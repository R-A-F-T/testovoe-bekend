from repository import Repository


def _core_tables(con, context):
    con.execute("""create table if not exists users (
        id text primary key, referrer_id text, clan_inviter_id text, balance int not null default 0)""")
    con.execute("""create table if not exists promos (
        code text primary key, percent int, max_uses int, used int not null default 0)""")
    con.execute("""create table if not exists orders (
        id text primary key, user_id text, game text, pack text, qty int, fields text, nickname text,
        status text, price double precision, cost double precision, promo text, promo_percent int,
        total double precision, pay_bonuses int, pay_amount double precision,
        delivered int not null default 0, invoice_id text, pay_url text, payment_id text,
        created_at timestamptz default now())""")


def _payment_tables(con, context):
    con.execute("""create table if not exists payments (
        payment_id text primary key,
        order_id text not null,
        amount numeric(14,2) not null,
        status text not null,
        created_at timestamptz not null)""")
    con.execute("""create table if not exists refunds (
        id bigserial primary key,
        order_id text,
        payment_id text not null unique,
        amount numeric(14,2) not null,
        idempotency_key text not null unique,
        status text not null,
        created_at timestamptz not null)""")
    con.execute("""create table if not exists clock (
        id int primary key,
        offset_seconds bigint not null default 0)""")
    con.execute("insert into clock (id, offset_seconds) values (1, 0) on conflict (id) do nothing")


def _snapshot_columns(con, context):
    con.execute("""alter table orders
        add column if not exists split_clan int,
        add column if not exists split_cashback int,
        add column if not exists split_referral int,
        add column if not exists split_discount numeric(14,2),
        add column if not exists split_shop numeric(14,2),
        add column if not exists sku text""")


def _snapshot_backfill(con, context):
    Repository(con).backfill_order_snapshots(context["settings"])


def _types_and_cleanup(con, context):
    field_type = con.execute(
        "select data_type from information_schema.columns "
        "where table_schema = current_schema() and table_name = 'orders' and column_name = 'fields'"
    ).fetchone()[0]
    if field_type != "jsonb":
        con.execute(
            "update orders set fields = '{}' where fields is null or btrim(fields) = '' "
            "or not pg_input_is_valid(fields, 'jsonb')")
        con.execute("alter table orders alter column fields type jsonb using fields::jsonb")
    con.execute("update orders set fields = '{}'::jsonb "
                "where fields is null or jsonb_typeof(fields) <> 'object'")
    for column in ("price", "cost", "total", "pay_amount"):
        column_type = con.execute(
            "select data_type from information_schema.columns "
            "where table_schema = current_schema() and table_name = 'orders' and column_name = %s",
            (column,)).fetchone()[0]
        if column_type != "numeric":
            con.execute(
                f"update orders set {column} = 0 where {column} is null "
                f"or {column}::text in ('NaN', 'Infinity', '-Infinity') "
                f"or {column} < 0")
            con.execute(f"alter table orders alter column {column} type numeric(14,2) "
                        f"using {column}::numeric(14,2)")
        else:
            con.execute(f"update orders set {column} = 0 where {column} is null or {column} < 0")
    con.execute("update users set balance = 0 where balance < 0")
    con.execute("update orders set game = 'unknown' where game is null")
    con.execute("update orders set pack = 'unknown' where pack is null")
    con.execute("update orders set qty = 1 where qty is null or qty <= 0")
    con.execute("update orders set nickname = '' where nickname is null")
    con.execute("update orders set status = 'cancelled' where status is null "
                "or status not in ('awaiting_payment', 'processing', 'completed', "
                "'partially_completed', 'cancelled', 'expired')")
    con.execute("update orders set pay_bonuses = 0 where pay_bonuses is null or pay_bonuses < 0")
    con.execute("update orders set promo_percent = 0 where promo_percent is null "
                "or promo_percent < 0 or promo_percent > 100")
    con.execute("update orders set delivered = 0 where delivered is null or delivered < 0")
    con.execute("update orders set delivered = qty where delivered > qty")
    con.execute("update orders set created_at = now() where created_at is null")
    con.execute(
        "insert into users (id) select distinct o.user_id from orders o "
        "where o.user_id is not null and not exists (select 1 from users u where u.id = o.user_id) "
        "on conflict (id) do nothing")
    con.execute("delete from promos where percent is null or max_uses is null or used is null "
                "or percent < 0 or percent > 100 or max_uses < 0 or used < 0")
    con.execute("update payments set amount = 0 where amount is null or amount < 0")
    con.execute("update payments set status = 'received' where status is null "
                "or status not in ('received', 'accepted', 'refunded')")
    con.execute("update payments set created_at = now() where created_at is null")
    con.execute("delete from refunds where amount is null or amount <= 0 "
                "or status is null or status not in ('pending', 'done')")
    con.execute("update refunds set created_at = now() where created_at is null")


