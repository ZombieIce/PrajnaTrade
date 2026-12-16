"""Personal, owner-side three-ETF operations over native daily acquisitions."""

import fcntl
import os
from argparse import Namespace
from datetime import date, datetime, timedelta

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import sha256_text
from prajna_core.data.acquisition import acquire_daily
from prajna_core.data.etf_evidence_refs import PURPOSE
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE, personal_field_scope
from prajna_core.data.etf_handoff import (
    preflight_personal_shards,
    publish_personal_history,
    read_etf_handoff,
    verified_closed_interval,
)
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.data.market_versions import (
    market_lake,
    personal_etf_inventory,
    unreceipted_personal_acquisitions,
)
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


def _capture(roots, part, *, offline=False):
    args = Namespace(mode="preview", asset="etf", profile="minimal", market=None,
                     synthetic_sdk=None, synthetic_sha256=None, archive_reference=None,
                     confirm_private_archive=None, closed_calendar=True, **part)
    preview = acquire_daily(roots, args)
    args.mode = "offline" if offline else "execute"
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
            for field in ("first_quote", "first_settled_quote"):
                summary[field] = min(summary[field], values[field])
            for field in ("last_quote", "last_settled_quote", "latest_settled_session"):
                summary[field] = max(summary[field], values[field])
            for field in ("missing_dates", "suspended_dates", "zero_volume_dates"):
                summary[field] = summary[field] + values[field]
    missing = [{"symbols": [g["symbol"]], "start": g["start"], "end": g["end"]}
               for g in release["gaps"] if g["code"] == "uncovered_interval"]
    for code, summary in funds.items():
        # A complementary shard can now cover a previously empty session.
        summary["missing_dates"] = sorted(set(summary["suspended_dates"]) |
                                          {q["session"] for q in release["quarantined"] if q["symbol"] == code} |
                                          {m["start"] for m in missing if code in m["symbols"]})
    return {
        **report, "status": release["status"], "securities": funds, "gaps": release["gaps"],
        "coverage_status": release["coverage_status"], "quarantined": release["quarantined"],
        **({"status": "partial", "reason": "amount_volume_inconsistent"} if release["quarantined"] else {}),
        "units": release["shards"][0]["units"], "etf_handoff_version": release.get("etf_handoff_version"),
        "calendar_sha256": release.get("calendar_sha256"), "missing_intervals": missing,
        "exchange_sessions": release["exchange_sessions"],
        "grade": "L3", "restriction": "discovery_exploration_only",
        "assumption": "daily_bar_after_close_for_exploration", "original_publication": None,
        "same_session_system_replay": False, "receipts": [
            {k: item[k] for k in ("version_id", "system", "source_requests", "source_rows", "reused", "presence_counts")}
            for item in release["field_evidence"]
        ],
    }


def history(roots, args):
    if args.version is not None:
        if args.mode != "offline":
            raise HistoryError("Select a pinned release only with --offline")
        sha256_text(args.version, "ETF version")
    validate_market_roots(roots)
    interval = DateRange(args.start, args.end)
    if date.fromisoformat(interval.end) >= datetime.now(legacy_v1.CN_TZ).date():
        raise HistoryError("Only settled history through yesterday is supported")
    if args.mode != "preview" and not args.personal_research:
        raise HistoryError("Confirm permission for personal local research before acquiring or reading history")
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


