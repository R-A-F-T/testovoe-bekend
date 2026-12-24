"""Задание 1.2. Сейчас эти сценарии не проходят."""
from common import *  # noqa: F403


def raw(body) -> httpx.Response:
    return httpx.post(f"{SHOP}/orders", json=body)


@scenario("Неверное тело запроса: 422 bad_request, а не 500")
def _():
    u = user()
    body = order_body(u)
    for change in ({"qty": 0}, {"qty": 11}, {"qty": "два"}, {"qty": 1.5}, {"pay_bonuses": -5}, {"pay_bonuses": "много"},
                   {"fields": None}, {"fields": "71234567"}, {"game": None}):
        refused(raw({**body, **change}), 422, "bad_request")
    for key in ("game", "pack", "qty", "fields"):
        refused(raw({k: v for k, v in body.items() if k != key}), 422, "bad_request")
    refused(raw([1, 2, 3]), 422, "bad_request")
    eq(available(u), 0, "бонусы после отказов")


@scenario("Нет игры или товара: 422 unknown_pack")
def _():
    u = user()
    refused(post(order_body(u, pack="sa-999")), 422, "unknown_pack")
    refused(post(order_body(u, game="chess")), 422, "unknown_pack")
    refused(post(order_body(u, game="nova-legends", pack="sa-100")), 422, "unknown_pack")


@scenario("Поля не подходят игре: 422 bad_fields")
def _():
    u = user()
    nova = {"player_id": player(), "server": "eu"}
    refused(post(order_body(u, fields={})), 422, "bad_fields")
    refused(post(order_body(u, fields={"player_id": "1234567abc"})), 422, "bad_fields")
    refused(post(order_body(u, fields={"player_id": 71234567})), 422, "bad_fields")
    refused(post(order_body(u, fields={"player_id": player(), "server": "eu"})), 422, "bad_fields")
    refused(post(order_body(u, "nova-legends", "nl-60", fields={**nova, "server": "mars"})), 422, "bad_fields")
    refused(post(order_body(u, "nova-legends", "nl-60", fields={"player_id": nova["player_id"]})), 422, "bad_fields")


@scenario("Покупатель, игрок, промокод, бонусы: свой код на каждый отказ")
def _():
    u = user(bonuses=300)
    refused(post(order_body("нет-такого")), 422, "unknown_user")
    refused(post(order_body(u, fields={"player_id": "40412345"})), 422, "player_not_found")
    refused(post(order_body(u, promo="NOPE")), 422, "promo_invalid")
    refused(post(order_body(u, pay_bonuses=301)), 422, "not_enough_bonuses")
    refused(post(order_body(None, pay_bonuses=1)), 422, "not_enough_bonuses")
    refused(post(order_body(u, pay_bonuses=300)), 422, "too_many_bonuses")
    eq(available(u), 300, "бонусы после отказов")
    order(user(), promo="LAST")
    refused(post(order_body(u, promo="LAST")), 409, "promo_used")


@scenario("Поставщик: 409 cannot_sell и 503 supplier_unavailable")
def _():
    state(sku="SA500", available=False)
    try:
        refused(post(order_body(user(), pack="sa-500")), 409, "cannot_sell")
    finally:
        state(sku="SA500", available=True)
    state(check_down=True)
    refused(post(order_body(user())), 503, "supplier_unavailable")


@scenario("Чего нет, того нет: 404 not_found")
def _():
    refused(http.get(f"{SHOP}/orders/нет-такого"), 404, "not_found")
    refused(http.get(f"{SHOP}/users/нет-такого/bonuses"), 404, "not_found")


@scenario("В ответе об ошибке только code")
def _():
    for r in (post(order_body(user(), pack="sa-999")), raw({}), http.get(f"{SHOP}/orders/нет-такого")):
        eq(sorted(r.json()), ["code"], "поля ответа")