def _constraints(con, context):
    con.execute("alter table users alter column balance set not null")
    con.execute("alter table users add constraint users_balance_nonnegative check (balance >= 0)")
    con.execute("alter table promos alter column percent set not null, "
                "alter column max_uses set not null, alter column used set not null")
    con.execute("alter table promos add constraint promos_percent_range check (percent between 0 and 100)")
    con.execute("alter table promos add constraint promos_max_uses_nonnegative check (max_uses >= 0)")
    con.execute("alter table promos add constraint promos_used_nonnegative check (used >= 0)")
    con.execute("""alter table orders
        alter column game set not null,
        alter column pack set not null,
        alter column qty set not null,
        alter column fields set not null,
        alter column nickname set not null,
        alter column status set not null,
        alter column price set not null,
        alter column cost set not null,
        alter column total set not null,
        alter column pay_bonuses set not null,
        alter column promo_percent set not null,
        alter column pay_amount set not null,
        alter column delivered set not null,
        alter column created_at set not null""")
    con.execute("alter table orders add constraint orders_status_check check "
                "(status in ('awaiting_payment', 'processing', 'completed', "
                "'partially_completed', 'cancelled', 'expired'))")
    con.execute("alter table orders add constraint orders_qty_check check (qty > 0)")
    con.execute("alter table orders add constraint orders_delivered_check "
                "check (delivered >= 0 and delivered <= qty)")
    con.execute("alter table orders add constraint orders_money_nonnegative check "
                "(price >= 0 and cost >= 0 and total >= 0 and pay_amount >= 0)")
    con.execute("alter table orders add constraint orders_pay_bonuses_nonnegative check (pay_bonuses >= 0)")
    con.execute("alter table orders add constraint orders_promo_percent_range check "
                "(promo_percent between 0 and 100)")
    con.execute("alter table orders add constraint orders_user_id_fkey "
                "foreign key (user_id) references users(id) on delete set null")
    con.execute("alter table payments add constraint payments_status_check "
                "check (status in ('received', 'accepted', 'refunded'))")
    con.execute("alter table payments add constraint payments_amount_nonnegative check (amount >= 0)")
    con.execute("alter table payments add constraint payments_order_id_fkey "
                "foreign key (order_id) references orders(id)")
    con.execute("alter table refunds add constraint refunds_status_check "
                "check (status in ('pending', 'done'))")
    con.execute("alter table refunds add constraint refunds_amount_positive check (amount > 0)")
    con.execute("alter table refunds add constraint refunds_order_id_fkey "
                "foreign key (order_id) references orders(id) on delete set null")
    con.execute("alter table refunds add constraint refunds_payment_id_fkey "
                "foreign key (payment_id) references payments(payment_id)")
    con.execute("alter table clock add constraint clock_single_row check (id = 1)")


def _indexes(con, context):
    con.execute("create index orders_history_idx on orders (user_id, created_at desc, id desc)")
    con.execute("create index orders_player_idx on orders ((fields ->> 'player_id'), created_at desc, id desc)")
    con.execute("create index orders_report_idx on orders (created_at) "
                "include (game, total, delivered) "
                "where status in ('completed', 'partially_completed')")
    con.execute("create index orders_expiry_idx on orders (created_at) where status = 'awaiting_payment'")
    con.execute("create index refunds_pending_idx on refunds (id) where status = 'pending'")


def _statistics(con, context):
    for table in ("users", "promos", "orders", "payments", "refunds", "clock"):
        con.execute(f"analyze {table}")


