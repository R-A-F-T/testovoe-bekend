"""Задание 2.1. Сейчас эти сценарии не проходят."""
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



@scenario("Заказ не оплатили за 60 минут: истёк, промокод и бонусы вернулись")
def _():
    p = plan()
    u = user(referrer=user(), bonuses=50)
    o = order(u, promo="LAST", pay_bonuses=50, fields={"player_id": p})
    eq((o["pay_amount"], available(u)), ("201.00", 0), "к оплате и бонусы")
    refused(post(order_body(user(), promo="LAST")))
    advance(minutes=59)
    time.sleep(2)
    eq(get(o["id"])["status"], "awaiting_payment", "статус через 59 минут")
    advance(minutes=2)
    reach(o["id"], "expired")
    eq(available(u), 50, "бонусы после истечения")
    late = order(user(), promo="LAST", fields={"player_id": plan(finals=["FAILED"])})
    pay(o["id"], copies=2)
    wait(lambda: refunded(o["id"]), "возврат оплаты истёкшего заказа")
    time.sleep(1)
    eq((get(o["id"])["status"], len(bought(p)), refunded(o["id"]), available(u)), ("expired", 0, ["201.00"], 50),
       "статус, закупы, возвраты, бонусы")
    pay(late["id"])
    reach(late["id"], "cancelled")


@scenario("Оплата на 59-й минуте проходит, часы переживают перезапуск")
def _():
    import common
    p = plan()
    o = order(user(), fields={"player_id": p})
    advance(minutes=59)
    common.service.kill()
    common.service.start()
    pay(o["id"])
    reach(o["id"], "completed")
    stale = order(user())
    advance(minutes=30)
    common.service.kill()
    common.service.start()
    advance(minutes=31)
    reach(stale["id"], "expired")
