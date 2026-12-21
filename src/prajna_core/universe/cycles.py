"""Bind definitions to a calendar grant, never a quote union or strategy."""

import re
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.capital import checked_capital_history, read_local_evidence
from prajna_core.data.daily_builds import (
    DailyBuildScopeError,
    daily_selection,
    read_build_manifest,
    verify_daily_selection,
)
from prajna_core.data.daily_cycles import (
    check_shared_cycle_schedule,
    daily_records,
    guard_legacy_read,
    protected_sessions,
    publish_daily_cycle,
)
from prajna_core.data.daily_package import daily_decimal
from prajna_core.data.development import research_cut
from prajna_core.data.historical_directory import visible_notice
from prajna_core.data.market_versions import (
    archive_daily_projection,
    archive_membership_locked,
    load_daily_projection,
    market_lake,
    membership_source,
    read_market_version,
)
from prajna_core.data.membership import load_snapshots
from prajna_core.data.native_cycle_guard import shared_native_cycle_records
from prajna_core.market.pit import available_by, observed_signal_clock, observed_signal_cutoff
from prajna_core.universe.definitions import read_definition, registry
from prajna_core.universe.history import history_rows
from prajna_core.universe.schedule import plan_policy
from prajna_core.universe.selection import select_day
from prajna_core.workspace.roots import WorkspaceRoots, contains_root


def _known(stamp, date, decision):
    if stamp is None:
        return True
    # A publication date without a timestamp is first usable next session.
    return stamp < date if len(stamp) == 10 else available_by(stamp, decision)


def _entries(data, rule, by_symbol):
    if rule["type"] == "history":
        raw = membership_source(data, rule["sha256"])
        for entry in history_rows(raw, rule["format"], rule["collected_at"]):
            row = by_symbol.get(entry["symbol"])
            if not row or entry["exchange"] != row["exchange"]:
                raise DailyBuildScopeError("Membership identity outside authorized Build")
            if (entry["effective_from"] < row["listing"] or
                    (row["delisting"] and entry["effective_from"] >= row["delisting"])):
                raise DailyBuildScopeError("Membership starts outside listed interval")
            yield entry
        return
    if rule["type"] == "fixed":
        selected = rule["symbols"]
        if not set(selected) <= by_symbol.keys():
            raise DailyBuildScopeError("Fixed identity outside authorized Build")
    else:
        board = {"cn_main_board": "main", "cn_etf": "etf", "cn_all": None}[rule["market"]]
        selected = [s for s, r in by_symbol.items() if board is None or r["board"] == board]
    for symbol in sorted(selected):
        row = by_symbol[symbol]
        yield {"symbol": symbol, "exchange": row["exchange"], "effective_from": row["listing"],
               "effective_to": None, "available_at": None}


def _project(data, rule, securities, days, clock):
    """A compact Development-only interval index, never expose an upcoming exit in a daily row."""
    by_symbol = {r["symbol"]: r for r in securities}
    final = observed_signal_cutoff(days[-1], clock)
    intervals = []
    for entry in _entries(data, rule, by_symbol):
        row = by_symbol[entry["symbol"]]
        end = min((d for d in (entry["effective_to"], row["delisting"]) if d), default=None)
        listing_known = row.get("listing_announced_at")
        # Extended directory grants require a listing notice. Original v1
        # identity packages have no such field and remain exploration-only.
        if "listing_announced_at" in row and listing_known is None:
            continue
        if (entry["effective_from"] > days[-1] or (end and end <= days[0])
                or not _known(entry["available_at"], days[-1], final)
                or not _known(listing_known, days[-1], final)):
            continue
        intervals.append({
            "symbol": row["symbol"], "exchange": row["exchange"],
            "effective_from": entry["effective_from"], "available_at": entry["available_at"],
            "listing_announced_at": listing_known,
            "basis": "declared_interval" if entry["available_at"] else "listing_calendar",
            "until": end if end and end <= days[-1] else None,
        })
    return intervals


