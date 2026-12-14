"""Shared ordinary-filing structure and clocks. No PIT selection or coverage inference."""

import re

from prajna_core.contracts.schema import session, text
from prajna_core.data.daily_package import package_instant
from prajna_core.data.field_catalog import FIELDS

STATEMENTS = {
    "total_assets": "balance_sheet",
    "attributable_equity": "balance_sheet",
    "revenue": "income_statement",
    "net_profit": "income_statement",
    "attributable_net_profit": "income_statement",
    "operating_cash_flow": "cash_flow",
}


def filing_type(period):
    name = {"03-31": "q1", "06-30": "half_year", "09-30": "q3", "12-31": "annual"}
    kind = name.get(session(period, "period")[5:])
    if not kind:
        raise ValueError("Expected quarter end")
    return kind


def _require_shape(item, keys):
    if not isinstance(item, dict) or item.keys() != keys:
        raise ValueError("Missing or unexpected filing fields")


def _reference(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", text(value, "reference")):
        raise ValueError("Expected non-secret filing reference")
    return value


def _validate_items(version, company, units):
    seen = False
    for basis in ("instant", "ytd", "quarter"):
        items = version[basis]
        if not isinstance(items, dict) or not items.keys() <= units.keys():
            raise ValueError("Expected declared items")
        for key, value in items.items():
            if (basis == "instant") != (STATEMENTS[key] == "balance_sheet"):
                raise ValueError("Balance and flow items cannot be mixed")
            if company == "parent" and key in ("attributable_net_profit", "attributable_equity"):
                raise ValueError("Items attributable to parent shareholders are consolidated only")
            if not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,17})(?:\.[0-9]{1,2})?", text(value, "CNY")):
                raise ValueError("Expected exact CNY amount, not more than two decimal places")
            seen = True
    if not seen:
        raise ValueError("Empty filing version")


def _release_clock(stamp, period, collected):
    if len(text(stamp, "publication")) == 10:
        day = session(stamp, "publication")
        clock = None
    else:
        clock = package_instant(stamp, "publication")
        day = clock.date().isoformat()
    if day <= period or day > collected.date().isoformat() or (clock and clock > collected):
        raise ValueError("Publication must follow period end and precede or equal collection")
    return day, clock


def _validate_versions(row, meta, collected):
    versions = row["versions"]
    if not isinstance(versions, list) or not versions:
        raise ValueError("Expected ordered filing versions")
    documents = set()
    previous_day = previous_clock = None
    for index, version in enumerate(versions, 1):
        current = isinstance(version, dict) and version.get("version") is None
        columns = {"version", "document", "revision", "received_at", "instant", "ytd", "quarter"}
        _require_shape(version, columns | {"updated_on"} if current else columns)
        doc = _reference(version["document"])
        if doc in documents:
            raise ValueError("Duplicate document")
        documents.add(doc)
        _validate_items(version, row["company"], meta["units"])
        receipt = version["received_at"]
        received = package_instant(receipt, "receipt") if receipt is not None else collected
        if received > collected or received.date().isoformat() <= row["period"]:
            raise ValueError("Receipt must follow period end and precede or equal collection")
        if current:
            if len(versions) != 1 or row["audit"] is not None:
                raise ValueError("Current snapshot cannot certify filing history")
            updated = version["updated_on"]
            if updated is not None:
                if not row["period"] < session(updated, "update") <= received.date().isoformat():
                    raise ValueError("Invalid snapshot update date")
        elif type(version["version"]) is not int or version["version"] != index:
            raise ValueError("Require original and contiguous corrections")
        if index == 1 and version["revision"] is not None:
            raise ValueError("Original notice is not a revision")
        stamp = row["announcement"] if index == 1 else version["revision"]
        if current and stamp is None:
            continue
        day, clock = _release_clock(stamp, row["period"], received)
        if current and updated is not None and updated < day:
            raise ValueError("Snapshot update before first publication")
        if not current and day not in meta["calendar"]:
            raise ValueError("Calendar must cover publication dates")
        if previous_day and (
            day < previous_day
            or (day == previous_day and not (previous_clock and clock and previous_clock < clock))
        ):
            raise ValueError("Ambiguous or reversed revisions")
        previous_day, previous_clock = day, clock
    audit = row["audit"]
    if audit is not None:
        _require_shape(audit, {"through", "reference"})
        if (
            _reference(audit["reference"]) in documents
            or package_instant(audit["through"], "audit") > collected
        ):
            raise ValueError("Expected independent revision coverage through a known cutoff")


def validate_filings(meta, collected):
    if meta["pack"] != "financial" or meta["convention"] != "ordinary-filings-v1":
        raise ValueError("Expected ordinary company filing history")
    units = meta["units"]
    if (
        not isinstance(units, dict)
        or not units
        or not units.keys() <= STATEMENTS.keys()
        or any(units[key] != FIELDS[key].unit for key in units)
    ):
        raise ValueError("Expected statement fields in exact CNY")
    if (
        not isinstance(meta["observations"], list)
        or not meta["observations"]
        or any(item["security_type"] != "stock" for item in meta["securities"].values())
    ):
        raise ValueError("Expected ordinary stock reports")
    seen = set()
    for row in meta["observations"]:
        _require_shape(row, {"symbol", "period", "company", "announcement", "versions", "audit"})
        filing_type(row["period"])
        key = text(row["symbol"], "symbol"), row["period"], text(row["company"], "company")
        if (
            key in seen
            or key[0] not in meta["securities"]
            or key[2] not in ("consolidated", "parent")
        ):
            raise ValueError("Invalid or ambiguous report identity")
        seen.add(key)
        _validate_versions(row, meta, collected)
