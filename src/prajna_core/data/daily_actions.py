"""Read-only action audit for one raw close-to-close interval. No account entries."""

import json
from decimal import ROUND_HALF_UP, Decimal, localcontext
from hashlib import sha256

from prajna_core.contracts.schema import session, sha256_text, text
from prajna_core.data.calendar_preview import settlement_bound, unique_sample_keys
from prajna_core.data.daily_builds import daily_selection, read_build_manifest, read_daily_build
from prajna_core.data.daily_package import (
    check_source_license,
    daily_decimal,
    package_instant,
    require_columns,
)
from prajna_core.data.field_catalog import ACTION_BASES, PURPOSES
from prajna_core.data.market_versions import read_field_version, read_market_version
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff


def _notices(packet, available):
    notices = packet["notices"]
    response = packet["response"]
    if (response not in ("records", "empty", "failed") or not isinstance(notices, list)
            or bool(notices) != (response == "records")):
        raise ValueError("Inconsistent action response")
    seen = set()
    statuses = []
    for notice in notices:
        require_columns(notice, {"id", "status", "published", "cash", "reference_cash", "bonus",
                                 "transfer", "conversion"}, "action notice")
        identifier = text(notice["id"], "notice ID")
        status = notice["status"]
        if identifier in seen or status not in ("proposal", "approved", "implemented", "cancelled"):
            raise ValueError("Ambiguous action notice")
        seen.add(identifier)
        statuses.append(status)
        stamp = text(notice["published"], "publication")
        if len(stamp) == 10:
            if session(stamp, "publication date") > available.date().isoformat():
                raise ValueError("Early action availability")
        elif package_instant(stamp, "publication") > available:
            raise ValueError("Early action availability")
        ratios = {k: daily_decimal(notice[k], k) for k in ("cash", "reference_cash", "bonus", "transfer", "conversion")}
        if packet["unit"] == "CNY/unit":
            if ratios["conversion"] <= 0 or ratios["bonus"] or ratios["transfer"]:
                raise ValueError("Expected a positive ETF conversion, not stock terms")
        elif ratios["conversion"] != 1:
            raise ValueError("Unexpected stock conversion")
    if statuses.count("implemented") > 1 or ("implemented" in statuses and "cancelled" in statuses):
        raise ValueError("Conflicting implementation evidence")


def _evidence(path, expected):
    if path.is_symlink() or not path.is_file():
        raise ValueError("Expected a local action evidence file")
    with path.open("rb") as stream:
        raw = stream.read(1024 * 1024 + 1)
    if len(raw) > 1024 * 1024 or sha256(raw).hexdigest() != sha256_text(expected, "action digest"):
        raise ValueError("Invalid action size or digest")
    try:
        packet = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_sample_keys)
    except RecursionError:
        raise ValueError("Invalid action evidence nesting") from None
    if not isinstance(packet, dict) or packet.get("schema") != "cn-action-day-v1":
        raise ValueError("Expected cn-action-day-v1")
    require_columns(packet, {"schema", "data_kind", "date", "symbol", "unit", "source", "license",
                             "collected_at", "available_at", "response", "notices"}, "action evidence")
    check_source_license(packet)
    if packet["unit"] not in ("CNY/share", "CNY/unit"):
        raise ValueError("Invalid action units")
    available = package_instant(packet["available_at"], "action availability")
    received = package_instant(packet["collected_at"], "action receipt")
    if available > received:
        raise ValueError("Terms available after collection")
    _notices(packet, available)
    return packet, received


def _known(packet, received, cutoff):
    # Date-only publication: a decision must be on a strictly later open session.
    return received <= cutoff and all(
        len(n["published"]) != 10 or n["published"] < cutoff.date().isoformat() for n in packet["notices"]
    )


def _ratio(value, base):
    with localcontext() as context:
        context.prec = 48
        change = value / base - 1
        return str(change) if change else "0"


def _corroborate(root, version, report, cutoff, security):
    # A reported observation has no implementation status. Never promote it,
    # use it to bridge missing terms, or rely on it for a historical signal.
    meta, fields = read_field_version(root, version, day=report["date"])
    if (meta["pack"] != "actions" or meta["data_kind"] != report["data_kind"]
            or meta["source"] == report["source"]):
        raise ValueError("Expected an independent reported stock actions version of the same kind")
    report.update(reported_version=version, reported_source=meta["source"], reported_cash_check="BLOCKED")
    if package_instant(meta["collected_at"], "reported collection") > cutoff:
        return "reported_version_not_available"
    issuer = next((r for r in fields["securities"] if r["symbol"] == report["symbol"]), None)
    if issuer is None:
        return "missing_reported_identity"
    if (any(issuer[key] != security[key] for key in ("listing", "exchange", "security_type", "board"))
            or (issuer["delisting"] and issuer["delisting"] <= report["date"])):
        return "reported_identity_conflict"
    for row in fields["observations"]:
        if (row["symbol"], row["date"], row["field"]) == (report["symbol"], report["date"], "dividend"):
            if package_instant(row["available_at"], "reported available") > cutoff:
                return "reported_cash_not_available"
            if Decimal(row["value"]) != Decimal(report["terms"]["cash"]):
                return "reported_cash_conflict"
            report["reported_cash_check"] = "PASS"
            return None
    return "missing_reported_cash"


