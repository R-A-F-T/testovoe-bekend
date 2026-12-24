import psycopg
from fastapi.testclient import TestClient

from support import create_user, order_body


def test_сдвиг_часов_переживает_перезапуск(api, main_module, database_url):
    u = create_user(api)
    first = api.post("/orders", json=order_body(u)).json()
    r = api.post("/test/advance", json={"seconds": 3600})
    assert r.status_code == 200 and r.json() == {"ok": True}
    with psycopg.connect(database_url) as con:
        before_restart = con.execute("select offset_seconds from clock where id = 1").fetchone()[0]
    with TestClient(main_module.app) as restarted:
        r = restarted.post("/orders", json=order_body(u))
        assert r.status_code == 201, r.text
        second = r.json()
        with psycopg.connect(database_url) as con:
            after_restart = con.execute("select offset_seconds from clock where id = 1").fetchone()[0]
    assert after_restart == before_restart
    with psycopg.connect(database_url) as con:
        rows = con.execute("select id, created_at from orders where id = any(%s)",
                           ([first["id"], second["id"]],)).fetchall()
    created = dict(rows)
    assert (created[second["id"]] - created[first["id"]]).total_seconds() >= 3600
