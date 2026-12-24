"""Магазин игровой валюты."""
import json
import os
import time
import uuid
from datetime import timedelta, timezone

import httpx
import psycopg
from fastapi import Depends, FastAPI, Query, Request

from errors import ApiError, register_error_handlers
from helpers import check_sign, get_cashback, get_clan, get_referral, money
from schemas import (BonusesOut, GameOut, OkOut, OrderIn, OrderOut, OrdersPageOut, SalesRowOut,
                     SplitOut, UserIn, UserOut)
from validation import validate_game_fields

DB_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:5432/shop")
VENDOR = os.getenv("VENDOR_URL", "http://127.0.0.1:9000")
KEY = os.getenv("SUPPLIER_KEY", "test-key")

app = FastAPI()
register_error_handlers(app)

GAMES = [
    {
        "slug": "star-arena",
        "title": "Star Arena",
        "fields": [{"name": "player_id", "label": "ID игрока", "pattern": "[0-9]{6,12}"}],
        "packs": [
            {"id": "sa-100", "title": "100 звёзд", "price": "300.00"},
            {"id": "sa-500", "title": "500 звёзд", "price": "704.00"},
        ],
    },
    {
        "slug": "nova-legends",
        "title": "Nova Legends",
        "fields": [
            {"name": "player_id", "label": "ID игрока", "pattern": "[0-9]{6,12}"},
            {"name": "server", "label": "Сервер", "options": ["eu", "asia"]},
        ],
        "packs": [
            {"id": "nl-60", "title": "60 кристаллов", "price": "195.00"},
            {"id": "nl-10", "title": "10 кристаллов", "price": "40.50"},
        ],
    },
]

# товар -> [игра, sku поставщика, цена]
PACKS = {
    "sa-100": ["star-arena", "SA100", 300.0],
    "sa-500": ["star-arena", "SA500", 704.0],
    "nl-60": ["nova-legends", "NL60", 195.0],
    "nl-10": ["nova-legends", "NL10", 40.5],
}
GAME_BY_SLUG = {game["slug"]: game for game in GAMES}


def connect():
    return psycopg.connect(DB_URL)


