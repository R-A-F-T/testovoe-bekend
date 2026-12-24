"""Магазин игровой валюты."""
import json
import os
import sys
import threading
import time
import uuid
from datetime import timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

import httpx
from fastapi import Depends, FastAPI, Query, Request

from config import ConfigError, DEFAULT_SHOP_FILE, load_config
from db import Database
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

try:
    SETTINGS = load_config(os.getenv("SHOP_FILE", str(DEFAULT_SHOP_FILE)))
except ConfigError as exc:
    print(f"Ошибка в файле настроек: {exc}", file=sys.stderr, flush=True)
    raise SystemExit(1)

app = FastAPI()
register_error_handlers(app)
DB = Database(DB_URL)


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
    with repository(DB) as tx:
        balance = tx.get_balance(user_id)
    if balance is None:
        raise ApiError(404, "not_found")
    return BonusesOut(available=balance)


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
        user = None
        if user_id:
            user = tx.get_user_order_context(user_id)
            if not user:
                raise ApiError(422, "unknown_user")
        if pay_bonuses:
            if not user or user[3] < pay_bonuses:
                raise ApiError(422, "not_enough_bonuses")

        promo_percent = 0
        if promo:
            p = tx.get_promo(promo)
            if not p:
                raise ApiError(422, "promo_invalid")
            if p[2] >= p[1]:
                raise ApiError(409, "promo_used")
            promo_percent = p[0]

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

        if promo:
            claimed = tx.claim_promo(promo)
            if not claimed:
                raise ApiError(409, "promo_used")
            promo_percent = claimed[0]

        split = split_for_order(SETTINGS, game, pack, price, cost, qty, promo_percent, user)
        total = price * qty - split.discount
        pay_amount = total - pay_bonuses
        if pay_amount <= 0:
            raise ApiError(422, "too_many_bonuses")

        order_id = str(uuid.uuid4())
        r = httpx.post(VENDOR + "/pay/invoices", json={"order_id": order_id, "amount": money(pay_amount)},
                       headers={"Idempotency-Key": order_id}, timeout=10)
        invoice = r.json()
        created_at = tx.now()
        tx.insert_order(order_id, user_id, game, pack, qty, fields, nickname, price, cost,
                        promo, promo_percent, total, pay_bonuses, pay_amount, invoice["id"],
                        invoice["url"], split, sku, created_at)
        if pay_bonuses:
            tx.deduct_balance(user_id, pay_bonuses)
    return order_json(order_id)


def order_json(order_id) -> OrderOut | None:
    with repository(DB) as tx:
        o = tx.get_order_row(order_id)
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


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: str):
    o = order_json(order_id)
    if not o:
        raise ApiError(404, "not_found")
    return o


@app.get("/users/{user_id}/orders", response_model=OrdersPageOut)
def user_orders(user_id: str, page: int = 1, per_page: int = 20):
    with repository(DB) as tx:
        rows = tx.orders_for_user(user_id)
    rows.sort(key=lambda r: (r[1], r[0]), reverse=True)
    items = [order_json(r[0]) for r in rows]
    start = (page - 1) * per_page
    return OrdersPageOut(total=len(items), page=page, items=items[start:start + per_page])


@app.get("/orders", response_model=list[OrderOut])
def find_orders(request: Request):
    values = list(request.query_params.values())
    if not values:
        raise ApiError(422, "bad_request")
    wanted = values[0]
    with repository(DB) as tx:
        rows = tx.all_order_fields()
    found = []
    for r in rows:
        fields = r[1] if isinstance(r[1], dict) else json.loads(r[1])
        if any(isinstance(value, str) and value == wanted for value in fields.values()):
            found.append(r)
    found.sort(key=lambda r: (r[2], r[0]), reverse=True)
    return [order_json(r[0]) for r in found[:50]]


