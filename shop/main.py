"""Магазин игровой валюты."""
import json
import os
import sys
import threading
import uuid
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

import httpx
from fastapi import Depends, FastAPI, Query, Request

from config import ConfigError, DEFAULT_SHOP_FILE, load_config
from db import Database
from bonuses import BonusService
from errors import ApiError, register_error_handlers
from helpers import check_sign, money
from migrations import apply_migrations
from repository import repository, split_for_order
from schemas import (BonusesOut, GameOut, OkOut, OrderIn, OrderOut, OrdersPageOut, SalesRowOut,
                     SplitOut, UserIn, UserOut)
from validation import validate_game_fields

DB_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:5432/shop")
VENDOR = os.getenv("VENDOR_URL", "http://127.0.0.1:9000")
KEY = os.getenv("SUPPLIER_KEY", "test-key")
WORKER_ID = f"{os.getpid()}-{uuid.uuid4().hex[:8]}"
UNIT_LEASE_SECONDS = 8
UNIT_HTTP_TIMEOUT = 5
FINAL_SUPPLIER_STATUSES = {"COMPLETED": "completed", "FAILED": "failed", "CANCELED": "failed"}

try:
    SETTINGS = load_config(os.getenv("SHOP_FILE", str(DEFAULT_SHOP_FILE)))
except ConfigError as exc:
    print(f"Ошибка в файле настроек: {exc}", file=sys.stderr, flush=True)
    raise SystemExit(1)

app = FastAPI()
register_error_handlers(app)
DB = Database(DB_URL)
BONUSES = BonusService(DB)


async def raw_body(request: Request):
    return await request.body()


@app.on_event("startup")
def startup():
    apply_migrations(DB, {"settings": SETTINGS})
    with repository(DB) as tx:
        tx.backfill_order_snapshots(SETTINGS)
        tx.sync_promos(SETTINGS.promos)
    start_workers()


@app.on_event("shutdown")
def shutdown():
    stop_workers()


@app.get("/games", response_model=list[GameOut], response_model_exclude_none=True)
def games():
    return SETTINGS.public_games()


@app.put("/users/{user_id}", response_model=UserOut)
def put_user(user_id: str, body: UserIn):
    with repository(DB) as tx:
        tx.put_user(user_id, body.referrer_id, body.clan_inviter_id)
    return UserOut(id=user_id)


@app.get("/users/{user_id}/bonuses", response_model=BonusesOut)
def get_bonuses(user_id: str):
    available, pending, burning = BONUSES.summary(user_id)
    return BonusesOut(available=available, pending=pending, burning=burning)


