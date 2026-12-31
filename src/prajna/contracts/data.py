"""Market data requests, trusted builds, and their Discovery-safe projection."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from .schema import JsonContract, JsonValue, session, text

type DataKind = Literal["bars", "status", "corporate_actions", "dividends", "fundamentals"]
type PriceBasis = Literal["unadjusted", "forward_adjusted", "backward_adjusted"]
CN_MARKETS = frozenset({"cn_etf", "cn_a_share_main_board"})


def validate_market(value: object) -> None:
    market = text(value, "market")
    if market not in CN_MARKETS and not re.fullmatch(r"crypto_[a-z0-9]+(?:_[a-z0-9]+)*", market):
        raise ValueError("Unsupported market")


def _strings(values: Sequence[str], name: str) -> tuple[str, ...]:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        raise ValueError(f"{name} must be a sequence")
    result = tuple(text(value, name) for value in values)
    if not result or len(set(result)) != len(result):
        raise ValueError(f"{name} must contain unique, nonempty entries")
    return result


@dataclass(frozen=True, slots=True)
class DateRange(JsonContract):
    start: str
    end: str

    def __post_init__(self) -> None:
        if session(self.start, "start") > session(self.end, "end"):
            raise ValueError("history range start must not follow end")


@dataclass(frozen=True, slots=True, kw_only=True)
class DataRequirement(JsonContract):
    universe: Sequence[str]
    market: str
    data_kinds: Sequence[DataKind]
    frequency: str
    price_basis: PriceBasis
    history_range: DateRange | Literal["auto"]
    date_axis: Literal["authority", "observed_union"] = "authority"
    allow_subset: bool = False

    def __post_init__(self) -> None:
        if type(self.allow_subset) is not bool:
            raise ValueError("allow_subset must be boolean")
        validate_market(self.market)
        text(self.frequency, "frequency")
        object.__setattr__(self, "universe", _strings(self.universe, "universe"))
        kinds = _strings(self.data_kinds, "data_kinds")
        if set(kinds) - {"bars", "status", "corporate_actions", "dividends", "fundamentals"}:
            raise ValueError("Unsupported data_kinds")
        object.__setattr__(self, "data_kinds", kinds)
        if self.price_basis not in ("unadjusted", "forward_adjusted", "backward_adjusted"):
            raise ValueError("Unsupported price_basis")
        if not isinstance(self.history_range, DateRange) and self.history_range != "auto":
            raise ValueError("history_range must be a DateRange or 'auto'")
        if self.date_axis not in ("authority", "observed_union"):
            raise ValueError("Unsupported date_axis")

    def to_json(self) -> dict[str, JsonValue]:
        # The absence of the selector is the historical authority wire form.
        result = JsonContract.to_json(self)
        if self.date_axis == "authority":
            del result["date_axis"]
        if not self.allow_subset:
            del result["allow_subset"]
        return result