def _materialize(data: Path, lake, build, grant, rule, references, native):
    selection, clock = grant["selection"], grant["clock"]
    interval = DateRange(selection["start"], selection["end"])
    manifest, rows = read_market_version(
        data, build["version_id"], symbols=selection["symbols"], interval=interval,
        columns={"calendar": None, "securities": None},
    )
    instant, bound = settlement_bound(selection["as_of"])
    bound = min(bound, interval.end, settlement_bound(manifest["collected_at"])[1])
    open_venues = {
        row["date"]: row["open_exchanges"] for row in rows["calendar"]
        if row["open_exchanges"] and interval.start <= row["date"] <= bound
        and observed_signal_cutoff(row["date"], clock) <= instant
    }
    days = list(open_venues)
    cut = research_cut(days)
    development = days[:cut]
    check_shared_cycle_schedule({"warmup": [], "development": development, "validation": days[cut:]}, native)
    extras = {}
    base = rule
    if rule["type"] == "selection":
        main_only = all("operation" in s or "snapshots" in s or s.get("market") in
                        ("cn_main_board_filtered", "cn_main_board") for s in rule["steps"])
        base = {"type": "market", "market": "cn_main_board" if main_only else "cn_all"}
    intervals = _project(data, base, rows["securities"], development, clock)
    if rule["type"] == "selection":
        projected = {r["symbol"] for r in intervals}
        extras["boards"] = {r["symbol"]: r["board"] for r in rows["securities"] if r["symbol"] in projected}
        extras["references"] = {
            version: _project(data, ref, rows["securities"], development, clock)
            for version, ref in references.items()
        }
    snapshot = archive_daily_projection(lake, {
        "scope": "development_universe", "data_kind": build["data_kind"],
        "clock": clock, "dev_calendar": development,
        "open_exchanges": {day: open_venues[day] for day in development},
        "directory_basis": manifest.get("directory_basis", "declared_identities"),
        **extras, "intervals": intervals,
    })
    return {"dev_snapshot_id": snapshot, "warmup": [], "development": development,
            "validation": days[cut:], "data_kind": build["data_kind"]}


def _references(roots, rule, data_kind):
    result = {}
    signals = [stage["signal"] for stage in rule.get("pipeline", {}).get("stages", []) if "signal" in stage]
    for step in rule["steps"] + signals:
        if "universe" not in step:
            continue
        ref = read_definition(roots, step["universe"], step["version"])["rule"]
        if ref["type"] not in ("history", "fixed", "market") or ref.get("data_kind", data_kind) != data_kind:
            raise ValueError("Expected a compatible base membership definition")
        if step in signals and ref["type"] != "history":
            raise ValueError("Signal requires dated membership history")
        result[step["version"]] = ref
    return result


def directory_identities(data, build, *, require_history):
    manifest, rows = read_market_version(data, build["version_id"], symbols=build["universe"]["symbols"],
                                         columns={"securities": None})
    if manifest.get("directory_basis") != "historical_intervals":
        if require_history:
            raise ValueError("Market cap requires a historical main-board directory")
        return {}
    return {s["symbol"]: s for s in rows["securities"]}


def _stage_evidence(data, build, grant, projection, day, *, only=None):
    """Count unresolved identities, never reveal a future or unannounced name."""
    pin = grant.get("capital_sha256")
    identities = directory_identities(data, build, require_history=pin is not None)
    cutoff = observed_signal_cutoff(day, grant["clock"])
    unknown = 0
    for row in identities.values():
        if only is not None and row["symbol"] not in only:
            continue
        if row["exchange"] not in projection["open_exchanges"][day] or row["listing"] > day:
            continue
        retired = row["delisting"] and day >= row["delisting"]
        key = "delisting_announced_at" if retired else "listing_announced_at"
        if not visible_notice(row[key], day, cutoff):
            unknown += 1
    history = None
    if pin is not None:
        if pin not in grant["membership_sources"] or "close" not in grant["selection"]["fields"]:
            raise ValueError("Incomplete capital grant")
        history = checked_capital_history(membership_source(data, pin), build["data_kind"], identities)
    return {"directory_unknown_count": unknown, "capital_history": history}


def bind_universe(roots: WorkspaceRoots, universe, version, name, build_id, signal_cutoff="15:31",
                  *, plan_policy_json=None, capital=None, capital_sha256=None,
                  industry_snapshot=None, cap_bands=None, strategy_id=None):
    """Trusted operator freezes a membership-only grant, no daily field entitlement."""
    if not re.fullmatch("[a-z][a-z0-9_-]{0,63}", name):
        raise ValueError("Invalid cycle name")
    definition = read_definition(roots, universe, version)
    if definition["rule"].get("pipeline", {}).get("state") == "draft":
        raise ValueError("Cannot bind a draft pipeline")
    clock = observed_signal_clock({"signal_cutoff": signal_cutoff})
    build = read_build_manifest(roots.data, build_id)
    selection = daily_selection(build)
    lake = market_lake(roots.data)
    with legacy_v1.writer_lock(lake):
        native = shared_native_cycle_records(lake)
        guard_legacy_read(roots.data, build, protected_sessions(native))
        return _bind_locked(
            roots, lake, native, definition, universe, version, name, build, build_id, selection, clock,
            plan_policy_json, capital, capital_sha256, industry_snapshot, cap_bands, strategy_id,
        )