@app.post("/orders", response_model=OrderOut, status_code=201)
def create_order(body: OrderIn):
    user_id = body.user_id
    game = body.game
    pack = body.pack
    qty = body.qty
    fields = body.fields
    promo = body.promo
    pay_bonuses = body.pay_bonuses

    pack_def = SETTINGS.find_pack(game, pack)
    if pack_def is None:
        raise ApiError(422, "unknown_pack")
    sku = pack_def.sku
    price = pack_def.price
    validate_game_fields(fields, {"fields": SETTINGS.game_fields(game)})

    with repository(DB) as tx:
        user = tx.get_user_order_context(user_id) if user_id else None
        if user_id and not user:
            raise ApiError(422, "unknown_user")
        if pay_bonuses:
            if not user_id:
                raise ApiError(422, "not_enough_bonuses")
            BONUSES.check_available(tx, user_id, pay_bonuses)
        if promo:
            p = tx.get_promo(promo)
            if not p:
                raise ApiError(422, "promo_invalid")
            if p[2] >= p[1]:
                raise ApiError(409, "promo_used")

    try:
        r = httpx.get(VENDOR + "/v1/packs", headers={"X-Api-Key": KEY}, timeout=10)
        cost = None
        available = False
        for p in r.json():
            if p["sku"] == sku:
                cost = Decimal(str(p["cost"]))
                available = p["available"]
        r = httpx.post(VENDOR + "/v1/players/check", json={"sku": sku, "fields": fields},
                       headers={"X-Api-Key": KEY}, timeout=10)
    except Exception:
        raise ApiError(503, "supplier_unavailable")
    if r.status_code == 404:
        raise ApiError(422, "player_not_found")
    if r.status_code != 200:
        raise ApiError(503, "supplier_unavailable")
    nickname = r.json()["nickname"]
    if not available or cost >= price:
        raise ApiError(409, "cannot_sell")

    order_id = str(uuid.uuid4())
    with repository(DB) as tx:
        user = tx.get_user_order_context(user_id) if user_id else None
        if user_id and not user:
            raise ApiError(422, "unknown_user")
        if pay_bonuses:
            BONUSES.check_available(tx, user_id, pay_bonuses)
        promo_percent = 0
        if promo:
            claimed = tx.claim_promo(promo)
            if not claimed:
                raise ApiError(409, "promo_used")
            promo_percent = claimed[0]
        split = split_for_order(SETTINGS, game, pack, price, cost, qty, promo_percent, user)
        total = price * qty - split.discount
        pay_amount = total - pay_bonuses
        if pay_amount <= 0:
            tx.restore_promo(promo)
            raise ApiError(422, "too_many_bonuses")
        if pay_bonuses:
            tx.lock_user(user_id)
        created_at = tx.now()
        tx.insert_order(order_id, user_id, game, pack, qty, fields, nickname, price, cost,
                        promo, promo_percent, total, pay_bonuses, pay_amount, None,
                        None, split, sku, created_at)
        if pay_bonuses:
            BONUSES.spend(tx, user_id, pay_bonuses, order_id)
    try:
        r = httpx.post(VENDOR + "/pay/invoices", json={"order_id": order_id, "amount": money(pay_amount)},
                       headers={"Idempotency-Key": order_id}, timeout=10)
        invoice = r.json()
        with repository(DB) as tx2:
            tx2.update_order_invoice(order_id, invoice["id"], invoice["url"])
    except Exception:
        with repository(DB) as tx2:
            tx2.lock_order(order_id)
            if pay_bonuses and user_id:
                BONUSES.restore_order_bonuses(tx2, order_id, user_id, pay_bonuses)
            if promo:
                tx2.restore_promo(promo)
            tx2.delete_order(order_id)
        raise ApiError(503, "supplier_unavailable")
    return order_json(order_id)


def build_order(o) -> OrderOut | None:
    if not o:
        return None
    return OrderOut(
        id=o[0],
        status=o[2],
        nickname=o[1],
        qty=o[3],
        delivered=o[4],
        total=money(o[5]),
        pay_bonuses=o[6],
        pay_amount=money(o[7]),
        pay_url=o[8],
        split=SplitOut(clan=o[9], cashback=o[10], referral=o[11],
                       discount=money(o[12]), shop=money(o[13])),
    )


def order_json(order_id) -> OrderOut | None:
    with repository(DB) as tx:
        o = tx.get_order_row(order_id)
    return build_order(o)


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: str):
    o = order_json(order_id)
    if not o:
        raise ApiError(404, "not_found")
    return o


@app.get("/users/{user_id}/orders", response_model=OrdersPageOut)
def user_orders(user_id: str, page: int = 1, per_page: int = 20):
    offset = (page - 1) * per_page
    with repository(DB) as tx:
        total, rows = tx.user_orders_page(user_id, per_page, offset)
    return OrdersPageOut(total=total, page=page, items=[build_order(r) for r in rows])


@app.get("/orders", response_model=list[OrderOut])
def find_orders(request: Request):
    values = list(request.query_params.values())
    if not values:
        raise ApiError(422, "bad_request")
    with repository(DB) as tx:
        rows = tx.find_orders_by_player(values[0], 50)
    return [build_order(r) for r in rows]


@app.get("/reports/sales", response_model=list[SalesRowOut])
def sales_report(date_from: str = Query(alias="from"), date_to: str = Query(alias="to")):
    with repository(DB) as tx:
        rows = tx.sales_report(date_from, date_to)
    return [
        SalesRowOut(date=str(r[0]), game=r[1], orders=r[2], delivered=r[3], revenue=money(r[4]))
        for r in rows
    ]


