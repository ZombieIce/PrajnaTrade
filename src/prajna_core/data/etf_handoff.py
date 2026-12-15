"""Operator-only, fixed Minimal ETF shard references. Never a Build or a data grant."""

from argparse import Namespace
from datetime import date, timedelta

from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.acquisition import (
    acquire_daily,
    plan_archive_permission,
    read_minimal_etf_handoff,
)
from prajna_core.data.daily_package import check_publication_origin, decode_daily
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.data.market_versions import (
    acquired_version_id,
    archive_pack_receipt,
    archived_pack,
    read_daily_version_header,
    read_market_version,
    read_pack_receipt,
)
from prajna_core.data.minimal_etf import summarize_etfs
from prajna_core.data.standard_handoff import audit_daily_rows
from prajna_core.data.standard_selection import selected_etf_symbols

_SCOPE = "etf_input_handoff_v1"


class ETFHandoffError(ValueError):
    """Operator-safe diagnostic with no payload text or paths."""


def _selection(symbols, start, end, expected_data_kind, archive_reference):
    if expected_data_kind not in ("real", "synthetic") or not isinstance(archive_reference, str) or not archive_reference:
        raise ETFHandoffError("Supply the expected ETF evidence kind and current private archive reference")
    return {"scope": _SCOPE, "etf_symbols": selected_etf_symbols(symbols), "interval": DateRange(start, end).to_json(),
            "data_kind": expected_data_kind, "archive_reference": archive_reference}


def _preflight(roots, version, selection):
    meta = read_daily_version_header(roots.data, version)
    check_publication_origin(meta, selection["data_kind"])
    bound = meta["acquisition"]
    plan = bound["plan"]
    symbols = [code[3:] for code in plan["codes"]]
    target = selection["interval"]
    interval = DateRange(**meta["interval"])
    if (not set(symbols) <= set(selection["etf_symbols"])
            or not target["start"] <= interval.start <= interval.end <= target["end"]):
        raise ETFHandoffError("ETF version outside approved symbols or interval")
    native = acquire_daily(roots, Namespace(
        mode="preview", asset="etf", profile="minimal", market=None, symbols=symbols,
        start=interval.start, end=interval.end, synthetic_sha256=plan["fixture_sha256"], synthetic_sdk=None,
        archive_reference=None, confirm_private_archive=None,
    ))
    grant = plan_archive_permission(native, Namespace(
        mode="offline", archive_reference=selection["archive_reference"], confirm_private_archive=native["plan_id"],
    ))
    if (plan != native["plan"] or native["plan_id"] != bound["plan_id"] or meta["license"] != grant
            or any(meta[key] != plan[key] for key in ("source", "data_kind", "price_basis", "units", "frequency", "timezone"))
            or digest({"plan": plan, "license": grant}) != bound["request_id"]
            or acquired_version_id(roots.data, bound["request_id"]) != version):
        raise ETFHandoffError("ETF acquisition does not match the native plan, grant and version")
    return interval.start, interval.end, version, symbols, native["plan_id"], grant


def _holes(selection, pins):
    # Calendar dates, not a union of quote dates: a missing calendar cannot
    # be interpreted as a holiday. Different funds may share a date range.
    interval = selection["interval"]
    gaps = []
    for code in selection["etf_symbols"]:
        cursor = date.fromisoformat(interval["start"])
        for start, end, _, symbols, _, _ in pins:
            if code not in symbols:
                continue
            first = date.fromisoformat(start)
            if cursor > first:
                raise ETFHandoffError("Resolve overlapping ETF versions for the same symbol")
            if cursor < first:
                gaps.append({"code": "uncovered_interval", "symbol": code, "start": cursor.isoformat(),
                             "end": (first - timedelta(days=1)).isoformat()})
            cursor = date.fromisoformat(end) + timedelta(days=1)
        if cursor.isoformat() <= interval["end"]:
            gaps.append({"code": "uncovered_interval", "symbol": code,
                         "start": cursor.isoformat(), "end": interval["end"]})
    return gaps


def _plan(versions, selection):
    if not 1 <= len(versions) <= 64 or len(set(versions)) != len(versions):
        raise ETFHandoffError("Select 1–64 distinct Minimal ETF price versions")
    return {**selection, "approval_scope": "verified_observation_references_only",
            "versions": sorted(sha256_text(v, "ETF version") for v in versions)}


def _verified_rows(root, version, fingerprint):
    # A valid digest per file does not prove that the pinned partitions
    # actually represent the normalized capture verified by acquisition.
    normalized = archived_pack(root, fingerprint)
    if not normalized:
        raise ETFHandoffError("Missing normalized Minimal ETF input")
    expected, records = decode_daily(normalized)
    meta, rows = read_market_version(root, version, with_clocks=True, use_threads=False)
    if rows != records or any(meta[k] != value for k, value in expected.items()):
        raise ETFHandoffError("ETF partitions do not match the authorized SDK evidence")
    return meta, rows


