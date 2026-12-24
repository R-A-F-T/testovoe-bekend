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
        retry_after = 0.0
        try:
            retry_after = float(r.headers.get("Retry-After") or 0)
        except ValueError:
            retry_after = 0.0
        error = SupplierError(f"{r.status_code} {r.text[:200]}", r.status_code)
        error.retry_after = retry_after
        raise error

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
    return [HttpSupplier(url, key)]


def build_payment_client():
    return PaymentClient(os.getenv("VENDOR_URL", "http://127.0.0.1:9000"))
