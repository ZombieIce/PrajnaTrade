"""Offline synthetic calendar preview. No acquisition, Build or strategy access."""

import json
from datetime import date, datetime
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import session

_EXCHANGES = ("SSE", "SZSE")


def unique_sample_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate key in local sample")
    return result


def check_calendar(calendar: dict) -> DateRange:
    if not isinstance(calendar, dict) or not calendar:
        raise ValueError("Expected a nonempty calendar")
    interval = DateRange(min(calendar), max(calendar))
    for day, opened in calendar.items():
        session(day, "calendar date")
        if (not isinstance(opened, list) or any(e not in _EXCHANGES for e in opened)
                or len(opened) != len(set(opened))):
            raise ValueError(f"Expected distinct SSE/SZSE exchanges on {day}")
        if opened and date.fromisoformat(day).weekday() >= 5:
            raise ValueError(f"Unexpected weekend session: {day}")
    if (date.fromisoformat(interval.end) - date.fromisoformat(interval.start)).days + 1 != len(calendar):
        raise ValueError("Expected contiguous calendar dates; include closed dates explicitly")
    return interval


def check_listing(symbol: str, item: dict, calendar: dict) -> tuple[str, str]:
    exchange, kind = item.get("exchange"), item.get("security_type")
    if exchange not in _EXCHANGES or kind not in ("stock", "etf") or not symbol.isascii():
        raise ValueError(f"Expected Shanghai/Shenzhen stock or ETF: {symbol}")
    legacy_v1.stock_code(exchange, symbol, etf=kind == "etf")
    listing = session(item.get("listing"), "listing")
    if listing in calendar and exchange not in calendar[listing]:
        raise ValueError(f"{symbol} listing on a closed date")
    return exchange, listing


def _check_security(symbol: str, item: dict, calendar: dict) -> None:
    if not isinstance(item, dict) or item.keys() != {"exchange", "security_type", "listing", "halts", "volume"}:
        raise ValueError(f"Invalid security fields for {symbol}")
    exchange, listing = check_listing(symbol, item, calendar)
    halts, volume = item["halts"], item["volume"]
    if (not isinstance(halts, list) or not all(isinstance(day, str) for day in halts)
            or len(halts) != len(set(halts))):
        raise ValueError(f"Expected distinct halt dates for {symbol}")
    if not isinstance(volume, dict) or any(type(v) is not int or v < 0 for v in volume.values()):
        raise ValueError(f"Expected nonnegative daily volume for {symbol}")
    for day in sorted(volume.keys() | set(halts)):
        if exchange not in calendar.get(day, ()):
            raise ValueError(f"{symbol} evidence on closed or unknown date {day}")
        if day < listing:
            raise ValueError(f"{symbol} evidence before listing on {day}")
        if day in halts and volume.get(day):
            raise ValueError(f"{symbol} positive volume during whole-session halt on {day}")


def _state(day: str, opened: list[str], bound: str, security: dict) -> str:
    if security["exchange"] not in opened:
        return "closed"
    if day > bound:
        return "unsettled"
    if day < security["listing"]:
        return "not_listed"
    if day in security["halts"]:
        return "suspended"
    if day not in security["volume"]:
        return "missing"
    return "reported" if security["volume"][day] else "zero_volume"


def settlement_bound(as_of: object) -> tuple[datetime, str]:
    try:
        instant = legacy_v1.evidence_instant(as_of, "as_of").astimezone(legacy_v1.CN_TZ)
        bound = legacy_v1.latest_settled_day(instant)
    except OverflowError as error:
        raise ValueError("as_of is outside the supported settlement range") from error
    return instant, bound


def preview_calendar(sample: Path, as_of: str) -> dict:
    """Apply the platform daily settlement cutoff to explicit market sessions, not quotes."""
    instant, bound = settlement_bound(as_of)
    data = json.loads(sample.read_text(encoding="utf-8"), object_pairs_hook=unique_sample_keys)
    if (not isinstance(data, dict) or data.keys() != {"calendar", "securities", "data_kind"}
            or data["data_kind"] != "synthetic"):
        raise ValueError("Expected a synthetic sample with calendar and securities")
    calendar, securities = data["calendar"], data["securities"]
    interval = check_calendar(calendar)
    if not isinstance(securities, dict) or not securities:
        raise ValueError("Expected a nonempty securities map")
    for symbol, item in securities.items():
        _check_security(symbol, item, calendar)
    days = []
    latest = None
    by_exchange = dict.fromkeys(_EXCHANGES)
    for day, opened in sorted(calendar.items()):
        if opened and day <= bound:
            latest = day
            for exchange in opened:
                by_exchange[exchange] = day
        days.append({
            "date": day, "open_exchanges": sorted(opened),
            "symbols": {symbol: _state(day, opened, bound, item) for symbol, item in securities.items()},
        })
    return {
        "status": "planned", "scope": "calendar_preview", "data_kind": "synthetic",
        "query_interval": interval.to_json(), "as_of": instant.isoformat(),
        "latest_settled_session": latest, "latest_settled_by_exchange": by_exchange, "days": days,
    }