def _compose(roots, plan):
    pins = sorted(_preflight(roots, v, plan) for v in plan["versions"])
    gaps = _holes(plan, pins)
    shards, calendar, identities = [], {}, {}
    for start, _, version, symbols, plan_id, grant in pins:
        exact = read_minimal_etf_handoff(roots, version, expected_plan_id=plan_id, expected_retention=grant)
        meta, rows = _verified_rows(roots.data, version, exact["package_sha256"])
        proof, days, _ = audit_daily_rows(meta, rows, version, "etf", gaps)
        for day, markets in days.items():
            if calendar.setdefault(day, markets) != markets:
                raise ETFHandoffError("Inconsistent ETF calendar")
        if sorted(item["symbol"] for item in rows["securities"]) != sorted(symbols):
            raise ETFHandoffError("Unexpected ETF identity")
        for item in rows["securities"]:
            if identities.setdefault(item["symbol"], item) != item:
                raise ETFHandoffError("Inconsistent ETF identity across shards")
        funds = summarize_etfs(symbols, start, meta["collected_at"], rows)
        shards.append({**proof, "securities": funds, "acquisition_plan_id": plan_id,
                       "package_sha256": exact["package_sha256"], "source_assurance": exact["source_assurance"]})
    context = {"scope": _SCOPE, "requests": 0, "data_kind": plan["data_kind"], "decision_ready": False,
               "formal_validation_eligible": False, "historical_coverage_verified": False, "gaps": gaps}
    if gaps:
        return {**context, "status": "partial", "shards": shards, "selection": plan,
                "recovery": "Verify missing prices independently and preview a new set of authorized versions"}
    return {**context, "status": "recorded", "plan": plan, "plan_id": digest(plan),
            "calendar_sha256": digest(calendar), "shards": shards}


def read_etf_handoff(roots, version, *, symbols, start, end, expected_data_kind, archive_reference):
    """Verify the complete externally authorized selection; not a query or field grant."""
    validate_market_roots(roots)
    selection = _selection(symbols, start, end, expected_data_kind, archive_reference)
    stored = read_pack_receipt(roots.data, sha256_text(version, "ETF handoff version"))
    try:
        plan = _plan(stored["plan"]["versions"], selection)
        if stored["scope"] != _SCOPE or stored["plan"] != plan or stored["plan_id"] != digest(plan):
            raise ETFHandoffError("ETF grant or scope does not match the requested handoff")
        expected = _compose(roots, plan)
        if digest(expected) != version:
            raise ETFHandoffError("ETF handoff no longer matches its verified evidence")
        return {**expected, "etf_handoff_version": version}
    except (KeyError, AttributeError, TypeError, RecursionError) as exc:
        raise ETFHandoffError("Invalid ETF handoff receipt") from exc


def initialize_etf_handoff(roots, args, emit):
    if any(getattr(args, name) is not None for name in (
        "profile", "pack", "collector_port", "timeout", "market", "synthetic_sha256", "synthetic_sdk",
        "input_source", "directory_version", "reported_version", "sha256", "resume_history",
        "share_event_versions", "share_report_versions", "etf_price_versions",
    )):
        raise ETFHandoffError("Select only Minimal ETF versions, scope and archive grant")
    scope = dict(symbols=args.etf_symbols, start=args.start, end=args.end, expected_data_kind=args.expect_data_kind,
                 archive_reference=args.archive_reference)
    if args.etf_handoff_version is not None:
        if not args.offline or args.confirm_private_archive is not None:
            raise ETFHandoffError("Use the exact ETF handoff offline")
        return read_etf_handoff(roots, args.etf_handoff_version, **scope)
    if not (args.preview or args.execute):
        raise ETFHandoffError("Preview or approve the exact ETF handoff")
    try:
        plan = _plan(args.publish_etf, _selection(**scope))
        if args.confirm_private_archive != (None if args.preview else digest(plan)):
            raise ETFHandoffError("Confirm the exact ETF handoff plan")
        result = _compose(roots, plan)
    except (KeyError, AttributeError, TypeError, RecursionError) as exc:
        raise ETFHandoffError("Expected a Minimal ETF acquisition") from exc
    if result["status"] != "recorded":
        return result
    estimate = {"requests": 0, "new_market_versions": 0, "shards": len(args.publish_etf)}
    if args.preview:
        return {**result, "status": "planned", "estimate": estimate}
    emit({"event": "estimate", "scope": _SCOPE, **estimate})
    version = archive_pack_receipt(roots.data, result)
    return {**result, "etf_handoff_version": version}
