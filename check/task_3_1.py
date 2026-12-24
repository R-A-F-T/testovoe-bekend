"""Задание 3.1. Сейчас эти сценарии не проходят."""
import common
from common import *  # noqa: F403


@scenario("Поставщик думает 6 секунд: вебхук кассы принят сразу, закуп один")
def _():
    p = plan(delay=6)
    u = user()
    o = order(u, fields={"player_id": p})
    started = time.time()
    answer = pay(o["id"])
    eq((answer["webhook_statuses"], time.time() - started < 3), ([200], True), "ответ на вебхук и что он быстрый")
    eq(get(o["id"])["status"], "processing", "статус сразу после оплаты")
    reach(o["id"], "completed")
    eq((len(bought(p)), available(u)), (1, 1), "закупы и кешбэк")


@scenario("Таймаут, но поставщик заказ создал: второй раз не покупаем")
def _():
    p = plan(answers=["error_created"])
    u = user()
    o = order(u, fields={"player_id": p})
    pay(o["id"])
    reach(o["id"], "completed")
    time.sleep(1)
    eq((len(bought(p)), available(u), refunded(o["id"])), (1, 1, []), "закупы, кешбэк, возвраты")


@scenario("Лимит запросов и ошибка без заказа: повторяем сами")
def _():
    p = plan(answers=["rate_limit", "error_not_created", "rate_limit"])
    o = order(user(), fields={"player_id": p})
    pay(o["id"])
    reach(o["id"], "completed")
    eq((len(bought(p)), refunded(o["id"])), (1, []), "закупы и возвраты")


@scenario("Три штуки вперемешку со сбоями: три закупа, не больше")
def _():
    p = plan(answers=["ok", "error_created", "rate_limit", "error_not_created", "ok"], webhook="duplicate")
    u = user()
    o = order(u, qty=3, fields={"player_id": p})
    pay(o["id"])
    eq(reach(o["id"], "completed")["delivered"], 3, "выдано")
    time.sleep(1)
    eq((len(bought(p)), available(u), refunded(o["id"])), (3, 3, []), "закупы, кешбэк, возвраты")


@scenario("У поставщика кончились деньги: заказ ждёт, потом доводится сам")
def _():
    p = plan()
    o = order(user(), fields={"player_id": p})
    state(funds=False)
    pay(o["id"])
    time.sleep(3)
    eq((get(o["id"])["status"], refunded(o["id"])), ("processing", []), "статус и возвраты, пока денег нет")
    state(funds=True)
    reach(o["id"], "completed")
    eq(len(bought(p)), 1, "закупы")


@scenario("Сервис убили посреди закупа: после запуска заказ доведён, закуп один")
def _():
    p = plan(delay=3, webhook="none")
    u = user()
    o = order(u, qty=2, fields={"player_id": p})
    threading.Thread(target=lambda: pay(o["id"]), daemon=True).start()
    time.sleep(1)
    common.service.kill()
    time.sleep(1)
    common.service.start()
    eq(reach(o["id"], "completed", 20)["delivered"], 2, "выдано")
    time.sleep(1)
    eq((len(bought(p)), available(u), refunded(o["id"])), (2, 2, []), "закупы, кешбэк, возвраты")


@scenario("Два экземпляра сервиса на одной базе: каждая штука куплена один раз")
def _():
    with second_instance():
        made = []
        for _ in range(4):
            p = plan(delay=1, answers=["ok", "error_created"])
            u = user()
            o = order(u, qty=3, fields={"player_id": p})
            pay(o["id"], copies=2)
            made.append((o, p, u))
        for o, p, u in made:
            eq(reach(o["id"], "completed")["delivered"], 3, "выдано")
        time.sleep(2)
        for o, p, u in made:
            eq((len(bought(p)), available(u), refunded(o["id"])), (3, 3, []), "закупы, кешбэк, возвраты")
