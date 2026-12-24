import time

from support import create_user, order_body, pay_webhook


def wait_for(check, seconds=5):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("не дождались")


def test_бонусы_выдаются_и_списываются_при_заказе(api):
    u = create_user(api, bonuses=100)
    assert api.get(f"/users/{u}/bonuses").json() == {"available": 100, "pending": 0, "burning": []}
    o = api.post("/orders", json=order_body(u, pay_bonuses=30)).json()
    assert o["pay_amount"] == "270.00"
    assert api.get(f"/users/{u}/bonuses").json() == {"available": 70, "pending": 0, "burning": []}
    assert api.get(f"/users/{u}/bonuses").status_code == 200


def test_начисление_после_выполнения_и_возврат_при_отмене(api, vendor):
    friend = create_user(api)
    u = create_user(api, referrer_id=friend, bonuses=40)
    o = api.post("/orders", json=order_body(u, pay_bonuses=40)).json()
    assert api.get(f"/users/{u}/bonuses").json() == {"available": 0, "pending": 0, "burning": []}
    assert pay_webhook(api, o["id"], o["pay_amount"]).status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "completed")
    assert api.get(f"/users/{u}/bonuses").json() == {"available": 1, "pending": 0, "burning": []}
    assert api.get(f"/users/{friend}/bonuses").json() == {"available": 1, "pending": 0, "burning": []}

    vendor.finals = ["FAILED"]
    u2 = create_user(api, bonuses=40)
    o2 = api.post("/orders", json=order_body(u2, pay_bonuses=40)).json()
    assert api.get(f"/users/{u2}/bonuses").json() == {"available": 0, "pending": 0, "burning": []}
    assert pay_webhook(api, o2["id"], o2["pay_amount"], payment_id="payment-2").status_code == 200
    wait_for(lambda: api.get(f"/orders/{o2['id']}").json()["status"] == "cancelled")
    assert api.get(f"/users/{u2}/bonuses").json() == {"available": 40, "pending": 0, "burning": []}


def test_возврат_бонусов_при_истечении(api):
    u = create_user(api, bonuses=50)
    o = api.post("/orders", json=order_body(u, pay_bonuses=50)).json()
    assert api.get(f"/users/{u}/bonuses").json() == {"available": 0, "pending": 0, "burning": []}
    assert api.post("/test/advance", json={"seconds": 3700}).status_code == 200
    wait_for(lambda: api.get(f"/orders/{o['id']}").json()["status"] == "expired")
    assert api.get(f"/users/{u}/bonuses").json() == {"available": 50, "pending": 0, "burning": []}
