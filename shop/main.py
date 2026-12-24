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
import psycopg
from fastapi import Depends, FastAPI, Query, Request

import clock
from config import ConfigError, DEFAULT_SHOP_FILE, load_config
from errors import ApiError, register_error_handlers
from helpers import check_sign, money
from pricing import calculate_split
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

def connect():
    return psycopg.connect(DB_URL)


async def raw_body(request: Request):
    return await request.body()


def split_for_order(game, pack, price, cost, qty, promo_percent, user):
    clan_percent, cashback_percent, referral_percent = SETTINGS.bonus_for(game, pack)
    return calculate_split(
        price=Decimal(str(price)),
        cost=Decimal(str(cost)),
        qty=qty,
        clan_percent=clan_percent,
        cashback_percent=cashback_percent,
        referral_percent=referral_percent,
        promo_percent=Decimal(str(promo_percent or 0)),
        has_user=user is not None,
        has_clan_inviter=bool(user and user[2]),
        has_referrer=bool(user and user[1]),
    )


@app.on_event("startup")
def startup():
    con = connect()
    cur = con.cursor()
    cur.execute("""create table if not exists users (
        id text primary key, referrer_id text, clan_inviter_id text, balance int not null default 0)""")
    cur.execute("""create table if not exists promos (
        code text primary key, percent int, max_uses int, used int not null default 0)""")
    cur.execute("""create table if not exists orders (
        id text primary key, user_id text, game text, pack text, qty int, fields text, nickname text,
        status text, price double precision, cost double precision, promo text, promo_percent int,
        total double precision, pay_bonuses int, pay_amount double precision,
        delivered int not null default 0, invoice_id text, pay_url text, payment_id text,
        created_at timestamptz default now(), split_clan int, split_cashback int, split_referral int,
        split_discount numeric(14,2), split_shop numeric(14,2), sku text)""")
    cur.execute("""alter table orders
        add column if not exists split_clan int,
        add column if not exists split_cashback int,
        add column if not exists split_referral int,
        add column if not exists split_discount numeric(14,2),
        add column if not exists split_shop numeric(14,2),
        add column if not exists sku text""")
    cur.execute("select id, game, pack from orders where sku is null")
    for order_id, game, pack in cur.fetchall():
        pack_def = SETTINGS.find_pack(game, pack)
        if pack_def is not None:
            cur.execute("update orders set sku = %s where id = %s", (pack_def.sku, order_id))
    cur.execute("select id, user_id, game, pack, qty, price, cost, promo_percent from orders where split_clan is null")
    for o in cur.fetchall():
        user = None
        if o[1]:
            cur.execute("select id, referrer_id, clan_inviter_id from users where id = %s", (o[1],))
            user = cur.fetchone()
        s = split_for_order(o[2], o[3], o[5], o[6], o[4], o[7], user)
        cur.execute(
            "update orders set split_clan = %s, split_cashback = %s, split_referral = %s, "
            "split_discount = %s, split_shop = %s where id = %s",
            (s.clan, s.cashback, s.referral, s.discount, s.shop, o[0]))
    for promo in SETTINGS.promos:
        cur.execute(
            "insert into promos (code, percent, max_uses) values (%s, %s, %s) "
            "on conflict (code) do update set percent = excluded.percent, max_uses = excluded.max_uses",
            (promo.code, promo.percent, promo.max_uses))
    cur.execute("delete from promos where code <> all(%s)", ([promo.code for promo in SETTINGS.promos],))
    cur.execute("""create table if not exists payments (
        payment_id text primary key,
        order_id text not null,
        amount numeric(14,2) not null,
        status text not null,
        created_at timestamptz not null)""")
    cur.execute("""create table if not exists refunds (
        id bigserial primary key,
        order_id text,
        payment_id text not null unique,
        amount numeric(14,2) not null,
        idempotency_key text not null unique,
        status text not null,
        created_at timestamptz not null)""")
    clock.init(cur)
    con.commit()
    con.close()
    start_workers()


