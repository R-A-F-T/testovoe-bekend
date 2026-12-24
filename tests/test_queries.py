import psycopg

from support import create_user, order_body


def test_история_и_поиск_на_маленькой_базе(api):
    u = create_user(api)
    other = create_user(api)
    first = api.post("/orders", json=order_body(u, fields={"player_id": "70000001"})).json()
    second = api.post("/orders", json=order_body(u, fields={"player_id": "70000002"})).json()
    api.post("/orders", json=order_body(other, fields={"player_id": "70000003"}))
    page = api.get(f"/users/{u}/orders", params={"page": 1, "per_page": 1}).json()
    assert page["total"] == 2 and page["page"] == 1
    assert [o["id"] for o in page["items"]] == [second["id"]]
    rest = api.get(f"/users/{u}/orders", params={"page": 2, "per_page": 1}).json()
    assert [o["id"] for o in rest["items"]] == [first["id"]]
    found = api.get("/orders", params={"player_id": "70000002"}).json()
    assert [o["id"] for o in found] == [second["id"]]
    assert api.get("/orders", params={"player_id": "70000000"}).json() == []


def test_отчёт_по_московским_дням_и_статусам(api, database_url):
    u = create_user(api)
    first = api.post("/orders", json=order_body(u)).json()
    second = api.post("/orders", json=order_body(u, qty=2)).json()
    cancelled = api.post("/orders", json=order_body(u, game="nova-legends", pack="nl-60")).json()
    waiting = api.post("/orders", json=order_body(u)).json()
    with psycopg.connect(database_url, autocommit=True) as con:
        con.execute("update orders set status = 'completed', delivered = 1, "
                    "created_at = '2026-03-01 00:30:00+03' where id = %s", (first["id"],))
        con.execute("update orders set status = 'partially_completed', delivered = 1, "
                    "created_at = '2026-03-01 23:30:00+03', total = 500 where id = %s", (second["id"],))
        con.execute("update orders set status = 'cancelled', delivered = 0, "
                    "created_at = '2026-03-01 12:00:00+03' where id = %s", (cancelled["id"],))
        con.execute("update orders set status = 'awaiting_payment', delivered = 0, "
                    "created_at = '2026-02-28 23:30:00+03' where id = %s", (waiting["id"],))
    rows = api.get("/reports/sales", params={"from": "2026-03-01", "to": "2026-03-01"}).json()
    assert rows == [{"date": "2026-03-01", "game": "star-arena", "orders": 2,
                     "delivered": 2, "revenue": "800.00"}]
    feb = api.get("/reports/sales", params={"from": "2026-02-28", "to": "2026-02-28"}).json()
    assert feb == []
    assert api.get("/reports/sales", params={"from": "2026-03-01", "to": "2026-03-02"}).json() == rows
