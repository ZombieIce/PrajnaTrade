"""Read-only, use-scoped diagnostics. This is not a source or a version publisher."""

import json
from datetime import date, datetime, time
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import number
from prajna_core.data.calendar_preview import (
    check_calendar,
    check_listing,
    settlement_bound,
    unique_sample_keys,
)
from prajna_core.data.daily_package import daily_close, package_instant
from prajna_core.data.field_catalog import FIELDS, catalog
from prajna_core.market.pit import session_cutoff


def _coverage(days: list[str], present: list[str]) -> str:
    if not present:
        return "UNAVAILABLE"
    if days == present:
        return "READY"
    return "STALE" if days[:len(present)] == present else "PARTIAL"


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def plausible_field(key: str, value: object, symbol: str) -> bool:
    unit = FIELDS[key].unit
    if key == "calendar":
        return value is True
    if key == "security":
        return value == symbol
    if unit == "flag":
        return type(value) is bool
    if unit == "classification":
        return _text(value)
    if unit == "index_codes":
        return isinstance(value, list) and all(map(_text, value)) and len(set(value)) == len(value)
    if unit in {"shares", "units"}:
        return type(value) is int and (value >= 0 if key.endswith("volume") else value > 0)
    try:
        amount = number(value, key)
    except (ValueError, OverflowError):
        return False
    if key in {"revenue", "net_profit", "attributable_net_profit", "attributable_equity", "operating_cash_flow", "pe", "pb", "ps"}:
        return True
    if key in {"amount", "etf_amount", "dividend", "turnover", "bonus_ratio", "total_assets"}:
        return amount >= 0
    return amount > 0


def _row_checks(key: str, symbol: str, day: str, row: dict, cutoff: datetime, source: str) -> tuple[dict, dict]:
    if (not isinstance(row, dict) or "value" not in row
            or row.keys() - {"value", "available_at", "reference", "correction_received_at"}):
        return {"structure": False}, {}
    clocks = {}
    try:
        known = package_instant(row.get("available_at"), "available_at")
        clocks["available_at"] = known.isoformat()
        timely = known <= cutoff
        received = row.get("correction_received_at")
        if received is not None:
            receipt = package_instant(received, "correction_received_at")
            clocks["correction_received_at"] = receipt.isoformat()
            timely = timely and known <= receipt <= cutoff
        # Prior closes, identities, statuses and announcements may predate a session.
        field = key.removeprefix("etf_")
        if field == "open":
            timely = timely and known >= session_cutoff(day, opening=True)
        elif field in {"high", "low", "close", "volume", "amount", "turnover",
                       "adjusted_close", "total_market_cap", "nav"}:
            timely = timely and known >= daily_close(day)
    except (ValueError, OverflowError):
        timely = False
    checks = {
        "structure": True, "market_plausibility": plausible_field(key, row["value"], symbol),
        "time_leakage": timely,
    }
    if "reference" in row:
        ref = row["reference"]
        checks["cross_source"] = (
            isinstance(ref, dict) and ref.keys() == {"source", "value"}
            and _text(ref["source"]) and ref["source"] != source
            and plausible_field(key, ref["value"], symbol) and ref["value"] == row["value"]
        )
    return checks, clocks


def _diagnose(key: str, symbol: str, security: dict, days: list[str], purpose: str, instant: datetime,
              *, basis: str | None) -> dict:
    field = FIELDS[key]
    failure = field.reserved_reason
    if not failure and key not in ("calendar", "security", "suspended"):
        if (field.package == "etf") != (security["security_type"] == "etf"):
            failure = "incompatible_security_type"
    evidence = {} if failure else security["fields"].get(key, {})
    if not isinstance(evidence, dict):
        failure, evidence = "structure", {}
    if evidence.keys() == {"failure"} and evidence["failure"] in ("source_timeout", "rate_limit", "not_authorized"):
        failure = evidence["failure"]
    elif evidence and (evidence.keys() != {"source", "unit", "observations"}
                       or not _text(evidence.get("source")) or evidence.get("unit") != field.unit
                       or not isinstance(evidence.get("observations"), dict)):
        failure = "structure"
    observations = evidence.get("observations", {})
    if not isinstance(observations, dict):
        observations = {}
    present = [day for day in days if day in observations]
    missing = [day for day in days if day not in observations]
    availability = "RESERVED" if field.reserved_reason else _coverage(days, present)
    failure = failure or (None if days else "no_settled_sessions")
    restriction = failure
    if not restriction and basis == "reported_snapshot" and evidence and purpose == "decision":
        restriction = "reported_snapshot_only"
    if not restriction and basis == "original_share_event" and evidence and purpose != "review":
        restriction = "original_event_only"
    if not restriction and purpose not in field.uses:
        restriction = "unsupported_purpose"
    rejected, details = {}, {}
    usable = []
    checks = dict.fromkeys(("structure", "market_plausibility", "time_leakage", "cross_source"))
    if failure == "structure":
        checks["structure"] = "BLOCKED"
    for day in days:
        cutoff = (datetime.combine(date.fromisoformat(day), time(15, 31), legacy_v1.CN_TZ)
                  if purpose == "decision" else instant)
        daily = dict.fromkeys(checks)
        if failure == "structure":
            daily["structure"] = "BLOCKED"
        clocks = {}
        if not failure and day in observations:
            outcomes, clocks = _row_checks(key, symbol, day, observations[day], cutoff, evidence["source"])
            for check, ok in outcomes.items():
                daily[check] = "PASS" if ok else "BLOCKED"
                if not ok:
                    rejected.setdefault(day, []).append(check)
                if not ok or checks[check] is None:
                    checks[check] = daily[check]
        available = "READY" if day in observations else "UNAVAILABLE"
        daily["history_completeness"] = "PASS" if day in observations else "BLOCKED"
        reason = restriction or (rejected[day][0] if day in rejected else None)
        if not reason and day not in observations:
            reason = "missing_sessions"
        if not reason:
            usable.append(day)
        details[day] = {
            **clocks, "cutoff": cutoff.isoformat(),
            "availability": "RESERVED" if field.reserved_reason else available,
            "checks": daily, **_conclusion("BLOCKED" if reason else "PASS", reason, field.reserved_reason),
        }
    checks["history_completeness"] = {
        "READY": "PASS", "PARTIAL": "WARNING", "STALE": "WARNING",
    }.get(availability, "BLOCKED")
    quality = "BLOCKED" if restriction or rejected else checks["history_completeness"]
    reason = restriction or next((issues[0] for issues in rejected.values()), None)
    return {
        "availability": availability, "by_date": details,
        "source": evidence.get("source") if failure != "structure" else None,
        "checks": checks, "rejected_dates": rejected, "available_through": usable[-1] if usable else None,
        "missing_dates": missing, "affected_dates": sorted(set(days) - set(usable)),
        **_conclusion(quality, reason or ("missing_sessions" if missing else None), field.reserved_reason),
    }


