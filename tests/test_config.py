import copy
import json
import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from config import ConfigError, load_config, parse_config

ROOT = Path(__file__).resolve().parents[1]
SHOP_FILE = ROOT / "shop.json"
THREE_GAMES = ROOT / "check" / "data" / "shop_three_games.json"


def base():
    return json.loads(SHOP_FILE.read_text(encoding="utf-8"))


def test_shop_json_загружается_и_отдаёт_витрину():
    settings = load_config(SHOP_FILE)
    assert list(settings.games_by_slug) == ["star-arena", "nova-legends"]
    assert settings.public_games() == [
        {
            "slug": "star-arena",
            "title": "Star Arena",
            "fields": [{"name": "player_id", "label": "ID игрока", "pattern": "[0-9]{6,12}"}],
            "packs": [
                {"id": "sa-100", "title": "100 звёзд", "price": "300.00"},
                {"id": "sa-500", "title": "500 звёзд", "price": "704.00"},
            ],
        },
        {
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
        },
    ]


def test_товар_чужой_игры_не_находится():
    settings = load_config(SHOP_FILE)
    assert settings.find_pack("star-arena", "sa-100").sku == "SA100"
    assert settings.find_pack("star-arena", "nl-60") is None
    assert settings.find_pack("chess", "sa-100") is None
    assert settings.find_pack("star-arena", "sa-999") is None


def test_проценты_ищутся_у_товара_потом_у_игры_потом_общие():
    settings = load_config(SHOP_FILE)
    assert settings.bonus_for("star-arena", "sa-100") == (Decimal(5), Decimal(1), Decimal(1))
    assert settings.bonus_for("star-arena", "sa-500") == (Decimal(5), Decimal(10), Decimal(0))
    assert settings.bonus_for("nova-legends", "nl-60") == (Decimal(5), Decimal(50), Decimal(50))
    assert settings.bonus_for("nova-legends", "nl-10") == (Decimal(5), Decimal(0), Decimal(0))


def test_ноль_у_товара_это_заданный_процент():
    settings = load_config(THREE_GAMES)
    assert settings.bonus_for("tank-rally", "tr-gold") == (Decimal(5), Decimal(20), Decimal(10))
    assert settings.bonus_for("tank-rally", "tr-mini") == (Decimal(5), Decimal(0), Decimal(10))
    assert settings.find_pack("tank-rally", "tr-mini").price_text == "90.00"


def test_дубликат_товара_отклоняется():
    data = base()
    data["games"][1]["packs"][0]["id"] = "sa-100"
    with pytest.raises(ConfigError, match=r"games\[1\]\.packs\[0\]\.id: duplicate pack"):
        parse_config(data)


def test_кешбэк_с_рефералкой_больше_100_отклоняются():
    data = base()
    data["games"][0]["packs"][0]["bonus"] = {"cashback": 60, "referral": 50}
    with pytest.raises(ConfigError, match=r"games\[0\]\.packs\[0\]: cashback \+ referral"):
        parse_config(data)


def test_цена_не_число_отклоняется():
    data = base()
    data["games"][0]["packs"][0]["price"] = "abc"
    with pytest.raises(ConfigError, match=r"games\[0\]\.packs\[0\]\.price: expected number"):
        parse_config(data)


def test_поле_без_pattern_и_options_отклоняется():
    data = base()
    data["games"][0]["fields"][0].pop("pattern")
    with pytest.raises(ConfigError, match=r"games\[0\]\.fields\[0\]: field must have pattern or options"):
        parse_config(data)


def test_поле_с_обоими_pattern_и_options_отклоняется():
    data = base()
    data["games"][0]["fields"][0]["options"] = ["ru"]
    with pytest.raises(ConfigError, match=r"games\[0\]\.fields\[0\]: field must have either pattern or options"):
        parse_config(data)


def test_плохое_выражение_pattern_отклоняется():
    data = base()
    data["games"][0]["fields"][0]["pattern"] = "["
    with pytest.raises(ConfigError, match=r"games\[0\]\.fields\[0\]\.pattern: invalid regex"):
        parse_config(data)


def test_несколько_ошибок_собираются_с_координатами():
    data = copy.deepcopy(base())
    data["games"][0]["packs"][0]["price"] = "abc"
    data["games"][0]["fields"][0].pop("pattern")
    with pytest.raises(ConfigError) as exc:
        parse_config(data, "shop.json")
    message = str(exc.value)
    assert "shop.json:" in message
    assert "games[0].packs[0].price" in message
    assert "games[0].fields[0]" in message


def test_плохой_json_пишет_строку_и_колонку(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"games": [', encoding="utf-8")
    with pytest.raises(ConfigError, match=r"bad\.json:\d+:\d+: invalid JSON"):
        load_config(path)


def test_нет_файла_настроек(tmp_path):
    with pytest.raises(ConfigError, match="cannot read file"):
        load_config(tmp_path / "missing.json")


def test_плохой_файл_не_даёт_сервису_стартовать(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"games": [', encoding="utf-8")
    env = {**os.environ, "SHOP_FILE": str(path)}
    result = subprocess.run(
        [sys.executable, "-c", "import main"],
        cwd=ROOT / "shop",
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "bad.json" in result.stderr
    assert "invalid JSON" in result.stderr
