from decimal import Decimal
from types import SimpleNamespace

import pytest

from domain.errors import ApiError
from domain.orders import OrderRequest, close_order, prepare_order, price_order, refund_amount
from domain.pricing import calculate_split
from domain.suppliers import PlayerNotFound, Purchase, SupplierError, SupplierOffer, choose_supplier


class FakeSupplier:
    def __init__(self, name, cost, available=True, nickname="Player_1", error=None):
        self.name = name
        self.cost = Decimal(str(cost))
        self.available = available
        self.nickname = nickname
        self.error = error

    def offer(self, sku, fields):
        if self.error:
            raise self.error
        return SupplierOffer(self.name, self.cost, self.available, self.nickname)

    def lookup_player(self, sku, fields):
        if self.error:
            raise self.error
        return self.nickname

    def buy(self, order_id, unit_index, sku, fields):
        return Purchase(self.name, f"{order_id}:{unit_index}", "queued")

    def status(self, supplier_order_id):
        return "COMPLETED"


class Settings:
    def find_pack(self, game, pack):
        return SimpleNamespace(sku="SA100", price=Decimal("300.00"))

    def bonus_for(self, game, pack):
        return Decimal(0), Decimal(1), Decimal(1)


def test_выбор_поставщика_дешевле_и_равенство_первому():
    first = FakeSupplier("first", "200.00")
    second = FakeSupplier("second", "150.00")
    assert choose_supplier([first, second], "SA100", {}, Decimal("300.00")).supplier.name == "second"
    assert choose_supplier([first, FakeSupplier("second", "200.00")], "SA100", {}, Decimal("300.00")).supplier.name == "first"


def test_выбор_поставщика_пропускает_недоступных_и_незнающих_игрока():
    first = FakeSupplier("first", "150.00", error=SupplierError())
    second = FakeSupplier("second", "160.00")
    assert choose_supplier([first, second], "SA100", {}, Decimal("300.00")).supplier.name == "second"
    first = FakeSupplier("first", "150.00", error=PlayerNotFound())
    with pytest.raises(ApiError) as exc:
        choose_supplier([first, second], "SA100", {}, Decimal("300.00"))
    assert (exc.value.status, exc.value.code) == (422, "player_not_found")


def test_выбор_поставщика_отказы():
    with pytest.raises(ApiError) as exc:
        choose_supplier([FakeSupplier("first", "200.00", available=False)], "SA100", {}, Decimal("300.00"))
    assert (exc.value.status, exc.value.code) == (409, "cannot_sell")
    with pytest.raises(ApiError) as exc:
        choose_supplier([FakeSupplier("first", "200.00", error=SupplierError())], "SA100", {}, Decimal("300.00"))
    assert (exc.value.status, exc.value.code) == (503, "supplier_unavailable")


def test_подготовка_и_расчёт_заказа():
    supplier = FakeSupplier("second", "150.00")
    prepared = prepare_order(Settings(), [supplier], OrderRequest(
        None, "star-arena", "sa-100", 2, {"player_id": "1"}, None, 10), None, "o-1", "now")
    assert (prepared.supplier, prepared.cost, prepared.nickname) == ("second", Decimal("150.00"), "Player_1")
    priced = price_order(Settings(), prepared, 0, None)
    assert priced.total == Decimal("600.00")
    assert priced.pay_amount == Decimal("590.00")
    assert (priced.split.cashback, priced.split.shop) == (0, Decimal("300.00"))


def test_расчёт_делёжа_без_базы():
    split = calculate_split(
        price=Decimal("300"), cost=Decimal("200"), qty=1, clan_percent=Decimal(0),
        cashback_percent=Decimal(1), referral_percent=Decimal(1), promo_percent=Decimal(0),
        has_user=True, has_clan_inviter=False, has_referrer=True)
    assert (split.clan, split.cashback, split.referral, split.shop) == (0, 1, 1, Decimal("98"))


def test_закрытие_заказа_и_возврат():
    assert close_order(["completed", "completed"]) == ("completed", 2)
    assert close_order(["completed", "failed"]) == ("partially_completed", 1)
    assert close_order(["failed", "failed"]) == ("cancelled", 0)
    assert refund_amount("300.00", 3, 2) == Decimal("100.00")
    assert refund_amount("300.00", 3, 0) == Decimal("300.00")