@app.on_event("shutdown")
def shutdown():
    stop_workers()


@app.get("/games", response_model=list[GameOut], response_model_exclude_none=True)
def games():
    return SETTINGS.public_games()


@app.put("/users/{user_id}", response_model=UserOut)
def put_user(user_id: str, body: UserIn):
    with connect() as con:
        cur = con.cursor()
        cur.execute("select id from users where id = %s", (user_id,))
        if cur.fetchone():
            cur.execute("update users set referrer_id = %s, clan_inviter_id = %s where id = %s",
                        (body.referrer_id, body.clan_inviter_id, user_id))
        else:
            cur.execute("insert into users (id, referrer_id, clan_inviter_id) values (%s, %s, %s)",
                        (user_id, body.referrer_id, body.clan_inviter_id))
    return UserOut(id=user_id)


@app.get("/users/{user_id}/bonuses", response_model=BonusesOut)
def get_bonuses(user_id: str):
    with connect() as con:
        cur = con.cursor()
        cur.execute("select balance from users where id = %s", (user_id,))
        row = cur.fetchone()
    if not row:
        raise ApiError(404, "not_found")
    return BonusesOut(available=row[0])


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

    with connect() as con:
        cur = con.cursor()
        user = None
        if user_id:
            cur.execute("select id, referrer_id, clan_inviter_id, balance from users where id = %s", (user_id,))
            user = cur.fetchone()
            if not user:
                raise ApiError(422, "unknown_user")
        if pay_bonuses:
            if not user or user[3] < pay_bonuses:
                raise ApiError(422, "not_enough_bonuses")

        promo_percent = 0
        if promo:
            cur.execute("select percent, max_uses, used from promos where code = %s", (promo,))
            p = cur.fetchone()
            if not p:
                raise ApiError(422, "promo_invalid")
            if p[2] >= p[1]:
                raise ApiError(409, "promo_used")
            promo_percent = p[0]

        # спрашиваем поставщика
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
            cur.execute("update promos set used = used + 1 where code = %s and used < max_uses returning percent",
                        (promo,))
            claimed = cur.fetchone()
            if not claimed:
                raise ApiError(409, "promo_used")
            promo_percent = claimed[0]

        split = split_for_order(game, pack, price, cost, qty, promo_percent, user)
        total = price * qty - split.discount
        pay_amount = total - pay_bonuses
        if pay_amount <= 0:
            raise ApiError(422, "too_many_bonuses")

        order_id = str(uuid.uuid4())
        r = httpx.post(VENDOR + "/pay/invoices", json={"order_id": order_id, "amount": money(pay_amount)},
                       headers={"Idempotency-Key": order_id}, timeout=10)
        invoice = r.json()
        created_at = clock.now(cur)
        cur.execute(
            "insert into orders (id, user_id, game, pack, qty, fields, nickname, status, price, cost, promo, "
            "promo_percent, total, pay_bonuses, pay_amount, invoice_id, pay_url, split_clan, split_cashback, "
            "split_referral, split_discount, split_shop, sku, created_at) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (order_id, user_id, game, pack, qty, json.dumps(fields), nickname, "awaiting_payment", price, cost,
             promo, promo_percent, total, pay_bonuses, pay_amount, invoice["id"], invoice["url"],
             split.clan, split.cashback, split.referral, split.discount, split.shop, sku, created_at))
        if pay_bonuses:
            cur.execute("update users set balance = balance - %s where id = %s", (pay_bonuses, user_id))
    return order_json(order_id)


def order_json(order_id) -> OrderOut | None:
    with connect() as con:
        cur = con.cursor()
        cur.execute("select id, nickname, status, qty, delivered, total, pay_bonuses, pay_amount, pay_url, "
                    "split_clan, split_cashback, split_referral, split_discount, split_shop "
                    "from orders where id = %s", (order_id,))
        o = cur.fetchone()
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
    with connect() as con:
        cur = con.cursor()
        cur.execute("select id, created_at from orders where user_id = '%s'" % user_id)
        rows = cur.fetchall()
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
    con = connect()
    cur = con.cursor()
    cur.execute("select id, fields, created_at from orders")
    found = []
    for r in cur.fetchall():
        fields = json.loads(r[1])
        if any(isinstance(value, str) and value == wanted for value in fields.values()):
            found.append(r)
    con.close()
    found.sort(key=lambda r: (r[2], r[0]), reverse=True)
    return [order_json(r[0]) for r in found[:50]]


