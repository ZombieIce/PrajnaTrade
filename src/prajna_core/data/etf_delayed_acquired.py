"""Data-only projection of independently authorized, already acquired ETF sessions.

The provider lease must verify the complete locator, raw field contract, original
receipt/readback and purpose-specific facts. Nothing here issues that permission.
"""
from copy import deepcopy
from datetime import datetime, time
from zoneinfo import ZoneInfo

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_package import daily_decimal, package_instant
from prajna_core.data.etf_delayed_daily_custody import file_pin
from prajna_core.data.etf_handoff import read_acquired_etf_day
from prajna_core.data.market_objects import market_key, market_lake, market_object

ACQUIRED = "real_delayed_acquired_day_v1"
_SH = ZoneInfo("Asia/Shanghai")


def check_acquired_reference(ref, purpose, day, members):
    if (not isinstance(ref, dict) or set(ref) != {
            "scope", "purpose", "day", "members", "version_id", "receipt_id", "archive_reference",
            "daily", "status", "basis", "raw_read_at", "facts_digest"}
            or ref["scope"] != ACQUIRED or ref["purpose"] != purpose or ref["day"] != day
            or ref["members"] != members or ref["basis"] not in ("vendor_reference", "actual_close")
            or not isinstance(ref["archive_reference"], str) or not ref["archive_reference"]):
        raise ValueError("Missing exact independent acquired day or source scope")
    for key in ("version_id", "receipt_id", "daily", "status", "facts_digest"):
        sha256_text(ref[key], key)
    package_instant(ref["raw_read_at"], "original first raw readback")


def acquired_pin(roots, reference):
    """Metadata only. Bind publication to the same four private market objects."""
    lake = market_lake(roots.data)
    return {key: list(file_pin(market_object(lake, market_key(group, reference[key])).lstat()))
            for group, key in (("daily_versions", "version_id"), ("pack_receipts", "receipt_id"),
                               ("daily_parquet", "daily"), ("daily_parquet", "status"))}


def _at(day, hour, minute=0):
    return datetime.combine(datetime.fromisoformat(day).date(), time(hour, minute), _SH)


def _row(quote, halted, fact, previous, ref, read):
    day = ref["day"]
    if (not isinstance(fact, dict) or set(fact) != {"opening_status", "effective_at", "reference_session",
            "previous_close", "close_version", "close_receipt", "available_at", "share_events", "coverage_through"}
            or fact["opening_status"] not in ("normal", "suspended")
            or package_instant(fact["effective_at"], "opening") != _at(day, 9, 30)
            or fact["reference_session"] != previous or fact["coverage_through"] != day
            or not isinstance(fact["share_events"], list)):
        raise ValueError(f"Missing independent opening, prior close or share coverage for {day}")
    close_version = sha256_text(fact["close_version"], "prior version")
    close_receipt = sha256_text(fact["close_receipt"], "prior receipt")
    if (len({close_version, close_receipt, ref["version_id"], ref["receipt_id"]}) != 4
            or not _at(previous, 15) <= package_instant(fact["available_at"], "prior close") < _at(day, 9, 10)):
        raise ValueError("Prior close must be independent and available before lock")
    value = daily_decimal(fact["previous_close"], "previous_close")
    raw = daily_decimal(quote["previous_close"], "previous_close")
    if raw != value and ref["basis"] != "vendor_reference":
        raise ValueError("Actual prior close differs from the reviewed source basis")
    volume = quote["volume"]
    collected = package_instant(quote["available_at"], "collection")
    if (not (day < collected.date().isoformat() and collected <= read)
            or type(volume) is not int or not 0 <= volume < 2**63
            or type(halted) is not bool or (halted and volume) or (not halted and not volume)
            or (not halted and (quote["open"] is None or quote["close"] is None))):
        raise ValueError("Raw daily receipt, volume or full-day status differs")
    # A later first trade after a halt is never a 09:30 price.
    return {"symbol": quote["symbol"], "status": "suspended" if halted else "normal",
            "open": quote["open"] if fact["opening_status"] == "normal" else None,
            "opening_status": fact["opening_status"], "close": quote["close"],
            "previous_close": fact["previous_close"], "share_events": fact["share_events"]}


def project_acquired_day(roots, ref, *, purpose, day, members, calendar, checkpoint, now, pins):
    """Internal to Data. Caller holds the provider, account and H or F grant together."""
    check_acquired_reference(ref, purpose, day, members)
    if day not in calendar or day >= now.astimezone(_SH).date().isoformat():
        raise ValueError("Expected an authorized settled session")
    if not calendar.index(day):
        raise ValueError(f"Missing preceding session in independent calendar for {day}")
    if not isinstance(pins, dict) or set(pins) != {"version_id", "receipt_id", "daily", "status"}:
        raise ValueError("Missing physical evidence for acquired day")
    read_facts = checkpoint()
    facts = deepcopy(read_facts())
    checkpoint()
    if (not isinstance(facts, dict) or digest(facts) != ref["facts_digest"]
            or set(facts) != {"day", "purpose", "received_at", "read_at", "rows"}
            or facts["day"] != day or facts["purpose"] != purpose
            or not isinstance(facts["rows"], dict) or sorted(facts["rows"]) != members):
        raise ValueError("Independent daily facts differ from original proof")
    received = package_instant(facts["received_at"], "facts receipt")
    read = package_instant(facts["read_at"], "facts first readback")
    raw_read = package_instant(ref["raw_read_at"], "raw first readback")
    if not (_at(day, 15) <= received <= read <= now and raw_read <= now):
        raise ValueError("Invalid independent facts or raw readback chronology")
    daily = read_acquired_etf_day(
        roots, ref["version_id"], ref["receipt_id"], day=day, symbols=members, expected_data_kind="real",
        archive_reference=ref["archive_reference"], before_read=checkpoint,
        physical_pins=pins, expected_parts={table: ref[table] for table in ("daily", "status")})
    status = {r["symbol"]: r["suspended"] for r in daily["status"]}
    previous = calendar[calendar.index(day)-1]
    rows = {r["symbol"]: _row(r, status[r["symbol"]], facts["rows"][r["symbol"]], previous, ref, raw_read)
            for r in daily["daily"]}
    collected = package_instant(daily["daily"][0]["available_at"], "raw receipt")
    return {"session": day, "source_version": ref["version_id"], "price_basis": "unadjusted",
            "received_at": max(received, collected).isoformat(), "read_at": max(read, raw_read).isoformat(),
            "rows": rows}
