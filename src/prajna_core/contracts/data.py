"""Market data requests, trusted builds, and their Discovery-safe projection."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from .schema import FrozenJson, JsonContract, JsonValue, digest, frozen_object, session, text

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


def _calendar(values: Sequence[str], as_of: str) -> tuple[str, ...]:
    calendar = tuple(session(day, "trading session") for day in _strings(values, "calendar"))
    if calendar != tuple(sorted(calendar)) or calendar[-1] > session(as_of, "as_of"):
        raise ValueError("calendar must be ordered and end at or before as_of")
    return calendar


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

    def __post_init__(self) -> None:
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
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class SplitDescriptor(JsonContract):
    development: DateRange
    trailing: DateRange
    development_hash: str
    trailing_hash: str

    def __post_init__(self) -> None:
        if not isinstance(self.development, DateRange) or not isinstance(self.trailing, DateRange):
            raise ValueError("split_descriptor requires Development and Trailing date ranges")
        if self.development.end >= self.trailing.start:
            raise ValueError("Development must precede Trailing without overlap")
        text(self.development_hash, "development_hash")
        text(self.trailing_hash, "trailing_hash")

    @property
    def identity(self) -> str:
        return digest(self)


@dataclass(frozen=True, slots=True, kw_only=True)
class DataSnapshot(JsonContract):
    build_id: str
    snapshot_id: str
    trading_calendar: Sequence[str]
    as_of: str
    split_descriptor: SplitDescriptor
    quality_summary: Mapping[str, FrozenJson] | None = None
    split_identity: str = field(init=False)

    def __post_init__(self) -> None:
        text(self.build_id, "build_id")
        text(self.snapshot_id, "snapshot_id")
        if not isinstance(self.split_descriptor, SplitDescriptor):
            raise ValueError("split_descriptor must be a SplitDescriptor")
        calendar = _calendar(self.trading_calendar, self.as_of)
        cut = len(calendar) * 7 // 10
        if not 0 < cut < len(calendar) or (
            self.split_descriptor.development != DateRange(calendar[0], calendar[cut - 1])
            or self.split_descriptor.trailing != DateRange(calendar[cut], calendar[-1])
        ):
            raise ValueError("split_descriptor must describe one 70/30 cut across the trading calendar")
        object.__setattr__(self, "trading_calendar", calendar)
        object.__setattr__(self, "split_identity", self.split_descriptor.identity)
        if self.quality_summary is not None:
            object.__setattr__(
                self, "quality_summary", frozen_object(self.quality_summary, "quality_summary")
            )


_TRUSTED_FIELDS = frozenset({
    "build_id", "snapshot_id", "trailing_hash", "trailing", "split_identity", "split_descriptor",
    "quality_summary", "full_interval_quality", "full_interval_quality_summary",
    "full_interval_quality_summaries",
})


@dataclass(frozen=True, slots=True, kw_only=True)
class DevDataProjection(JsonContract):
    """The producer must supply values derived exclusively from Development."""

    dev_snapshot_id: str
    dev_slice_digest: str
    dev_calendar: Sequence[str]
    dev_as_of: str
    trading_status: Sequence[Mapping[str, FrozenJson]]
    corporate_actions: Sequence[Mapping[str, FrozenJson]]
    quality_metadata: Mapping[str, FrozenJson]

    def __post_init__(self) -> None:
        text(self.dev_snapshot_id, "dev_snapshot_id")
        text(self.dev_slice_digest, "dev_slice_digest")
        calendar = _calendar(self.dev_calendar, self.dev_as_of)
        if self.dev_as_of != calendar[-1]:
            raise ValueError("dev_as_of must be the final Development session")
        object.__setattr__(self, "dev_calendar", calendar)
        for name in ("trading_status", "corporate_actions"):
            rows = getattr(self, name)
            if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
                raise ValueError(f"{name} must be a sequence of objects")
            object.__setattr__(
                self, name, tuple(frozen_object(row, name, forbidden=_TRUSTED_FIELDS) for row in rows),
            )
        object.__setattr__(self, "quality_metadata", frozen_object(
            self.quality_metadata, "quality_metadata", forbidden=_TRUSTED_FIELDS,
        ))

# #327 isolated contract fallback; do not merge.