@app.get("/reports/sales", response_model=list[SalesRowOut])
def sales_report(date_from: str = Query(alias="from"), date_to: str = Query(alias="to")):
    # продажи по дням и играм, дни по Москве
    with connect() as con:
        cur = con.cursor()
        cur.execute("select game, status, total, delivered, created_at from orders")
        rows = cur.fetchall()
    msk = timezone(timedelta(hours=3))
    res = {}
    for r in rows:
        day = r[4].astimezone(msk).strftime("%Y-%m-%d")
        if day < date_from or day > date_to:
            continue
        if r[1] != "completed" and r[1] != "partially_completed":
            continue
        if (day, r[0]) not in res:
            res[(day, r[0])] = [0, 0, 0.0]
        res[(day, r[0])][0] += 1
        res[(day, r[0])][1] += r[3]
        res[(day, r[0])][2] += r[2]
    out = []
    for k in sorted(res):
        out.append(SalesRowOut(date=k[0], game=k[1], orders=res[k][0], delivered=res[k][1],
                               revenue=money(res[k][2])))
    return out


def queue_refund(cur, order_id, payment_id, amount, now):
    if amount <= 0:
        return
    cur.execute(
        "insert into refunds (order_id, payment_id, amount, idempotency_key, status, created_at) "
        "values (%s, %s, %s, %s, 'pending', %s) on conflict (payment_id) do nothing",
        (order_id, payment_id, amount, f"refund:{payment_id}", now))


def restore_order_resources(cur, user_id, promo, pay_bonuses):
    if pay_bonuses and user_id:
        cur.execute("update users set balance = balance + %s where id = %s", (pay_bonuses, user_id))
    if promo:
        cur.execute("update promos set used = used - 1 where code = %s and used > 0", (promo,))


def expire_locked_order(cur, order_id):
    cur.execute("select status, user_id, promo, pay_bonuses from orders where id = %s", (order_id,))
    o = cur.fetchone()
    if not o or o[0] != "awaiting_payment":
        return False
    cur.execute("update orders set status = 'expired' where id = %s and status = 'awaiting_payment'", (order_id,))
    restore_order_resources(cur, o[1], o[2], o[3])
    return True


def accept_payment(event):
    order_id = event["order_id"]
    payment_id = event["payment_id"]
    amount = Decimal(str(event["amount"])).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    with connect() as con:
        cur = con.cursor()
        now = clock.now(cur)
        cur.execute(
            "insert into payments (payment_id, order_id, amount, status, created_at) "
            "values (%s, %s, %s, 'received', %s) on conflict (payment_id) do nothing returning payment_id",
            (payment_id, order_id, amount, now))
        if not cur.fetchone():
            return False
        cur.execute("select status, pay_amount, created_at from orders where id = %s for update", (order_id,))
        o = cur.fetchone()
        if not o:
            raise ApiError(404, "not_found")
        status, pay_amount, created_at = o
        accepted = False
        if status == "awaiting_payment" and now >= created_at + timedelta(minutes=60):
            expire_locked_order(cur, order_id)
            queue_refund(cur, order_id, payment_id, amount, now)
            payment_status = "refunded"
        elif status == "awaiting_payment" and amount == Decimal(str(pay_amount)).quantize(Decimal("0.01")):
            cur.execute("update orders set status = 'processing', payment_id = %s where id = %s",
                        (payment_id, order_id))
            payment_status = "accepted"
            accepted = True
        else:
            queue_refund(cur, order_id, payment_id, amount, now)
            payment_status = "refunded"
        cur.execute("update payments set status = %s where payment_id = %s", (payment_status, payment_id))
        return accepted


