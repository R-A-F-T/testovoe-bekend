import time

from support import create_user, order_body, pay_webhook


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
