"""Задание 2.2. Сервис запущен на базе прежней версии с 300 тысячами заказов. Сейчас большинство этих сценариев не проходит."""
import psycopg

from common import *  # noqa: F403

HEAVY, PLAYER = "seed-heavy", "7999000111"
SEED = """
create table users (
    id text primary key, referrer_id text, clan_inviter_id text, balance int not null default 0);
create table promos (
    code text primary key, percent int, max_uses int, used int not null default 0);
create table orders (
    id text primary key, user_id text, game text, pack text, qty int, fields text, nickname text,
    status text, price double precision, cost double precision, promo text, promo_percent int,
    total double precision, pay_bonuses int, pay_amount double precision,
    delivered int not null default 0, invoice_id text, pay_url text, payment_id text,
    created_at timestamptz default now());

insert into users (id, referrer_id, balance)
select 'seed-u-' || n, case when n % 3 = 0 then 'seed-u-' || (n - 1) end, n % 50 from generate_series(1, 2000) n;
insert into users (id, balance) values ('seed-heavy', 15);

insert into orders (id, user_id, game, pack, qty, fields, nickname, status, price, cost, promo_percent,
                    total, pay_bonuses, pay_amount, delivered, invoice_id, pay_url, payment_id, created_at)
select 'seed-' || lpad(n::text, 7, '0'),
       case when n % 600 = 0 then 'seed-heavy' when n % 11 = 0 then null else 'seed-u-' || (n::bigint * 7919 % 2000 + 1) end,
       g.game, g.pack, q.qty,
       '{"player_id": "' || case when n % 43000 = 7 then '7999000111' else (7000000000 + n::bigint * 104729 % 900000)::text end || '"'
           || case when g.game = 'nova-legends' then ', "server": "eu"' else '' end || '}',
       'Player_' || n, s.status, g.price, g.cost, 0,
       g.price * q.qty, 0, g.price * q.qty,
       case s.status when 'completed' then q.qty when 'partially_completed' then q.qty - 1 else 0 end,
       'inv-' || n, 'https://pay.example/inv-' || n, case when s.status <> 'awaiting_payment' then 'pay-' || n end,
       timestamptz '2026-01-01 00:00:00+03' + n * interval '97 seconds'
from generate_series(1, 300000) n
cross join lateral (select 1 + n % 3 as qty) q
cross join lateral (select * from (values ('star-arena', 'sa-100', 300.0, 200.0), ('star-arena', 'sa-500', 704.0, 700.0),
                                          ('nova-legends', 'nl-60', 195.0, 100.0), ('nova-legends', 'nl-10', 40.5, 30.0))
                    as v(game, pack, price, cost) offset n % 4 limit 1) g
cross join lateral (select case when n % 10 < 6 then 'completed' when n % 10 = 6 and q.qty > 1 then 'partially_completed'
                                when n % 10 < 9 then 'cancelled' else 'awaiting_payment' end as status) s;
"""
want = {}


def prepare(db: str):
    with psycopg.connect(db, autocommit=True) as c:
        c.execute(SEED)
        ids = [r[0] for r in c.execute("select id from orders where user_id = %s order by created_at desc, id desc", (HEAVY,))]
        want["history"] = ids
        want["player"] = [r[0] for r in c.execute(
            "select id from orders where fields::json ->> 'player_id' = %s order by created_at desc, id desc limit 50", (PLAYER,))]
        want["report"] = [
            {"date": str(r[0]), "game": r[1], "orders": r[2], "delivered": r[3], "revenue": f"{r[4]:.2f}"}
            for r in c.execute(
                "select (created_at at time zone 'Europe/Moscow')::date d, game, count(*), sum(delivered), sum(total::numeric) "
                "from orders where status in ('completed', 'partially_completed') "
                "and (created_at at time zone 'Europe/Moscow')::date between '2026-03-01' and '2026-03-31' group by 1, 2 order by 1, 2")]
        want["total"] = c.execute("select sum(total::numeric) from orders").fetchone()[0]
        want["one"] = c.execute("select id, total::numeric, status, delivered, qty from orders where id = 'seed-0000042'").fetchone()


def history(page=1, per_page=20, who=HEAVY) -> httpx.Response:
    return http.get(f"{SHOP}/users/{who}/orders", params={"page": page, "per_page": per_page})


def by_player(player_id=PLAYER) -> httpx.Response:
    return http.get(f"{SHOP}/orders", params={"player_id": player_id})


def report(since="2026-03-01", until="2026-03-31") -> httpx.Response:
    return http.get(f"{SHOP}/reports/sales", params={"from": since, "to": until})


@scenario("Старые заказы на месте после запуска на базе прежней версии")
def _():
    o = get(want["one"][0])
    eq((o["id"], o["total"], o["status"], o["delivered"], o["qty"]),
       (want["one"][0], f"{want['one'][1]:.2f}", *want["one"][2:]), "старый заказ")
    eq(available("seed-u-49"), 49, "бонусы старого покупателя")


@scenario("История заказов: те же заказы в том же порядке, страница за 150 мс")
def _():
    r = history().json()
    eq((r["total"], r["page"], [o["id"] for o in r["items"]]), (len(want["history"]), 1, want["history"][:20]), "первая страница")
    eq(sorted(r["items"][0]), sorted(get(r["items"][0]["id"])), "поля заказа в истории")
    eq([o["id"] for o in history(20, 20).json()["items"]], want["history"][380:400], "страница 20")
    eq(history(1, 5, "seed-u-0").json(), {"total": 0, "page": 1, "items": []}, "покупатель без заказов")
    fast(history, 150, "первая страница истории")
    fast(lambda: history(20), 150, "страница 20 истории")


@scenario("Поиск заказов по ID игрока: за 150 мс")
def _():
    eq([o["id"] for o in by_player().json()], want["player"], "заказы игрока")
    eq(by_player("1").json(), [], "игрок без заказов")
    fast(by_player, 150, "поиск по игроку")
    fast(lambda: by_player("1"), 150, "поиск по игроку без заказов")


@scenario("Отчёт о продажах за месяц: те же цифры, за 300 мс")
def _():
    eq(report().json(), want["report"], "отчёт за март")
    eq(report("2026-03-05", "2026-03-05").json(), [x for x in want["report"] if x["date"] == "2026-03-05"], "отчёт за день")
    eq(report("2020-01-01", "2020-01-31").json(), [], "отчёт за пустой месяц")
    fast(report, 300, "отчёт за месяц")


@scenario("Кавычка в адресе не ломает запрос")
def _():
    try:
        r = httpx.get(f"{SHOP}/users/seed-heavy' or '1'='1/orders", timeout=5)
    except httpx.TimeoutException:
        raise AssertionError("запрос с кавычкой в имени покупателя не ответил за 5 секунд")
    eq(r.json()["total"], 0, "заказы несуществующего покупателя")


@scenario("Новый заказ попадает в историю, поиск и отчёт")
def _():
    u, p = user(), plan()
    o = order(u, fields={"player_id": p})
    pay(o["id"])
    reach(o["id"], "completed")
    eq([x["id"] for x in history(who=u).json()["items"]], [o["id"]], "история")
    eq([x["id"] for x in by_player(p).json()], [o["id"]], "поиск")
    rows = report("2020-01-01", "2100-01-01").json()
    eq(sum(x["orders"] for x in rows) > 150000, True, "в отчёте за всё время есть заказы")
    fast(lambda: get(o["id"]), 50, "один заказ")
