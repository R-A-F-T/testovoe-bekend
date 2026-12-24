import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

DEFAULT_SHOP_FILE = Path(__file__).resolve().parents[1] / "shop.json"
BONUS_KEYS = ("clan", "cashback", "referral")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    pattern: str | None = None
    options: tuple[str, ...] | None = None

    def as_dict(self) -> dict:
        out = {"name": self.name, "label": self.label}
        if self.pattern is not None:
            out["pattern"] = self.pattern
        if self.options is not None:
            out["options"] = list(self.options)
        return out


@dataclass(frozen=True)
class Pack:
    id: str
    title: str
    sku: str
    price: Decimal
    price_text: str
    bonus: dict
    game: str


@dataclass(frozen=True)
class Game:
    slug: str
    title: str
    fields: tuple[Field, ...]
    packs: tuple[Pack, ...]
    bonus: dict


@dataclass(frozen=True)
class Promo:
    code: str
    percent: int
    max_uses: int


@dataclass(frozen=True)
class Settings:
    bonus: dict
    games: tuple[Game, ...]
    promos: tuple[Promo, ...]
    games_by_slug: dict
    packs_by_id: dict

    def public_games(self) -> list[dict]:
        return [
            {
                "slug": game.slug,
                "title": game.title,
                "fields": [field.as_dict() for field in game.fields],
                "packs": [
                    {"id": pack.id, "title": pack.title, "price": pack.price_text}
                    for pack in game.packs
                ],
            }
            for game in self.games
        ]

    def game_fields(self, slug: str) -> list[dict] | None:
        game = self.games_by_slug.get(slug)
        if game is None:
            return None
        return [field.as_dict() for field in game.fields]

    def find_pack(self, game_slug: str, pack_id: str) -> Pack | None:
        pack = self.packs_by_id.get(pack_id)
        if pack is None or pack.game != game_slug:
            return None
        return pack

    def bonus_for(self, game_slug: str, pack_id: str) -> tuple[Decimal, Decimal, Decimal]:
        game = self.games_by_slug.get(game_slug)
        pack = self.packs_by_id.get(pack_id)
        values = []
        for key in BONUS_KEYS:
            if pack is not None and key in pack.bonus:
                values.append(pack.bonus[key])
            elif game is not None and key in game.bonus:
                values.append(game.bonus[key])
            else:
                values.append(self.bonus.get(key, Decimal(0)))
        return values[0], values[1], values[2]


def _parse_number(value, path: str, errors: list[str]) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        errors.append(f"{path}: expected number")
        return None
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        errors.append(f"{path}: expected number")
        return None
    if not result.is_finite():
        errors.append(f"{path}: expected finite number")
        return None
    return result


def _parse_bonus(raw, path: str, errors: list[str]) -> dict[str, Decimal]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        errors.append(f"{path}: expected object")
        return {}
    out: dict[str, Decimal] = {}
    for key, value in raw.items():
        if key not in BONUS_KEYS:
            errors.append(f"{path}.{key}: unknown bonus key")
            continue
        number = _parse_number(value, f"{path}.{key}", errors)
        if number is None:
            continue
        if number < 0 or number > 100:
            errors.append(f"{path}.{key}: must be between 0 and 100")
            continue
        out[key] = number
    return out


def _parse_price(value, path: str, errors: list[str]) -> tuple[Decimal, str] | None:
    number = _parse_number(value, path, errors)
    if number is None:
        return None
    if number <= 0:
        errors.append(f"{path}: price must be positive")
        return None
    result = number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return result, format(result, "f")


def _parse_fields(raw, path: str, errors: list[str]) -> tuple[Field, ...]:
    if not isinstance(raw, list):
        errors.append(f"{path}: expected list")
        return ()
    out = []
    seen = set()
    for index, item in enumerate(raw):
        item_path = f"{path}[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{item_path}: expected object")
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name:
            errors.append(f"{item_path}.name: expected non-empty string")
            name = None
        elif name in seen:
            errors.append(f"{item_path}.name: duplicate field {name!r}")
            name = None
        else:
            seen.add(name)
        label = item.get("label")
        if not isinstance(label, str) or not label:
            errors.append(f"{item_path}.label: expected non-empty string")
            label = None
        has_pattern = "pattern" in item
        has_options = "options" in item
        pattern = None
        options = None
        if has_pattern and has_options:
            errors.append(f"{item_path}: field must have either pattern or options, not both")
        elif not has_pattern and not has_options:
            errors.append(f"{item_path}: field must have pattern or options")
        elif has_pattern:
            pattern = item["pattern"]
            if not isinstance(pattern, str):
                errors.append(f"{item_path}.pattern: expected string")
                pattern = None
            else:
                try:
                    re.compile(pattern)
                except re.error as exc:
                    errors.append(f"{item_path}.pattern: invalid regex: {exc}")
                    pattern = None
        else:
            raw_options = item["options"]
            if (not isinstance(raw_options, list) or not raw_options
                    or not all(isinstance(option, str) for option in raw_options)):
                errors.append(f"{item_path}.options: expected non-empty list of strings")
            elif len(set(raw_options)) != len(raw_options):
                errors.append(f"{item_path}.options: duplicate values")
            else:
                options = tuple(raw_options)
        if name and label and (pattern is not None or options is not None):
            out.append(Field(name=name, label=label, pattern=pattern, options=options))
    return tuple(out)


