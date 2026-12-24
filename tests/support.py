import hashlib
import hmac
import json
import uuid
from urllib.parse import urlsplit

import httpx


class FakeVendor:

    def __init__(self):
        self.costs = {"SA100": "200.00", "SA500": "700.00", "NL60": "100.00", "NL10": "30.00"}
        self.available = {sku: True for sku in self.costs}
        self.down = False
        self.calls: list[tuple] = []
        self.finals: list[str] = []
        self.answers: list[str] = []
        self.orders: dict[str, dict] = {}
        self.order_keys: dict[str, str] = {}
        self.refunds: list[dict] = []
        self.refund_keys: dict[str, dict] = {}
        self.refund_failures = 0
        self.refund_calls = 0

    def get(self, url, **kwargs):
        self.calls.append(("GET", url))
        if self.down:
            raise httpx.ConnectError("поставщик недоступен")
        path = urlsplit(url).path
        if path == "/v1/packs":
            return httpx.Response(200, json=[
                {"sku": sku, "cost": cost, "available": self.available[sku]}
                for sku, cost in self.costs.items()
            ])
        if path.startswith("/v1/orders/"):
            order_id = path.rsplit("/", 1)[1]
            if order_id not in self.orders:
                return httpx.Response(404, json={"detail": {"code": "NOT_FOUND"}})
            return httpx.Response(200, json=self.orders[order_id])
        raise AssertionError(f"неожиданный GET к поставщику: {url}")

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs.get("json")))
        if self.down:
            raise httpx.ConnectError("поставщик недоступен")
        path = urlsplit(url).path
        body = kwargs.get("json") or {}
        if path == "/v1/players/check":
            player_id = str(body.get("fields", {}).get("player_id"))
            if player_id.startswith("404"):
                return httpx.Response(404, json={"detail": {"code": "NOT_FOUND"}})
            return httpx.Response(200, json={"nickname": f"Player_{player_id}"})
        if path == "/pay/invoices":
            return httpx.Response(201, json={"id": "invoice-1", "url": "https://pay.example/invoice-1"})
        if path == "/v1/orders":
            key = kwargs.get("headers", {}).get("Idempotency-Key")
            fingerprint = json.dumps(body, sort_keys=True)
            if key in self.order_keys:
                return httpx.Response(201, json=self.orders[self.order_keys[key]])
            answer = self.answers.pop(0) if self.answers else "ok"
            if answer == "rate_limit":
                return httpx.Response(429, headers={"Retry-After": "1"}, json={"detail": {"code": "RATE_LIMIT"}})
            if answer == "error_not_created":
                return httpx.Response(503, json={"detail": {"code": "TEMPORARY_ERROR"}})
            order_id = f"supplier-{uuid.uuid4().hex[:8]}"
            final = self.finals.pop(0) if self.finals else "COMPLETED"
            order = {"id": order_id, "client_ref": body.get("client_ref"), "sku": body.get("sku"),
                     "fields": body.get("fields"), "status": final}
            self.orders[order_id] = order
            self.order_keys[key] = order_id
            if answer == "error_created":
                return httpx.Response(504, json={"detail": {"code": "TIMEOUT"}})
            return httpx.Response(201, json={"id": order_id, "status": "PENDING"})
        if path == "/pay/refunds":
            self.refund_calls += 1
            if self.refund_failures > 0:
                self.refund_failures -= 1
                return httpx.Response(503, json={"detail": {"code": "TEMPORARY_ERROR"}})
            key = kwargs.get("headers", {}).get("Idempotency-Key")
            if key in self.refund_keys:
                return httpx.Response(201, json=self.refund_keys[key])
            refund = {"id": f"refund-{uuid.uuid4().hex[:8]}", "payment_id": body.get("payment_id"),
                      "amount": body.get("amount"), "order_id": None}
            self.refund_keys[key] = refund
            self.refunds.append(refund)
            return httpx.Response(201, json=refund)
        raise AssertionError(f"неожиданный POST к поставщику: {url}")


class FakeHttpx:

    def __init__(self, vendor: FakeVendor):
        self.vendor = vendor

    def get(self, url, **kwargs):
        return self.vendor.get(url, **kwargs)

    def post(self, url, **kwargs):
        return self.vendor.post(url, **kwargs)


def patch_httpx(monkeypatch, main_module, vendor):
    fake = FakeHttpx(vendor)
    monkeypatch.setattr(main_module, "httpx", fake)
    import suppliers
    monkeypatch.setattr(suppliers, "_httpx", fake)


def create_user(api, user_id=None, referrer_id=None, clan_inviter_id=None, bonuses=0) -> str:
    user_id = user_id or f"u-{uuid.uuid4().hex[:8]}"
    r = api.put(f"/users/{user_id}", json={"referrer_id": referrer_id, "clan_inviter_id": clan_inviter_id})
    assert r.status_code == 200, r.text
    if bonuses:
        r = api.post("/test/bonuses", json={"user_id": user_id, "amount": bonuses})
        assert r.status_code == 200, r.text
    return user_id


def order_body(user_id, game="star-arena", pack="sa-100", qty=1, promo=None, pay_bonuses=0, fields=None) -> dict:
    if fields is None:
        fields = {"player_id": "71234567"}
        if game == "nova-legends":
            fields["server"] = "eu"
    return {"user_id": user_id, "game": game, "pack": pack, "qty": qty, "fields": fields,
            "promo": promo, "pay_bonuses": pay_bonuses}


def pay_webhook(api, order_id, amount, payment_id="payment-1", secret="pay-secret"):
    event = {"event_id": f"event-{uuid.uuid4().hex[:8]}", "payment_id": payment_id,
             "invoice_id": "invoice-1", "order_id": order_id, "amount": amount, "status": "PAID"}
    raw = json.dumps(event).encode()
    sign = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return api.post("/webhooks/pay", content=raw,
                    headers={"Content-Type": "application/json", "X-Signature": sign})


def supplier_webhook(api, supplier_order_id, client_ref, status="COMPLETED", event_id=None,
                     secret="supplier-secret"):
    event = {"event_id": event_id or f"event-{uuid.uuid4().hex[:8]}",
             "order_id": supplier_order_id, "client_ref": client_ref, "status": status}
    raw = json.dumps(event).encode()
    sign = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return api.post("/webhooks/supplier", content=raw,
                    headers={"Content-Type": "application/json", "X-Signature": sign})
