from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from domain.errors import ApiError


class SupplierError(Exception):

    def __init__(self, code: str = "supplier_unavailable", status: int = 503, retry_after: float = 0.0):
        super().__init__(code)
        self.code = code
        self.status = status
        self.retry_after = retry_after


class PlayerNotFound(SupplierError):
    pass


@dataclass(frozen=True)
class SupplierOffer:
    supplier: str
    cost: Decimal
    available: bool
    nickname: str


@dataclass(frozen=True)
class Purchase:
    supplier: str
    supplier_order_id: str | None
    status: str


class Supplier(Protocol):
    name: str

    def offer(self, sku: str, fields: dict) -> SupplierOffer:
        ...

    def lookup_player(self, sku: str, fields: dict) -> str:
        ...

    def buy(self, order_id: str, unit_index: int, sku: str, fields: dict) -> Purchase:
        ...

    def status(self, supplier_order_id: str) -> str:
        ...


@dataclass(frozen=True)
class ChosenOffer:
    supplier: Supplier
    offer: SupplierOffer


def choose_supplier(suppliers, sku: str, fields: dict, price: Decimal) -> ChosenOffer:
    candidates = []
    failures = 0
    for index, supplier in enumerate(suppliers):
        try:
            offer = supplier.offer(sku, fields)
        except PlayerNotFound:
            raise ApiError(422, "player_not_found")
        except SupplierError:
            failures += 1
            continue
        except Exception:
            failures += 1
            continue
        if offer.available and offer.cost < price:
            candidates.append((offer.cost, index, supplier, offer))
    if not candidates:
        if failures:
            raise ApiError(503, "supplier_unavailable")
        raise ApiError(409, "cannot_sell")
    cost, _, supplier, offer = min(candidates, key=lambda item: (item[0], item[1]))
    return ChosenOffer(supplier, offer)
