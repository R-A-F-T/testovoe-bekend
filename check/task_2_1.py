"""Задание 2.1. Сервис запущен с check/data/shop_three_games.json. Сейчас эти сценарии не проходят."""
from common import *  # noqa: F403

TANK = {"player_id": "TR-12345", "region": "kz", "platform": "mobile"}


def tank(user_id, pack="tr-gold", **fields) -> dict:
    return order_body(user_id, "tank-rally", pack, fields={**TANK, **fields})


def tank_order(user_id, pack="tr-gold") -> dict:
    r = post(tank(user_id, pack))
    if r.status_code != 201:
        raise AssertionError(f"заказ в третьей игре не создан: {r.status_code} {r.text[:200]}")
    return r.json()


@scenario("Третья игра есть на витрине")
def _():
    games = {g["slug"]: g for g in http.get(f"{SHOP}/games").json()}
    eq(sorted(games), ["nova-legends", "star-arena", "tank-rally"], "игры")
    eq([f["name"] for f in games["tank-rally"]["fields"]], ["player_id", "region", "platform"], "поля")
    eq(games["tank-rally"]["fields"][1]["options"], ["ru", "kz"], "варианты региона")
    eq(games["tank-rally"]["packs"], [{"id": "tr-gold", "title": "1000 золота", "price": "500.00"},
                                      {"id": "tr-mini", "title": "100 золота", "price": "90.00"}], "товары")


@scenario("Заказ в третьей игре: проценты игры, закуп, начисление")
def _():
    friend = user()
    u = user(referrer=friend)
    o = tank_order(u)
    eq((o["total"], o["nickname"]), ("500.00", "Player_TR-12345"), "сумма и ник")
    split_is(o, 0, 24, 12, "0.00", "84.00")
    pay(o["id"])
    reach(o["id"], "completed")
    eq((available(u), available(friend)), (24, 12), "кешбэк и рефералка")


@scenario("Процент товара важнее процента игры, 0 — это тоже процент")
def _():
    o = tank_order(user(referrer=user(), inviter=user()), "tr-mini")
    split_is(o, 2, 0, 3, "0.00", "25.00")


@scenario("Поля третьей игры проверяются по её описанию")
def _():
    u = user()
    tank_order(u)
    refused(post(tank(u, player_id="71234567")))
    refused(post(tank(u, player_id="TR-123456")))
    refused(post(tank(u, region="us")))
    refused(post(tank(u, extra="1")))
    refused(post(order_body(u, "tank-rally", "tr-gold", fields={"player_id": "TR-12345", "region": "ru"})))
    refused(post(order_body(u, "tank-rally", "sa-100", fields=TANK)))
