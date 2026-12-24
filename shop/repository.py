from contextlib import contextmanager
from decimal import Decimal

from psycopg.types.json import Jsonb

from pricing import calculate_split


def split_for_order(settings, game, pack, price, cost, qty, promo_percent, user):
    clan_percent, cashback_percent, referral_percent = settings.bonus_for(game, pack)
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


@contextmanager
def repository(db):
    with db.connection() as con:
        yield Repository(con)


class Repository:
    def __init__(self, con):
        self.con = con

    def create_schema(self):
        cur = self.con.cursor()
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
        cur.execute("""create table if not exists clock (
            id int primary key,
            offset_seconds bigint not null default 0)""")
        cur.execute("insert into clock (id, offset_seconds) values (1, 0) on conflict (id) do nothing")

    def put_user(self, user_id, referrer_id, clan_inviter_id):
        self.con.execute(
            "insert into users (id, referrer_id, clan_inviter_id) values (%s, %s, %s) "
            "on conflict (id) do update set referrer_id = excluded.referrer_id, "
            "clan_inviter_id = excluded.clan_inviter_id",
            (user_id, referrer_id, clan_inviter_id))

    def get_balance(self, user_id):
        row = self.con.execute("select balance from users where id = %s", (user_id,)).fetchone()
        return None if not row else row[0]

    def get_user_order_context(self, user_id):
        return self.con.execute(
            "select id, referrer_id, clan_inviter_id, balance from users where id = %s", (user_id,)
        ).fetchone()

    def get_user_relations(self, user_id):
        return self.con.execute(
            "select id, referrer_id, clan_inviter_id from users where id = %s", (user_id,)
        ).fetchone()

    def add_balance(self, user_id, amount):
        self.con.execute("update users set balance = balance + %s where id = %s", (amount, user_id))

    def deduct_balance(self, user_id, amount):
        self.con.execute("update users set balance = balance - %s where id = %s", (amount, user_id))

    def get_promo(self, code):
        return self.con.execute("select percent, max_uses, used from promos where code = %s", (code,)).fetchone()

    def claim_promo(self, code):
        return self.con.execute(
            "update promos set used = used + 1 where code = %s and used < max_uses returning percent", (code,)
        ).fetchone()

    def restore_promo(self, code):
        self.con.execute("update promos set used = used - 1 where code = %s and used > 0", (code,))

    def sync_promos(self, promos):
        for promo in promos:
            self.con.execute(
                "insert into promos (code, percent, max_uses) values (%s, %s, %s) "
                "on conflict (code) do update set percent = excluded.percent, max_uses = excluded.max_uses",
                (promo.code, promo.percent, promo.max_uses))
        self.con.execute("delete from promos where code <> all(%s)", ([promo.code for promo in promos],))

    def insert_order(self, order_id, user_id, game, pack, qty, fields, nickname, price, cost, promo,
                     promo_percent, total, pay_bonuses, pay_amount, invoice_id, pay_url, split, sku, created_at):
        self.con.execute(
            "insert into orders (id, user_id, game, pack, qty, fields, nickname, status, price, cost, promo, "
            "promo_percent, total, pay_bonuses, pay_amount, invoice_id, pay_url, split_clan, split_cashback, "
            "split_referral, split_discount, split_shop, sku, created_at) "
            "values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (order_id, user_id, game, pack, qty, Jsonb(fields), nickname, "awaiting_payment", price, cost,
             promo, promo_percent, total, pay_bonuses, pay_amount, invoice_id, pay_url,
             split.clan, split.cashback, split.referral, split.discount, split.shop, sku, created_at))

    def get_order_row(self, order_id):
        return self.con.execute(
            "select id, nickname, status, qty, delivered, total, pay_bonuses, pay_amount, pay_url, "
            "split_clan, split_cashback, split_referral, split_discount, split_shop "
            "from orders where id = %s", (order_id,)
        ).fetchone()

    def user_orders_page(self, user_id, limit, offset):
        total = self.con.execute("select count(*) from orders where user_id = %s", (user_id,)).fetchone()[0]
        rows = self.con.execute(
            "select id, nickname, status, qty, delivered, total, pay_bonuses, pay_amount, pay_url, "
            "split_clan, split_cashback, split_referral, split_discount, split_shop "
            "from orders where user_id = %s order by created_at desc, id desc limit %s offset %s",
            (user_id, limit, offset)).fetchall()
        return total, rows

    def find_orders_by_player(self, player_id, limit=50):
        return self.con.execute(
            "select id, nickname, status, qty, delivered, total, pay_bonuses, pay_amount, pay_url, "
            "split_clan, split_cashback, split_referral, split_discount, split_shop "
            "from orders where fields ->> 'player_id' = %s order by created_at desc, id desc limit %s",
            (player_id, limit)).fetchall()

    def sales_report(self, date_from, date_to):
        return self.con.execute(
            "select (created_at at time zone 'Europe/Moscow')::date as day, game, "
            "count(*), sum(delivered), sum(total) "
            "from orders where status in ('completed', 'partially_completed') "
            "and created_at >= (%s::date::timestamp at time zone 'Europe/Moscow') "
            "and created_at < ((%s::date + 1)::timestamp at time zone 'Europe/Moscow') "
            "group by 1, 2 order by 1, 2",
            (date_from, date_to)).fetchall()

    def insert_payment(self, payment_id, order_id, amount, now):
        row = self.con.execute(
            "insert into payments (payment_id, order_id, amount, status, created_at) "
            "values (%s, %s, %s, 'received', %s) on conflict (payment_id) do nothing returning payment_id",
            (payment_id, order_id, amount, now)).fetchone()
        return row is not None

    def update_payment_status(self, payment_id, status):
        self.con.execute("update payments set status = %s where payment_id = %s", (status, payment_id))

    def lock_order_for_payment(self, order_id):
        return self.con.execute(
            "select status, pay_amount, created_at from orders where id = %s for update", (order_id,)
        ).fetchone()

    def mark_order_processing(self, order_id, payment_id):
        self.con.execute("update orders set status = 'processing', payment_id = %s where id = %s",
                         (payment_id, order_id))

    def get_order_for_fulfill(self, order_id):
        return self.con.execute(
            "select game, pack, qty, fields, status, sku from orders where id = %s", (order_id,)
        ).fetchone()

    def lock_order_for_close(self, order_id):
        return self.con.execute(
            "select user_id, qty, status, pay_amount, pay_bonuses, promo, payment_id, "
            "split_clan, split_cashback, split_referral from orders where id = %s for update", (order_id,)
        ).fetchone()

    def finish_order(self, order_id, status, delivered):
        self.con.execute("update orders set status = %s, delivered = %s where id = %s",
                         (status, delivered, order_id))

    def queue_refund(self, order_id, payment_id, amount, now):
        if amount <= 0:
            return
        self.con.execute(
            "insert into refunds (order_id, payment_id, amount, idempotency_key, status, created_at) "
            "values (%s, %s, %s, %s, 'pending', %s) on conflict (payment_id) do nothing",
            (order_id, payment_id, amount, f"refund:{payment_id}", now))

    def restore_order_resources(self, user_id, promo, pay_bonuses):
        if pay_bonuses and user_id:
            self.add_balance(user_id, pay_bonuses)
        if promo:
            self.restore_promo(promo)

    def expire_locked_order(self, order_id):
        row = self.con.execute("select status, user_id, promo, pay_bonuses from orders where id = %s",
                               (order_id,)).fetchone()
        if not row or row[0] != "awaiting_payment":
            return False
        self.con.execute("update orders set status = 'expired' where id = %s and status = 'awaiting_payment'",
                         (order_id,))
        self.restore_order_resources(row[1], row[2], row[3])
        return True

    def due_order_ids(self, cutoff):
        return self.con.execute(
            "select id from orders where status = 'awaiting_payment' and created_at <= %s "
            "for update skip locked", (cutoff,)).fetchall()

    def processing_order_ids(self, limit):
        return self.con.execute(
            "select id from orders where status = 'processing' order by created_at, id limit %s",
            (limit,)).fetchall()

    def pending_refunds(self, limit):
        return self.con.execute(
            "select id, payment_id, amount, idempotency_key from refunds "
            "where status = 'pending' order by id limit %s", (limit,)).fetchall()

    def mark_refund_done(self, refund_id):
        self.con.execute("update refunds set status = 'done' where id = %s and status = 'pending'", (refund_id,))

    def now(self):
        return self.con.execute(
            "select now() + (offset_seconds * interval '1 second') from clock where id = 1").fetchone()[0]

    def advance_clock(self, seconds):
        self.con.execute("update clock set offset_seconds = offset_seconds + %s where id = 1", (seconds,))

    def backfill_order_snapshots(self, settings):
        rows = self.con.execute(
            "select o.id, o.game, o.pack, o.qty, o.price, o.cost, o.promo_percent, "
            "u.id, u.referrer_id, u.clan_inviter_id, o.split_clan, o.split_cashback, o.split_referral, "
            "o.split_discount, o.split_shop "
            "from orders o left join users u on u.id = o.user_id "
            "where o.sku is null or o.split_clan is null or o.split_cashback is null "
            "or o.split_referral is null or o.split_discount is null or o.split_shop is null"
        ).fetchall()
        if not rows:
            return
        split_cache = {}
        data = []
        for row in rows:
            order_id, game, pack, qty, price, cost, promo_percent, uid, referrer, clan_inviter, *splits = row
            pack_def = settings.find_pack(game, pack)
            sku = pack_def.sku if pack_def is not None else None
            if any(value is None for value in splits):
                price_num = Decimal(str(price))
                cost_num = Decimal(str(cost))
                promo_num = promo_percent or 0
                has_user = uid is not None
                has_referrer = bool(referrer)
                has_clan = bool(clan_inviter)
                key = (game, pack, qty, price_num, cost_num, promo_num, has_user, has_referrer, has_clan)
                split = split_cache.get(key)
                if split is None:
                    clan_percent, cashback_percent, referral_percent = settings.bonus_for(game, pack)
                    split = calculate_split(
                        price=price_num, cost=cost_num, qty=qty,
                        clan_percent=clan_percent, cashback_percent=cashback_percent,
                        referral_percent=referral_percent, promo_percent=Decimal(str(promo_num)),
                        has_user=has_user, has_referrer=has_referrer, has_clan_inviter=has_clan)
                    split_cache[key] = split
                split_values = (split.clan, split.cashback, split.referral,
                                str(split.discount), str(split.shop))
            else:
                split_values = (None, None, None, None, None)
            data.append((order_id, sku, *split_values))
        cur = self.con.cursor()
        cur.execute("drop table if exists pg_temp.backfill_orders")
        cur.execute("""create temp table backfill_orders (
            id text primary key, sku text, split_clan int, split_cashback int, split_referral int,
            split_discount numeric(14,2), split_shop numeric(14,2)) on commit drop""")
        with cur.copy("copy backfill_orders (id, sku, split_clan, split_cashback, split_referral, "
                      "split_discount, split_shop) from stdin") as copy:
            for item in data:
                copy.write_row(item)
        cur.execute("""update orders o set
            sku = coalesce(o.sku, b.sku),
            split_clan = coalesce(o.split_clan, b.split_clan),
            split_cashback = coalesce(o.split_cashback, b.split_cashback),
            split_referral = coalesce(o.split_referral, b.split_referral),
            split_discount = coalesce(o.split_discount, b.split_discount),
            split_shop = coalesce(o.split_shop, b.split_shop)
            from backfill_orders b where o.id = b.id""")
