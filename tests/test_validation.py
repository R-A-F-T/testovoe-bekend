import pytest
from pydantic import ValidationError

from errors import ApiError
from schemas import OrderIn
from validation import validate_game_fields

STAR_FIELDS = [{"name": "player_id", "pattern": "[0-9]{6,12}"}]
NOVA_FIELDS = [
    {"name": "player_id", "pattern": "[0-9]{6,12}"},
    {"name": "server", "options": ["eu", "asia"]},
]


def body(**kw):
    data = {"user_id": None, "game": "star-arena", "pack": "sa-100", "qty": 1,
            "fields": {"player_id": "71234567"}, "promo": None, "pay_bonuses": 0}
    data.update(kw)
    return data


@pytest.mark.parametrize("change", [
    {"qty": 0}, {"qty": 11}, {"qty": "два"}, {"qty": 1.5}, {"qty": None},
    {"pay_bonuses": -5}, {"pay_bonuses": "много"}, {"pay_bonuses": 1.5},
    {"fields": None}, {"fields": "71234567"}, {"game": None}, {"game": 1},
])
def test_order_in_неверные_значения(change):
    with pytest.raises(ValidationError):
        OrderIn.model_validate({**body(), **change})


@pytest.mark.parametrize("key", ["game", "pack", "qty", "fields"])
def test_order_in_обязательные_поля(key):
    data = body()
    del data[key]
    with pytest.raises(ValidationError):
        OrderIn.model_validate(data)


def test_order_in_обычный_заказ():
    o = OrderIn.model_validate(body())
    assert (o.game, o.pack, o.qty, o.pay_bonuses) == ("star-arena", "sa-100", 1, 0)


def test_поля_подходят():
    validate_game_fields({"player_id": "71234567"}, {"fields": STAR_FIELDS})
    validate_game_fields({"player_id": "71234567", "server": "eu"}, {"fields": NOVA_FIELDS})


@pytest.mark.parametrize("fields,game_fields", [
    ({}, STAR_FIELDS),
    ({"player_id": "1234567abc"}, STAR_FIELDS),
    ({"player_id": "71234567", "extra": "x"}, STAR_FIELDS),
    ({"player_id": 71234567}, STAR_FIELDS),
    ({"player_id": "71234567", "server": "eu"}, STAR_FIELDS),
    ({"player_id": "71234567"}, NOVA_FIELDS),
    ({"player_id": "71234567", "server": "mars"}, NOVA_FIELDS),
    ({"player_id": "71234567", "server": 1}, NOVA_FIELDS),
    ({"player_id": "1234567890123"}, STAR_FIELDS),
    ({"player_id": "71234"}, STAR_FIELDS),
])
def test_поля_не_подходят(fields, game_fields):
    with pytest.raises(ApiError) as exc:
        validate_game_fields(fields, {"fields": game_fields})
    assert (exc.value.status, exc.value.code) == (422, "bad_fields")
