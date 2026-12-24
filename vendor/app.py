"""Учебные поставщики и касса. Всё хранится в памяти: перезапустил — чисто."""
import hashlib
import hmac
import json
import os
import threading
import time
import uuid
from decimal import Decimal
from pathlib import Path

import httpx
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

SHOP_URL = os.getenv("SHOP_URL", "http://127.0.0.1:8000")
API_KEY = os.getenv("SUPPLIER_KEY", "test-key")
SUPPLIER_SECRET = os.getenv("SUPPLIER_WEBHOOK_SECRET", "supplier-secret")
PAY_SECRET = os.getenv("PAY_WEBHOOK_SECRET", "pay-secret")
B_TOKEN = os.getenv("SUPPLIER_B_TOKEN", "b-token")
CATALOG = json.loads(
    Path(os.getenv("CATALOG_FILE", Path(__file__).with_name("catalog.json"))).read_text("utf-8")
)

app = FastAPI(title="Учебные поставщик и касса")
lock = threading.RLock()
packs = {p["sku"]: {**p, "available": True} for p in CATALOG}
orders: dict[str, dict] = {}
order_keys: dict[str, tuple[str, str]] = {}
plans: dict[str, dict] = {}
invoices: dict[str, dict] = {}
invoice_keys: dict[str, str] = {}
payments: dict[str, dict] = {}
refunds: dict[str, dict] = {}
state = {"funds": True, "check_down": False, "refund_failures": 0}


def fail(status: int, code: str, headers: dict | None = None):
    raise HTTPException(status, {"code": code}, headers)


def deliver(path: str, secret: str, event: dict, tries: int = 3) -> int | None:
    """Шлёт вебхук. Не 2xx или нет связи — повторяет, всего до трёх раз."""
    raw = json.dumps(event).encode()
    sign = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    headers = {"Content-Type": "application/json", "X-Signature": sign}
    status = None
    for n in range(tries):
        try:
            status = httpx.post(SHOP_URL + path, content=raw, headers=headers, timeout=5).status_code
            if status < 300:
                return status
        except httpx.HTTPError:
            status = None
        if n + 1 < tries:
            time.sleep(1)
    return status


def supplier_event(order: dict, status: str) -> dict:
    return {
        "event_id": str(uuid.uuid4()),
        "order_id": order["id"],
        "client_ref": order["client_ref"],
        "status": status,
    }


def run_order(order: dict, final: str, webhook: str, delay: float):
    """Ведёт заказ до конечного статуса и шлёт вебхуки по плану."""
    time.sleep(delay)
    with lock:
        order["status"] = final
    if webhook == "none":
        return
    event = supplier_event(order, final)
    deliver("/webhooks/supplier", SUPPLIER_SECRET, event)
    if webhook == "duplicate":
        deliver("/webhooks/supplier", SUPPLIER_SECRET, event)
        deliver("/webhooks/supplier", SUPPLIER_SECRET, supplier_event(order, final))
    if webhook == "reorder":
        deliver("/webhooks/supplier", SUPPLIER_SECRET, supplier_event(order, "PROCESSING"))


# ---------- поставщик ----------

def auth(key: str | None):
    if key != API_KEY:
        fail(401, "BAD_KEY")


@app.get("/v1/packs")
def list_packs(x_api_key: str | None = Header(None)):
    auth(x_api_key)
    return [{"sku": p["sku"], "cost": p["cost"], "available": p["available"]} for p in packs.values()]


@app.post("/v1/players/check")
def check_player(body: dict, x_api_key: str | None = Header(None)):
    auth(x_api_key)
    if state["check_down"]:
        fail(503, "TEMPORARY_ERROR")
    pack = packs.get(body.get("sku"))
    fields = body.get("fields") or {}
    if not pack or set(fields) != set(pack["fields"]):
        fail(422, "BAD_FIELDS")
    if str(fields["player_id"]).startswith("404"):
        fail(404, "PLAYER_NOT_FOUND")
    return {"nickname": f"Player_{fields['player_id']}"}