def fulfill_order(order_id):
    with connect() as con:
        cur = con.cursor()
        cur.execute("select game, pack, qty, fields, status, sku from orders where id = %s", (order_id,))
        o = cur.fetchone()
    if not o or o[4] != "processing":
        return
    game, pack, qty, fields, _, sku = o
    if not sku:
        pack_def = SETTINGS.find_pack(game, pack)
        if pack_def is None:
            raise ApiError(409, "cannot_sell")
        sku = pack_def.sku
    delivered = 0
    for i in range(qty):
        r = httpx.post(VENDOR + "/v1/orders",
                       json={"sku": sku, "fields": json.loads(fields), "client_ref": order_id},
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
    with connect() as con:
        cur = con.cursor()
        now = clock.now(cur)
        cur.execute("select user_id, qty, status, pay_amount, pay_bonuses, promo, payment_id, "
                    "split_clan, split_cashback, split_referral from orders where id = %s for update",
                    (order_id,))
        o = cur.fetchone()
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
            cur.execute("select id, referrer_id, clan_inviter_id from users where id = %s", (user_id,))
            user = cur.fetchone()
            if user:
                if user[2] and cl:
                    cur.execute("update users set balance = balance + %s where id = %s",
                                (cl * delivered // qty, user[2]))
                if cb:
                    cur.execute("update users set balance = balance + %s where id = %s",
                                (cb * delivered // qty, user[0]))
                if user[1] and rf:
                    cur.execute("update users set balance = balance + %s where id = %s",
                                (rf * delivered // qty, user[1]))
        if delivered < qty:
            paid = Decimal(str(pay_amount)).quantize(Decimal("0.01"))
            back = (paid * delivered / qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if payment_id:
                queue_refund(cur, order_id, payment_id, paid - back, now)
        if delivered == 0:
            restore_order_resources(cur, user_id, promo, pay_bonuses)
        cur.execute("update orders set status = %s, delivered = %s where id = %s",
                    (new_status, delivered, order_id))


def process_pending_refunds():
    with connect() as con:
        cur = con.cursor()
        cur.execute("select id, payment_id, amount, idempotency_key from refunds "
                    "where status = 'pending' order by id limit 50")
        pending = cur.fetchall()
    for refund_id, payment_id, amount, key in pending:
        try:
            r = httpx.post(VENDOR + "/pay/refunds",
                           json={"payment_id": payment_id, "amount": money(amount)},
                           headers={"Idempotency-Key": key}, timeout=10)
        except Exception as exc:
            print("возврат не прошёл", payment_id, exc)
            continue
        if 200 <= r.status_code < 300:
            with connect() as con:
                con.cursor().execute("update refunds set status = 'done' where id = %s and status = 'pending'",
                                     (refund_id,))
        else:
            print("возврат не прошёл", payment_id, r.status_code, r.text)


def expire_due_orders():
    with connect() as con:
        cur = con.cursor()
        now = clock.now(cur)
        cur.execute("select id from orders where status = 'awaiting_payment' "
                    "and created_at + interval '60 minutes' <= %s for update skip locked", (now,))
        for (order_id,) in cur.fetchall():
            expire_locked_order(cur, order_id)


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
    # статус закупа узнаём сами, см. pay_webhook
    return OkOut(ok=True)


if os.getenv("TEST_MODE") == "1":
    @app.post("/test/bonuses", response_model=OkOut)
    def test_bonuses(body: dict):
        con = connect()
        cur = con.cursor()
        cur.execute("update users set balance = balance + %s where id = %s", (body["amount"], body["user_id"]))
        con.commit()
        con.close()
        return OkOut(ok=True)

    @app.post("/test/advance", response_model=OkOut)
    def test_advance(body: dict):
        seconds = body.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise ApiError(422, "bad_request")
        with connect() as con:
            clock.advance(con.cursor(), seconds)
        return OkOut(ok=True)
