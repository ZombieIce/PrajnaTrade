"""Bind definitions to a calendar grant, never a quote union or strategy."""

import re
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.daily_builds import (
    daily_selection,
    read_build_manifest,
    verify_daily_selection,
)
from prajna_core.data.daily_cycles import daily_records, publish_daily_cycle
from prajna_core.data.development import research_cut
from prajna_core.data.market_versions import (
    archive_daily_projection,
    load_daily_projection,
    market_lake,
    membership_source,
    read_market_version,
)
from prajna_core.data.membership import load_snapshots
from prajna_core.market.pit import available_by, observed_signal_clock, observed_signal_cutoff
from prajna_core.universe.definitions import read_definition, registry
from prajna_core.universe.history import history_rows
from prajna_core.universe.selection import select_day
from prajna_core.workspace.roots import WorkspaceRoots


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
                raise ValueError("Membership identity outside authorized Build")
            if (entry["effective_from"] < row["listing"] or
                    (row["delisting"] and entry["effective_from"] >= row["delisting"])):
                raise ValueError("Membership starts outside listed interval")
            yield entry
        return
    if rule["type"] == "fixed":
        selected = rule["symbols"]
        if not set(selected) <= by_symbol.keys():
            raise ValueError("Fixed identity outside authorized Build")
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


def _materialize(data: Path, lake, build, grant, rule, references):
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


def _references(roots, steps, data_kind):
    result = {}
    for step in steps:
        if "universe" not in step:
            continue
        ref = read_definition(roots, step["universe"], step["version"])["rule"]
        if ref["type"] not in ("history", "fixed", "market") or ref.get("data_kind", data_kind) != data_kind:
            raise ValueError("Expected a compatible base membership definition")
        result[step["version"]] = ref
    return result


def bind_universe(roots: WorkspaceRoots, universe, version, name, build_id, signal_cutoff="15:31"):
    """Trusted operator freezes a membership-only grant, no daily field entitlement."""
    if not re.fullmatch("[a-z][a-z0-9_-]{0,63}", name):
        raise ValueError("Invalid cycle name")
    definition = read_definition(roots, universe, version)
    clock = observed_signal_clock({"signal_cutoff": signal_cutoff})
    build = read_build_manifest(roots.data, build_id)
    selection = daily_selection(build)
    verify_daily_selection(roots.data, build_id, selection)
    grant = {
        "universe_version": version, "universe": universe, "build_id": build_id,
        "selection": {**selection, "fields": []}, "clock": clock,
    }
    if definition["rule"]["type"] == "history":
        if definition["rule"]["data_kind"] != build["data_kind"]:
            raise ValueError("Membership and Build data kinds differ")
        grant["membership_source"] = definition["rule"]["sha256"]
    references = {}
    if definition["rule"]["type"] == "selection":
        steps = definition["rule"]["steps"]
        references = _references(roots, steps, build["data_kind"])
        snapshots = {step["snapshots"] for step in steps if "snapshots" in step}
        for identity in snapshots:
            load_snapshots(roots.data, identity, build["data_kind"])
        histories = {ref["sha256"] for ref in references.values() if ref["type"] == "history"}
        grant["membership_sources"] = sorted(histories | snapshots)
        explicit = {step["field"] for step in steps if "field" in step}
        if not explicit.issubset(build["fields"]):
            raise ValueError("Condition outside authorized Build")
        flags = set().union(*(step.get("exclude", []) for step in steps))
        grant["selection"]["fields"] = sorted(explicit | flags.intersection(build["fields"]))
    lake = market_lake(roots.data)
    with legacy_v1.writer_lock(lake):
        records = daily_records(lake)
        for record in records:
            if record["name"] == name:
                if record["authorization"] != grant:
                    raise ValueError("Daily cycle is frozen; choose a new name")
                load_daily_projection(lake, record["dev_snapshot_id"])
                return record
        frozen = _materialize(roots.data, lake, build, grant, definition["rule"], references)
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


def export_universe(roots: WorkspaceRoots, name: str, cycle_id: str, *, day=None):
    """Resolve an exact grant before any projection read. Never return metadata or paths."""
    registry(roots)
    lake = market_lake(roots.data)
    record = next((r for r in daily_records(lake) if r["name"] == name and r["cycle_id"] == cycle_id), None)
    if (not record or "universe_version" not in record["authorization"]
            or (day is not None and day not in record["development"])):
        raise ValueError("No matching Discovery grant")
    grant = record["authorization"]
    rule = read_definition(roots, grant["universe"], grant["universe_version"])["rule"]
    if rule["type"] == "selection" and not day:
        raise ValueError("Selection requires one Discovery date")
    build = read_build_manifest(roots.data, grant["build_id"])
    verify_daily_selection(roots.data, grant["build_id"], daily_selection(build))
    projection = load_daily_projection(lake, record["dev_snapshot_id"])
    if projection["scope"] != "development_universe" or projection["dev_calendar"] != record["development"]:
        raise ValueError("Inconsistent membership grant")
    days = []
    selected = [day] if day else projection["dev_calendar"]
    if not day and len(selected) * len(projection["intervals"]) > 100_000:
        raise ValueError("Select one Discovery session with --date")
    for date in selected:
        members = _visible_members(projection, date, projection["intervals"])
        details = {}
        if rule["type"] == "selection":
            _references(roots, rule["steps"], build["data_kind"])
            references = {key: _visible_members(projection, date, intervals)
                          for key, intervals in projection["references"].items()}
            evidence = select_day(roots.data, grant, projection, date, members, rule["steps"], references)
            candidates = set(evidence["steps"][-1]["members"])
            members = [row for row in members if row["symbol"] in candidates]
            details["selection"] = evidence
        days.append({"date": date, "members": members, "count": len(members), **details})
    return {
        "scope": "development", "data_kind": projection["data_kind"],
        "clock": projection["clock"], "days": days, "quality": "unassessed",
        "directory_basis": projection["directory_basis"], "full_market_verified": False,
    }
