import os
from decimal import Decimal

import httpx as _httpx

from domain.suppliers import PlayerNotFound, Purchase, SupplierError, SupplierOffer


class HttpSupplier:

    def __init__(self, url: str, api_key: str, timeout: float = 10.0):
        self.name = "first"
        self.url = url
        self.api_key = api_key
        self.timeout = timeout

    def offer(self, sku: str, fields: dict) -> SupplierOffer:
        try:
            r = _httpx.get(self.url + "/v1/packs", headers={"X-Api-Key": self.api_key}, timeout=self.timeout)
            if r.status_code != 200:
                raise SupplierError()
            cost = None
            available = False
            for item in r.json():
                if item.get("sku") == sku:
                    cost = Decimal(str(item["cost"]))
                    available = bool(item["available"])
            if cost is None:
                raise SupplierError()
            r = _httpx.post(self.url + "/v1/players/check", json={"sku": sku, "fields": fields},
                           headers={"X-Api-Key": self.api_key}, timeout=self.timeout)
        except SupplierError:
            raise
        except Exception:
            raise SupplierError()
        if r.status_code == 404:
            raise PlayerNotFound()
        if r.status_code != 200:
            raise SupplierError()
        return SupplierOffer(self.name, cost, available, r.json()["nickname"])

    def lookup_player(self, sku: str, fields: dict) -> str:
        r = _httpx.post(self.url + "/v1/players/check", json={"sku": sku, "fields": fields},
                        headers={"X-Api-Key": self.api_key}, timeout=self.timeout)
        if r.status_code == 404:
            raise PlayerNotFound()
        if r.status_code != 200:
            raise SupplierError()
        return r.json()["nickname"]

    def buy(self, order_id: str, unit_index: int, sku: str, fields: dict) -> Purchase:
        try:
            r = _httpx.post(self.url + "/v1/orders",
                           json={"sku": sku, "fields": fields, "client_ref": order_id},
                           headers={"X-Api-Key": self.api_key, "Idempotency-Key": f"{order_id}:{unit_index}"},
                           timeout=self.timeout)
        except Exception as exc:
            raise SupplierError(f"{type(exc).__name__}: {exc}")
        if 200 <= r.status_code < 300:
            try:
                supplier_order_id = r.json()["id"]
            except Exception:
                raise SupplierError(f"bad supplier response: {r.text[:200]}")
            if not isinstance(supplier_order_id, str) or not supplier_order_id:
                raise SupplierError(f"bad supplier response: {r.text[:200]}")
            return Purchase(self.name, supplier_order_id, "pending")
        try:
            retry_after = float(r.headers.get("Retry-After") or 0)
        except ValueError:
            retry_after = 0.0
        raise SupplierError(f"{r.status_code} {r.text[:200]}", r.status_code, retry_after)

    def status(self, supplier_order_id: str) -> str:
        try:
            r = _httpx.get(self.url + "/v1/orders/" + supplier_order_id,
                          headers={"X-Api-Key": self.api_key}, timeout=self.timeout)
        except Exception as exc:
            raise SupplierError(f"{type(exc).__name__}: {exc}")
        if 200 <= r.status_code < 300:
            try:
                return r.json()["status"]
            except Exception:
                raise SupplierError(f"bad supplier response: {r.text[:200]}")
        try:
            retry_after = float(r.headers.get("Retry-After") or 0)
        except ValueError:
            retry_after = 0.0
        raise SupplierError(f"{r.status_code} {r.text[:200]}", r.status_code, retry_after)


class SecondSupplier:

    def __init__(self, url: str, token: str, timeout: float = 10.0):
        self.name = "second"
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}"}

    def offer(self, sku: str, fields: dict) -> SupplierOffer:
        try:
            r = _httpx.get(self.url + "/catalog", headers=self._headers(), timeout=self.timeout)
            if r.status_code != 200:
                raise SupplierError()
            item = None
            for candidate in r.json().get("items", []):
                if candidate.get("code") == sku:
                    item = candidate
                    break
            if item is None:
                raise SupplierError()
            cost = Decimal(item["price_kopecks"]) / 100
            available = bool(item.get("in_stock"))
            r = _httpx.post(self.url + "/accounts/lookup",
                            json={"code": sku, "account": fields},
                            headers=self._headers(), timeout=self.timeout)
        except SupplierError:
            raise
        except Exception:
            raise SupplierError()
        if r.status_code != 200:
            raise SupplierError()
        body = r.json()
        if not body.get("found"):
            raise PlayerNotFound()
        return SupplierOffer(self.name, cost, available, body["name"])

    def lookup_player(self, sku: str, fields: dict) -> str:
        r = _httpx.post(self.url + "/accounts/lookup",
                        json={"code": sku, "account": fields},
                        headers=self._headers(), timeout=self.timeout)
        if r.status_code != 200:
            raise SupplierError()
        body = r.json()
        if not body.get("found"):
            raise PlayerNotFound()
        return body["name"]

    def buy(self, order_id: str, unit_index: int, sku: str, fields: dict) -> Purchase:
        ref = f"{order_id}:{unit_index}"
        try:
            r = _httpx.post(self.url + "/purchases",
                            json={"ref": ref, "code": sku, "account": fields},
                            headers=self._headers(), timeout=self.timeout)
        except Exception as exc:
            raise SupplierError(f"{type(exc).__name__}: {exc}")
        if 200 <= r.status_code < 300:
            body = r.json()
            purchase_id = body.get("purchase_id")
            if not purchase_id:
                raise SupplierError(f"bad supplier response: {r.text[:200]}")
            return Purchase(self.name, purchase_id, body.get("state", "queued"))
        raise SupplierError(f"{r.status_code} {r.text[:200]}", r.status_code)

    def status(self, purchase_id: str) -> str:
        try:
            r = _httpx.get(self.url + "/purchases/" + purchase_id,
                           headers=self._headers(), timeout=self.timeout)
        except Exception as exc:
            raise SupplierError(f"{type(exc).__name__}: {exc}")
        if 200 <= r.status_code < 300:
            return r.json().get("state")
        raise SupplierError(f"{r.status_code} {r.text[:200]}", r.status_code)


class PaymentClient:

    def __init__(self, url: str, timeout: float = 10.0):
        self.url = url
        self.timeout = timeout

    def create_invoice(self, order_id: str, amount: str) -> dict:
        r = _httpx.post(self.url + "/pay/invoices", json={"order_id": order_id, "amount": amount},
                        headers={"Idempotency-Key": order_id}, timeout=self.timeout)
        if not 200 <= r.status_code < 300:
            raise RuntimeError(f"invoice failed: {r.status_code}")
        return r.json()

    def refund(self, payment_id: str, amount: str, key: str) -> int:
        r = _httpx.post(self.url + "/pay/refunds", json={"payment_id": payment_id, "amount": amount},
                        headers={"Idempotency-Key": key}, timeout=self.timeout)
        return r.status_code


def build_suppliers():
    url = os.getenv("VENDOR_URL", "http://127.0.0.1:9000")
    key = os.getenv("SUPPLIER_KEY", "test-key")
    suppliers = [HttpSupplier(url, key)]
    second_url = os.getenv("SUPPLIER_B_URL")
    if second_url:
        suppliers.append(SecondSupplier(second_url, os.getenv("SUPPLIER_B_TOKEN", "")))
    return suppliers


def build_payment_client():
    return PaymentClient(os.getenv("VENDOR_URL", "http://127.0.0.1:9000"))
