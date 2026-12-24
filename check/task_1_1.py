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
