"""Shared primitives for the Batch-1 wire schemas."""

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from datetime import date
from types import MappingProxyType

type JsonValue = None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
type FrozenJson = (
    None | bool | int | float | str | tuple[FrozenJson, ...] | Mapping[str, FrozenJson]
)


def text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")
    return value


def sha256_text(value: object, name: str) -> str:
    value = text(value, name)
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")
    return value


def session(value: object, name: str) -> str:
    value = text(value, name)
    try:
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError
    except ValueError:
        # fromisoformat can echo arbitrary source text into a durable rejection.
        raise ValueError(f"{name} must be an ISO trading-session date") from None
    return value


def number(value: object, name: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    return float(value)


def freeze_json(value: object, *, forbidden: frozenset[str] = frozenset()) -> FrozenJson:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if type(value) is float:
        return number(value, "JSON number")
    if isinstance(value, Mapping):
        return frozen_object(value, "JSON value", forbidden=forbidden)
    if isinstance(value, (tuple, list)):
        return tuple(freeze_json(item, forbidden=forbidden) for item in value)
    raise ValueError("Expected a JSON-compatible value")


def frozen_object(
    value: object, name: str, *, forbidden: frozenset[str] = frozenset()
) -> Mapping[str, FrozenJson]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a JSON object")
    result = {}
    for key, item in value.items():
        if type(key) is not str:
            raise ValueError("JSON objects require string keys")
        if key in forbidden:
            raise ValueError("Development metadata contains a trusted-only field")
        result[key] = freeze_json(item, forbidden=forbidden)
    return MappingProxyType(result)


def json_value(value: FrozenJson) -> JsonValue:
    if isinstance(value, Mapping):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [json_value(item) for item in value]
    return value


class JsonContract:
    """Export detached JSON primitives, without exposing mutable contract internals."""

    __slots__ = ()

    def to_json(self) -> dict[str, JsonValue]:
        def encode(value: object) -> JsonValue:
            if isinstance(value, JsonContract):
                return value.to_json()
            if isinstance(value, Mapping):
                return {key: encode(item) for key, item in value.items()}
            if isinstance(value, tuple):
                return [encode(item) for item in value]
            return json_value(freeze_json(value))

        if not is_dataclass(self):
            raise TypeError("JSON contracts must be dataclasses")
        return {field.name: encode(getattr(self, field.name)) for field in fields(self)}


def canonical_json(value: object) -> str:
    """The single ASCII, key-sorted, compact wire form behind every V2 identity."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def digest(value: FrozenJson | JsonContract) -> str:
    payload = value.to_json() if isinstance(value, JsonContract) else json_value(value)
    return hashlib.sha256(canonical_json(payload).encode("ascii")).hexdigest()