def _inventory(roots, interval, *, recover):
    versions, releases, listings = {}, set(), {}
    required, observed = {}, {}
    required_closed, closed = set(), {}
    expected, actual = set(), set()
    for key, receipt in personal_etf_inventory(roots.data, PERSONAL_ARCHIVE):
        plan = receipt["plan"]
        if receipt["scope"] == "etf_calendar_closed_v1":
            span = plan["interval"]
            if interval.start <= span["start"] <= span["end"] <= interval.end:
                closed[key] = verified_closed_interval(roots, key)
            continue
        if receipt["scope"] != "daily_acquisition":
            span = plan["interval"]
            if span == interval.to_json():
                releases.add(key)
            if span["end"] >= interval.start and span["start"] <= interval.end:
                if interval.start <= span["start"] <= span["end"] <= interval.end:
                    required_closed.update(plan.get("closed_calendar_refs", []))
                for ref in plan["field_references"]:
                    if required.setdefault(ref["receipt_id"], ref) != ref:
                        raise HistoryError("Conflicting ETF publication references")
            continue
        if not personal_field_scope(plan, PERSONAL_ARCHIVE) or len(plan["codes"]) != 1:
            continue
        ref = {"receipt_id": key, "version_id": receipt["version_id"], "field_evidence_id": receipt["field_evidence_id"]}
        observed[key] = ref
        bounds = plan["interval"]
        if bounds["end"] < interval.start or bounds["start"] > interval.end:
            continue
        if bounds["start"] < interval.start or bounds["end"] > interval.end:
            raise HistoryError("Requested boundary cuts an archived shard; select its recorded dates or exact version")
        symbol = plan["codes"][0][3:]
        listing = receipt["coverage"]["personal_daily"]["listings"][symbol]
        if listings.setdefault(symbol, listing) != listing:
            raise HistoryError("Conflicting listing dates in ETF custody")
        window = (symbol, bounds["start"], bounds["end"])
        previous = versions.get(window)
        if previous and previous["version_id"] != ref["version_id"]:
            raise HistoryError("Conflicting ETF versions; inspect the exact publication")
        if previous is None:
            for cell in receipt["field_evidence"]["cells"]:
                if cell["field"] == "suspended":
                    point = symbol, cell["session"]
                    expected.add(point)
                    if cell["presence"] == "present":
                        if point in actual:
                            raise HistoryError("Conflicting observations in ETF custody")
                        actual.add(point)
        if previous is None or key < previous["receipt_id"]:
            versions[window] = ref
    # A lost receipt is not a date gap. Never replace published lineage by
    # fetching a differently shaped shard from the same provider.
    if not required_closed <= closed.keys() or any(observed.get(key) != ref for key, ref in required.items()):
        raise HistoryError("Restore the original ETF publication receipts before extending history")
    recovered = False
    known = {ref["version_id"] for ref in observed.values()}
    for version, plan in unreceipted_personal_acquisitions(roots.data, PERSONAL_ARCHIVE, known):
        if not personal_field_scope(plan, PERSONAL_ARCHIVE) or len(plan["codes"]) != 1:
            continue
        bounds = plan["interval"]
        if bounds["end"] < interval.start or bounds["start"] > interval.end:
            continue
        if not recover or not interval.start <= bounds["start"] <= bounds["end"] <= interval.end:
            raise HistoryError("Interrupted private publication; execute the original interval to recover offline")
        result = _capture(roots, {**bounds, "symbols": [plan["codes"][0][3:]]}, offline=True)
        if not result.get("reused") or result["requests"] != 0 or result.get("version_id") != version:
            raise HistoryError("Restore the previous private ETF acquisition before continuing")
        recovered = True
    if recovered:
        return _inventory(roots, interval, recover=False)
    if len(releases) > 1:
        raise HistoryError("Multiple ETF releases; use an explicit version offline")
    return versions, next(iter(releases), None), listings, expected - actual, closed


