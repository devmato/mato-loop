import json


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise ValueError("non-finite JSON number")


def decode_json(data: str | bytes) -> object:
    return json.loads(data, object_pairs_hook=_strict_object, parse_constant=_reject_constant)
