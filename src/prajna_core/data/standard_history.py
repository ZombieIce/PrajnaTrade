"""Compose approved Standard windows. No acquisition, source substitution or research access."""

from collections import Counter
from datetime import date, timedelta
from itertools import pairwise

from prajna_core.adapters.baostock_daily import BoardRange
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.market_versions import (
    archive_pack_receipt,
    read_market_version,
    read_pack_receipt,
)
from prajna_core.data.standard_references import read_standard_references

_SCOPE = "standard_window_history_v1"
_MAX_WINDOWS = 32


def _ordered(root, versions):
    if not 2 <= len(versions) <= _MAX_WINDOWS or len(set(versions)) != len(versions):
        raise ValueError("Select 2–32 distinct Standard versions")
    # Header dates only schedule the replays. Every body and its pinned
    # dependencies must reproduce the exact same ID before publication.
    ordered = []
    for version in versions:
        stored = read_pack_receipt(root, sha256_text(version, "Standard version"))
        if stored["scope"] != "standard_mainboard_references_v1":
            raise ValueError("Expected an approved Mainboard Standard inventory")
        dates = DateRange(**stored["plan"]["interval"])
        ordered.append((dates.start, dates.end, version))
    ordered.sort()
    if any(left[1] >= right[0] for left, right in pairwise(ordered)):
        raise ValueError("Resolve overlapping Standard windows explicitly")
    return ordered


def _sessions(root, plan, closed, halts):
    count = 0
    for shard in plan["shards"]:
        _, rows = read_market_version(
            root, shard["directory_version"], use_threads=False,
            columns={"calendar": None, "status": ["date", "suspended"]},
        )
        for row in rows["calendar"]:
            if row["open_exchanges"]:
                count += 1
            else:
                closed.append(row["date"])
        # The range reader has verified equality of absent bars and
        # suspension keys; do not enumerate or fabricate bars for the gap.
        halts.update(row["date"] for row in rows["status"] if row["suspended"] is True)
    return count


def _history(roots, versions):
    ordered = _ordered(roots.data, versions)
    interval = {"start": ordered[0][0], "end": ordered[-1][1]}
    board = BoardRange(interval)
    windows, holes, closed, halts = [], [], [], Counter()
    common, prior = None, None
    opened = 0
    for start, end, version in ordered:
        if prior is not None and (date.fromisoformat(start) - prior).days > 1:
            holes.append({"start": (prior + timedelta(days=1)).isoformat(),
                          "end": (date.fromisoformat(start) - timedelta(days=1)).isoformat()})
            board.break_continuity()
        bundle = read_standard_references(roots, version, allow_partial=True, enclosing=board)
        plan = bundle["plan"]
        contract = {key: plan[key] for key in ("source", "license", "data_kind")}
        if common is not None and common != contract:
            raise ValueError("Incompatible Standard window sources, kinds or archive grants")
        common = contract
        opened += _sessions(roots.data, plan, closed, halts)
        windows.append({
            "standard_version": version, "missing_components": bundle["missing_components"],
            **{key: plan[key] for key in ("interval", "first_observation", "available_through", "missing_sessions")},
            "shard_gaps": [{"interval": s["interval"], "gaps": s["gaps"]} for s in plan["shards"] if s["gaps"]],
        })
        prior = date.fromisoformat(end)
    evidence = board.evidence()
    if "reason" in evidence:
        raise ValueError("Conflicting Standard windows: " + evidence["reason"])
    missing = sum(w["missing_sessions"] for w in windows)
    if missing != sum(halts.values()):
        raise ValueError("Inconsistent Standard halt evidence")
    plan = {
        "scope": _SCOPE, **common, **evidence, "approval_scope": "references_only",
        "interval": interval, "windows": windows, "uncovered_intervals": holes, "closed_dates": sorted(closed),
        "open_sessions": opened, "status_only_by_date": dict(halts), "missing_sessions": missing,
        "first_observation": windows[0]["first_observation"], "available_through": windows[-1]["available_through"],
    }
    return {
        "scope": _SCOPE, "data_kind": plan["data_kind"], "status": "partial", "profile": "standard",
        "plan": plan, "plan_id": digest(plan), "requests": 0, "profile_complete": False,
        "decision_ready": False, "formal_validation_eligible": False, "historical_coverage_verified": False,
        "reliable_start": None, "recovery": "Review missing windows and fields; add only separately approved versions",
    }


def read_standard_history(roots, version, *, allow_partial=False):
    """One flat layer of verified Standard references, never a recursive history lookup."""
    if allow_partial is not True:
        raise ValueError("Historical references require explicit partial review")
    stored = read_pack_receipt(roots.data, version)
    try:
        if stored["scope"] != _SCOPE:
            raise ValueError("Expected a Standard history version")
        result = _history(roots, [item["standard_version"] for item in stored["plan"]["windows"]])
        if digest(result) != version:
            raise ValueError("Historical reference mismatch")
        return {**result, "history_version": version}
    except (KeyError, TypeError, AttributeError, RecursionError) as error:
        raise ValueError("Invalid history evidence") from error


def initialize_history(roots, args, emit):
    if args.profile not in (None, "standard") or any(v is not None for v in (
        args.pack, args.market, args.start, args.end, args.synthetic_sdk, args.synthetic_sha256,
        args.timeout, args.collector_port, args.archive_reference, args.directory_version,
        args.reported_version, args.sha256, args.input_source, args.expect_data_kind,
        args.share_event_versions, args.share_report_versions,
    )):
        raise ValueError("Use only approved Standard windows")
    if args.history_version is not None:
        if not args.offline or args.resume_history is not None or args.confirm_private_archive is not None:
            raise ValueError("Use --history-version with --offline only")
        return read_standard_history(roots, args.history_version, allow_partial=True)
    if not args.standard_windows or not (args.preview or args.execute):
        raise ValueError("Preview or explicitly confirm --standard-windows")
    versions = list(args.standard_windows)
    if args.resume_history is not None:
        previous = read_standard_history(roots, args.resume_history, allow_partial=True)
        versions.extend(w["standard_version"] for w in previous["plan"]["windows"])
    try:
        result = _history(roots, versions)
    except (KeyError, TypeError, AttributeError, RecursionError) as error:
        raise ValueError("Invalid Standard window evidence") from error
    if args.confirm_private_archive != (None if args.preview else result["plan_id"]):
        raise ValueError("Confirm the exact expanded history plan")
    estimate = {"windows": len(versions), "requests": 0, "new_market_versions": 0}
    if args.preview:
        return {**result, "status": "planned", "estimate": estimate}
    context = {"scope": _SCOPE, "data_kind": result["data_kind"], "plan_id": result["plan_id"]}
    emit({**context, "event": "estimate", **estimate})
    version = archive_pack_receipt(roots.data, result)
    emit({**context, "event": "pack", "pack": "standard", "status": "partial", "history_version": version})
    return {**result, "history_version": version}