def _parts(first, last, code):
    # One symbol per physical partition permits independent omission of
    # unavailable fields, without decoding unrelated or ineligible observations.
    # Balanced rolling windows avoid stranding a holiday at either side
    # of a year boundary. The native adapter permits at most 366 dates.
    while first <= last:
        size = (last - first).days + 1
        windows = (size + 365) // 366
        end = first + timedelta(days=(size - 1) // windows)
        yield {"start": first.isoformat(), "end": end.isoformat(), "symbols": [code]}
        first = end + timedelta(days=1)


def _missing(interval, versions, listings, absent, closed):
    for code, day in sorted(absent):
        yield {"start": day, "end": day, "symbols": [code]}
    for code in FUNDS:
        cursor = date.fromisoformat(interval.start)
        if code in listings:
            earliest = min((start for s, start, _ in versions if s == code), default=listings[code])
            cursor = max(cursor, date.fromisoformat(min(earliest, listings[code])))
        covered = set(versions) | {(code, span.start, span.end) for span in closed.values()}
        for symbol, start, end in sorted(covered):
            if symbol != code:
                continue
            first = date.fromisoformat(start)
            yield from _parts(cursor, first - timedelta(days=1), code)
            cursor = max(cursor, date.fromisoformat(end) + timedelta(days=1))
        yield from _parts(cursor, date.fromisoformat(interval.end), code)


def _unverified_prefix(interval, versions, listings, closed):
    """Listing evidence exempts bars, never the independent exchange calendar."""
    if len(listings) < len(FUNDS):
        return []
    cursor = date.fromisoformat(interval.start)
    stop = date.fromisoformat(min(listings.values()))
    spans = {(start, end) for _, start, end in versions}
    spans.update((span.start, span.end) for span in closed.values())
    gaps = []
    for first, last in sorted(spans):
        if cursor >= stop:
            break
        edge = min(stop, date.fromisoformat(first))
        if cursor < edge:
            gaps.append({"start": cursor.isoformat(), "end": (edge - timedelta(days=1)).isoformat(), "symbols": []})
        cursor = max(cursor, date.fromisoformat(last) + timedelta(days=1))
    if cursor < stop:
        gaps.append({"start": cursor.isoformat(), "end": (stop - timedelta(days=1)).isoformat(), "symbols": []})
    return gaps


def _sync(roots, args, interval):
    report = {
        "scope": "etf_history_v1", "data_kind": "real", "symbols": FUNDS,
        "interval": interval.to_json(), "requests": 0, "transfers": [], "source": "baostock-public-daily",
        "price_basis": "unadjusted", "formal_validation_eligible": False, "shadow_eligible": False,
    }
    versions, published, listings, absent, closed = {}, args.version, {}, set(), {}
    if not published and args.personal_research:
        versions, published, listings, absent, closed = _inventory(roots, interval, recover=args.mode == "execute")
    if not published and (prefix := _unverified_prefix(interval, versions, listings, closed)):
        return {**report, "status": "partial", "reason": "unverified_prelisting_calendar",
                "missing_intervals": prefix}
    # Start with the latest period to learn actual listings from the approved
    # directory response. Do not fetch annual shards before a fund existed.
    missing = [] if published else sorted(_missing(interval, versions, listings, absent, closed), key=lambda part: part["end"], reverse=True)
    report["missing_intervals"] = missing
    if args.mode == "preview":
        return {**report, "status": "planned", "etf_handoff_version": published}
    if published:
        release = read_etf_handoff(
            roots, published, symbols=FUNDS, start=interval.start, end=interval.end, expected_data_kind="real",
            archive_reference=PERSONAL_ARCHIVE, evidence_purpose=PURPOSE,
        )
        return _summary(report, release)
    if not missing and not versions and closed:
        return {**report, "status": "partial", "reason": "no_open_session"}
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
        if any(span.start <= part["start"] and span.end >= part["end"] for span in closed.values()):
            continue
        result = _capture(roots, part)
        counts = (report["requests"], result["requests"])
        report["requests"] = None if None in counts else sum(counts)
        if result["requests"] != 0:
            report["transfers"].append({**part, "requests": result["requests"], "attempts": result.get("attempts"),
                                        "rows": result.get("coverage", {}).get("upstream_daily_rows")})
        if "calendar_receipt" in result:
            key = result["calendar_receipt"]
            closed[key] = verified_closed_interval(roots, key)
            continue
        if result["status"] != "recorded":
            isolated = result.get("coverage", {}).get("quarantined", [])
            reason = "amount_volume_inconsistent" if isolated else result.get("reason", "incomplete_provider_response")
            return {**report, "status": "partial", "reason": reason, "quarantined": isolated,
                    "missing_intervals": missing[index:]}
        listing = result["coverage"]["personal_daily"]["listings"][code]
        if listings.setdefault(code, listing) != listing:
            raise HistoryError("Provider changed ETF listing dates; retain original history")
        refs.append({k: result[k] for k in ("version_id", "receipt_id", "field_evidence_id")})
    if not refs:
        return {**report, "status": "partial", "reason": "no_open_session", "missing_intervals": []}
    return _summary(report, publish_personal_history(roots, refs, interval.start, interval.end, closed))
