from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from domain.errors import ApiError
from domain.pricing import calculate_split
from domain.suppliers import choose_supplier


@dataclass(frozen=True)
class OrderRequest:
    user_id: str | None
    game: str
    pack: str
    qty: int
    fields: dict
    promo: str | None
    pay_bonuses: int


@dataclass(frozen=True)
class PreparedOrder:
    order_id: str
    user_id: str | None
    game: str
    pack: str
    qty: int
    fields: dict
    promo: str | None
    pay_bonuses: int
    sku: str
    price: Decimal
    cost: Decimal
    nickname: str
    supplier: str
    promo_percent: int
    split: object
    total: Decimal
    pay_amount: Decimal
    invoice_id: str | None
    pay_url: str | None
    created_at: object


def prepare_order(settings, suppliers, body: OrderRequest, user, order_id, now) -> PreparedOrder:
    pack_def = settings.find_pack(body.game, body.pack)
    if pack_def is None:
        raise ApiError(422, "unknown_pack")
    chosen = choose_supplier(suppliers, pack_def.sku, body.fields, pack_def.price)
    return PreparedOrder(
        order_id=order_id, user_id=body.user_id, game=body.game, pack=body.pack,
        qty=body.qty, fields=body.fields, promo=body.promo, pay_bonuses=body.pay_bonuses,
        sku=pack_def.sku, price=pack_def.price, cost=chosen.offer.cost,
        nickname=chosen.offer.nickname, supplier=chosen.supplier.name,
        promo_percent=0, split=None, total=Decimal("0"), pay_amount=Decimal("0"),
        invoice_id=None, pay_url=None, created_at=now,
    )


def price_order(settings, prepared: PreparedOrder, promo_percent: int, user) -> PreparedOrder:
    clan_percent, cashback_percent, referral_percent = settings.bonus_for(prepared.game, prepared.pack)
    split = calculate_split(
        price=prepared.price, cost=prepared.cost, qty=prepared.qty,
        clan_percent=clan_percent, cashback_percent=cashback_percent,
        referral_percent=referral_percent, promo_percent=Decimal(str(promo_percent or 0)),
        has_user=user is not None,
        has_clan_inviter=bool(user and user[2]),
        has_referrer=bool(user and user[1]),
    )
    total = prepared.price * prepared.qty - split.discount
    pay_amount = total - prepared.pay_bonuses
    if pay_amount <= 0:
        raise ApiError(422, "too_many_bonuses")
    return PreparedOrder(**{**prepared.__dict__, "promo_percent": promo_percent, "split": split,
                            "total": total, "pay_amount": pay_amount})


def close_order(statuses) -> tuple[str, int]:
    delivered = sum(1 for status in statuses if status == "completed")
    if delivered == len(statuses):
        return "completed", delivered
    if delivered > 0:
        return "partially_completed", delivered
    return "cancelled", delivered


def refund_amount(pay_amount, qty: int, delivered: int) -> Decimal:
    paid = Decimal(str(pay_amount)).quantize(Decimal("0.01"))
    back = (paid * delivered / qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return paid - back


def split_amounts(clan: int, cashback: int, referral: int, delivered: int, qty: int):
    return (clan * delivered // qty, cashback * delivered // qty, referral * delivered // qty)
