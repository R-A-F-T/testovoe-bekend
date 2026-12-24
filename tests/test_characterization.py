from support import create_user, order_body


def test_создаёт_заказ_с_реферером(api):
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    r = api.post("/orders", json=order_body(u))
    assert r.status_code == 201, r.text
    o = r.json()
    assert (o["status"], o["total"], o["pay_amount"], o["delivered"], o["pay_url"]) == (
        "awaiting_payment", "300.00", "300.00", 0, "https://pay.example/invoice-1")
    assert o["nickname"] == "Player_71234567"
    assert o["split"] == {"clan": 0, "cashback": 1, "referral": 1, "discount": "0.00", "shop": "98.00"}


def test_гость_без_пригласившего_и_бонусов(api):
    r = api.post("/orders", json=order_body(None))
    assert r.status_code == 201, r.text
    o = r.json()
    assert o["split"] == {"clan": 0, "cashback": 0, "referral": 0, "discount": "0.00", "shop": "100.00"}


def test_промокод_и_скидка(api):
    friend = create_user(api)
    u = create_user(api, referrer_id=friend)
    r = api.post("/orders", json=order_body(u, promo="HALF"))
    assert r.status_code == 201, r.text
    assert r.json()["total"] == "251.00"
    assert r.json()["split"] == {"clan": 0, "cashback": 1, "referral": 1, "discount": "49.00", "shop": "49.00"}


def test_клан_кешбэк_рефералка(api):
    friend, chief = create_user(api), create_user(api)
    u = create_user(api, referrer_id=friend, clan_inviter_id=chief)
    r = api.post("/orders", json=order_body(u, game="nova-legends", pack="nl-60"))
    assert r.status_code == 201, r.text
    assert r.json()["split"] == {"clan": 5, "cashback": 45, "referral": 45, "discount": "0.00", "shop": "0.00"}


def test_get_заказа_совпадает_с_созданием(api):
    o = api.post("/orders", json=order_body(create_user(api))).json()
    got = api.get(f"/orders/{o['id']}").json()
    assert got == o


def test_история_заказов_покупателя(api):
    u = create_user(api)
    first = api.post("/orders", json=order_body(u)).json()
    second = api.post("/orders", json=order_body(u)).json()
    page = api.get(f"/users/{u}/orders").json()
    assert page["total"] == 2 and page["page"] == 1
    assert [i["id"] for i in page["items"]] == [second["id"], first["id"]]


def test_неизвестный_товар_сейчас_404_текстом(api):
    r = api.post("/orders", json=order_body(create_user(api), pack="sa-999"))
    assert (r.status_code, r.json()) == (404, {"error": "товар не найден"})


def test_нет_обязательного_поля_сейчас_500(api):
    body = order_body(create_user(api))
    del body["game"]
    r = api.post("/orders", json=body)
    assert r.status_code == 500


def test_неверное_количество_сейчас_400(api):
    r = api.post("/orders", json=order_body(create_user(api), qty=11))
    assert (r.status_code, r.json()) == (400, {"error": "неверное количество"})


def test_мусор_в_id_игрока_и_лишние_поля_сейчас_проходят(api):
    r = api.post("/orders", json=order_body(create_user(api), fields={"player_id": "1234567abc"}))
    assert r.status_code == 201
    r = api.post("/orders", json=order_body(
        create_user(api), fields={"player_id": "71234567", "server": "eu"}))
    assert r.status_code == 201


def test_отрицательные_бонусы_сейчас_начисляются(api):
    u = create_user(api)
    r = api.post("/orders", json=order_body(u, pay_bonuses=-5))
    assert r.status_code == 201
    assert api.get(f"/users/{u}/bonuses").json() == {"available": 5}


def test_покупатель_не_найден_сейчас_400(api):
    r = api.post("/orders", json=order_body("нет-такого"))
    assert (r.status_code, r.json()) == (400, {"error": "покупатель не найден"})


def test_игрок_не_найден_сейчас_400(api):
    r = api.post("/orders", json=order_body(create_user(api), fields={"player_id": "40412345"}))
    assert (r.status_code, r.json()) == (400, {"error": "игрок не найден"})


def test_поставщик_недоступен_сейчас_400(api, vendor):
    vendor.down = True
    r = api.post("/orders", json=order_body(create_user(api)))
    assert (r.status_code, r.json()) == (400, {"error": "поставщик недоступен"})


def test_товара_нет_сейчас_400(api, vendor):
    vendor.available["SA100"] = False
    r = api.post("/orders", json=order_body(create_user(api)))
    assert (r.status_code, r.json()) == (400, {"error": "товар сейчас нельзя купить"})


def test_нет_заказа_сейчас_404_текстом(api):
    r = api.get("/orders/нет-такого")
    assert (r.status_code, r.json()) == (404, {"error": "заказ не найден"})


def test_промокод_закончился_сейчас_400(api):
    api.post("/orders", json=order_body(create_user(api), promo="LAST"))
    r = api.post("/orders", json=order_body(create_user(api), promo="LAST"))
    assert (r.status_code, r.json()) == (400, {"error": "промокод уже использован"})


def test_делёж_старого_заказа_пересчитывается_сейчас_при_смене_пригласившего(api):
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    assert o["split"]["referral"] == 0
    friend = create_user(api)
    api.put(f"/users/{u}", json={"referrer_id": friend, "clan_inviter_id": None})
    assert api.get(f"/orders/{o['id']}").json()["split"]["referral"] == 1