def _bind_locked(roots, lake, native, definition, universe, version, name, build, build_id, selection, clock,
                 plan_policy_json, capital, capital_sha256, industry_snapshot, cap_bands, strategy_id):
    verify_daily_selection(roots.data, build_id, selection)
    grant = {
        "universe_version": version, "universe": universe, "build_id": build_id,
        "selection": {**selection, "fields": []}, "clock": clock,
    }
    if strategy_id is not None:
        if not re.fullmatch("[a-z][a-z0-9_]{0,63}", strategy_id):
            raise ValueError("Invalid strategy identifier")
        grant["strategy_id"] = strategy_id
    if definition["rule"]["type"] == "history":
        if definition["rule"]["data_kind"] != build["data_kind"]:
            raise ValueError("Membership and Build data kinds differ")
        grant["membership_source"] = definition["rule"]["sha256"]
    references = {}
    pipeline = definition["rule"].get("pipeline", {})
    dependencies = {step["field"] for step in pipeline.get("stages", []) if "field" in step}
    needs_cap = "total_market_cap" in dependencies
    archive_cap = needs_cap or cap_bands is not None
    if archive_cap != (capital is not None) or archive_cap != (capital_sha256 is not None):
        raise ValueError("Market-cap stages or bands require both --capital and --capital-sha256")
    if definition["rule"]["type"] == "selection":
        steps = definition["rule"]["steps"]
        references = _references(roots, definition["rule"], build["data_kind"])
        snapshots = {step["snapshots"] for step in steps if "snapshots" in step}
        for identity in snapshots:
            load_snapshots(roots.data, identity, build["data_kind"])
        histories = {ref["sha256"] for ref in references.values() if ref["type"] == "history"}
        grant["membership_sources"] = sorted(histories | snapshots)
        explicit = {step["field"] for step in steps if "field" in step}
        explicit.update(dependencies - {"total_market_cap"})
        if needs_cap:
            explicit.add("close")
        if not explicit.issubset(build["fields"]):
            raise DailyBuildScopeError("Condition outside authorized Build")
        flags = set().union(*(step.get("exclude", []) for step in steps))
        grant["selection"]["fields"] = sorted(explicit | flags.intersection(build["fields"]))
    if plan_policy_json is not None:
        grant["plan_policy"] = plan_policy(plan_policy_json, definition["rule"])
        grant["plan_fields"] = sorted({"st", "suspended", "delisting_period"} & set(build["fields"]))
        for schedule in grant["plan_policy"].values():
            if isinstance(schedule, dict) and "event" in schedule and schedule["event"] not in grant["plan_fields"]:
                raise DailyBuildScopeError("Planning event requires authorized status in Build")
    if industry_snapshot is not None:
        load_snapshots(roots.data, industry_snapshot, build["data_kind"])
        grant["industry_snapshot"] = industry_snapshot
        grant["membership_sources"] = sorted(set(grant.get("membership_sources", [])) | {industry_snapshot})
    if cap_bands is not None:
        bounds = [daily_decimal(v, "total_market_cap") for v in cap_bands]
        if (not 1 <= len(bounds) <= 32 or bounds[0] <= 0 or bounds != sorted(set(bounds))
                or "close" not in build["fields"]):
            raise ValueError("Expected raw close and 1–32 increasing positive CNY boundaries")
        grant["cap_distribution"] = {"bands": list(cap_bands), "field": "close", "pin": capital_sha256}
    if archive_cap:
        cutoff = observed_signal_cutoff(selection["start"], grant["clock"])
        if settlement_bound(cutoff.isoformat())[1] < selection["start"]:
            raise ValueError("Market cap requires a settled decision clock")
        protected = (registry(roots), roots.data, roots.strategies, roots.environment, roots.state_path.parent)
        if any(contains_root(root, capital) for root in protected):
            raise ValueError("Use a licensed import outside private managed assets")
        raw = read_local_evidence(capital, capital_sha256, "share-event")
        checked_capital_history(raw, build["data_kind"], directory_identities(roots.data, build, require_history=True))
        if needs_cap:
            grant["capital_sha256"] = capital_sha256
        grant["membership_sources"] = sorted(set(grant.get("membership_sources", [])) | {capital_sha256})
    records = daily_records(lake)
    for record in records:
        if record["name"] == name:
            if record["authorization"] != grant:
                raise ValueError("Daily cycle is frozen; choose a new name")
            load_daily_projection(lake, record["dev_snapshot_id"])
            if archive_cap:
                membership_source(roots.data, capital_sha256, verify_only=True)
            return record
    frozen = _materialize(roots.data, lake, build, grant, definition["rule"], references, native)
    if archive_cap:
        archive_membership_locked(lake, raw)
    return publish_daily_cycle(lake, records, name, grant, frozen)