@app.post("/v1/orders", status_code=201)
def create_order(
    body: dict,
    x_api_key: str | None = Header(None),
    idempotency_key: str | None = Header(None),
):
    auth(x_api_key)
    pack = packs.get(body.get("sku"))
    fields = body.get("fields") or {}
    if not idempotency_key or not body.get("client_ref"):
        fail(422, "KEY_AND_REF_REQUIRED")
    if not pack or set(fields) != set(pack["fields"]):
        fail(422, "BAD_FIELDS")
    fingerprint = json.dumps(body, sort_keys=True)
    with lock:
        known = order_keys.get(idempotency_key)
        if known:
            if known[1] != fingerprint:
                fail(409, "KEY_REUSED")
            return orders[known[0]]
        plan = plans.setdefault(str(fields["player_id"]), {})
        answers = plan.get("answers") or []
        answer = answers.pop(0) if answers else "ok"
        if answer == "rate_limit":
            fail(429, "RATE_LIMIT", {"Retry-After": "1"})
        if answer == "error_not_created":
            fail(503, "TEMPORARY_ERROR")
        if not state["funds"]:
            fail(402, "INSUFFICIENT_FUNDS")
        if not pack["available"]:
            fail(409, "PRICE_UNAVAILABLE")
        finals = plan.get("finals") or []
        final = finals.pop(0) if finals else "COMPLETED"
        order = {
            "id": str(uuid.uuid4()),
            "client_ref": body["client_ref"],
            "sku": body["sku"],
            "fields": fields,
            "status": "PENDING",
        }
        orders[order["id"]] = order
        order_keys[idempotency_key] = (order["id"], fingerprint)
        webhook = plan.get("webhook", "normal")
        delay = plan.get("delay", 0.2)
    if webhook == "early":
        with lock:
            order["status"] = final
        deliver("/webhooks/supplier", SUPPLIER_SECRET, supplier_event(order, final), tries=1)
        return {**order, "status": "PENDING"}
    threading.Thread(target=run_order, args=(order, final, webhook, delay), daemon=True).start()
    if answer == "error_created":
        fail(504, "TIMEOUT")
    return {**order, "status": "PENDING"}


@app.get("/v1/orders/{order_id}")
def get_order(order_id: str, x_api_key: str | None = Header(None)):
    auth(x_api_key)
    if order_id not in orders:
        fail(404, "NOT_FOUND")
    return orders[order_id]


@app.get("/v1/orders")
def find_orders(client_ref: str, x_api_key: str | None = Header(None)):
    auth(x_api_key)
    return [o for o in orders.values() if o["client_ref"] == client_ref]


# ---------- второй поставщик: свой API, цены в копейках, вебхуков нет ----------

def b_defaults() -> dict:
    return {p["sku"]: {"price_kopecks": int(Decimal(p["cost"]) * 100) + 200, "in_stock": True} for p in CATALOG}


b_items = b_defaults()
b_state = {"down": False}
b_purchases: dict[str, dict] = {}


def b_fail(status: int, kind: str):
    return JSONResponse({"error": {"type": kind}}, status)


def b_guard(authorization: str | None):
    if authorization != f"Bearer {B_TOKEN}":
        return b_fail(401, "unauthorized")
    if b_state["down"]:
        return b_fail(503, "unavailable")


def b_finish(purchase: dict, state: str, delay: float):
    time.sleep(delay)
    with lock:
        purchase["state"] = state


@app.get("/b/catalog")
def b_catalog(authorization: str | None = Header(None)):
    if bad := b_guard(authorization):
        return bad
    return {"items": [{"code": code, **item} for code, item in b_items.items()]}


@app.post("/b/accounts/lookup")
def b_lookup(body: dict, authorization: str | None = Header(None)):
    if bad := b_guard(authorization):
        return bad
    account = body.get("account") or {}
    pack = packs.get(body.get("code"))
    if not pack or set(account) != set(pack["fields"]):
        return b_fail(422, "bad_account")
    if str(account["player_id"]).startswith("404"):
        return {"found": False}
    return {"found": True, "name": f"Player_{account['player_id']}"}


@app.post("/b/purchases")
def b_purchase(body: dict, authorization: str | None = Header(None)):
    if bad := b_guard(authorization):
        return bad
    account = body.get("account") or {}
    pack = packs.get(body.get("code"))
    if not body.get("ref"):
        return b_fail(422, "ref_required")
    if not pack or set(account) != set(pack["fields"]):
        return b_fail(422, "bad_account")
    with lock:
        if body["ref"] in b_purchases:
            return b_purchases[body["ref"]]
        if not b_items[body["code"]]["in_stock"]:
            return b_fail(409, "out_of_stock")
        plan = plans.setdefault(str(account["player_id"]), {})
        finals = plan.get("finals") or []
        final = finals.pop(0) if finals else "COMPLETED"
        purchase = {"purchase_id": str(uuid.uuid4()), "ref": body["ref"], "code": body["code"],
                    "account": account, "state": "queued"}
        b_purchases[body["ref"]] = purchase
        delay = plan.get("delay", 0.2)
    state = "done" if final == "COMPLETED" else "rejected"
    threading.Thread(target=b_finish, args=(purchase, state, delay), daemon=True).start()
    return {**purchase, "state": "queued"}