def _resolve_bonus(key: str, pack_bonus: dict, game_bonus: dict, root_bonus: dict) -> Decimal:
    if key in pack_bonus:
        return pack_bonus[key]
    if key in game_bonus:
        return game_bonus[key]
    return root_bonus.get(key, Decimal(0))


def _parse_promos(raw, errors: list[str]) -> tuple[Promo, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        errors.append("promos: expected list")
        return ()
    out = []
    seen = set()
    for index, item in enumerate(raw):
        path = f"promos[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{path}: expected object")
            continue
        code = item.get("code")
        if not isinstance(code, str) or not code:
            errors.append(f"{path}.code: expected non-empty string")
            code = None
        elif code in seen:
            errors.append(f"{path}.code: duplicate promo {code!r}")
            code = None
        else:
            seen.add(code)
        percent = item.get("percent")
        if isinstance(percent, bool) or not isinstance(percent, int):
            errors.append(f"{path}.percent: expected integer")
            percent = None
        elif percent < 0 or percent > 100:
            errors.append(f"{path}.percent: must be between 0 and 100")
            percent = None
        max_uses = item.get("max_uses")
        if isinstance(max_uses, bool) or not isinstance(max_uses, int):
            errors.append(f"{path}.max_uses: expected integer")
            max_uses = None
        elif max_uses < 0:
            errors.append(f"{path}.max_uses: must not be negative")
            max_uses = None
        if code and percent is not None and max_uses is not None:
            out.append(Promo(code=code, percent=percent, max_uses=max_uses))
    return tuple(out)


def parse_config(data, source: str = "<config>") -> Settings:
    errors: list[str] = []
    if not isinstance(data, dict):
        raise ConfigError(f"{source}: expected JSON object")
    root_bonus = _parse_bonus(data.get("bonus"), "bonus", errors)
    raw_games = data.get("games")
    if not isinstance(raw_games, list):
        errors.append("games: expected list")
        raw_games = []
    games = []
    seen_slugs = set()
    seen_packs = set()
    for game_index, raw_game in enumerate(raw_games):
        game_path = f"games[{game_index}]"
        if not isinstance(raw_game, dict):
            errors.append(f"{game_path}: expected object")
            continue
        slug = raw_game.get("slug")
        if not isinstance(slug, str) or not slug:
            errors.append(f"{game_path}.slug: expected non-empty string")
            slug = None
        elif slug in seen_slugs:
            errors.append(f"{game_path}.slug: duplicate game {slug!r}")
            slug = None
        else:
            seen_slugs.add(slug)
        title = raw_game.get("title")
        if not isinstance(title, str) or not title:
            errors.append(f"{game_path}.title: expected non-empty string")
            title = None
        game_bonus = _parse_bonus(raw_game.get("bonus"), f"{game_path}.bonus", errors)
        fields = _parse_fields(raw_game.get("fields"), f"{game_path}.fields", errors)
        raw_packs = raw_game.get("packs")
        if not isinstance(raw_packs, list):
            errors.append(f"{game_path}.packs: expected list")
            raw_packs = []
        packs = []
        for pack_index, raw_pack in enumerate(raw_packs):
            pack_path = f"{game_path}.packs[{pack_index}]"
            if not isinstance(raw_pack, dict):
                errors.append(f"{pack_path}: expected object")
                continue
            pack_id = raw_pack.get("id")
            if not isinstance(pack_id, str) or not pack_id:
                errors.append(f"{pack_path}.id: expected non-empty string")
                pack_id = None
            elif pack_id in seen_packs:
                errors.append(f"{pack_path}.id: duplicate pack {pack_id!r}")
                pack_id = None
            else:
                seen_packs.add(pack_id)
            pack_title = raw_pack.get("title")
            if not isinstance(pack_title, str) or not pack_title:
                errors.append(f"{pack_path}.title: expected non-empty string")
                pack_title = None
            sku = raw_pack.get("sku")
            if not isinstance(sku, str) or not sku:
                errors.append(f"{pack_path}.sku: expected non-empty string")
                sku = None
            parsed_price = _parse_price(raw_pack.get("price"), f"{pack_path}.price", errors)
            pack_bonus = _parse_bonus(raw_pack.get("bonus"), f"{pack_path}.bonus", errors)
            cashback = _resolve_bonus("cashback", pack_bonus, game_bonus, root_bonus)
            referral = _resolve_bonus("referral", pack_bonus, game_bonus, root_bonus)
            if cashback + referral > 100:
                errors.append(
                    f"{pack_path}: cashback + referral must be <= 100, got {cashback} + {referral}")
            if pack_id and pack_title and sku and parsed_price is not None and slug and title:
                price, price_text = parsed_price
                packs.append(Pack(id=pack_id, title=pack_title, sku=sku, price=price,
                                  price_text=price_text, bonus=pack_bonus, game=slug))
        if slug and title:
            games.append(Game(slug=slug, title=title, fields=fields, packs=tuple(packs), bonus=game_bonus))
    promos = _parse_promos(data.get("promos"), errors)
    if errors:
        raise ConfigError(f"{source}: " + "; ".join(errors))
    games_tuple = tuple(games)
    return Settings(
        bonus=root_bonus,
        games=games_tuple,
        promos=promos,
        games_by_slug={game.slug: game for game in games_tuple},
        packs_by_id={pack.id: pack for game in games_tuple for pack in game.packs},
    )


def load_config(path: str | Path) -> Settings:
    config_path = Path(path)
    try:
        text = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"{config_path}: cannot read file: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{config_path}:{exc.lineno}:{exc.colno}: invalid JSON: {exc.msg}") from exc
    return parse_config(data, str(config_path))
