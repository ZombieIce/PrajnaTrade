"""Immutable, read-only ETF day input projection; not economic authority."""

import re
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from prajna_core.contracts.schema import JsonContract, digest, sha256_text
from prajna_core.data.etf_events import validated_events
from prajna_core.market.pit import observed_signal_cutoff, session_cutoff

_OPEN = frozenset({"etf_open", "opening_suspended"})
_PRICE = frozenset({"etf_open", "etf_close", "previous_close"})
_STATUS = frozenset({"opening_suspended", "closing_suspended"})
_EVENT = "share_event_coverage"


def phase_fields(phase):
    """The phase, not a caller list, determines the only readable fields."""
    if phase == "opening":
        return ("etf_open", "opening_suspended", _EVENT)
    if phase == "closing":
        return ("etf_close", "previous_close", "closing_suspended", _EVENT)
    raise ValueError("Expected opening or closing observation phase")


@dataclass(frozen=True)
class ShareEvent(JsonContract):
    symbol: str
    record_date: str
    effective_date: str
    known_on: str
    ratio: str
    rounding: str
    full_day_halt: bool
    source: str


@dataclass(frozen=True)
class ForwardObservedFact(JsonContract):
    session: str
    symbol: str
    field: str
    value: str | bool | None | tuple[ShareEvent, ...]
    unit: str
    source_version: str
    packet_digest: str
    fact_digest: str
    receipt_digest: str
    query_digest: str
    effective_at: str
    received_at: str
    queryable_observed_by: str


@dataclass(frozen=True)
class ForwardDayAvailability(JsonContract):
    day: str
    status: str
    reason: str
    reason_zh: str
    scope_digest: str | None = None
    calendar_digest: str | None = None
    calendar: tuple[str, ...] = ()
    missing_fields: tuple[str, ...] = ()
    late_fields: tuple[str, ...] = ()
    opening: tuple[ForwardObservedFact, ...] = ()
    closing: tuple[ForwardObservedFact, ...] = ()
    warmup: tuple[ForwardObservedFact, ...] = ()
    data_authorization_id: str | None = None
    historical_authorization_id: str | None = None
    source_version: str | None = None
    historical_source_version: str | None = None
    opening_ready: bool = False
    decision_ready: bool = False
    actual_forward: bool = False


@dataclass(frozen=True)
class ForwardPhaseAvailability(JsonContract):
    day: str
    phase: str
    status: str
    reason: str
    reason_zh: str
    scope_digest: str | None = None
    calendar_digest: str | None = None
    calendar: tuple[str, ...] = ()
    missing_fields: tuple[str, ...] = ()
    late_fields: tuple[str, ...] = ()
    facts: tuple[ForwardObservedFact, ...] = ()
    warmup: tuple[ForwardObservedFact, ...] = ()
    data_authorization_id: str | None = None
    historical_authorization_id: str | None = None
    source_version: str | None = None
    historical_source_version: str | None = None
    activation_digest: str | None = None
    last_complete_digest: str | None = None
    opening_digest: str | None = None
    ready: bool = False
    actual_forward: bool = False


@dataclass(frozen=True)
class SyntheticOpeningEvidence(JsonContract):
    day: str
    account_identity_digest: str
    account_approval_digest: str
    activation_digest: str
    prior_head: str
    calendar_digest: str
    source_digest: str
    source_metadata_digest: str
    source_reference_digest: str
    grant_digest: str
    facts: tuple[ForwardObservedFact, ...]
    facts_digest: str
    scope: str = "named_synthetic_forward_opening_evidence_v1"
    purpose: str = "synthetic_forward_opening_only"
    data_kind: str = "synthetic"
    actual_forward: bool = False


@dataclass(frozen=True)
class SyntheticClosingEvidence(JsonContract):
    day: str
    account_identity_digest: str
    account_approval_digest: str
    activation_digest: str
    prior_head: str
    opening_record_digest: str
    opening_evidence_digest: str
    calendar_digest: str
    source_digest: str
    source_metadata_digest: str
    source_reference_digest: str
    grant_digest: str
    facts: tuple[ForwardObservedFact, ...]
    facts_digest: str
    full_day_halts: tuple[str, ...]
    scope: str = "named_synthetic_forward_closing_evidence_v1"
    purpose: str = "synthetic_forward_closing_only"
    data_kind: str = "synthetic"
    actual_forward: bool = False


@dataclass(frozen=True)
class SyntheticPhaseMissEvidence(JsonContract):
    day: str
    phase: str
    account_identity_digest: str
    account_approval_digest: str
    activation_digest: str
    prior_head: str
    opening_record_digest: str | None
    calendar_digest: str
    source_digest: str
    source_metadata_digest: str
    source_reference_digest: str
    grant_digest: str
    packet_digest: str
    cutoff: str
    missing_fields: tuple[str, ...]
    late_fields: tuple[str, ...]
    conflict_fields: tuple[str, ...]
    reason_zh: str
    purpose: str
    scope: str = "named_synthetic_forward_phase_miss_evidence_v1"
    data_kind: str = "synthetic"
    actual_forward: bool = False
    terminal: bool = True


def _stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Expected aware actual input timestamp")
    return stamp