@app.get("/b/purchases/{purchase_id}")
def b_get(purchase_id: str, authorization: str | None = Header(None)):
    if bad := b_guard(authorization):
        return bad
    found = [p for p in b_purchases.values() if p["purchase_id"] == purchase_id]
    return found[0] if found else b_fail(404, "not_found")


@app.get("/b/purchases")
def b_find(ref: str, authorization: str | None = Header(None)):
    if bad := b_guard(authorization):
        return bad
    return {"items": [p for p in b_purchases.values() if p["ref"] == ref]}


# ---------- касса ----------

@app.post("/pay/invoices", status_code=201)
def create_invoice(body: dict, idempotency_key: str | None = Header(None)):
    if not idempotency_key or Decimal(body["amount"]) <= 0:
        fail(422, "BAD_REQUEST")
    with lock:
        if idempotency_key in invoice_keys:
            return invoices[invoice_keys[idempotency_key]]
        invoice_id = str(uuid.uuid4())
        invoices[invoice_id] = {
            "id": invoice_id,
            "order_id": str(body["order_id"]),
            "amount": body["amount"],
            "url": f"https://pay.example/{invoice_id}",
        }
        invoice_keys[idempotency_key] = invoice_id
        return invoices[invoice_id]


@app.post("/pay/refunds", status_code=201)
def create_refund(body: dict, idempotency_key: str | None = Header(None)):
    with lock:
        payment = payments.get(body.get("payment_id"))
        if not payment or not idempotency_key:
            fail(422, "BAD_REQUEST")
        if idempotency_key in refunds:
            return refunds[idempotency_key]
        if state["refund_failures"] > 0:
            state["refund_failures"] -= 1
            fail(503, "TEMPORARY_ERROR")
        amount = Decimal(body["amount"])
        done = sum(Decimal(r["amount"]) for r in refunds.values() if r["payment_id"] == payment["id"])
        if amount <= 0 or done + amount > Decimal(payment["amount"]):
            fail(422, "BAD_AMOUNT")
        refunds[idempotency_key] = {
            "id": str(uuid.uuid4()),
            "payment_id": payment["id"],
            "order_id": payment["order_id"],
            "amount": f"{amount:.2f}",
        }
        return refunds[idempotency_key]


# ---------- пульт: управляет поведением, в реальной жизни его нет ----------

@app.post("/control/plan")
def set_plan(body: dict):
    """{"player_id", "answers": [], "finals": [], "webhook", "delay"}"""
    with lock:
        plans[str(body["player_id"])] = body
    return {"ok": True}


@app.post("/control/state")
def set_state(body: dict):
    """{"funds", "check_down", "refund_failures"} или {"sku", "cost", "available"}"""
    with lock:
        if "sku" in body:
            packs[body["sku"]].update({k: body[k] for k in ("cost", "available") if k in body})
        state.update({k: body[k] for k in state if k in body})
    return {"ok": True}


@app.post("/control/b")
def set_b(body: dict):
    """{"down"} или {"code", "price_kopecks", "in_stock"}; {"reset": true} возвращает всё как было"""
    with lock:
        if body.get("reset"):
            b_items.update(b_defaults())
            b_state["down"] = False
        if "down" in body:
            b_state["down"] = body["down"]
        if "code" in body:
            b_items[body["code"]].update({k: body[k] for k in ("price_kopecks", "in_stock") if k in body})
    return {"ok": True}


@app.get("/control/b/purchases")
def seen_b(player_id: str):
    return [p for p in b_purchases.values() if str(p["account"]["player_id"]) == player_id]


@app.post("/control/pay")
def pay(body: dict):
    """Покупатель оплатил счёт. {"order_id", "amount"?, "copies"?}"""
    with lock:
        invoice = next((i for i in invoices.values() if i["order_id"] == str(body["order_id"])), None)
        if not invoice:
            fail(404, "NO_INVOICE")
        payment_id = str(uuid.uuid4())
        payments[payment_id] = {
            "id": payment_id,
            "order_id": invoice["order_id"],
            "amount": body.get("amount", invoice["amount"]),
        }
    event = {
        "event_id": str(uuid.uuid4()),
        "payment_id": payment_id,
        "invoice_id": invoice["id"],
        "order_id": invoice["order_id"],
        "amount": payments[payment_id]["amount"],
        "status": "PAID",
    }
    statuses = [deliver("/webhooks/pay", PAY_SECRET, event) for _ in range(body.get("copies", 1))]
    return {"payment_id": payment_id, "webhook_statuses": statuses}


@app.get("/control/orders")
def seen_orders(player_id: str):
    return [o for o in orders.values() if str(o["fields"]["player_id"]) == player_id]


@app.get("/control/refunds")
def seen_refunds(order_id: str):
    return [r for r in refunds.values() if r["order_id"] == order_id]
