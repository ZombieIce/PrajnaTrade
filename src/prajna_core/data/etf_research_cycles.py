"""Native synthetic ETF cycles: frozen metadata first, protected dates never read."""

import re

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import digest
from prajna_core.data.daily_cycles import daily_records
from prajna_core.data.etf_research_builds import authorize_research_access
from prajna_core.data.etf_research_cycle_plan import checked_calendar, plan_split, scoped_sessions
from prajna_core.data.etf_research_grants import ResearchBuildError
from prajna_core.data.market_versions import (
    archive_daily_projection,
    load_daily_projection,
    market_lake,
)
from prajna_core.data.research_cycles import append_cycle, read_cycle_index
from prajna_core.market.pit import observed_signal_clock
from prajna_core.workspace.upgrade import safe_directory

NATIVE_CYCLE = "native_etf_daily_cycle_v1"
_PROJECTION = "native_etf_discovery_reference_v1"


def _index(lake):
    path = lake / "daily_cycles" / "native-etf"
    safe_directory(path)
    return path


def _check_name(name):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
        raise ResearchBuildError("Expected a lower-case ETF cycle name")


def _authorization(access, manifest, build_id, selection, warmup):
    if selection["symbols"] != access.stored["plan"]["etf_symbols"]:
        raise ResearchBuildError("A native ETF cycle requires all three fixed basket symbols")
    return {
        "build_id": build_id, "version_id": manifest["version_id"], "grant_id": access.key,
        "workspace_ref": access.grant["workspace_ref"], "purpose": manifest["purpose"],
        "calendar_sha256": manifest["calendar_sha256"], "evidence_plan_id": manifest["evidence_plan_id"],
        "selection": selection, "warmup_sessions": warmup, "clock": observed_signal_clock(),
        "allow_l3": manifest["allow_l3"],
    }


def _axis(auth):
    selection = auth["selection"]
    return (auth["workspace_ref"], auth["version_id"], selection["start"], selection["end"], selection["as_of"])


def _protected(records):
    return {day for record in records for day in record["validation"]}


def _protect(days, protected):
    if protected.intersection(days):
        raise ResearchBuildError("ETF cycle request overlaps protected sessions")


def _admitted_for_day(access, selection, day, protected):
    _protect((day,), protected)
    admitted, _ = access.assess({**selection, "start": day, "end": day})
    return {(row["symbol"], row["field"]) for row in admitted}


def _schedule(access, auth, records, protected):
    selected = auth["selection"]
    warmup = auth["warmup_sessions"]
    required = {(symbol, field) for symbol in selected["symbols"] for field in selected["fields"]}
    previous = next((r for r in records if _axis(r["authorization"]) == _axis(auth)), None)

    def eligible(day):
        return _admitted_for_day(access, selected, day, protected)

    if previous is not None:
        # Changed fields/purpose may reuse a known split under their own
        # current grant, but may not choose a new anchor or move a boundary.
        if warmup != len(previous["warmup"]):
            raise ResearchBuildError("ETF cycle dates and warmup are already frozen")
        first = previous["warmup"] + previous["development"][:1]
        missing = [
            {"session": day, "missing": [{"symbol": s, "field": f} for s, f in sorted(required - found)]}
            for day in first if (found := eligible(day)) != required
        ]
        if missing:
            return {"status": "partial", "reason": "frozen_anchor_evidence_unavailable", "blocking": missing}
        return {key: previous[key] for key in ("warmup", "development", "validation")} | {"status": "planned"}
    calendar = checked_calendar(access.stored, access.headers)
    days = scoped_sessions(calendar, selected)
    return plan_split(days, required, warmup=warmup, eligible=eligible)


def _discovery_bounds(selected, days):
    return {**selected, "start": days[0], "end": days[-1]}


def _assessment(access, selected, allowed):
    admitted, gaps = access.assess(selected)
    if any(row["session"] not in allowed for row in admitted + gaps):
        raise ResearchBuildError("ETF projection left its frozen Discovery scope")
    return admitted, gaps


def _projection_plan(access, authorization, schedule):
    warmup, dev = schedule["warmup"], schedule["development"]
    days = warmup + dev
    selected = _discovery_bounds(authorization["selection"], days)
    admitted, gaps = _assessment(access, selected, set(days))
    access.eligible_objects(admitted)  # Prove physical closure without opening any object.
    return {
        "scope": _PROJECTION, "data_kind": "synthetic", "authorization": authorization,
        "frozen_id": digest({key: schedule[key] for key in ("warmup", "development", "validation")}
                            | {key: authorization[key] for key in ("calendar_sha256", "version_id")}),
        "dev_calendar": dev, "warmup": warmup, "selection": selected,
        "assessment_id": digest({"admitted": admitted, "gaps": gaps}),
        "exploration_only": any(row["grade"] == "L3" for row in admitted),
        "formal_validation_eligible": False, "shadow_eligible": False,
    }


def _current_projection(lake, access, record):
    access.checkpoint()
    expected = _projection_plan(access, record["authorization"], record)
    if record["frozen_id"] != expected["frozen_id"] or record["dev_snapshot_id"] != digest(expected):
        raise ResearchBuildError("ETF cycle projection differs from its frozen reference")
    document = load_daily_projection(lake, record["dev_snapshot_id"])
    access.checkpoint()
    if document != expected:
        raise ResearchBuildError("ETF cycle reference cache does not match current evidence")
    return document