async def raw_body(request: Request):
    return await request.body()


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
        created_at timestamptz default now())""")
    for p in [("HALF", 50, 1000), ("THIRD", 33, 1000), ("LAST", 50, 1)]:
        cur.execute("insert into promos (code, percent, max_uses) values (%s, %s, %s) on conflict do nothing", p)
    con.commit()
    con.close()


@app.get("/games", response_model=list[GameOut], response_model_exclude_none=True)
def games():
    return GAMES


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

    if pack not in PACKS or PACKS[pack][0] != game:
        raise ApiError(422, "unknown_pack")
    sku = PACKS[pack][1]
    price = PACKS[pack][2]
    validate_game_fields(fields, GAME_BY_SLUG[game])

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
                    cost = float(p["cost"])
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

        # считаем скидку
        markup = (price - cost) * qty
        clan = 0
        if user and user[2]:
            clan = round(markup * get_clan(game, pack) / 100)
        cashback = round((markup - clan) * get_cashback(game, pack) / 100)
        referral = round((markup - clan) * get_referral(game, pack) / 100)
        if not user:
            cashback = 0
        if not user or not user[1]:
            referral = 0
        discount = 0
        if promo:
            discount = round((markup - clan - cashback - referral) * promo_percent / 100, 2)
        total = price * qty - discount
        pay_amount = total - pay_bonuses
        if pay_amount <= 0:
            raise ApiError(422, "too_many_bonuses")

        order_id = str(uuid.uuid4())
        r = httpx.post(VENDOR + "/pay/invoices", json={"order_id": order_id, "amount": money(pay_amount)},
                       headers={"Idempotency-Key": order_id}, timeout=10)
        invoice = r.json()
        cur.execute(
            "insert into orders (id, user_id, game, pack, qty, fields, nickname, status, price, cost, promo, "
            "promo_percent, total, pay_bonuses, pay_amount, invoice_id, pay_url) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (order_id, user_id, game, pack, qty, json.dumps(fields), nickname, "awaiting_payment", price, cost,
             promo, promo_percent, total, pay_bonuses, pay_amount, invoice["id"], invoice["url"]))
        if promo:
            cur.execute("update promos set used = used + 1 where code = %s", (promo,))
        if pay_bonuses:
            cur.execute("update users set balance = balance - %s where id = %s", (pay_bonuses, user_id))
    return order_json(order_id)


def order_json(order_id) -> OrderOut | None:
    with connect() as con:
        cur = con.cursor()
        cur.execute("select id, user_id, game, pack, qty, nickname, status, price, cost, promo, promo_percent, "
                    "total, pay_bonuses, pay_amount, delivered, pay_url from orders where id = %s", (order_id,))
        o = cur.fetchone()
        if not o:
            return None
        user = None
        if o[1]:
            cur.execute("select id, referrer_id, clan_inviter_id from users where id = %s", (o[1],))
            user = cur.fetchone()
    markup = (o[7] - o[8]) * o[4]
    clan = 0
    if user and user[2]:
        clan = round(markup * get_clan(o[2], o[3]) / 100)
    base = markup - clan
    cashback = round(base * get_cashback(o[2], o[3]) / 100)
    referral = round(base * get_referral(o[2], o[3]) / 100)
    if not user:
        cashback = 0
        referral = 0
    elif not user[1]:
        referral = 0
    discount = 0
    if o[9]:
        discount = round((base - cashback - referral) * o[10] / 100, 2)
    shop = base - cashback - referral - discount
    return OrderOut(
        id=o[0],
        status=o[6],
        nickname=o[5],
        qty=o[4],
        delivered=o[14],
        total=money(o[11]),
        pay_bonuses=o[12],
        pay_amount=money(o[13]),
        pay_url=o[15],
        split=SplitOut(clan=clan, cashback=cashback, referral=referral, discount=money(discount), shop=money(shop)),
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
def find_orders(player_id: str):
    # для поддержки: заказы по ID игрока
    con = connect()
    cur = con.cursor()
    cur.execute("select id, fields, created_at from orders")
    found = []
    for r in cur.fetchall():
        if json.loads(r[1]).get("player_id") == player_id:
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


@app.post("/webhooks/pay", response_model=OkOut)
def pay_webhook(request: Request, raw: bytes = Depends(raw_body)):
    if not check_sign(raw, request.headers.get("X-Signature"), "PAY_WEBHOOK_SECRET"):
        raise ApiError(401, "bad_signature")
    event = json.loads(raw)
    con = connect()
    cur = con.cursor()
    cur.execute("select id, user_id, game, pack, qty, fields, status, price, cost, promo, promo_percent, "
                "pay_bonuses, pay_amount from orders where id = %s", (event["order_id"],))
    o = cur.fetchone()
    if not o:
        con.close()
        raise ApiError(404, "not_found")
    if o[6] != "awaiting_payment":
        con.close()
        return OkOut(ok=True)
    order_id = o[0]
    qty = o[4]
    sku = PACKS[o[3]][1]

    # закупаем у поставщика
    delivered = 0
    for i in range(qty):
        r = httpx.post(VENDOR + "/v1/orders",
                       json={"sku": sku, "fields": json.loads(o[5]), "client_ref": order_id},
                       headers={"X-Api-Key": KEY, "Idempotency-Key": str(uuid.uuid4())}, timeout=10)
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

    if delivered == qty:
        new_status = "completed"
    elif delivered > 0:
        new_status = "partially_completed"
    else:
        new_status = "cancelled"

    # бонусы
    if delivered > 0 and o[1]:
        cur.execute("select id, referrer_id, clan_inviter_id from users where id = %s", (o[1],))
        user = cur.fetchone()
        m = (o[7] - o[8]) * qty
        cl = 0
        if user[2]:
            cl = round(m * get_clan(o[2], o[3]) / 100)
            cur.execute("update users set balance = balance + %s where id = %s", (cl * delivered // qty, user[2]))
        cb = round((m - cl) * get_cashback(o[2], o[3]) / 100)
        cur.execute("update users set balance = balance + %s where id = %s", (cb * delivered // qty, user[0]))
        if user[1]:
            rf = round((m - cl) * get_referral(o[2], o[3]) / 100)
            cur.execute("update users set balance = balance + %s where id = %s", (rf * delivered // qty, user[1]))

    # возврат
    if delivered < qty:
        refund = o[12] - round(o[12] * delivered / qty, 2)
        try:
            r = httpx.post(VENDOR + "/pay/refunds", json={"payment_id": event["payment_id"], "amount": money(refund)},
                           headers={"Idempotency-Key": str(uuid.uuid4())}, timeout=10)
            if r.status_code != 201:
                print("возврат не прошёл", order_id, r.text)
        except Exception as e:
            print("возврат не прошёл", order_id, e)
    if delivered == 0:
        if o[11] and o[1]:
            cur.execute("update users set balance = balance + %s where id = %s", (o[11], o[1]))
        if o[9]:
            cur.execute("update promos set used = used - 1 where code = %s", (o[9],))

    cur.execute("update orders set status = %s, delivered = %s, payment_id = %s where id = %s",
                (new_status, delivered, event["payment_id"], order_id))
    con.commit()
    con.close()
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