def _value(field, value, unit, symbol, day, calendar):
    if field in _PRICE:
        if unit != "CNY/unit" or (value is None and field == "previous_close"):
            raise ValueError("Expected raw positive ETF unit price")
        if value is None:
            return value
        try:
            if (not isinstance(value, str) or len(value) > 32
                    or re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]*[1-9])?", value) is None
                    or not Decimal(value).is_finite() or Decimal(value) <= 0
                    or format(Decimal(value).normalize(), "f") != value):
                raise ValueError("Expected canonical positive raw ETF price")
        except InvalidOperation:
            raise ValueError("Expected canonical positive raw ETF price") from None
        return value
    if field in _STATUS:
        if unit != "flag" or type(value) is not bool:
            raise ValueError("Unknown or invalid ETF opening/closing status")
        return value
    if field != _EVENT or unit != "share_events" or not isinstance(value, list) or len(value) > 1:
        raise ValueError("Expected explicit, independently covered ETF share-event facts")
    if not value:
        return ()  # explicit verified no event, not an absent observation
    if any(not isinstance(row, dict) or row.get("symbol") != symbol or row.get("effective_date") != day for row in value):
        raise ValueError("Share event belongs to another security or session")
    if validated_events(value, [symbol], calendar) != value:
        raise ValueError("Unverified, conflicting or unsupported ETF split terms")
    return tuple(ShareEvent(**row) for row in value)


class ConfirmedETFPhaseFactConflict(ValueError):
    """Decoded, individually verified facts contradict each other; still a ValueError for old readers."""
    def __init__(self, reason, fields):
        super().__init__(reason)
        self.fields = tuple(sorted(fields))


def checked_facts(scope, source, days, records, *, calendar, checked_at, historical=False, use_day, phase=None):
    """Check only exact selected provider facts; detached output does not grant permission."""
    selected = tuple(scope["fields"]) if phase is None else phase_fields(phase)
    if not set(selected) <= set(scope["fields"]) or phase is not None and (historical or tuple(days) != (use_day,)):
        raise ValueError("Phase fact scope differs from exact authorized day")
    required = {f"{day}/{symbol}/{field}" for day in days for symbol in scope["symbols"] for field in selected}
    if not isinstance(records, dict) or not set(records) <= required:
        raise ValueError("Provider returned unexpected or conflicting field identities")
    missing, late, facts = required - set(records), set(), {}
    use_cutoff = observed_signal_cutoff(use_day, scope["clock"])
    for key, row in records.items():
        day, symbol, field = key.split("/", 2)
        fields = {"value", "unit", "price_basis", "source_version", "packet_digest", "fact_digest", "receipt_digest",
                  "query_digest", "effective_at", "received_at", "queryable_observed_by"}
        if not isinstance(row, dict) or set(row) != fields or row["source_version"] != source["source_version"]:
            raise ValueError("Provider fact source or exact schema differs")
        if row["price_basis"] != ("unadjusted" if field in _PRICE else None):
            raise ValueError("Adjusted or unknown ETF price basis")
        if any(row[name] is None for name in fields - {"value", "price_basis"}):
            missing.add(key)
            continue
        for name in ("packet_digest", "fact_digest", "receipt_digest", "query_digest"):
            sha256_text(row[name], name)
        identity = {"session": day, "symbol": symbol, "field": field, **{name: row[name] for name in (
            "value", "unit", "price_basis", "source_version", "effective_at")}}
        if digest(identity) != row["fact_digest"]:
            raise ValueError("Decoded ETF fact differs from its exact evidence identity")
        value = _value(field, row["value"], row["unit"], symbol, day, calendar)
        cutoff = observed_signal_cutoff(day, scope["clock"])
        opening = session_cutoff(day, opening=True)
        effective, received, queried = (_stamp(row[name]) for name in (
            "effective_at", "received_at", "queryable_observed_by"))
        if not effective <= received <= queried <= checked_at:
            raise ValueError("Actual provider receipt/readback chronology differs")
        if field in _OPEN and effective != opening:
            raise ValueError("Opening quote/status does not refer to the actual opening")
        if field in {"etf_close", "closing_suspended"} and not cutoff.replace(hour=15, minute=0) <= effective <= cutoff:
            raise ValueError("Closing quote/status is not a final same-day fact")
        if field not in _OPEN and effective > cutoff:
            raise ValueError("Provider fact is from after its decision cutoff")
        if field in {_EVENT, "previous_close"} and effective > opening:
            raise ValueError("Previous-close or share-event coverage not effective by the opening")
        if not historical and phase != "closing" and field in (_OPEN | {_EVENT}) and queried > opening:
            late.add(key)
        elif queried > (min(use_cutoff, checked_at) if historical else cutoff):
            late.add(key)
        facts[key] = ForwardObservedFact(day, symbol, field, value, row["unit"], row["source_version"],
                                          row["packet_digest"], row["fact_digest"], row["receipt_digest"],
                                          row["query_digest"], row["effective_at"], row["received_at"],
                                          row["queryable_observed_by"])
    for day in days:
        for symbol in scope["symbols"]:
            group = {f: facts[f"{day}/{symbol}/{f}"].value for f in selected if f"{day}/{symbol}/{f}" in facts}
            for price, status in (("etf_open", "opening_suspended"), ("etf_close", "closing_suspended")):
                if price in group and status in group and (group[price] is None) != group[status]:
                    raise ConfirmedETFPhaseFactConflict("ETF price and trading suspension disagree",
                                                        (f"{day}/{symbol}/{price}", f"{day}/{symbol}/{status}"))
            if _EVENT in group and group[_EVENT] and group[_EVENT][0].full_day_halt and any(
                    group.get(status) is False or group.get(price) is not None
                    for price, status in (("etf_open", "opening_suspended"), ("etf_close", "closing_suspended"))):
                conflicts = [_EVENT, *(field for field in group if (field in _STATUS and group[field] is False)
                                     or (field in _PRICE and field != "previous_close" and group[field] is not None))]
                raise ConfirmedETFPhaseFactConflict("ETF share split and market halt evidence disagree",
                                                    (f"{day}/{symbol}/{field}" for field in conflicts))
    return facts, missing, late
