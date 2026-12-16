"""Operator filing history, separate from retrospective consolidated-ytd-v1 snapshots."""

from bisect import bisect_right
from hashlib import sha256

from prajna_core.contracts.schema import session
from prajna_core.data.daily_package import package_instant, snapshot_header
from prajna_core.data.field_catalog import FIELDS
from prajna_core.data.filing_evidence import STATEMENTS, filing_type, validate_filings
from prajna_core.data.local_evidence import read_local_packet, require_external_original
from prajna_core.market.pit import available_by, session_cutoff


def _fields(version, args):
    result = {}
    for name in args.fields or STATEMENTS:
        statement = STATEMENTS[name]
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
    require_external_original(args.sample)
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
    validate_filings(meta, collected)
    cutoff = package_instant(args.as_of, "as_of")
    covered = cutoff.date().isoformat() in meta["calendar"]
    if args.delay_sessions < 0 or (not covered and not report_calendar_gap):
        raise ValueError("Expected nonnegative delay and calendar coverage of as-of")
    report_type = filing_type(args.period)
    fields = args.fields or list(STATEMENTS)
    if len(set(fields)) != len(fields) or not set(fields) <= STATEMENTS.keys():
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
