from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr


class UserIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    referrer_id: StrictStr | None = None
    clan_inviter_id: StrictStr | None = None


class OrderIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    user_id: StrictStr | None = None
    game: StrictStr
    pack: StrictStr
    qty: StrictInt = Field(ge=1, le=10)
    fields: dict[str, Any]
    promo: StrictStr | None = None
    pay_bonuses: StrictInt = Field(default=0, ge=0)


class ErrorOut(BaseModel):
    code: str


class UserOut(BaseModel):
    id: str


class BurningOut(BaseModel):
    amount: int
    expires_at: str


class BonusesOut(BaseModel):
    available: int
    pending: int
    burning: list[BurningOut]


class SplitOut(BaseModel):
    clan: int
    cashback: int
    referral: int
    discount: str
    shop: str


class OrderOut(BaseModel):
    id: str
    status: str
    nickname: str
    qty: int
    delivered: int
    total: str
    pay_bonuses: int
    pay_amount: str
    pay_url: str
    split: SplitOut


class OrdersPageOut(BaseModel):
    total: int
    page: int
    items: list[OrderOut]


class SalesRowOut(BaseModel):
    date: str
    game: str
    orders: int
    delivered: int
    revenue: str


class FieldOut(BaseModel):
    name: str
    label: str
    pattern: str | None = None
    options: list[str] | None = None


class PackOut(BaseModel):
    id: str
    title: str
    price: str


class GameOut(BaseModel):
    slug: str
    title: str
    fields: list[FieldOut]
    packs: list[PackOut]


class OkOut(BaseModel):
    ok: bool
