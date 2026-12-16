"""Personal, owner-side three-ETF operations over native daily acquisitions."""

import fcntl
import os
from argparse import Namespace
from datetime import date, datetime, timedelta

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.data.acquisition import acquire_daily
from prajna_core.data.etf_evidence_refs import PURPOSE
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE, personal_field_scope
from prajna_core.data.etf_handoff import (
    preflight_personal_shards,
    publish_personal_history,
    read_etf_handoff,
)
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.data.market_versions import market_lake, personal_etf_inventory
from prajna_core.workspace.storage import open_existing_directory

FUNDS = ["511260", "513300", "518880"]


class HistoryError(ValueError):
    """Safe operator diagnostics only."""


def add_options(command, once):
    command.allow_abbrev = False
    for flag in ("--start", "--end"):
        command.add_argument(flag, action=once, required=True, help="Inclusive Shanghai date, YYYY-MM-DD")
    mode = command.add_mutually_exclusive_group(required=True)
    for name in ("preview", "execute", "offline"):
        mode.add_argument("--" + name, dest="mode", action="store_const", const=name)
    command.add_argument("--personal-research", action="store_true",
                         help="Confirm permitted local private use of BaoStock result tables for this request")
    command.add_argument("--version", action=once, help="Exact published ETF history (offline only)")


def _capture(roots, part):
    args = Namespace(mode="preview", asset="etf", profile="minimal", market=None,
                     synthetic_sdk=None, synthetic_sha256=None, archive_reference=None,
                     confirm_private_archive=None, **part)
    preview = acquire_daily(roots, args)
    args.mode = "execute"
    args.archive_reference = PERSONAL_ARCHIVE
    args.confirm_private_archive = preview["plan_id"]
    return acquire_daily(roots, args)


def _summary(report, release):
    funds = {}
    for shard in release["shards"]:
        for code, values in shard["securities"].items():
            if code not in funds:
                funds[code] = values.copy()
                continue
            summary = funds[code]
            for field in ("last_quote", "last_settled_quote", "latest_settled_session"):
                summary[field] = values[field]
            for field in ("missing_dates", "suspended_dates", "zero_volume_dates"):
                summary[field] = summary[field] + values[field]
    return {
        **report, "status": release["status"], "securities": funds, "gaps": release["gaps"],
        "units": release["shards"][0]["units"], "etf_handoff_version": release.get("etf_handoff_version"),
        "calendar_sha256": release.get("calendar_sha256"), "missing_intervals": [],
        "exchange_sessions": release["exchange_sessions"],
        "grade": "L3", "restriction": "discovery_exploration_only",
        "assumption": "daily_bar_after_close_for_exploration", "original_publication": None,
        "same_session_system_replay": False, "receipts": [
            {k: item[k] for k in ("version_id", "system", "source_requests", "source_rows", "reused", "presence_counts")}
            for item in release["field_evidence"]
        ],
    }


def history(roots, args):
    validate_market_roots(roots)
    interval = DateRange(args.start, args.end)
    if date.fromisoformat(interval.end) >= datetime.now(legacy_v1.CN_TZ).date():
        raise HistoryError("Only settled history through yesterday is supported")
    if args.mode != "preview" and not args.personal_research:
        raise HistoryError("Confirm permission for personal local research before acquiring or reading history")
    if args.version and args.mode != "offline":
        raise HistoryError("Select a pinned release only with --offline")
    if args.mode != "execute":
        return _sync(roots, args, interval)
    # Serialize diff + transfer on the same private lake across workspaces.
    # The ordinary writer lock is acquired independently by each publication.
    lock = open_existing_directory(market_lake(roots.data, create=True))
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _sync(roots, args, interval)
    finally:
        os.close(lock)


