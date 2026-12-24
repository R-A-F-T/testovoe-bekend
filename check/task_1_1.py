"""Задание 1.1. Сейчас эти сценарии не проходят."""
from common import *  # noqa: F403


@scenario("50% + 50% от 95 ₽: вместе не больше наценки")
def _():
    split_is(order(user(referrer=user()), game="nova-legends", pack="nl-60"), 0, 47, 48, "0.00", "0.00")


@scenario("50% + 50% от 285 ₽ за три штуки")
def _():
    split_is(order(user(referrer=user()), game="nova-legends", pack="nl-60", qty=3), 0, 142, 143, "0.00", "0.00")


@scenario("Половина рубля округляется вверх: клан 5% от 570 ₽")
def _():
    o = order(user(referrer=user(), inviter=user()), game="nova-legends", pack="nl-60", qty=6)
    split_is(o, 29, 270, 271, "0.00", "0.00")


@scenario("Гость с промокодом: его кешбэк остаётся магазину, скидка та же")
def _():
    o = order(None, promo="HALF")
    split_is(o, 0, 0, 0, "49.00", "51.00")
    eq(o["pay_amount"], "251.00", "к оплате")


@scenario("Покупателя никто не приглашал: рефералка остаётся магазину, скидка та же")
def _():
    split_is(order(user(), promo="HALF"), 0, 1, 0, "49.00", "50.00")


@scenario("Скидка до копейки: 33% от 10,50 ₽")
def _():
    o = order(user(), game="nova-legends", pack="nl-10", promo="THIRD")
    split_is(o, 0, 0, 0, "3.47", "7.03")
    eq(o["total"], "37.03", "сумма")


@scenario("Делёж считается один раз: новый пригласивший не меняет старый заказ")
def _():
    u, friend = user(), user()
    o = order(u)
    split_is(o, 0, 1, 0, "0.00", "99.00")
    set_user(u, referrer=friend)
    split_is(get(o["id"]), 0, 1, 0, "0.00", "99.00")
    pay(o["id"])
    split_is(reach(o["id"], "completed"), 0, 1, 0, "0.00", "99.00")
    eq((available(u), available(friend)), (1, 0), "кешбэк и рефералка")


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


@scenario("Шесть заказов разом с промокодом на одно применение: проходит один")
def _():
    codes = [r.status_code for r in together(lambda i: post(order_body(user(), promo="LAST")), 6)]
    eq(codes.count(201), 1, f"создано заказов, ответы {codes}")
    refused(post(order_body(user(), promo="LAST")), 409, "promo_used")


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
