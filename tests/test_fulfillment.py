import time

import psycopg

from support import create_user, order_body, pay_webhook, supplier_webhook


def wait_for(check, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("не дождались")


def test_обычный_закуп_одной_штуки(api, vendor):
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    fields = {"player_id": "71234567"}
    o = api.post("/orders", json=order_body(u, fields=fields)).json()
    r = pay_webhook(api, o["id"], o["pay_amount"])
    assert r.status_code == 200, r.text
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 1)
    assert len(vendor.orders) == 1
    supplier = next(iter(vendor.orders.values()))
    assert (supplier["client_ref"], supplier["sku"], supplier["fields"], supplier["status"]) == (
        o["id"], "SA100", fields, "COMPLETED")
    assert set(vendor.order_keys) == {f"{o['id']}:0"}
    assert vendor.refunds == []
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 1


def test_обычный_закуп_двух_штук(api, vendor):
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    fields = {"player_id": "71234568"}
    o = api.post("/orders", json=order_body(u, qty=2, fields=fields)).json()
    r = pay_webhook(api, o["id"], o["pay_amount"])
    assert r.status_code == 200, r.text
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 2)
    assert len(vendor.orders) == 2
    for supplier in vendor.orders.values():
        assert (supplier["client_ref"], supplier["sku"], supplier["fields"], supplier["status"]) == (
            o["id"], "SA100", fields, "COMPLETED")
    assert set(vendor.order_keys) == {f"{o['id']}:0", f"{o['id']}:1"}
    assert vendor.refunds == []
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 2
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 2


def test_обычный_закуп_гостя(api, vendor):
    fields = {"player_id": "71234569"}
    o = api.post("/orders", json=order_body(None, fields=fields)).json()
    r = pay_webhook(api, o["id"], o["pay_amount"])
    assert r.status_code == 200, r.text
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 1)
    assert len(vendor.orders) == 1
    assert set(vendor.order_keys) == {f"{o['id']}:0"}
    assert vendor.refunds == []


def test_каждая_штука_хранится_отдельной_строкой(api, vendor, database_url):
    o = api.post("/orders", json=order_body(create_user(api), qty=3)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    with psycopg.connect(database_url) as con:
        rows = con.execute(
            "select unit_index, status, supplier_order_id from order_units where order_id = %s order by unit_index",
            (o["id"],)).fetchall()
    assert len(rows) == 3
    assert [row[0] for row in rows] == [0, 1, 2]
    assert all(row[1] == "completed" and row[2] for row in rows)


def test_временные_отказы_повторяются_без_отмены(api, vendor):
    vendor.answers = ["error_not_created", "rate_limit", "error_created"]
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed", seconds=10)
    assert len(vendor.orders) == 1
    assert vendor.refunds == []
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1


def test_вебхук_поставщика_завершает_штуку_и_не_откатывает_терминальный_статус(
        api, main_module, vendor, database_url):
    main_module.stop_workers()
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    o = api.post("/orders", json=order_body(u)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    with psycopg.connect(database_url, autocommit=True) as con:
        con.execute("update order_units set status = 'pending', supplier_order_id = 'supplier-1' "
                    "where order_id = %s", (o["id"],))
    assert supplier_webhook(api, "supplier-1", o["id"], "COMPLETED", event_id="ev-1").status_code == 200
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 1)
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 1
    assert supplier_webhook(api, "supplier-1", o["id"], "COMPLETED", event_id="ev-1").status_code == 200
    assert supplier_webhook(api, "supplier-1", o["id"], "PROCESSING", event_id="ev-2").status_code == 200
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 1)
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 1
    assert vendor.orders == {}
