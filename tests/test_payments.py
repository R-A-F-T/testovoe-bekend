from support import create_user, order_body, pay_webhook


def test_успешная_оплата_закупает_и_начисляет(api, vendor):
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    o = api.post("/orders", json=order_body(u)).json()
    r = pay_webhook(api, o["id"], o["pay_amount"])
    assert r.status_code == 200, r.text
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("completed", 1)
    assert len(vendor.orders) == 1
    assert vendor.refunds == []
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 1


def test_частичная_выдача_возвращает_разницу_и_начисляет_пропорционально(api, vendor):
    vendor.finals = ["COMPLETED", "FAILED"]
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    o = api.post("/orders", json=order_body(u, qty=2)).json()
    assert o["pay_amount"] == "600.00"
    r = pay_webhook(api, o["id"], o["pay_amount"])
    assert r.status_code == 200, r.text
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("partially_completed", 1)
    assert [(x["payment_id"], x["amount"]) for x in vendor.refunds] == [("payment-1", "300.00")]
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 1


def test_неудача_возвращает_бонусы_промокод_и_деньги(api, vendor):
    vendor.finals = ["FAILED"]
    friend = create_user(api)
    u = create_user(api, referrer_id=friend, bonuses=100)
    o = api.post("/orders", json=order_body(u, promo="LAST", pay_bonuses=100)).json()
    assert (o["pay_amount"], api.get(f"/users/{u}/bonuses").json()["available"]) == ("151.00", 0)
    r = pay_webhook(api, o["id"], o["pay_amount"])
    assert r.status_code == 200, r.text
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("cancelled", 0)
    assert [(x["payment_id"], x["amount"]) for x in vendor.refunds] == [("payment-1", "151.00")]
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 100
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 0
    next_order = api.post("/orders", json=order_body(create_user(api), promo="LAST"))
    assert next_order.status_code == 201, next_order.text


def test_повторный_вебхук_завершённого_заказа_ничего_не_делает(api, vendor):
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    assert len(vendor.orders) == 1
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert vendor.refunds == []
