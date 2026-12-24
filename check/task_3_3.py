"""Задание 3.3. У стенда есть второй поставщик, сервис о нём пока не знает. Сейчас большинство этих сценариев не проходит."""
from common import *  # noqa: F403


@scenario("Второй поставщик дешевле: покупаем у него, наценка считается от его цены")
def _():
    supplier_b(code="SA100", price_kopecks=15000)
    p = plan()
    friend = user()
    u = user(referrer=friend)
    o = order(u, fields={"player_id": p})
    eq((o["total"], o["nickname"]), ("300.00", f"Player_{p}"), "сумма и ник")
    split_is(o, 0, 2, 2, "0.00", "146.00")
    pay(o["id"])
    reach(o["id"], "completed")
    eq((len(bought(p)), len(bought_b(p)), available(u), available(friend)), (0, 1, 2, 2), "закупы у первого, у второго, бонусы")


@scenario("Цена поставщика закрепляется за заказом")
def _():
    supplier_b(code="SA100", price_kopecks=15000)
    p = plan()
    u = user()
    o = order(u, qty=2, fields={"player_id": p})
    split_is(o, 0, 3, 0, "0.00", "297.00")
    supplier_b(code="SA100", price_kopecks=29000)
    pay(o["id"])
    split_is(reach(o["id"], "completed"), 0, 3, 0, "0.00", "297.00")
    eq((len(bought(p)), len(bought_b(p)), available(u)), (0, 2, 3), "закупы у первого, у второго, кешбэк")


@scenario("Первый поставщик не отвечает или у него нет товара: продаём через второго")
def _():
    for breakage, repair in (({"check_down": True}, {"check_down": False}),
                             ({"sku": "SA100", "available": False}, {"sku": "SA100", "available": True})):
        state(**breakage)
        try:
            p = plan()
            o = order(user(), fields={"player_id": p})
            split_is(o, 0, 1, 0, "0.00", "97.00")
        finally:
            state(**repair)
        pay(o["id"])
        reach(o["id"], "completed")
        eq((len(bought(p)), len(bought_b(p))), (0, 1), "закупы у первого и у второго")


@scenario("Второй дешевле, но недоступен, или цены равны: покупаем у первого")
def _():
    for change in ({"code": "SA100", "price_kopecks": 15000, "in_stock": False}, {"down": True},
                   {"code": "SA100", "price_kopecks": 20000}):
        supplier_b(reset=True)
        supplier_b(code="SA100", price_kopecks=15000)
        supplier_b(**change)
        p = plan()
        o = order(user(), fields={"player_id": p})
        split_is(o, 0, 1, 0, "0.00", "99.00")
        pay(o["id"])
        reach(o["id"], "completed")
        eq((len(bought(p)), len(bought_b(p))), (1, 0), f"закупы у первого и у второго при {change}")


@scenario("Продать не может никто: заказа нет")
def _():
    supplier_b(down=True)
    state(check_down=True)
    r = post(order_body(user()))
    eq(r.status_code >= 400, True, f"отказ, пришло {r.status_code}")
    state(check_down=False)
    supplier_b(reset=True)
    supplier_b(code="SA500", price_kopecks=70400)
    state(sku="SA500", available=False)
    try:
        refused(post(order_body(user(), pack="sa-500")))
    finally:
        state(sku="SA500", available=True)


@scenario("Игрока не знает выбранный поставщик: отказ до оплаты")
def _():
    supplier_b(code="SA100", price_kopecks=15000)
    refused(post(order_body(user(), fields={"player_id": "40412345"})))


@scenario("Второй поставщик выдал 1 из 2: возврат и бонусы как обычно")
def _():
    supplier_b(code="SA100", price_kopecks=15000)
    p = plan(finals=["COMPLETED", "FAILED"], delay=1)
    u = user()
    o = order(u, qty=2, fields={"player_id": p})
    pay(o["id"])
    eq(reach(o["id"], "partially_completed")["delivered"], 1, "выдано")
    wait(lambda: refunded(o["id"]), "возврат")
    eq((len(bought(p)), len(bought_b(p)), refunded(o["id"]), available(u)), (0, 2, ["300.00"], 1),
       "закупы у первого, у второго, возврат, кешбэк")