def _inventory(roots, interval):
    versions, releases, listings = {}, set(), {}
    for key, receipt in personal_etf_inventory(roots.data, PERSONAL_ARCHIVE):
        plan = receipt["plan"]
        if receipt["scope"] != "daily_acquisition":
            if plan["interval"] == interval.to_json():
                releases.add(key)
            continue
        if not personal_field_scope(plan, PERSONAL_ARCHIVE) or len(plan["codes"]) != 1:
            continue
        bounds = plan["interval"]
        if bounds["end"] < interval.start or bounds["start"] > interval.end:
            continue
        if bounds["start"] < interval.start or bounds["end"] > interval.end:
            raise HistoryError("Requested boundary cuts an archived shard; select its recorded dates or exact version")
        ref = {"receipt_id": key, "version_id": receipt["version_id"], "field_evidence_id": receipt["field_evidence_id"]}
        symbol = plan["codes"][0][3:]
        listing = receipt["coverage"]["personal_daily"]["listings"][symbol]
        if listings.setdefault(symbol, listing) != listing:
            raise HistoryError("Conflicting listing dates in ETF custody")
        window = (symbol, bounds["start"], bounds["end"])
        previous = versions.get(window)
        if previous and previous["version_id"] != ref["version_id"]:
            raise HistoryError("Conflicting ETF versions; inspect the exact publication")
        if previous is None or key < previous["receipt_id"]:
            versions[window] = ref
    if len(releases) > 1:
        raise HistoryError("Multiple ETF releases; use an explicit version offline")
    return versions, next(iter(releases), None), listings


def _parts(first, last, code):
    # One symbol per physical partition permits independent omission of
    # unavailable fields, without decoding unrelated or ineligible observations.
    while first <= last:
        end = min(last, date(first.year, 12, 31))
        yield {"start": first.isoformat(), "end": end.isoformat(), "symbols": [code]}
        first = end + timedelta(days=1)


def _missing(interval, versions, listings):
    for code in FUNDS:
        cursor = date.fromisoformat(interval.start)
        if code in listings:
            earliest = min((start for s, start, _ in versions if s == code), default=listings[code])
            cursor = max(cursor, date.fromisoformat(min(earliest, listings[code])))
        for symbol, start, end in sorted(versions):
            if symbol != code:
                continue
            first = date.fromisoformat(start)
            if first < cursor:
                raise HistoryError("Overlapping ETF histories; inspect the original versions")
            yield from _parts(cursor, first - timedelta(days=1), code)
            cursor = date.fromisoformat(end) + timedelta(days=1)
        yield from _parts(cursor, date.fromisoformat(interval.end), code)


def _sync(roots, args, interval):
    report = {
        "scope": "etf_history_v1", "data_kind": "real", "symbols": FUNDS,
        "interval": interval.to_json(), "requests": 0, "transfers": [], "source": "baostock-public-daily",
        "price_basis": "unadjusted", "formal_validation_eligible": False, "shadow_eligible": False,
    }
    versions, published, listings = {}, args.version, {}
    if not published and args.personal_research:
        versions, published, listings = _inventory(roots, interval)
    # Start with the latest period to learn actual listings from the approved
    # directory response. Do not fetch annual shards before a fund existed.
    missing = [] if published else sorted(_missing(interval, versions, listings), key=lambda part: part["end"], reverse=True)
    report["missing_intervals"] = missing
    if args.mode == "preview":
        return {**report, "status": "planned", "etf_handoff_version": published}
    if published:
        release = read_etf_handoff(
            roots, published, symbols=FUNDS, start=interval.start, end=interval.end, expected_data_kind="real",
            archive_reference=PERSONAL_ARCHIVE, evidence_purpose=PURPOSE,
        )
        return _summary(report, release)
    if args.mode == "offline":
        return {**report, "status": "partial", "reason": "missing_history" if missing else "pending_publication"}
    refs = list(versions.values())
    if refs and missing:
        preflight_personal_shards(roots, refs, interval.start, interval.end)
    for index, part in enumerate(missing):
        code, = part["symbols"]
        if code in listings and part["end"] < listings[code]:
            continue
        if code in listings:
            part = {**part, "start": max(part["start"], listings[code])}
        result = _capture(roots, part)
        counts = (report["requests"], result["requests"])
        report["requests"] = None if None in counts else sum(counts)
        if result["requests"]:
            report["transfers"].append({**part, "requests": result["requests"],
                                        "rows": result.get("coverage", {}).get("upstream_daily_rows")})
        if result["status"] != "recorded":
            return {**report, "status": "partial", "reason": result.get("reason", "incomplete_provider_response"),
                    "missing_intervals": missing[index:]}
        listing = result["coverage"]["personal_daily"]["listings"][code]
        if listings.setdefault(code, listing) != listing:
            raise HistoryError("Provider changed ETF listing dates; retain original history")
        refs.append({k: result[k] for k in ("version_id", "receipt_id", "field_evidence_id")})
    return _summary(report, publish_personal_history(roots, refs, interval.start, interval.end))