def accept_payment(event):
    order_id = event["order_id"]
    payment_id = event["payment_id"]
    amount = Decimal(str(event["amount"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    with repository(DB) as tx:
        now = tx.now()
        o = tx.lock_order_for_payment(order_id)
        if not o:
            raise ApiError(404, "not_found")
        if not tx.insert_payment(payment_id, order_id, amount, now):
            return False
        status, pay_amount, created_at, qty = o
        accepted = False
        if status == "awaiting_payment" and now >= created_at + timedelta(minutes=60):
            tx.expire_locked_order(order_id)
            tx.queue_refund(order_id, payment_id, amount, now)
            payment_status = "refunded"
        elif status == "awaiting_payment" and amount == Decimal(str(pay_amount)).quantize(Decimal("0.01")):
            tx.mark_order_processing(order_id, payment_id, qty)
            payment_status = "accepted"
            accepted = True
        else:
            tx.queue_refund(order_id, payment_id, amount, now)
            payment_status = "refunded"
        tx.update_payment_status(payment_id, payment_status)
        return accepted


def retry_delay(attempts, retry_after=0.0):
    base = min(0.5 * (2 ** max(attempts - 1, 0)), 8.0)
    return max(base, retry_after)


def parse_retry_after(response):
    value = response.headers.get("Retry-After")
    if value is None:
        return 0.0
    try:
        return max(0.0, float(value))
    except ValueError:
        return 0.0


def apply_supplier_events(tx, supplier_order_id):
    events = tx.unprocessed_supplier_events(supplier_order_id)
    if not events:
        return
    unit_status = None
    for _, status in events:
        mapped = FINAL_SUPPLIER_STATUSES.get(status)
        if mapped:
            unit_status = mapped
    if unit_status:
        tx.finish_unit_by_supplier_id(supplier_order_id, unit_status)
    tx.mark_supplier_events_processed([event_id for event_id, _ in events])


def close_failed_unit(tx, unit_id, order_id, error):
    tx.lock_order(order_id)
    if tx.finish_unit_with_lease(unit_id, WORKER_ID, "failed", error):
        close_order_if_ready(tx, order_id)


def is_permanent_submit_failure(response):
    if response.status_code < 500:
        return False
    try:
        detail = response.json().get("detail") or {}
    except Exception:
        return False
    return isinstance(detail, dict) and detail.get("code") == "KEY_REUSED"


def close_order_if_ready(tx, order_id):
    o = tx.lock_order(order_id)
    if not o or o[2] != "processing":
        return
    statuses = tx.order_unit_statuses(order_id)
    if not statuses or any(status not in ("completed", "failed") for status in statuses):
        return
    delivered = sum(1 for status in statuses if status == "completed")
    now = tx.now()
    user_id, qty, _, pay_amount, pay_bonuses, promo, payment_id, cl, cb, rf = o
    if delivered == qty:
        new_status = "completed"
    elif delivered > 0:
        new_status = "partially_completed"
    else:
        new_status = "cancelled"
    if delivered > 0 and user_id:
        BONUSES.credit_order_split(tx, o, delivered)
    if delivered < qty:
        paid = Decimal(str(pay_amount)).quantize(Decimal("0.01"))
        back = (paid * delivered / qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if payment_id:
            tx.queue_refund(order_id, payment_id, paid - back, now)
    if delivered == 0:
        if promo:
            tx.restore_promo(promo)
        if pay_bonuses and user_id:
            BONUSES.restore_order_bonuses(tx, order_id, user_id, pay_bonuses)
    tx.finish_order(order_id, new_status, delivered)


def submit_unit(unit):
    unit_id, order_id, unit_index, _, _, _, sku, fields, game, pack = unit
    if not isinstance(fields, dict):
        fields = json.loads(fields)
    if not sku:
        pack_def = SETTINGS.find_pack(game, pack)
        if pack_def is None:
            with repository(DB) as tx:
                close_failed_unit(tx, unit_id, order_id, "unknown_pack")
            return
        sku = pack_def.sku
    with repository(DB) as tx:
        attempts = tx.mark_unit_submitting(unit_id, WORKER_ID)
    if attempts is None:
        return
    try:
        r = httpx.post(VENDOR + "/v1/orders",
                       json={"sku": sku, "fields": fields, "client_ref": order_id},
                       headers={"X-Api-Key": KEY, "Idempotency-Key": f"{order_id}:{unit_index}"},
                       timeout=UNIT_HTTP_TIMEOUT)
    except Exception as exc:
        with repository(DB) as tx:
            tx.schedule_unit(unit_id, WORKER_ID, "submitting", retry_delay(attempts),
                             f"{type(exc).__name__}: {exc}"[:500])
        return
    if 200 <= r.status_code < 300:
        try:
            supplier_order_id = r.json()["id"]
        except Exception:
            supplier_order_id = None
        if not isinstance(supplier_order_id, str) or not supplier_order_id:
            with repository(DB) as tx:
                tx.schedule_unit(unit_id, WORKER_ID, "submitting", retry_delay(attempts),
                                 f"bad supplier response: {r.text[:200]}")
            return
        with repository(DB) as tx:
            o = tx.lock_order(order_id)
            if not o or o[2] != "processing":
                return
            if not tx.record_unit_submitted(unit_id, WORKER_ID, supplier_order_id):
                return
            apply_supplier_events(tx, supplier_order_id)
            close_order_if_ready(tx, order_id)
        return
    retry_after = parse_retry_after(r)
    if is_permanent_submit_failure(r):
        with repository(DB) as tx:
            close_failed_unit(tx, unit_id, order_id, f"{r.status_code} {r.text[:200]}")
        return
    next_status = "submitting" if r.status_code >= 500 else "new"
    with repository(DB) as tx:
        tx.schedule_unit(unit_id, WORKER_ID, next_status,
                         retry_delay(attempts, retry_after), f"{r.status_code} {r.text[:200]}")


def poll_unit(unit):
    unit_id, order_id, _, _, supplier_order_id, attempts, _, _, _, _ = unit
    try:
        r = httpx.get(VENDOR + "/v1/orders/" + supplier_order_id,
                      headers={"X-Api-Key": KEY}, timeout=UNIT_HTTP_TIMEOUT)
    except Exception as exc:
        with repository(DB) as tx:
            tx.schedule_unit(unit_id, WORKER_ID, "pending", retry_delay(attempts + 1),
                             f"{type(exc).__name__}: {exc}"[:500], increment_attempts=True)
        return
    if 200 <= r.status_code < 300:
        try:
            supplier_status = r.json()["status"]
        except Exception:
            supplier_status = None
        mapped = FINAL_SUPPLIER_STATUSES.get(supplier_status)
        if mapped:
            with repository(DB) as tx:
                tx.lock_order(order_id)
                if tx.finish_unit_with_lease(unit_id, WORKER_ID, mapped):
                    tx.mark_supplier_order_events_processed(supplier_order_id)
                    close_order_if_ready(tx, order_id)
                else:
                    tx.mark_supplier_order_events_processed(supplier_order_id)
            return
        with repository(DB) as tx:
            tx.schedule_unit(unit_id, WORKER_ID, "pending", 0.5, None)
        return
    retry_after = parse_retry_after(r)
    with repository(DB) as tx:
        tx.schedule_unit(unit_id, WORKER_ID, "pending", retry_delay(attempts + 1, retry_after),
                         f"{r.status_code} {r.text[:200]}", increment_attempts=True)


def process_due_units():
    for _ in range(20):
        with repository(DB) as tx:
            unit = tx.claim_due_unit(WORKER_ID, UNIT_LEASE_SECONDS)
        if not unit:
            return
        try:
            if unit[3] in ("new", "submitting"):
                submit_unit(unit)
            else:
                poll_unit(unit)
        except Exception as exc:
            print("закуп штуки:", unit[1], unit[2], exc, file=sys.stderr, flush=True)
            try:
                with repository(DB) as tx:
                    if unit[3] in ("new", "submitting"):
                        tx.schedule_unit(unit[0], WORKER_ID, "submitting",
                                         retry_delay(unit[5] + 1), f"{type(exc).__name__}: {exc}"[:500])
                    else:
                        tx.schedule_unit(unit[0], WORKER_ID, "pending",
                                         retry_delay(unit[5] + 1), f"{type(exc).__name__}: {exc}"[:500],
                                         increment_attempts=True)
            except Exception as schedule_exc:
                print("закуп штуки: не удалось отложить", unit[0], schedule_exc,
                      file=sys.stderr, flush=True)


def process_pending_refunds():
    with repository(DB) as tx:
        pending = tx.pending_refunds(50)
    for refund_id, payment_id, amount, key in pending:
        try:
            r = httpx.post(VENDOR + "/pay/refunds",
                           json={"payment_id": payment_id, "amount": money(amount)},
                           headers={"Idempotency-Key": key}, timeout=10)
        except Exception as exc:
            print("возврат не прошёл", payment_id, exc)
            continue
        if 200 <= r.status_code < 300:
            with repository(DB) as tx:
                tx.mark_refund_done(refund_id)
        else:
            print("возврат не прошёл", payment_id, r.status_code, r.text)


def expire_due_orders():
    with repository(DB) as tx:
        now = tx.now()
        for (order_id,) in tx.due_order_ids(now - timedelta(minutes=60)):
            tx.expire_locked_order(order_id)


_worker_stop = threading.Event()
_worker_thread = None
_worker_lock = threading.Lock()


def _worker_loop():
    while not _worker_stop.is_set():
        try:
            expire_due_orders()
            process_pending_refunds()
            process_due_units()
        except Exception as exc:
            print("фоновая задача:", exc, file=sys.stderr, flush=True)
        _worker_stop.wait(0.25)


def start_workers():
    global _worker_thread
    with _worker_lock:
        if _worker_thread is not None and _worker_thread.is_alive():
            return
        _worker_stop.clear()
        _worker_thread = threading.Thread(target=_worker_loop, name="shop-worker", daemon=True)
        _worker_thread.start()


def stop_workers():
    global _worker_thread
    with _worker_lock:
        thread = _worker_thread
        _worker_thread = None
        _worker_stop.set()
    if thread is not None:
        thread.join(timeout=5)


@app.post("/webhooks/pay", response_model=OkOut)
def pay_webhook(request: Request, raw: bytes = Depends(raw_body)):
    if not check_sign(raw, request.headers.get("X-Signature"), "PAY_WEBHOOK_SECRET"):
        raise ApiError(401, "bad_signature")
    event = json.loads(raw)
    accept_payment(event)
    return OkOut(ok=True)


@app.post("/webhooks/supplier", response_model=OkOut)
def supplier_webhook(request: Request, raw: bytes = Depends(raw_body)):
    if not check_sign(raw, request.headers.get("X-Signature"), "SUPPLIER_WEBHOOK_SECRET"):
        raise ApiError(401, "bad_signature")
    event = json.loads(raw)
    event_id = event.get("event_id")
    supplier_order_id = event.get("order_id")
    client_ref = event.get("client_ref")
    status = event.get("status")
    if not all(isinstance(value, str) and value for value in (event_id, supplier_order_id, status)):
        return OkOut(ok=True)
    with repository(DB) as tx:
        inserted = tx.insert_supplier_event(
            event_id, supplier_order_id, client_ref if isinstance(client_ref, str) else None, status)
        if not inserted:
            return OkOut(ok=True)
        order_id = client_ref if isinstance(client_ref, str) else None
        if order_id:
            tx.lock_order(order_id)
        ref = tx.unit_ref_by_supplier_order_id(supplier_order_id)
        if ref:
            _, unit_order_id = ref
            if unit_order_id != order_id:
                tx.lock_order(unit_order_id)
            apply_supplier_events(tx, supplier_order_id)
            close_order_if_ready(tx, unit_order_id)
    return OkOut(ok=True)


if os.getenv("TEST_MODE") == "1":
    @app.post("/test/bonuses", response_model=OkOut)
    def test_bonuses(body: dict):
        expires_in_days = body.get("expires_in_days")
        expires_at = None
        if expires_in_days is not None:
            if isinstance(expires_in_days, bool) or not isinstance(expires_in_days, (int, float)) or expires_in_days < 0:
                raise ApiError(422, "bad_request")
            with repository(DB) as tx:
                expires_at = tx.now() + timedelta(days=expires_in_days)
        BONUSES.grant(body["user_id"], body["amount"], expires_at)
        return OkOut(ok=True)

    @app.post("/test/advance", response_model=OkOut)
    def test_advance(body: dict):
        seconds = body.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise ApiError(422, "bad_request")
        with repository(DB) as tx:
            tx.advance_clock(seconds)
        return OkOut(ok=True)
