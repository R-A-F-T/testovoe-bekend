from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP


@dataclass(frozen=True)
class Split:
    clan: int
    cashback: int
    referral: int
    discount: Decimal
    shop: Decimal


def _round_rubles(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _floor_rubles(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_DOWN))


def calculate_split(
    *,
    price: Decimal,
    cost: Decimal,
    qty: int,
    clan_percent: Decimal,
    cashback_percent: Decimal,
    referral_percent: Decimal,
    promo_percent: Decimal,
    has_user: bool,
    has_clan_inviter: bool,
    has_referrer: bool,
) -> Split:
    markup = (price - cost) * qty
    clan = 0
    if has_user and has_clan_inviter:
        clan = _round_rubles(markup * clan_percent / 100)
    base = markup - clan
    cashback_exact = base * cashback_percent / 100
    referral_exact = base * referral_percent / 100
    cashback = _round_rubles(cashback_exact)
    referral = _round_rubles(referral_exact)
    if cashback + referral > base:
        cashback = _floor_rubles(cashback_exact)
    if cashback + referral > base:
        referral = _floor_rubles(referral_exact)
    discount = ((base - cashback - referral) * promo_percent / 100).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    paid_cashback = cashback if has_user else 0
    paid_referral = referral if has_user and has_referrer else 0
    shop = markup - clan - paid_cashback - paid_referral - discount
    return Split(clan=clan, cashback=paid_cashback, referral=paid_referral, discount=discount, shop=shop)
