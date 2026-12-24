from dataclasses import replace

import psycopg

from config import Promo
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


def test_поиск_заказов_по_игроку(api):
    u = create_user(api)
    a = api.post("/orders", json=order_body(u, fields={"player_id": "71234567"})).json()
    api.post("/orders", json=order_body(u, fields={"player_id": "76543210"}))
    r = api.get("/orders", params={"player_id": "71234567"})
    assert r.status_code == 200, r.text
    assert [o["id"] for o in r.json()] == [a["id"]]
    r = api.get("/orders")
    assert (r.status_code, r.json()) == (422, {"code": "bad_request"})


def test_неизвестный_товар(api):
    r = api.post("/orders", json=order_body(create_user(api), pack="sa-999"))
    assert (r.status_code, r.json()) == (422, {"code": "unknown_pack"})


def test_неверное_количество(api):
    r = api.post("/orders", json=order_body(create_user(api), qty=11))
    assert (r.status_code, r.json()) == (422, {"code": "bad_request"})


def test_плохие_поля(api):
    u = create_user(api)
    r = api.post("/orders", json=order_body(u, fields={"player_id": "abc"}))
    assert (r.status_code, r.json()) == (422, {"code": "bad_fields"})
    r = api.post("/orders", json=order_body(u, game="nova-legends", pack="nl-60",
                                            fields={"player_id": "71234567", "server": "mars"}))
    assert (r.status_code, r.json()) == (422, {"code": "bad_fields"})


def test_покупатель_не_найден(api):
    r = api.post("/orders", json=order_body("нет-такого"))
    assert (r.status_code, r.json()) == (422, {"code": "unknown_user"})


def test_игрок_не_найден(api):
    r = api.post("/orders", json=order_body(create_user(api), fields={"player_id": "40412345"}))
    assert (r.status_code, r.json()) == (422, {"code": "player_not_found"})


def test_поставщик_недоступен(api, vendor):
    vendor.down = True
    r = api.post("/orders", json=order_body(create_user(api)))
    assert (r.status_code, r.json()) == (503, {"code": "supplier_unavailable"})


def test_товара_нет(api, vendor):
    vendor.available["SA100"] = False
    r = api.post("/orders", json=order_body(create_user(api)))
    assert (r.status_code, r.json()) == (409, {"code": "cannot_sell"})


def test_нет_заказа(api):
    r = api.get("/orders/нет-такого")
    assert (r.status_code, r.json()) == (404, {"code": "not_found"})


def test_нет_покупателя_бонусы(api):
    r = api.get("/users/нет-такого/bonuses")
    assert (r.status_code, r.json()) == (404, {"code": "not_found"})


def test_промокод_не_найден_и_закончился(api):
    r = api.post("/orders", json=order_body(create_user(api), promo="NOPE"))
    assert (r.status_code, r.json()) == (422, {"code": "promo_invalid"})
    api.post("/orders", json=order_body(create_user(api), promo="LAST"))
    r = api.post("/orders", json=order_body(create_user(api), promo="LAST"))
    assert (r.status_code, r.json()) == (409, {"code": "promo_used"})


def test_отказ_после_захвата_промокода_возвращает_применение(api):
    u = create_user(api, bonuses=300)
    r = api.post("/orders", json=order_body(u, promo="LAST", pay_bonuses=300))
    assert (r.status_code, r.json()) == (422, {"code": "too_many_bonuses"})
    r = api.post("/orders", json=order_body(u, promo="LAST"))
    assert r.status_code == 201, r.text


def test_бонусы_отказы(api):
    u = create_user(api, bonuses=300)
    r = api.post("/orders", json=order_body(u, pay_bonuses=301))
    assert (r.status_code, r.json()) == (422, {"code": "not_enough_bonuses"})
    r = api.post("/orders", json=order_body(None, pay_bonuses=1))
    assert (r.status_code, r.json()) == (422, {"code": "not_enough_bonuses"})
    r = api.post("/orders", json=order_body(u, pay_bonuses=300))
    assert (r.status_code, r.json()) == (422, {"code": "too_many_bonuses"})
    assert api.get(f"/users/{u}/bonuses").json() == {"available": 300, "pending": 0, "burning": []}


def test_плохая_подпись_вебхука(api):
    assert api.post("/webhooks/pay", json={}).status_code == 401
    assert api.post("/webhooks/pay", json={}).json() == {"code": "bad_signature"}
    r = api.post("/webhooks/supplier", json={})
    assert (r.status_code, r.json()) == (401, {"code": "bad_signature"})


def test_в_ответе_об_ошибке_только_code(api):
    for r in (api.post("/orders", json=order_body(create_user(api), pack="sa-999")),
              api.get("/orders/нет-такого")):
        assert list(r.json()) == ["code"]


