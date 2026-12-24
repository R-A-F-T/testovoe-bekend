from support import create_user, order_body


def games(api):
    return {g["slug"]: g for g in api.get("/games").json()}


def test_витрина_двух_игр(api):
    g = games(api)
    assert sorted(g) == ["nova-legends", "star-arena"]
    assert g["star-arena"] == {
        "slug": "star-arena",
        "title": "Star Arena",
        "fields": [{"name": "player_id", "label": "ID игрока", "pattern": "[0-9]{6,12}"}],
        "packs": [
            {"id": "sa-100", "title": "100 звёзд", "price": "300.00"},
            {"id": "sa-500", "title": "500 звёзд", "price": "704.00"},
        ],
    }
    assert g["nova-legends"] == {
        "slug": "nova-legends",
        "title": "Nova Legends",
        "fields": [
            {"name": "player_id", "label": "ID игрока", "pattern": "[0-9]{6,12}"},
            {"name": "server", "label": "Сервер", "options": ["eu", "asia"]},
        ],
        "packs": [
            {"id": "nl-60", "title": "60 кристаллов", "price": "195.00"},
            {"id": "nl-10", "title": "10 кристаллов", "price": "40.50"},
        ],
    }


def test_поля_игры_проверяются_по_её_описанию(api):
    u = create_user(api)
    for game, pack, fields in (
        ("star-arena", "sa-100", {"player_id": "1234567abc"}),
        ("star-arena", "sa-100", {"player_id": "71234567", "server": "eu"}),
        ("nova-legends", "nl-60", {"player_id": "71234567"}),
        ("nova-legends", "nl-60", {"player_id": "71234567", "server": "mars"}),
    ):
        r = api.post("/orders", json=order_body(u, game=game, pack=pack, fields=fields))
        assert (r.status_code, r.json()) == (422, {"code": "bad_fields"}), (game, fields)
    r = api.post("/orders", json=order_body(u, game="chess", pack="sa-100"))
    assert (r.status_code, r.json()) == (422, {"code": "unknown_pack"})


def test_проценты_общие_игры_и_товара(api):
    def split(game, pack, qty=1, referrer=False, inviter=False):
        u = create_user(api, referrer_id=create_user(api) if referrer else None,
                        clan_inviter_id=create_user(api) if inviter else None)
        r = api.post("/orders", json=order_body(u, game=game, pack=pack, qty=qty))
        assert r.status_code == 201, r.text
        return r.json()["split"]

    assert split("star-arena", "sa-100", referrer=True, inviter=True) == {
        "clan": 5, "cashback": 1, "referral": 1, "discount": "0.00", "shop": "93.00"}
    assert split("star-arena", "sa-500", qty=10, referrer=True, inviter=True) == {
        "clan": 2, "cashback": 4, "referral": 0, "discount": "0.00", "shop": "34.00"}
    assert split("nova-legends", "nl-60", referrer=True) == {
        "clan": 0, "cashback": 47, "referral": 48, "discount": "0.00", "shop": "0.00"}
    assert split("nova-legends", "nl-10", referrer=True, inviter=True) == {
        "clan": 1, "cashback": 0, "referral": 0, "discount": "0.00", "shop": "9.50"}