def _calculate(report, basis, purpose, *, etf, separate_cash):
    terms = report["terms"]
    price, close = Decimal(report["prior_raw_close"]), Decimal(report["raw_close"])
    with localcontext() as context:
        context.prec = 72  # two exact 30-digit inputs, including a potentially fractional conversion
        cash = Decimal(terms["cash"])
        multiplier = (Decimal(terms["conversion"]) if etf
                      else 1 + Decimal(terms["bonus"]) + Decimal(terms["transfer"]))
        tick = Decimal(".001" if etf else ".01")
        reference = ((price - Decimal(terms["reference_cash"])) / multiplier).quantize(tick, rounding=ROUND_HALF_UP)
        actual = report["reported_reference"]
        report["expected_reference"] = str(reference)
        if reference <= 0 or actual is None or Decimal(actual) != reference:
            return {**report, "status": "partial", "reason": "unverified_reference", "reference_check": "BLOCKED"}
        comparable = reference if basis in ("pit_adjusted", "retrospective") else price
        value = close * multiplier + cash if basis == "total_return" else close
        return {
            **report, "decision_input": purpose == "decision",
            "applied": terms["id"], "separate_cash": str(cash) if separate_cash else None,
            "unit_multiplier": str(multiplier), "cash": str(cash),
            "reference_check": "PASS",
            "comparable_prior_close": str(comparable), "return": _ratio(value, comparable),
        }


def explain_actions(root, build, path, expected, basis, purpose, *, separate_cash=False, reported_version=None):
    """Audit a single symbol and transition, not a dataset-wide eligibility grant."""
    if basis not in ACTION_BASES or purpose not in PURPOSES:
        raise ValueError("Unsupported action basis or purpose")
    if separate_cash and basis != "raw":
        raise ValueError("A separate cash leg would double count adjusted income")
    if purpose == "decision" and basis == "retrospective":
        raise ValueError("Retrospective decision input")
    packet, received = _evidence(path, expected)
    day = session(packet.get("date"), "ex date")
    symbol = text(packet.get("symbol"), "symbol")
    manifest = read_build_manifest(root, build)
    if packet.get("data_kind") != manifest["data_kind"]:
        raise ValueError("Different daily and action data kinds")
    clock = observed_signal_clock() if purpose == "decision" or basis == "pit_adjusted" else None
    cutoff = package_instant(manifest["as_of"], "Build cutoff")
    if clock:
        cutoff = min(cutoff, observed_signal_cutoff(day, clock))
    report = {
        "scope": "daily_action_audit", "data_kind": manifest["data_kind"], "status": "completed",
        "build_id": build, "action_sha256": expected, "symbol": symbol, "date": day,
        "basis": basis, "purpose": purpose, "formal_validation_eligible": False,
        "cutoff": cutoff.isoformat(), "decision_input": False, "return": None,
    }
    etf = packet["unit"] == "CNY/unit"
    if reported_version is not None and (purpose != "review" or etf or (basis == "raw" and not separate_cash)):
        raise ValueError("Reported stock dividend comparison requires review of action terms")
    close_key, ref_key = ("etf_close", "etf_previous_close") if etf else ("close", "previous_close")
    fields = [close_key, ref_key] if basis != "raw" or separate_cash else [close_key]
    selection = daily_selection(manifest, symbols=[symbol], fields=fields, end=day)
    # Find the previous session on the instrument's calendar, never the
    # previous *reported* row. Only open the two requested price partitions.
    _, dims = read_market_version(
        root, manifest["version_id"], symbols=[symbol], columns={"calendar": None, "securities": None},
    )
    security, = dims["securities"]
    if (security["security_type"] == "etf") != etf:
        raise ValueError("Action unit does not match the instrument")
    dates = [r["date"] for r in dims["calendar"]
             if selection["start"] <= r["date"] <= day and security["exchange"] in r["open_exchanges"]]
    if not dates or dates[-1] != day:
        raise ValueError("Expected an open ex date")
    if len(dates) < 2 or day > settlement_bound(cutoff.isoformat())[1]:
        return {**report, "status": "partial", "reason": "missing_settled_interval"}
    selection["start"] = dates[-2]
    daily = read_daily_build(root, build, **selection, signal_clock=clock)["rows"]
    bars = {row["date"]: row for row in daily["daily"] if close_key in row}
    if not set(dates[-2:]) <= bars.keys():
        return {**report, "status": "partial", "reason": "missing_timely_close"}
    prior, current = bars[dates[-2]], bars[day]
    report.update(prior_date=dates[-2], unit=packet["unit"], source_daily_version=manifest["version_id"])
    report.update(raw_close=current[close_key], prior_raw_close=prior[close_key])
    if basis == "raw" and not separate_cash:
        return {**report, "decision_input": purpose == "decision", "return": _ratio(Decimal(current[close_key]), Decimal(prior[close_key])),
                "comparable_prior_close": prior[close_key]}
    if not _known(packet, received, cutoff):
        return {**report, "status": "partial", "reason": "action_not_available"}
    report.update({k: packet[k] for k in ("source", "collected_at", "available_at", "unit", "response")})
    if packet["response"] in ("empty", "failed"):
        return {**report, "status": "partial", "reason": "source_" + packet["response"]}
    notices = packet["notices"]
    implemented = [row for row in notices if row["status"] == "implemented"]
    report["excluded"] = {r["id"]: r["status"] for r in notices if r["status"] != "implemented"}
    if not implemented:
        return {**report, "status": "partial", "reason": "no_implemented_terms"}
    terms, = implemented
    report["terms"] = terms
    if reported_version is not None:
        reason = _corroborate(root, reported_version, report, cutoff, security)
        if reason:
            return {**report, "status": "partial", "reason": reason}
    report["reported_reference"] = current.get(ref_key)
    return _calculate(report, basis, purpose, etf=etf, separate_cash=separate_cash)
