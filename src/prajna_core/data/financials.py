"""Operator filing history, separate from retrospective consolidated-ytd-v1 snapshots."""

import re
from bisect import bisect_right
from hashlib import sha256

from prajna_core.contracts.schema import session, text
from prajna_core.data.daily_package import package_instant, snapshot_header
from prajna_core.data.field_catalog import FIELDS
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.market.pit import available_by, session_cutoff

_STATEMENTS = {
    "total_assets": "balance_sheet",
    "attributable_equity": "balance_sheet",
    "revenue": "income_statement",
    "net_profit": "income_statement",
    "attributable_net_profit": "income_statement",
    "operating_cash_flow": "cash_flow",
}


def _report_type(period):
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
            if (basis == "instant") != (_STATEMENTS[key] == "balance_sheet"):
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


def _validate_sample(meta, collected):
    if meta["pack"] != "financial" or meta["convention"] != "ordinary-filings-v1":
        raise ValueError("Expected ordinary company filing history")
    units = meta["units"]
    if (
        not isinstance(units, dict)
        or not units
        or not units.keys() <= _STATEMENTS.keys()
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
        _report_type(row["period"])
        key = text(row["symbol"], "symbol"), row["period"], text(row["company"], "company")
        if (
            key in seen
            or key[0] not in meta["securities"]
            or key[2] not in ("consolidated", "parent")
        ):
            raise ValueError("Invalid or ambiguous report identity")
        seen.add(key)
        _validate_versions(row, meta, collected)


def _fields(version, args):
    result = {}
    for name in args.fields or _STATEMENTS:
        statement = _STATEMENTS[name]
        basis = "instant" if statement == "balance_sheet" else args.flow
        if name in version[basis]:
            result[name] = {
                "value": version[basis][name],
                "unit": FIELDS[name].unit,
                "statement": statement,
                "basis": basis,
            }
    return result


def _availability(stamp, sessions, delay):
    if len(stamp) == 10:
        day = session(stamp, "announcement date")
        delay += 1
    else:
        instant = package_instant(stamp, "publication")
        if not delay:
            return instant
        day = instant.date().isoformat()
    index = bisect_right(sessions, day) + delay - 1
    return session_cutoff(sessions[index], opening=True) if index < len(sessions) else None


def _blocked(reason):
    return {"fields": {}, "reason": reason, "tier": None, "decision_input": False}


def _current(row, cutoff, args):
    snapshot = row["versions"][0]
    if args.purpose != "review":
        return {**_blocked("unknown_original"), "tier": "retrospective"}
    if not available_by(snapshot["received_at"], cutoff):
        return _blocked("not_received")
    event = {
        k: snapshot[k] for k in ("document", "version", "revision", "received_at", "updated_on")
    }
    return {
        "tier": "retrospective",
        "reason": "unknown_original",
        "decision_input": False,
        "announcement": row["announcement"],
        "available_at": None,
        "version": None,
        "history": [event],
        "fields": _fields(snapshot, args),
    }


def _query(row, sessions, cutoff, args):
    if row["versions"][0]["version"] is None:
        return _current(row, cutoff, args)
    history = []
    for version in row["versions"]:
        published = version["revision"] or row["announcement"]
        available = _availability(published, sessions, args.delay_sessions)
        if available is None or cutoff < available:
            break
        event = {k: version[k] for k in ("document", "version", "revision", "received_at")}
        history.append({**event, "available_at": available.isoformat()})
    if not history:
        return _blocked("no_public_version")
    latest = history[-1]
    if args.purpose in ("review", "forward") and not available_by(latest["received_at"], cutoff):
        return _blocked("not_received")
    audit = row["audit"]
    verified = audit is not None and package_instant(audit["through"], "audit") >= cutoff
    return {
        "tier": "verified_pit" if verified else "reconstructed_pit",
        "reason": "complete_history" if verified else "revision_coverage_unverified",
        "announcement": row["announcement"],
        "available_at": latest["available_at"],
        "decision_input": args.purpose != "review",
        "version": latest["version"],
        "history": history,
        "audit": audit,
        "fields": _fields(row["versions"][len(history) - 1], args),
    }


def query_financials(args):
    report, _ = select_filings(read_local_packet(args.sample, "filing"), args)
    return report


def select_filings(raw: bytes, args, *, report_calendar_gap=False) -> tuple[dict, dict]:
    """Select from one packet; operators can report uncovered dates without using any fields."""
    sample_id = sha256(raw).hexdigest()
    if args.sha256 is not None and sample_id != args.sha256:
        raise ValueError("Financial evidence digest mismatch")
    meta, collected, _ = snapshot_header(raw, fields=True)
    if meta["data_kind"] != "synthetic" and not args.sha256:
        raise ValueError("Independent digest required for non-synthetic filings")
    _validate_sample(meta, collected)
    cutoff = package_instant(args.as_of, "as_of")
    covered = cutoff.date().isoformat() in meta["calendar"]
    if args.delay_sessions < 0 or (not covered and not report_calendar_gap):
        raise ValueError("Expected nonnegative delay and calendar coverage of as-of")
    report_type = _report_type(args.period)
    fields = args.fields or list(_STATEMENTS)
    if len(set(fields)) != len(fields) or not set(fields) <= _STATEMENTS.keys():
        raise ValueError("Expected distinct statement fields")
    selected = args.symbols or list(meta["securities"])
    if len(set(selected)) != len(selected) or not set(selected) <= meta["securities"].keys():
        raise ValueError("Expected distinct symbols in sample")
    sessions = {
        exchange: sorted(day for day, opened in meta["calendar"].items() if exchange in opened)
        for exchange in ("SSE", "SZSE")
    }
    missing = "no_matching_report" if covered else "filing_calendar_not_covered"
    symbols = {symbol: _blocked(missing) for symbol in selected}
    for row in meta["observations"]:
        symbol = row["symbol"]
        if covered and row["period"] == args.period and row["company"] == args.company and symbol in symbols:
            exchange = meta["securities"][symbol]["exchange"]
            symbols[symbol] = _query(row, sessions[exchange], cutoff, args)
    for report in symbols.values():
        report["missing_fields"] = sorted(set(fields) - report["fields"].keys())
        if not report["fields"] and "history" in report:
            report.update(_blocked("no_matching_fields"))
    report = {
        "sample_sha256": sample_id,
        "source": meta["source"],
        "license": meta["license"],
        "collected_at": collected.isoformat(),
        "qualification_basis": "declared_evidence_only",
        "f9_assessed": False,
        "period": args.period,
        "report_type": report_type,
        "company": args.company,
        "flow": args.flow,
        "status": "planned",
        "scope": "financial_history",
        "data_kind": meta["data_kind"],
        "formal_validation_eligible": False,
        "symbols": symbols,
        "purpose": args.purpose,
        "as_of": cutoff.isoformat(),
        "delay_sessions": args.delay_sessions,
    }
    return report, meta
