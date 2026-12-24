import time

from support import create_user, order_body, pay_webhook


def wait_for(check, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("не дождались")


def test_успешная_оплата_закупает_и_начисляет(api, vendor):
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    o = api.post("/orders", json=order_body(u)).json()
    r = pay_webhook(api, o["id"], o["pay_amount"])
    assert r.status_code == 200, r.text
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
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
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "partially_completed")
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("partially_completed", 1)
    wait_for(lambda: len(vendor.refunds) == 1)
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
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "cancelled")
    got = api.get(f"/orders/{o['id']}").json()
    assert (got["status"], got["delivered"]) == ("cancelled", 0)
    wait_for(lambda: len(vendor.refunds) == 1)
    assert [(x["payment_id"], x["amount"]) for x in vendor.refunds] == [("payment-1", "151.00")]
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 100
    assert api.get(f"/users/{friend}/bonuses").json()["available"] == 0
    next_order = api.post("/orders", json=order_body(create_user(api), promo="LAST"))
    assert next_order.status_code == 201, next_order.text


def test_повторный_вебхук_завершённого_заказа_ничего_не_делает(api, vendor):
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    assert len(vendor.orders) == 1
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1
    assert vendor.refunds == []


def test_неверная_сумма_возвращается_один_раз_и_заказ_ждёт(api, vendor):
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    for _ in range(3):
        assert pay_webhook(api, o["id"], "100.00", payment_id="bad-1").status_code == 200
    wait_for(lambda: len(vendor.refunds) == 1)
    assert api.get(f"/orders/{o['id']}").json()["status"] == "awaiting_payment"
    assert [(x["payment_id"], x["amount"]) for x in vendor.refunds] == [("bad-1", "100.00")]
    assert vendor.orders == {}
    assert pay_webhook(api, o["id"], o["pay_amount"], payment_id="good-1").status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    assert api.get(f"/orders/{o['id']}").json()["status"] == "completed"
    assert len(vendor.orders) == 1
    assert len(vendor.refunds) == 1
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1


def test_второй_платёж_по_закрытому_заказу_возвращается(api, vendor):
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    assert pay_webhook(api, o["id"], o["pay_amount"], payment_id="first").status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    assert api.get(f"/orders/{o['id']}").json()["status"] == "completed"
    assert pay_webhook(api, o["id"], o["pay_amount"], payment_id="second").status_code == 200
    wait_for(lambda: len(vendor.refunds) == 1)
    assert [(x["payment_id"], x["amount"]) for x in vendor.refunds] == [("second", "300.00")]
    assert len(vendor.orders) == 1
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 1


def test_возврат_повторяется_после_ошибок_кассы(api, vendor):
    vendor.finals = ["FAILED"]
    vendor.refund_failures = 2
    o = api.post("/orders", json=order_body(create_user(api))).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "cancelled")
    assert api.get(f"/orders/{o['id']}").json()["status"] == "cancelled"
    wait_for(lambda: len(vendor.refunds) == 1)
    time.sleep(0.6)
    assert len(vendor.refunds) == 1
    assert vendor.refund_calls >= 3
    assert [(x["payment_id"], x["amount"]) for x in vendor.refunds] == [("payment-1", "300.00")]


def test_истечение_возвращает_бонусы_и_промокод_один_раз(api, main_module, vendor):
    friend = create_user(api)
    u = create_user(api, referrer_id=friend, bonuses=50)
    o = api.post("/orders", json=order_body(u, promo="LAST", pay_bonuses=50)).json()
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 0
    assert api.post("/test/advance", json={"seconds": 59 * 60}).status_code == 200
    time.sleep(0.5)
    assert api.get(f"/orders/{o['id']}").json()["status"] == "awaiting_payment"
    assert api.post("/test/advance", json={"seconds": 120}).status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "expired")
    assert api.get(f"/users/{u}/bonuses").json()["available"] == 50
    assert api.post("/orders", json=order_body(create_user(api), promo="LAST")).status_code == 201
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    wait_for(lambda: len(vendor.refunds) == 1)
    assert api.get(f"/orders/{o['id']}").json()["status"] == "expired"
    assert vendor.orders == {}
    assert [(x["payment_id"], x["amount"]) for x in vendor.refunds] == [("payment-1", o["pay_amount"])]


def test_необработанный_возврат_подхватывается_после_перезапуска(api, main_module, vendor):
    main_module.stop_workers()
    o = api.post("/orders", json=order_body(create_user(api))).json()
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    with main_module.repository(main_module.DB) as tx:
        tx.con.execute("update order_units set status = 'failed' where order_id = %s", (o["id"],))
        main_module.close_order_if_ready(tx, o["id"])
    assert api.get(f"/orders/{o['id']}").json()["status"] == "cancelled"
    assert vendor.refunds == []
    main_module.startup()
    wait_for(lambda: len(vendor.refunds) == 1)
    assert [(x["payment_id"], x["amount"]) for x in vendor.refunds] == [("payment-1", "300.00")]