def _visible_members(projection, date, intervals):
    decision = observed_signal_cutoff(date, projection["clock"])
    return [
        {k: v for k, v in row.items() if k != "until"}
        for row in intervals
        if row["exchange"] in projection["open_exchanges"][date]
        and row["effective_from"] <= date and (not row["until"] or date < row["until"])
        and _known(row["available_at"], date, decision)
        and _known(row["listing_announced_at"], date, decision)
    ]


def universe_record(roots: WorkspaceRoots, name: str, cycle_id: str, days, *, strategy_id=None):
    """Operator-only authorization. Check every requested date before reading projections."""
    registry(roots)
    lake = market_lake(roots.data)
    record = next((r for r in daily_records(lake) if r["name"] == name and r["cycle_id"] == cycle_id), None)
    if (not record or "universe_version" not in record["authorization"]
            or record["authorization"].get("strategy_id") != strategy_id
            or not set(days).issubset(record["development"])):
        raise ValueError("No matching Discovery grant")
    return record


def checked_universe(roots: WorkspaceRoots, name: str, cycle_id: str, day, *, strategy_id=None):
    """Trusted host only: check exact entitlement before loading private inputs."""
    record = universe_record(roots, name, cycle_id, [] if day is None else [day], strategy_id=strategy_id)
    lake = market_lake(roots.data)
    grant = record["authorization"]
    rule = read_definition(roots, grant["universe"], grant["universe_version"])["rule"]
    if rule["type"] == "selection" and not day:
        raise ValueError("Selection requires one Discovery date")
    build = read_build_manifest(roots.data, grant["build_id"])
    verify_daily_selection(roots.data, grant["build_id"], daily_selection(build))
    projection = load_daily_projection(lake, record["dev_snapshot_id"])
    if projection["scope"] != "development_universe" or projection["dev_calendar"] != record["development"]:
        raise ValueError("Inconsistent membership grant")
    return grant, rule, build, projection


def selection_evidence(roots, grant, rule, build, projection, update, calculate):
    """Only after checked_universe: resolve both dates on the same grant."""
    if update > calculate or update not in projection["dev_calendar"] or calculate not in projection["dev_calendar"]:
        raise ValueError("Invalid selection lineage")
    _references(roots, rule, build["data_kind"])
    members = _visible_members(projection, update, projection["intervals"])
    references = {key: _visible_members(projection, update, intervals)
                  for key, intervals in projection["references"].items()}
    pipeline = rule.get("pipeline")
    extras = _stage_evidence(roots.data, build, grant, projection, update) if pipeline else {}
    if pipeline and calculate != update:
        extras["calculation"] = {
            "date": calculate,
            "active": {r["symbol"] for r in _visible_members(projection, calculate, projection["intervals"])},
            "references": {key: _visible_members(projection, calculate, intervals)
                           for key, intervals in projection["references"].items()},
        }
    return select_day(roots.data, grant, projection, update, members, rule["steps"], references,
                      pipeline=pipeline, **extras)


def export_universe(roots: WorkspaceRoots, name: str, cycle_id: str, *, day=None, strategy_id=None, include_directory=False):
    """Issue only dated membership evidence after exact authorization."""
    grant, rule, build, projection = checked_universe(roots, name, cycle_id, day, strategy_id=strategy_id)
    days = []
    selected = [day] if day else projection["dev_calendar"]
    if not day and len(selected) * len(projection["intervals"]) > 100_000:
        raise ValueError("Select one Discovery session with --date")
    for date in selected:
        members = _visible_members(projection, date, projection["intervals"])
        details = {}
        if rule["type"] == "selection":
            evidence = selection_evidence(roots, grant, rule, build, projection, date, date)
            candidates = set(evidence["steps"][-1]["members"])
            members = [row for row in members if row["symbol"] in candidates]
            details["selection"] = evidence
        if include_directory:
            count = details.get("selection", {}).get("directory_unknown_count")
            if count is None:
                only = set(rule["symbols"]) if rule["type"] == "fixed" else None
                audit = _stage_evidence(roots.data, build, grant, projection, date, only=only)
                count = audit["directory_unknown_count"]
            details.update(directory_unknown_count=count, membership_type=rule["type"])
        days.append({"date": date, "members": members, "count": len(members), **details})
    return {
        "scope": "development", "data_kind": projection["data_kind"],
        "clock": projection["clock"], "days": days, "quality": "unassessed",
        "directory_basis": projection["directory_basis"], "full_market_verified": False,
    }
