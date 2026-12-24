import psycopg
import pytest

from support import create_user, order_body


def test_схема_получает_типы_ограничения_и_версии(api, main_module, database_url):
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    with psycopg.connect(database_url) as con:
        columns = dict(con.execute(
            "select column_name, data_type from information_schema.columns "
            "where table_schema = current_schema() and table_name = 'orders' "
            "and column_name in ('fields', 'price', 'cost', 'total', 'pay_amount')").fetchall())
        assert columns == {"fields": "jsonb", "price": "numeric", "cost": "numeric",
                           "total": "numeric", "pay_amount": "numeric"}
        versions = con.execute("select version from schema_migrations order by version").fetchall()
        assert [row[0] for row in versions] == list(range(1, 11))
    with pytest.raises(psycopg.errors.CheckViolation):
        with psycopg.connect(database_url) as con:
            con.execute("update orders set status = 'broken' where id = %s", (o["id"],))
    with psycopg.connect(database_url) as con:
        offsets_before = con.execute("select offset_seconds from clock where id = 1").fetchone()
    main_module.startup()
    with psycopg.connect(database_url) as con:
        assert con.execute("select version from schema_migrations order by version").fetchall() == versions
        assert con.execute("select offset_seconds from clock where id = 1").fetchone() == offsets_before


def test_штуки_и_события_поставщика_создаются_с_ограничениями(api, database_url):
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    with psycopg.connect(database_url, autocommit=True) as con:
        con.execute("insert into order_units (order_id, unit_index) values (%s, 0)", (o["id"],))
        assert con.execute(
            "select status, attempts, supplier_order_id, lease_owner from order_units where order_id = %s",
            (o["id"],)).fetchone() == ("new", 0, None, None)
        with pytest.raises(psycopg.errors.UniqueViolation):
            con.execute("insert into order_units (order_id, unit_index) values (%s, 0)", (o["id"],))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            con.execute("insert into order_units (order_id, unit_index) values ('нет-заказа', 0)")
        with pytest.raises(psycopg.errors.CheckViolation):
            con.execute("insert into order_units (order_id, unit_index, status) values (%s, 1, 'bad')", (o["id"],))
        with pytest.raises(psycopg.errors.CheckViolation):
            con.execute("insert into order_units (order_id, unit_index) values (%s, -1)", (o["id"],))
        con.execute(
            "insert into supplier_events (event_id, supplier_order_id, client_ref, status) "
            "values ('ev-1', 'supplier-1', %s, 'COMPLETED')", (o["id"],))
        with pytest.raises(psycopg.errors.UniqueViolation):
            con.execute(
                "insert into supplier_events (event_id, supplier_order_id, client_ref, status) "
                "values ('ev-1', 'supplier-1', %s, 'COMPLETED')", (o["id"],))
        con.execute("delete from orders where id = %s", (o["id"],))
        assert con.execute("select count(*) from order_units where order_id = %s", (o["id"],)).fetchone() == (0,)