def _fulfillment_tables(con, context):
    con.execute("""create table if not exists order_units (
        id bigserial primary key,
        order_id text not null references orders(id) on delete cascade,
        unit_index int not null check (unit_index >= 0),
        status text not null default 'new'
            check (status in ('new', 'submitting', 'pending', 'completed', 'failed')),
        supplier_order_id text unique,
        attempts int not null default 0 check (attempts >= 0),
        next_attempt_at timestamptz not null default now(),
        lease_owner text,
        lease_until timestamptz,
        error text,
        created_at timestamptz not null default now(),
        updated_at timestamptz not null default now(),
        unique (order_id, unit_index))""")
    con.execute("""create table if not exists supplier_events (
        event_id text primary key,
        supplier_order_id text not null,
        client_ref text,
        status text not null,
        received_at timestamptz not null default now(),
        processed_at timestamptz)""")
    con.execute("""alter table orders
        add column if not exists supplier text""")
    con.execute("create index if not exists order_units_due_idx on order_units (next_attempt_at, id) "
                "where status in ('new', 'submitting', 'pending')")
    con.execute("""create index if not exists supplier_events_unprocessed_idx
                on supplier_events (supplier_order_id) where processed_at is null""")
    con.execute(
        "insert into order_units (order_id, unit_index) "
        "select o.id, g.unit_index from orders o cross join lateral "
        "generate_series(0, greatest(o.qty, 1) - 1) as g(unit_index) "
        "where o.status = 'processing' "
        "on conflict (order_id, unit_index) do nothing")


def _bonus_ledger(con, context):
    con.execute("""create table if not exists bonus_lots (
        id bigserial primary key,
        user_id text not null references users(id) on delete cascade,
        amount int not null check (amount > 0),
        remaining int not null check (remaining >= 0 and remaining <= amount),
        expires_at timestamptz,
        reason text not null,
        order_id text,
        created_at timestamptz not null default now())""")
    con.execute("""create table if not exists bonus_ledger (
        id bigserial primary key,
        user_id text not null references users(id) on delete cascade,
        amount int not null,
        reason text not null,
        order_id text,
        lot_id bigint references bonus_lots(id) on delete set null,
        expires_at timestamptz,
        created_at timestamptz not null default now())""")
    con.execute("""create table if not exists order_bonus_spends (
        id bigserial primary key,
        order_id text not null references orders(id) on delete cascade,
        lot_id bigint not null references bonus_lots(id) on delete restrict,
        amount int not null check (amount > 0),
        expires_at timestamptz)""")
    con.execute("create index if not exists bonus_lots_user_idx on bonus_lots (user_id, expires_at nulls last, id) "
                "where remaining > 0")
    con.execute("create index if not exists bonus_ledger_user_idx on bonus_ledger (user_id, id desc)")
    con.execute("create index if not exists order_bonus_spends_order_idx on order_bonus_spends (order_id, id)")
    con.execute("""insert into bonus_lots (user_id, amount, remaining, expires_at, reason, order_id, created_at)
        select u.id, u.balance, u.balance, null, 'legacy', null, now()
        from users u
        where u.balance > 0
          and not exists (select 1 from bonus_lots l where l.user_id = u.id and l.reason = 'legacy')""")
    con.execute("""insert into bonus_ledger (user_id, amount, reason, order_id, lot_id, expires_at, created_at)
        select l.user_id, l.amount, 'legacy', null, l.id, null, l.created_at
        from bonus_lots l
        where l.reason = 'legacy'
          and not exists (select 1 from bonus_ledger e where e.user_id = l.user_id and e.reason = 'legacy')""")


MIGRATIONS = (
    (1, "core_tables", _core_tables),
    (2, "payment_tables", _payment_tables),
    (3, "order_snapshot_columns", _snapshot_columns),
    (4, "snapshot_backfill", _snapshot_backfill),
    (5, "types_and_cleanup", _types_and_cleanup),
    (6, "constraints", _constraints),
    (7, "indexes", _indexes),
    (8, "statistics", _statistics),
    (9, "fulfillment_tables", _fulfillment_tables),
    (10, "bonus_ledger", _bonus_ledger),
)


def apply_migrations(db, context):
    with db.connection() as con:
        con.execute("select pg_advisory_xact_lock(%s)", (764321987,))
        con.execute("""create table if not exists schema_migrations (
            version int primary key, name text not null,
            applied_at timestamptz not null default now())""")
        applied = {row[0] for row in con.execute("select version from schema_migrations").fetchall()}
        for version, name, apply in MIGRATIONS:
            if version in applied:
                continue
            apply(con, context)
            con.execute("insert into schema_migrations (version, name) values (%s, %s)", (version, name))