def _conclusion(quality, reason, reserved):
    if reserved:
        recovery = "await_verified_source_do_not_fetch"
    elif quality == "PASS":
        recovery = "none"
    else:
        recovery = {
            "reported_snapshot_only": "supply_point_in_time_evidence",
            "original_event_only": "verify_event_timing_and_revisions_before_use",
            "unsupported_purpose": "restrict_to_allowed_uses",
            "incompatible_security_type": "select_matching_security_fields",
            "no_settled_sessions": "check_listing_calendar_and_cutoff",
            "time_leakage": "restore_timely_evidence",
            "cross_source": "reconcile_sources_without_splicing",
            "structure": "verify_schema_and_units",
            "market_plausibility": "verify_original_values",
        }.get(reason, "supply_verified_missing_sessions")
    return {
        "quality": quality, "reason": reason, "recovery": recovery,
        "impact": {"PASS": "complete", "WARNING": "subset_only", "BLOCKED": "do_not_use"}[quality],
    }


def diagnose_fields(sample: Path | None, names: list[str] | None, package: str | None,
                    symbols: list[str] | None, purpose: str | None, start: str | None, end: str | None) -> dict:
    report = catalog(names, package)
    if sample is None:
        if symbols or purpose or start is not None or end is not None:
            raise ValueError("Range, symbol and purpose diagnostics require --sample or --version")
        return report
    data = json.loads(sample.read_text(encoding="utf-8"), object_pairs_hook=unique_sample_keys)
    if not isinstance(data, dict) or data.get("data_kind") != "synthetic":
        raise ValueError("Expected synthetic diagnostic evidence")
    requested = None if start is None and end is None else DateRange(start, end)
    return assess_fields(data, report, symbols, purpose, requested)


def assess_fields(data, report, symbols, purpose, requested):
    """Assess normalized observations. Provenance comes from the caller, not the sample."""
    basis = report.get("publication", {}).get("price_basis")
    calendar = data.get("calendar")
    coverage = check_calendar(calendar)
    interval = requested or coverage
    if interval.start < coverage.start or interval.end > coverage.end:
        raise ValueError("Requested dates outside the evidence calendar")
    purpose = purpose or "decision"
    securities = data.get("securities")
    if not isinstance(securities, dict) or not securities:
        raise ValueError("Expected a nonempty securities map")
    if symbols and (len(symbols) != len(set(symbols)) or set(symbols) - securities.keys()):
        raise ValueError("Expected distinct symbols in the evidence")
    instant, bound = settlement_bound(data.get("as_of"))
    sessions = {exchange: [day for day in sorted(calendar) if exchange in calendar[day] and day <= bound]
                for exchange in ("SSE", "SZSE")}
    results, assessed = {}, {}
    for symbol in symbols or securities:
        security = securities[symbol]
        if not isinstance(security, dict) or not isinstance(security.get("fields"), dict):
            raise ValueError("Expected security and fields map")
        exchange, listing = check_listing(symbol, security, calendar)
        end_exclusive = security.get("delisting") if "publication" in report else None
        days = [day for day in sessions[exchange] if max(listing, interval.start) <= day <= interval.end
                and (not end_exclusive or day < end_exclusive)]
        assessed[symbol] = days
        results[symbol] = {
            key: _diagnose(key, symbol, security, days, purpose, instant, basis=basis)
            for key in report["fields"]
        }
    return {
        **report, "schema": "cn-field-diagnostics-v1", "scope": "field_diagnostics",
        "data_kind": data["data_kind"], "symbols": results,
        "query_interval": interval.to_json(), "as_of": instant.isoformat(), "purpose": purpose,
        "latest_settled_by_exchange": {k: v[-1] if v else None for k, v in sessions.items()},
        "assessed_sessions": assessed, "formal_validation_eligible": False,
    }
