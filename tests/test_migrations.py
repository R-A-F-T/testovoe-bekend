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
        assert [row[0] for row in versions] == list(range(1, 9))
    with pytest.raises(psycopg.errors.CheckViolation):
        with psycopg.connect(database_url) as con:
            con.execute("update orders set status = 'broken' where id = %s", (o["id"],))
    with psycopg.connect(database_url) as con:
        offsets_before = con.execute("select offset_seconds from clock where id = 1").fetchone()
    main_module.startup()
    with psycopg.connect(database_url) as con:
        assert con.execute("select version from schema_migrations order by version").fetchall() == versions
        assert con.execute("select offset_seconds from clock where id = 1").fetchone() == offsets_before