def test_неверное_тело_это_422_bad_request(api):
    u = create_user(api)
    body = order_body(u)
    for change in ({"qty": 0}, {"qty": 11}, {"qty": "два"}, {"qty": 1.5}, {"pay_bonuses": -5},
                   {"pay_bonuses": "много"}, {"fields": None}, {"fields": "71234567"}, {"game": None}):
        r = api.post("/orders", json={**body, **change})
        assert (r.status_code, r.json()) == (422, {"code": "bad_request"}), change
    for key in ("game", "pack", "qty", "fields"):
        r = api.post("/orders", json={k: v for k, v in body.items() if k != key})
        assert (r.status_code, r.json()) == (422, {"code": "bad_request"}), key
    r = api.post("/orders", json=[1, 2, 3])
    assert (r.status_code, r.json()) == (422, {"code": "bad_request"})
    assert api.get(f"/users/{u}/bonuses").json() == {"available": 0, "pending": 0, "burning": []}


def test_поля_игры_строго_проверяются(api):
    u = create_user(api)
    nova = {"player_id": "71234567", "server": "eu"}
    for fields in ({}, {"player_id": "1234567abc"}, {"player_id": 71234567},
                   {"player_id": "71234567", "server": "eu"}):
        r = api.post("/orders", json=order_body(u, fields=fields))
        assert (r.status_code, r.json()) == (422, {"code": "bad_fields"}), fields
    for fields in ({"player_id": "71234567"}, {**nova, "server": "mars"}):
        r = api.post("/orders", json=order_body(u, game="nova-legends", pack="nl-60", fields=fields))
        assert (r.status_code, r.json()) == (422, {"code": "bad_fields"}), fields


def test_неизвестная_игра_или_чужой_товар(api):
    u = create_user(api)
    for game, pack in (("chess", "sa-100"), ("star-arena", "sa-999"), ("nova-legends", "sa-100")):
        r = api.post("/orders", json=order_body(u, game=game, pack=pack))
        assert (r.status_code, r.json()) == (422, {"code": "unknown_pack"}), (game, pack)


def test_делёж_заказа_не_меняется_при_смене_пригласившего(api):
    u = create_user(api)
    o = api.post("/orders", json=order_body(u)).json()
    assert o["split"]["referral"] == 0
    friend = create_user(api)
    api.put(f"/users/{u}", json={"referrer_id": friend, "clan_inviter_id": None})
    assert api.get(f"/orders/{o['id']}").json()["split"] == o["split"]


def test_делёж_не_меняется_при_смене_пригласившего_на_другого(api):
    first, second = create_user(api), create_user(api)
    u = create_user(api, referrer_id=first, clan_inviter_id=first)
    o = api.post("/orders", json=order_body(u, game="nova-legends", pack="nl-60")).json()
    assert o["split"] == {"clan": 5, "cashback": 45, "referral": 45, "discount": "0.00", "shop": "0.00"}
    api.put(f"/users/{u}", json={"referrer_id": second, "clan_inviter_id": second})
    assert api.get(f"/orders/{o['id']}").json()["split"] == o["split"]


def test_промокоды_при_старте_сохраняют_used_и_берут_данные_из_файла(api, main_module, database_url, monkeypatch):
    u = create_user(api)
    r = api.post("/orders", json=order_body(u, promo="LAST"))
    assert r.status_code == 201, r.text
    original = main_module.SETTINGS
    changed_promos = tuple(
        Promo(code=p.code, percent=40 if p.code == "LAST" else p.percent,
              max_uses=5 if p.code == "LAST" else p.max_uses)
        for p in original.promos if p.code != "THIRD"
    )
    monkeypatch.setattr(main_module, "SETTINGS", replace(original, promos=changed_promos))
    main_module.startup()
    with psycopg.connect(database_url) as con:
        rows = con.execute("select code, percent, max_uses, used from promos order by code").fetchall()
    assert rows == [("HALF", 50, 1000, 0), ("LAST", 40, 5, 1)]


def test_старые_заказы_без_разбивки_заполняются_при_старте(api, main_module, database_url):
    u = create_user(api, referrer_id=create_user(api))
    o = api.post("/orders", json=order_body(u, promo="HALF")).json()
    with psycopg.connect(database_url, autocommit=True) as con:
        con.execute("update orders set split_clan = null, split_cashback = null, split_referral = null, "
                    "split_discount = null, split_shop = null, sku = null where id = %s", (o["id"],))
    main_module.startup()
    with psycopg.connect(database_url) as con:
        row = con.execute("select sku from orders where id = %s", (o["id"],)).fetchone()
    assert row == ("SA100",)
    assert api.get(f"/orders/{o['id']}").json()["split"] == o["split"]
