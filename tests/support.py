import uuid
from urllib.parse import urlsplit

import httpx


class FakeVendor:

    def __init__(self):
        self.costs = {"SA100": "200.00", "SA500": "700.00", "NL60": "100.00", "NL10": "30.00"}
        self.available = {sku: True for sku in self.costs}
        self.down = False
        self.calls: list[tuple] = []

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
        raise AssertionError(f"неожиданный POST к поставщику: {url}")


class FakeHttpx:

    def __init__(self, vendor: FakeVendor):
        self.vendor = vendor

    def get(self, url, **kwargs):
        return self.vendor.get(url, **kwargs)

    def post(self, url, **kwargs):
        return self.vendor.post(url, **kwargs)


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
