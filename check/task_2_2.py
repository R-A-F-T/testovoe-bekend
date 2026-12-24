"""Задание 2.2. Сейчас эти сценарии не проходят."""
from common import *  # noqa: F403


@scenario("Две оплаты одного заказа одновременно: один закуп, вторая возвращена")
def _():
    p = plan()
    u = user()
    o = order(u, fields={"player_id": p})
    together(lambda i: pay(o["id"]), 2)
    reach(o["id"], "completed")
    wait(lambda: refunded(o["id"]), "возврат второй оплаты")
    time.sleep(1)
    eq((len(bought(p)), available(u), refunded(o["id"])), (1, 1, ["300.00"]), "закупы, кешбэк, возвраты")


@scenario("Оплата не на ту сумму: вернуть всю, заказ ждёт дальше")
def _():
    p = plan()
    o = order(user(), fields={"player_id": p})
    pay(o["id"], amount="100.00", copies=3)
    wait(lambda: refunded(o["id"]), "возврат")
    eq((get(o["id"])["status"], len(bought(p)), refunded(o["id"])), ("awaiting_payment", 0, ["100.00"]), "статус, закупы, возвраты")
    pay(o["id"])
    reach(o["id"], "completed")
    eq((len(bought(p)), refunded(o["id"])), (1, ["100.00"]), "закупы и возвраты")


@scenario("Оплата выполненного заказа: вернуть, второй раз не закупать и не начислять")
def _():
    p = plan()
    u = user()
    o = order(u, fields={"player_id": p})
    pay(o["id"])
    reach(o["id"], "completed")
    pay(o["id"], copies=2)
    wait(lambda: refunded(o["id"]), "возврат")
    time.sleep(1)
    eq((len(bought(p)), available(u), refunded(o["id"])), (1, 1, ["300.00"]), "закупы, кешбэк, возвраты")


@scenario("Касса дважды не приняла возврат: он всё равно дошёл, и ровно один")
def _():
    p = plan(finals=["FAILED"])
    o = order(user(), fields={"player_id": p})
    state(refund_failures=2)
    pay(o["id"])
    reach(o["id"], "cancelled")
    wait(lambda: refunded(o["id"]), "возврат после двух отказов кассы")
    time.sleep(2)
    eq(refunded(o["id"]), ["300.00"], "возвраты")

