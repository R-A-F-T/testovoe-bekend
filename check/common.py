"""Общие помощники сценариев."""
import os
import signal
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
SHOP, SHOP2, VENDOR = "http://127.0.0.1:8000", "http://127.0.0.1:8001", "http://127.0.0.1:9000"
http = httpx.Client(timeout=40)
SCENARIOS = []
service = None  # ваш сервис: run.py кладёт сюда Service, сценарии могут его убить и поднять


def scenario(title: str):
    def add(fn):
        SCENARIOS.append((title, fn))
        return fn
    return add


def uid(prefix: str = "u") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def player() -> str:
    return "7" + str(uuid.uuid4().int)[:10]


def eq(got, want, what: str):
    if got != want:
        raise AssertionError(f"{what}: ждали {want}, пришло {got}")


def wait(fn, what: str, seconds: float = 15):
    """Ждёт, пока fn вернёт непустое."""
    end = time.time() + seconds
    while time.time() < end:
        if result := fn():
            return result
        time.sleep(0.2)
    raise AssertionError(f"не дождались за {seconds} с: {what}")


def together(fn, n: int) -> list:
    """Вызывает fn(i) в n потоках одновременно, возвращает результаты."""
    results = [None] * n
    start = threading.Barrier(n)

    def run(i):
        start.wait()
        try:
            results[i] = fn(i)
        except Exception as e:
            results[i] = e
    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return results


def user(referrer=None, inviter=None, bonuses=0) -> str:
    user_id = uid()
    set_user(user_id, referrer, inviter)
    if bonuses:
        grant(user_id, bonuses)
    return user_id


def set_user(user_id, referrer=None, inviter=None):
    http.put(f"{SHOP}/users/{user_id}", json={"referrer_id": referrer, "clan_inviter_id": inviter}).raise_for_status()


def grant(user_id, amount, days=None):
    body = {"user_id": user_id, "amount": amount, "expires_in_days": days}
    http.post(f"{SHOP}/test/bonuses", json=body).raise_for_status()


def order_body(user_id, game="star-arena", pack="sa-100", qty=1, promo=None, pay_bonuses=0, fields=None) -> dict:
    if fields is None:
        fields = {"player_id": player()}
        if game == "nova-legends":
            fields["server"] = "eu"
    return {"user_id": user_id, "game": game, "pack": pack, "qty": qty,
            "fields": fields, "promo": promo, "pay_bonuses": pay_bonuses}


def post(body, base: str = SHOP) -> httpx.Response:
    return httpx.post(f"{base}/orders", json=body, timeout=40)


def order(user_id, **kw) -> dict:
    r = post(order_body(user_id, **kw))
    if r.status_code != 201:
        raise AssertionError(f"заказ не создан: {r.status_code} {r.text[:200]}")
    return r.json()


def refused(r: httpx.Response, status: int | None = None, code: str | None = None):
    """Отказ. Без status и code — любой ответ 4xx."""
    if status is None:
        if not 400 <= r.status_code < 500:
            raise AssertionError(f"ждали отказ 4xx, пришло {r.status_code} {r.text[:200]}")
        return
    try:
        got = r.json().get("code")
    except Exception:
        got = r.text[:80]
    eq((r.status_code, got), (status, code), "отказ")


def get(order_id) -> dict:
    r = http.get(f"{SHOP}/orders/{order_id}")
    r.raise_for_status()
    return r.json()


def bonuses(user_id) -> dict:
    r = http.get(f"{SHOP}/users/{user_id}/bonuses")
    r.raise_for_status()
    return r.json()


def available(user_id) -> int:
    return bonuses(user_id)["available"]


def pay(order_id, **kw) -> dict:
    r = http.post(f"{VENDOR}/control/pay", json={"order_id": order_id, **kw})
    r.raise_for_status()
    return r.json()


def plan(**kw) -> str:
    """Задаёт поведение поставщика для нового игрока, возвращает его ID."""
    player_id = player()
    http.post(f"{VENDOR}/control/plan", json={"player_id": player_id, **kw}).raise_for_status()
    return player_id


def state(**kw):
    http.post(f"{VENDOR}/control/state", json=kw).raise_for_status()


def supplier_b(**kw):
    """Второй поставщик: down, или code с price_kopecks и in_stock, или reset."""
    http.post(f"{VENDOR}/control/b", json=kw).raise_for_status()


def bought_b(player_id) -> list:
    return http.get(f"{VENDOR}/control/b/purchases", params={"player_id": player_id}).json()


def fast(fn, limit_ms: int, what: str):
    """Пять вызовов после одного пробного; половина из них должна уложиться в limit_ms."""
    started = time.perf_counter()
    fn()
    if (first := (time.perf_counter() - started) * 1000) > limit_ms * 5:
        raise AssertionError(f"{what}: {first:.0f} мс, нужно не дольше {limit_ms} мс")
    times = []
    for _ in range(5):
        started = time.perf_counter()
        fn()
        times.append((time.perf_counter() - started) * 1000)
    if (median := sorted(times)[2]) > limit_ms:
        raise AssertionError(f"{what}: {median:.0f} мс, нужно не дольше {limit_ms} мс")


def advance(**kw):
    seconds = kw.get("days", 0) * 86400 + kw.get("minutes", 0) * 60 + kw.get("seconds", 0)
    http.post(f"{SHOP}/test/advance", json={"seconds": seconds}).raise_for_status()


def bought(player_id) -> list:
    return http.get(f"{VENDOR}/control/orders", params={"player_id": player_id}).json()


def refunded(order_id) -> list:
    return sorted(r["amount"] for r in http.get(f"{VENDOR}/control/refunds", params={"order_id": order_id}).json())


def reach(order_id, status: str, seconds: float = 15) -> dict:
    def check():
        o = get(order_id)
        return o if o["status"] == status else None
    try:
        return wait(check, f"статус {status}", seconds)
    except AssertionError:
        raise AssertionError(f"ждали статус {status}, заказ в {get(order_id)['status']}")


def split_is(o: dict, clan, cashback, referral, discount, shop):
    eq(o["split"], {"clan": clan, "cashback": cashback, "referral": referral, "discount": discount, "shop": shop},
       "делёж наценки")


class Service:
    """Процесс, который можно убить посреди работы и поднять снова."""

    def __init__(self, cmd, cwd, env, url, log, port=8000):
        self.template, self.cwd, self.env, self.url, self.log = cmd, cwd, env, url, log
        self.cmd = cmd.replace("{port}", str(port)) if isinstance(cmd, str) else cmd
        self.proc = None

    def start(self):
        self.proc = subprocess.Popen(self.cmd, cwd=self.cwd, env={**os.environ, **self.env}, shell=isinstance(self.cmd, str),
                                     stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        end = time.time() + 40
        while time.time() < end:
            if self.proc.poll() is not None:
                raise RuntimeError(f"процесс завершился сразу, лог: {self.log.name}")
            try:
                if http.get(self.url).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.2)
        raise RuntimeError(f"{self.url} не ответил за 40 с, лог: {self.log.name}")

    def kill(self):
        if self.proc and self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()


@contextmanager
def second_instance():
    """Поднимает второй экземпляр сервиса на порту 8001 с той же базой."""
    if "{port}" not in service.template:
        raise AssertionError("в команде запуска нет {port}: второй экземпляр не поднять")
    other = Service(service.template, service.cwd, service.env, f"{SHOP2}/games",
                    open(service.log.name + ".second", "w"), port=8001)
    try:
        other.start()
        yield
    finally:
        other.kill()
