"""Point-in-time projections of dividend disclosures for Discovery strategies."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from prajnatrade.trading_status import CN_TZ

_REQUIRED_DISCLOSURE_FIELDS = (
    "source",
    "security_class",
    "currency",
    "amount",
    "amount_unit",
    "record_date",
    "ex_date",
    "pay_date",
)
_CONFLICT_FIELDS = (
    "security_class",
    "currency",
    "amount_per_share",
    "cash_per_share_cny",
    "record_date",
    "ex_date",
    "pay_date",
)
_AMOUNT_UNITS = {"per_share": Decimal(1), "per_10_shares": Decimal(10)}


def _instant(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    elif isinstance(value, datetime):
        parsed = value
    else:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def normalized_amount(fact: dict[str, Any]) -> float | None:
    """Return the per-share amount in the source currency."""
    amount = fact.get("amount")
    unit = fact.get("amount_unit")
    if isinstance(amount, bool) or unit not in _AMOUNT_UNITS:
        return None
    try:
        value = Decimal(str(amount))
        if not value.is_finite() or value <= 0:
            return None
        return float(value / _AMOUNT_UNITS[unit])
    except (InvalidOperation, TypeError, ValueError):
        return None


def _observation(fact: dict[str, Any]) -> dict[str, Any]:
    result = dict(fact)
    amount_per_share = normalized_amount(fact)
    result["amount_per_share"] = amount_per_share
    result["missing_fields"] = [
        name for name in _REQUIRED_DISCLOSURE_FIELDS if fact.get(name) is None
    ]
    return result


def _conflicts(observations: list[dict[str, Any]]) -> list[str]:
    amounts_by_currency: dict[str, set[float]] = {}
    for row in observations:
        currency, amount = row.get("currency"), row["amount_per_share"]
        if currency is not None and amount is not None:
            amounts_by_currency.setdefault(currency, set()).add(amount)

    conflicts = []
    for field in _CONFLICT_FIELDS:
        if field == "amount_per_share":
            conflicting = any(len(amounts) > 1 for amounts in amounts_by_currency.values())
        else:
            conflicting = len({row[field] for row in observations if row.get(field) is not None}) > 1
        if conflicting:
            conflicts.append(field)
    return conflicts


def available_facts(
    facts: list[dict[str, Any]], cutoff: str | datetime
) -> list[dict[str, Any]]:
    """Keep the original rows for evidenced disclosures available by the cutoff."""
    cutoff_at = _instant(cutoff)
    if cutoff_at is None:
        raise ValueError("The dividend-fact cutoff must be a timezone-aware instant.")
    if not isinstance(facts, list):
        raise ValueError("Dividend facts must be an array.")

    local_day = cutoff_at.astimezone(CN_TZ).date()
    available = []
    for fact in facts:
        if not isinstance(fact, dict):
            continue
        try:
            publication_day = date.fromisoformat(fact.get("date"))
        except (TypeError, ValueError):
            continue
        available_at = _instant(fact.get("available_at"))
        evidence = fact.get("availability_evidence")
        if (
            publication_day > local_day
            or available_at is None
            or available_at > cutoff_at
            or not isinstance(evidence, str)
            or not evidence.strip()
        ):
            continue
        available.append(fact)
    return available


def for_decision(
    facts: list[dict[str, Any]], cutoff: str | datetime
) -> list[dict[str, Any]]:
    """Group available disclosures and normalize amounts to one share."""
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for fact in available_facts(facts, cutoff):
        event_id, stage = fact.get("event_id"), fact.get("stage")
        if not isinstance(event_id, str) or not event_id.strip():
            continue
        if not isinstance(stage, str) or not stage.strip():
            continue
        symbol = fact.get("symbol")
        if not isinstance(symbol, str) or not symbol.strip():
            continue
        grouped.setdefault((symbol, event_id, stage), []).append(_observation(fact))

    result = []
    for (symbol, event_id, stage), observations in sorted(grouped.items()):
        observations.sort(key=lambda row: (
            str(row.get("source") or ""),
            str(row.get("available_at") or ""),
            str(row.get("date") or ""),
        ))
        result.append({
            "symbol": symbol,
            "event_id": event_id,
            "stage": stage,
            "observations": observations,
            "conflict_fields": _conflicts(observations),
        })
    return result
