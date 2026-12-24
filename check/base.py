"""Страховочная сетка: это сервис умеет уже сейчас и должен уметь после любого задания."""
from common import *  # noqa: F403


@scenario("Витрина: игры, поля ввода, товары без закупочных цен")
def _():
    games = {g["slug"]: g for g in http.get(f"{SHOP}/games").json()}
    eq([f["name"] for f in games["star-arena"]["fields"]], ["player_id"], "поля Star Arena")
    eq([f["name"] for f in games["nova-legends"]["fields"]], ["player_id", "server"], "поля Nova Legends")
    eq(sorted(games["star-arena"]["packs"][0]), ["id", "price", "title"], "поля товара")
    eq(games["nova-legends"]["packs"][1]["price"], "40.50", "цена")


@scenario("Обычный заказ: оплата, закуп, бонусы после выполнения")
def _():
    friend = user()
    u = user(referrer=friend)
    o = order(u)
    eq((o["status"], o["total"], o["pay_amount"], o["delivered"]), ("awaiting_payment", "300.00", "300.00", 0), "новый заказ")
    eq(o["nickname"].startswith("Player_"), True, "ник игрока")
    split_is(o, 0, 1, 1, "0.00", "98.00")
    eq(available(u), 0, "бонусы до оплаты")
    pay(o["id"])
    eq(reach(o["id"], "completed")["delivered"], 1, "выдано")
    eq((available(u), available(friend)), (1, 1), "кешбэк и рефералка")


@scenario("Промокод: скидка после кешбэка и рефералки")
def _():
    o = order(user(referrer=user()), promo="HALF")
    split_is(o, 0, 1, 1, "49.00", "49.00")
    eq((o["total"], o["pay_amount"]), ("251.00", "251.00"), "сумма и к оплате")


@scenario("Клан: доля пригласившего, кешбэк и рефералка от остатка")
def _():
    friend, chief = user(), user()
    u = user(referrer=friend, inviter=chief)
    o = order(u, game="nova-legends", pack="nl-60")
    split_is(o, 5, 45, 45, "0.00", "0.00")
    pay(o["id"])
    reach(o["id"], "completed")
    eq((available(chief), available(u), available(friend)), (5, 45, 45), "клан, кешбэк, рефералка")


@scenario("Вебхук кассы пришёл трижды подряд: один закуп, одно начисление")
def _():
    p = plan(webhook="duplicate")
    u = user()
    o = order(u, fields={"player_id": p})
    pay(o["id"], copies=3)
    reach(o["id"], "completed")
    eq((len(bought(p)), available(u), refunded(o["id"])), (1, 1, []), "закупы, бонусы, возвраты")


@scenario("Оплата частью бонусами")
def _():
    u = user(bonuses=100)
    o = order(u, pay_bonuses=100)
    eq((o["total"], o["pay_bonuses"], o["pay_amount"], available(u)), ("300.00", 100, "200.00", 0), "заказ и остаток бонусов")
    refused(post(order_body(u, pay_bonuses=1)))


@scenario("Поставщик не выдал: отмена, деньги и бонусы возвращены, начислений нет")
def _():
    p = plan(finals=["FAILED"])
    friend = user()
    u = user(referrer=friend, bonuses=100)
    o = order(u, pay_bonuses=100, fields={"player_id": p})
    pay(o["id"])
    eq(reach(o["id"], "cancelled")["delivered"], 0, "выдано")
    wait(lambda: refunded(o["id"]), "возврат")
    eq((refunded(o["id"]), available(u), available(friend)), (["200.00"], 100, 0), "возврат, бонусы покупателя и друга")


@scenario("Выдано 2 из 3: возврат за одну штуку, бонусы за две")
def _():
    p = plan(finals=["COMPLETED", "FAILED", "COMPLETED"])
    u = user()
    o = order(u, qty=3, fields={"player_id": p})
    split_is(o, 0, 3, 0, "0.00", "297.00")
    pay(o["id"])
    eq(reach(o["id"], "partially_completed")["delivered"], 2, "выдано")
    wait(lambda: refunded(o["id"]), "возврат")
    eq((len(bought(p)), refunded(o["id"]), available(u)), (3, ["300.00"], 2), "закупы, возврат, кешбэк")


@scenario("Промокод на одно применение: второй заказ не проходит, после отмены свободен")
def _():
    p = plan(finals=["FAILED"])
    o = order(user(), promo="LAST", fields={"player_id": p})
    refused(post(order_body(user(), promo="LAST")))
    pay(o["id"])
    reach(o["id"], "cancelled")
    o = order(user(), promo="LAST", fields={"player_id": plan(finals=["FAILED"])})
    pay(o["id"])
    reach(o["id"], "cancelled")


@scenario("Отказы до оплаты: поля, игрок, товар, бонусы")
def _():
    u = user()
    refused(post(order_body(u, "nova-legends", "nl-60", fields={"player_id": player()})))
    refused(post(order_body(u, "nova-legends", "nl-60", fields={"player_id": player(), "server": "mars"})))
    refused(post(order_body(u, fields={"player_id": "abc"})))
    refused(post(order_body(u, fields={"player_id": "40412345"})))
    refused(post(order_body(u, pack="sa-999")))
    refused(post(order_body(u, qty=11)))
    refused(post(order_body(u, promo="NOPE")))
    refused(post(order_body(u, pay_bonuses=5)))


@scenario("Товара нет ни у одного поставщика: заказ не создаётся")
def _():
    state(sku="SA500", available=False)
    supplier_b(code="SA500", in_stock=False)
    try:
        refused(post(order_body(user(), pack="sa-500")))
    finally:
        state(sku="SA500", available=True)
    order(user(), pack="sa-500")


@scenario("Вебхук с чужой подписью или без неё ничего не меняет")
def _():
    o = order(user())
    event = {"event_id": uid(), "payment_id": uid(), "invoice_id": uid(), "order_id": o["id"], "amount": "300.00", "status": "PAID"}
    r = http.post(f"{SHOP}/webhooks/pay", json=event, headers={"X-Signature": "00"})
    eq((r.status_code, get(o["id"])["status"]), (401, "awaiting_payment"), "ответ и статус")
    r = http.post(f"{SHOP}/webhooks/pay", json=event)
    eq((r.status_code, get(o["id"])["status"]), (401, "awaiting_payment"), "ответ и статус без подписи")


@scenario("Вебхук поставщика не пришёл, пришёл раньше ответа или не по порядку")
def _():
    for kind in ("none", "early", "reorder"):
        p = plan(webhook=kind)
        o = order(user(), fields={"player_id": p})
        pay(o["id"])
        reach(o["id"], "completed")
        eq(len(bought(p)), 1, f"закупы, вебхук {kind}")