@app.get("/reports/sales", response_model=list[SalesRowOut])
def sales_report(date_from: str = Query(alias="from"), date_to: str = Query(alias="to")):
    with repository(DB) as tx:
        rows = tx.all_orders_for_report()
    msk = timezone(timedelta(hours=3))
    res = {}
    for r in rows:
        day = r[4].astimezone(msk).strftime("%Y-%m-%d")
        if day < date_from or day > date_to:
            continue
        if r[1] != "completed" and r[1] != "partially_completed":
            continue
        if (day, r[0]) not in res:
            res[(day, r[0])] = [0, 0, Decimal("0")]
        res[(day, r[0])][0] += 1
        res[(day, r[0])][1] += r[3]
        res[(day, r[0])][2] += r[2]
    out = []
    for k in sorted(res):
        out.append(SalesRowOut(date=k[0], game=k[1], orders=res[k][0], delivered=res[k][1],
                               revenue=money(res[k][2])))
    return out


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
        status, pay_amount, created_at = o
        accepted = False
        if status == "awaiting_payment" and now >= created_at + timedelta(minutes=60):
            tx.expire_locked_order(order_id)
            tx.queue_refund(order_id, payment_id, amount, now)
            payment_status = "refunded"
        elif status == "awaiting_payment" and amount == Decimal(str(pay_amount)).quantize(Decimal("0.01")):
            tx.mark_order_processing(order_id, payment_id)
            payment_status = "accepted"
            accepted = True
        else:
            tx.queue_refund(order_id, payment_id, amount, now)
            payment_status = "refunded"
        tx.update_payment_status(payment_id, payment_status)
        return accepted


def fulfill_order(order_id):
    with repository(DB) as tx:
        o = tx.get_order_for_fulfill(order_id)
    if not o or o[4] != "processing":
        return
    game, pack, qty, fields, _, sku = o
    if not sku:
        pack_def = SETTINGS.find_pack(game, pack)
        if pack_def is None:
            raise ApiError(409, "cannot_sell")
        sku = pack_def.sku
    fields = fields if isinstance(fields, dict) else json.loads(fields)
    delivered = 0
    for i in range(qty):
        r = httpx.post(VENDOR + "/v1/orders",
                       json={"sku": sku, "fields": fields, "client_ref": order_id},
                       headers={"X-Api-Key": KEY, "Idempotency-Key": f"{order_id}:{i}"}, timeout=10)
        if r.status_code != 201:
            print("поставщик не принял заказ", order_id, r.status_code, r.text)
            continue
        supplier_id = r.json()["id"]
        status = "PENDING"
        for _ in range(100):
            status = httpx.get(VENDOR + "/v1/orders/" + supplier_id, headers={"X-Api-Key": KEY}).json()["status"]
            if status in ("COMPLETED", "FAILED", "CANCELED"):
                break
            time.sleep(0.3)
        if status == "COMPLETED":
            delivered = delivered + 1
    close_order(order_id, delivered)


def close_order(order_id, delivered):
    with repository(DB) as tx:
        now = tx.now()
        o = tx.lock_order_for_close(order_id)
        if not o or o[2] != "processing":
            return
        user_id, qty, _, pay_amount, pay_bonuses, promo, payment_id, cl, cb, rf = o
        if delivered == qty:
            new_status = "completed"
        elif delivered > 0:
            new_status = "partially_completed"
        else:
            new_status = "cancelled"
        if delivered > 0 and user_id:
            user = tx.get_user_relations(user_id)
            if user:
                if user[2] and cl:
                    tx.add_balance(user[2], cl * delivered // qty)
                if cb:
                    tx.add_balance(user[0], cb * delivered // qty)
                if user[1] and rf:
                    tx.add_balance(user[1], rf * delivered // qty)
        if delivered < qty:
            paid = Decimal(str(pay_amount)).quantize(Decimal("0.01"))
            back = (paid * delivered / qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if payment_id:
                tx.queue_refund(order_id, payment_id, paid - back, now)
        if delivered == 0:
            tx.restore_order_resources(user_id, promo, pay_bonuses)
        tx.finish_order(order_id, new_status, delivered)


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
    if accept_payment(event):
        fulfill_order(event["order_id"])
    return OkOut(ok=True)


@app.post("/webhooks/supplier", response_model=OkOut)
def supplier_webhook(request: Request, raw: bytes = Depends(raw_body)):
    if not check_sign(raw, request.headers.get("X-Signature"), "SUPPLIER_WEBHOOK_SECRET"):
        raise ApiError(401, "bad_signature")
    return OkOut(ok=True)


if os.getenv("TEST_MODE") == "1":
    @app.post("/test/bonuses", response_model=OkOut)
    def test_bonuses(body: dict):
        with repository(DB) as tx:
            tx.add_balance(body["user_id"], body["amount"])
        return OkOut(ok=True)

    @app.post("/test/advance", response_model=OkOut)
    def test_advance(body: dict):
        seconds = body.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise ApiError(422, "bad_request")
        with repository(DB) as tx:
            tx.advance_clock(seconds)
        return OkOut(ok=True)
