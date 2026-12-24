"""Задание 3.2. Сервис запущен на базе прежней версии, см. check/data/old_db.sql. Сейчас эти сценарии не проходят."""
import psycopg

from common import *  # noqa: F403


def prepare(db: str):
    with psycopg.connect(db, autocommit=True) as c:
        c.execute((ROOT / "check" / "data" / "old_db.sql").read_text("utf-8"))


@scenario("Старые балансы не потерялись и стали бессрочными бонусами")
def _():
    eq(bonuses("old-user"), {"available": 70, "pending": 0, "burning": []}, "бонусы старого покупателя")
    eq(bonuses("old-empty"), {"available": 0, "pending": 0, "burning": []}, "бонусы без баланса")
    order("old-user", pay_bonuses=70)
    eq(available("old-user"), 0, "остаток")


@scenario("Восемь заказов разом на 300 бонусов: проходят три, минуса нет")
def _():
    u = user(bonuses=300)
    codes = [r.status_code for r in together(lambda i: post(order_body(u, pay_bonuses=100)), 8)]
    eq((codes.count(201), available(u)), (3, 0), "создано заказов и остаток")
    eq(all(400 <= c < 500 for c in codes if c != 201), True, f"остальные — отказ 4xx, пришло {codes}")


@scenario("Сначала тратятся те, что сгорят раньше")
def _():
    u = user()
    grant(u, 50)
    grant(u, 30, days=20)
    grant(u, 20, days=10)
    b = bonuses(u)
    eq((b["available"], [x["amount"] for x in b["burning"]]), (100, [20, 30]), "всего и сгорающие")
    eq(b["burning"][0]["expires_at"] < b["burning"][1]["expires_at"], True, "ближайшие первыми")
    order(u, pay_bonuses=35)
    b = bonuses(u)
    eq((b["available"], [x["amount"] for x in b["burning"]]), (65, [15]), "после оплаты 35 бонусами")
    advance(days=21)
    eq(bonuses(u), {"available": 50, "pending": 0, "burning": []}, "через 21 день")


@scenario("Сгоревшими бонусами заплатить нельзя")
def _():
    u = user()
    grant(u, 30, days=5)
    advance(days=4)
    eq(available(u), 30, "за день до срока")
    advance(days=2)
    eq(bonuses(u), {"available": 0, "pending": 0, "burning": []}, "после срока")
    refused(post(order_body(u, pay_bonuses=1)))


@scenario("Возврат бонусов при отмене сохраняет их срок")
def _():
    u = user()
    grant(u, 20, days=30)
    grant(u, 10)
    before = bonuses(u)
    o = order(u, pay_bonuses=25, fields={"player_id": plan(finals=["FAILED"])})
    eq(bonuses(u), {"available": 5, "pending": 0, "burning": []}, "пока заказ ждёт оплату")
    pay(o["id"])
    reach(o["id"], "cancelled")
    eq(bonuses(u), before, "после отмены")


@scenario("Оплаченный заказ: бонусы сначала в pending, после выполнения — бессрочные")
def _():
    friend = user()
    u = user(referrer=friend)
    o = order(u, fields={"player_id": plan(delay=3)})
    eq(bonuses(u)["pending"], 0, "pending до оплаты")
    threading.Thread(target=lambda: pay(o["id"]), daemon=True).start()
    wait(lambda: bonuses(u)["pending"] == 1 and bonuses(friend)["pending"] == 1, "pending у покупателя и друга", 3)
    reach(o["id"], "completed")
    eq((bonuses(u), bonuses(friend)), ({"available": 1, "pending": 0, "burning": []},) * 2, "после выполнения")


@scenario("Два экземпляра сервиса: десять заказов разом на 300 бонусов, проходят три")
def _():
    with second_instance():
        u = user(bonuses=300)
        codes = [r.status_code for r in together(lambda i: post(order_body(u, pay_bonuses=100), (SHOP, SHOP2)[i % 2]), 10)]
        eq((codes.count(201), available(u)), (3, 0), f"создано заказов и остаток, ответы {codes}")