def _cycle_report(record):
    # Never return internal chain IDs, other cycle IDs or protected dates.
    days = record["validation"]
    return {
        **{key: record[key] for key in ("scope", "status", "name", "cycle_id", "data_kind", "frozen_id",
                                        "dev_snapshot_id", "warmup", "development", "exploration_only",
                                        "formal_validation_eligible", "shadow_eligible")},
        "build_id": record["authorization"]["build_id"], "purpose": record["authorization"]["purpose"],
        "validation_boundary": {"start": days[0], "end": days[-1], "sessions": len(days)},
        "validation_overlap_count": record["validation_overlap_count"],
    }


def freeze_native_etf_cycle(roots, args, selection):
    _check_name(args.name)
    warmup = 0 if args.warmup is None else args.warmup
    if warmup < 0 or args.signal_cutoff not in (None, "15:31"):
        raise ResearchBuildError("Native ETF cycles require the original Shanghai 15:31 boundary and nonnegative warmup")
    access = authorize_research_access(roots, args.research_grant)
    manifest = access.read_build(args.build, cycle_reference=True)
    selected = access.selection(manifest["selection"], **selection)
    auth = _authorization(access, manifest, args.build, selected, warmup)
    lake = market_lake(roots.data)
    with legacy_v1.writer_lock(lake):
        access.checkpoint()
        directory = _index(lake)
        records = read_cycle_index(directory)
        protected = _protected(records + daily_records(lake))
        same_name = next((r for r in records if r["name"] == args.name
                          and r["authorization"]["workspace_ref"] == auth["workspace_ref"]), None)
        if same_name is not None and same_name["authorization"] != auth:
            raise ResearchBuildError("ETF cycle name is already frozen")
        alias = same_name or next((r for r in records if r["authorization"] == auth), None)
        if alias is not None:
            _protect(alias["warmup"] + alias["development"], protected)
            document = _current_projection(lake, access, alias)
            if same_name is not None:
                return _cycle_report(same_name)
            schedule = {key: alias[key] for key in ("warmup", "development", "validation")}
        else:
            schedule = _schedule(access, auth, records, protected)
            if schedule["status"] != "planned":
                access.checkpoint()
                return {"scope": NATIVE_CYCLE, "data_kind": "synthetic", **schedule}
            _protect(schedule["warmup"] + schedule["development"], protected)
            document = _projection_plan(access, auth, schedule)
        access.checkpoint()
        snapshot = archive_daily_projection(lake, document)
        access.checkpoint()
        validation = schedule["validation"]
        overlap_count = sum(r["authorization"]["grant_id"] == access.key
                            and bool(set(r["validation"]).intersection(validation)) for r in records)
        record = append_cycle(directory, records, {
            **{key: schedule[key] for key in ("warmup", "development", "validation")},
            "scope": NATIVE_CYCLE, "status": "recorded", "name": args.name, "data_kind": "synthetic",
            "authorization": auth, "dev_snapshot_id": snapshot, "frozen_id": document["frozen_id"],
            "previous_cycle_id": records[-1]["cycle_id"] if records else None,
            "validation_overlap_count": overlap_count, "exploration_only": document["exploration_only"],
            "formal_validation_eligible": False, "shadow_eligible": False,
        })
        return _cycle_report(record)


def project_native_etf_cycle(roots, args, selection):
    _check_name(args.name)
    if args.label_from is not None or args.horizon is not None:
        raise ResearchBuildError("Native ETF Discovery projections do not issue label windows")
    access = authorize_research_access(roots, args.research_grant)
    lake = market_lake(roots.data)
    # The market lock keeps new protection declarations from racing the
    # verified bounds. Individual owner/source liveness is checked per open.
    with legacy_v1.writer_lock(lake):
        access.checkpoint()
        records = read_cycle_index(_index(lake))
        record = next((r for r in records if r["name"] == args.name and r["cycle_id"] == args.cycle
                       and r["authorization"]["workspace_ref"] == access.grant["workspace_ref"]
                       and r["authorization"]["grant_id"] == access.key), None)
        if record is None or record["scope"] != NATIVE_CYCLE:
            raise ResearchBuildError("No ETF cycle with this exact current authority")
        auth = record["authorization"]
        manifest = access.read_build(auth["build_id"], cycle_reference=True)
        selected = access.selection(manifest["selection"], **auth["selection"])
        if auth != _authorization(access, manifest, auth["build_id"], selected, len(record["warmup"])):
            raise ResearchBuildError("ETF cycle authorization no longer matches its Build")
        days = record["warmup"] + record["development"]
        _protect(days, _protected(records + daily_records(lake)))
        narrowed = access.selection(_discovery_bounds(selected, days), **selection)
        document = _current_projection(lake, access, record)
        admitted, gaps = _assessment(access, narrowed, set(days))
        values = access.materialize(access.eligible_objects(admitted))
        return {
            "scope": "native_etf_discovery_projection_v1", "status": "completed", "data_kind": "synthetic",
            "cycle_id": record["cycle_id"], "frozen_id": record["frozen_id"], "purpose": auth["purpose"],
            "build_id": auth["build_id"], "version_id": auth["version_id"], "clock": auth["clock"],
            "dev_calendar": [day for day in record["development"] if narrowed["start"] <= day <= narrowed["end"]],
            "warmup": [day for day in record["warmup"] if narrowed["start"] <= day <= narrowed["end"]],
            "exploration_only": document["exploration_only"], "selection": narrowed,
            "formal_validation_eligible": False, "shadow_eligible": False,
            "observations": sorted(values, key=lambda item: (item["session"], item["symbol"], item["field"])),
            "gaps": gaps,
        }
