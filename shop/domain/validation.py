import re

from domain.errors import ApiError


def validate_game_fields(fields: dict, game: dict) -> None:
    specs = {field["name"]: field for field in game["fields"]}
    if set(fields) != set(specs):
        raise ApiError(422, "bad_fields")
    for name, spec in specs.items():
        value = fields[name]
        if not isinstance(value, str):
            raise ApiError(422, "bad_fields")
        if "pattern" in spec and re.fullmatch(spec["pattern"], value) is None:
            raise ApiError(422, "bad_fields")
        if "options" in spec and value not in spec["options"]:
            raise ApiError(422, "bad_fields")
