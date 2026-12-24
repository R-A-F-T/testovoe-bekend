from decimal import Decimal

from pricing import Split, calculate_split


def calc(price, cost, qty=1, clan=0, cashback=0, referral=0, promo=0,
         has_user=True, has_clan_inviter=False, has_referrer=False):
    return calculate_split(
        price=Decimal(str(price)),
        cost=Decimal(str(cost)),
        qty=qty,
        clan_percent=Decimal(str(clan)),
        cashback_percent=Decimal(str(cashback)),
        referral_percent=Decimal(str(referral)),
        promo_percent=Decimal(str(promo)),
        has_user=has_user,
        has_clan_inviter=has_clan_inviter,
        has_referrer=has_referrer,
    )


def test_строка_1_промокод_после_кешбэка_и_рефералки():
    assert calc(300, 200, cashback=1, referral=1, promo=50,
                has_referrer=True) == Split(0, 1, 1, Decimal("49.00"), Decimal("49.00"))


def test_строка_2_пятьдесят_на_пятьдесят_от_95():
    assert calc(195, 100, cashback=50, referral=50,
                has_referrer=True) == Split(0, 47, 48, Decimal("0.00"), Decimal("0.00"))


def test_строка_3_клан_уменьшает_базу():
    assert calc(195, 100, clan=5, cashback=10, referral=0,
                has_clan_inviter=True) == Split(5, 9, 0, Decimal("0.00"), Decimal("81.00"))


def test_строка_4_клан_и_пополам_весь_остаток():
    assert calc(195, 100, clan=5, cashback=50, referral=50, has_clan_inviter=True,
                has_referrer=True) == Split(5, 45, 45, Decimal("0.00"), Decimal("0.00"))


def test_строка_5_гость_с_промокодом():
    assert calc(300, 200, cashback=1, referral=1, promo=50,
                has_user=False, has_referrer=True) == Split(0, 0, 0, Decimal("49.00"), Decimal("51.00"))


def test_пятьдесят_на_пятьдесят_от_285():
    assert calc(195, 100, qty=3, cashback=50, referral=50,
                has_referrer=True) == Split(0, 142, 143, Decimal("0.00"), Decimal("0.00"))


def test_половина_рубля_вверх_клан_от_570():
    assert calc(195, 100, qty=6, clan=5, cashback=50, referral=50,
                has_clan_inviter=True, has_referrer=True) == Split(29, 270, 271, Decimal("0.00"), Decimal("0.00"))


def test_половина_рубля_вверх_кешбэк_и_рефералка():
    assert calc(250, 200, cashback=1, referral=1,
                has_referrer=True) == Split(0, 1, 1, Decimal("0.00"), Decimal("48.00"))


def test_без_пригласившего_рефералка_магазину():
    assert calc(300, 200, cashback=1, referral=1, promo=50,
                has_referrer=False) == Split(0, 1, 0, Decimal("49.00"), Decimal("50.00"))


def test_без_пригласившего_в_клан_доли_клана_нет():
    assert calc(300, 200, clan=5, cashback=10, referral=10,
                has_clan_inviter=False, has_referrer=True) == Split(0, 10, 10, Decimal("0.00"), Decimal("80.00"))


def test_скидка_до_копейки():
    split = calc(40.5, 30, cashback=0, referral=0, promo=33)
    assert split == Split(0, 0, 0, Decimal("3.47"), Decimal("7.03"))
    assert str(split.discount) == "3.47"
    assert str(split.shop) == "7.03"


def test_нулевой_процент_это_ноль():
    assert calc(300, 200, clan=0, cashback=0, referral=0, promo=0,
                has_clan_inviter=True, has_referrer=True) == Split(0, 0, 0, Decimal("0.00"), Decimal("100.00"))
