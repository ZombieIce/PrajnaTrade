"""Native ETF cycles: frozen metadata first, protected dates never read."""

import re
from contextlib import contextmanager
from dataclasses import dataclass

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import digest
from prajna_core.data.daily_cycles import (
    CycleProtectionError,
    check_shared_cycle_schedule,
    daily_records,
    native_cycle_index,
    native_daily_records,
    protect_legacy_replay,
    protected_sessions,
)
from prajna_core.data.etf_research_builds import authorize_research_access
from prajna_core.data.etf_research_cycle_plan import checked_calendar, plan_split, scoped_sessions
from prajna_core.data.etf_research_grants import ResearchBuildError, research_grant_lock
from prajna_core.data.market_versions import (
    market_lake,
)
from prajna_core.data.research_cycles import append_cycle
from prajna_core.market.pit import observed_signal_clock
from prajna_core.workspace.setup import previous_overlap_owners, workspace_state_lock

NATIVE_CYCLE = "native_etf_daily_cycle_v1"
_PROJECTION = "native_etf_discovery_reference_v1"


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


def _protect(days, protected):
    if protected.intersection(days):
        raise CycleProtectionError("ETF cycle request overlaps protected sessions")


def _protect_new(data_root, schedule, native, legacy):
    try:
        check_shared_cycle_schedule(schedule, native + legacy)
        protect_legacy_replay(data_root, legacy, schedule["validation"])
    except CycleProtectionError:
        raise CycleProtectionError("ETF cycle request overlaps protected sessions") from None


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
        "scope": _PROJECTION, "data_kind": access.grant["data_kind"], "authorization": authorization,
        "frozen_id": digest({key: schedule[key] for key in ("warmup", "development", "validation")}
                            | {key: authorization[key] for key in ("calendar_sha256", "version_id")}),
        "dev_calendar": dev, "warmup": warmup, "selection": selected,
        "assessment_id": digest({"admitted": admitted, "gaps": gaps}),
        "exploration_only": any(row["grade"] == "L3" for row in admitted),
        "formal_validation_eligible": False, "shadow_eligible": False,
    }


def _current_projection(access, record):
    access.checkpoint()
    expected = _projection_plan(access, record["authorization"], record)
    if record["frozen_id"] != expected["frozen_id"] or record["dev_snapshot_id"] != digest(expected):
        raise ResearchBuildError("ETF cycle projection differs from its frozen reference")
    # The reference is immutable metadata in the single atomic cycle record,
    # not a second cache file (and never materialized market values).
    access.checkpoint()
    document = record["projection_reference"]
    if document != expected:
        raise ResearchBuildError("ETF cycle reference cache does not match current evidence")
    return document


def _overlap(roots, records, auth, kind, validation):
    previous = previous_overlap_owners(roots)
    if previous is None:
        return {"validation_overlap_status": "unknown", "validation_overlap_count": None}
    owners = previous | {auth["workspace_ref"]}
    # Personal research always targets the fixed basket. Synthetic scopes
    # remain exact even when the owner renews a grant after an upgrade.
    exact = set() if kind == "real" else auth.keys() - {"workspace_ref", "grant_id", "build_id"}
    days = set(validation)
    count = sum(
        row["data_kind"] == kind and row["authorization"]["workspace_ref"] in owners
        and all(row["authorization"][key] == auth[key] for key in exact)
        and not days.isdisjoint(row["validation"])
        for row in records
    )
    return {"validation_overlap_status": "known", "validation_overlap_count": count}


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
        "validation_overlap_status": record["validation_overlap_status"],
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
    # Market → grant → setup (same suffix as revocation). Pin the verified
    # generation through publication, retaining the final deadline check.
    with legacy_v1.writer_lock(lake), research_grant_lock(roots), workspace_state_lock(roots):
        access.checkpoint()
        directory = native_cycle_index(lake)
        records = native_daily_records(lake, before_read=access.checkpoint)
        legacy = daily_records(lake)
        protected = protected_sessions(records + legacy)
        same_name = next((r for r in records if r["name"] == args.name
                          and r["authorization"]["workspace_ref"] == auth["workspace_ref"]), None)
        if same_name is not None and same_name["authorization"] != auth:
            raise ResearchBuildError("ETF cycle name is already frozen")
        alias = same_name or next((r for r in records if r["authorization"] == auth), None)
        if alias is not None:
            _protect(alias["warmup"] + alias["development"], protected)
            document = _current_projection(access, alias)
            if same_name is not None:
                if "validation_overlap_status" not in same_name:
                    # Legacy v1 totals used the grant generation. Correct the
                    # operator view only, never the immutable packet or its ID.
                    prior = records[:records.index(same_name)]
                    summary = _overlap(roots, prior, auth, same_name["data_kind"], same_name["validation"])
                    access.checkpoint()
                    return _cycle_report(same_name | summary)
                return _cycle_report(same_name)
            schedule = {key: alias[key] for key in ("warmup", "development", "validation")}
            _protect_new(roots.data, schedule, records, legacy)
        else:
            schedule = _schedule(access, auth, records, protected)
            if schedule["status"] != "planned":
                access.checkpoint()
                return {"scope": NATIVE_CYCLE, "data_kind": access.grant["data_kind"], **schedule}
            _protect_new(roots.data, schedule, records, legacy)
            document = _projection_plan(access, auth, schedule)
        snapshot = digest(document)
        overlap = _overlap(roots, records, auth, access.grant["data_kind"], schedule["validation"])
        record = append_cycle(directory, records, {
            **{key: schedule[key] for key in ("warmup", "development", "validation")},
            "scope": NATIVE_CYCLE, "status": "recorded", "name": args.name, "data_kind": access.grant["data_kind"],
            "authorization": auth, "dev_snapshot_id": snapshot, "frozen_id": document["frozen_id"],
            "projection_reference": document,
            "previous_cycle_id": records[-1]["cycle_id"] if records else None,
            **overlap, "exploration_only": document["exploration_only"],
            "formal_validation_eligible": False, "shadow_eligible": False,
        }, before_write=access.checkpoint)
        return _cycle_report(record)


@dataclass(frozen=True)
class NativeETFDiscovery:
    """Operator-held, current grant under the cycle and authorization locks."""

    _access: object
    _record: dict
    _selection: dict

    @property
    def metadata(self):
        record = self._record
        auth = record["authorization"]
        return {
            "cycle_id": record["cycle_id"], "frozen_id": record["frozen_id"], "data_kind": record["data_kind"],
            "purpose": auth["purpose"], "build_id": auth["build_id"], "version_id": auth["version_id"],
            "clock": auth["clock"], "dev_calendar": record["development"], "warmup": record["warmup"],
            "dev_snapshot_id": record["dev_snapshot_id"], "evidence_plan_id": auth["evidence_plan_id"],
            "calendar_sha256": auth["calendar_sha256"], "selection": self._selection,
        }

    def checkpoint(self):
        self._access.checkpoint()

    def _plan(self, **selection):
        record = self._record
        days = record["warmup"] + record["development"]
        narrowed = self._access.selection(self._selection, **selection)
        document = _current_projection(self._access, record)
        admitted, gaps = _assessment(self._access, narrowed, set(days))
        objects = self._access.eligible_objects(admitted)
        return narrowed, document, admitted, gaps, objects

    def evidence(self, **selection):
        _, document, admitted, gaps, _ = self._plan(**selection)
        return {
            "evidence_id": digest({"admitted": admitted, "gaps": gaps}),
            "exploration_only": document["exploration_only"],
        }

    def observations(self, **selection):
        narrowed, document, _, gaps, objects = self._plan(**selection)
        values = self._access.materialize(objects)
        report = self.metadata
        return {
            "scope": "native_etf_discovery_projection_v1", "status": "completed",
            "data_kind": report["data_kind"],
            **{key: report[key] for key in ("cycle_id", "frozen_id", "purpose", "build_id", "version_id", "clock")},
            **{key: [day for day in report[key] if narrowed["start"] <= day <= narrowed["end"]]
               for key in ("dev_calendar", "warmup")},
            "exploration_only": document["exploration_only"], "selection": narrowed,
            "formal_validation_eligible": False, "shadow_eligible": False,
            "observations": sorted(values, key=lambda item: (item["session"], item["symbol"], item["field"])),
            "gaps": gaps,
        }


@contextmanager
def native_etf_discovery(roots, name, cycle_id, research_grant, *, consumer_deadline=None, allow_real_prices=False):
    _check_name(name)
    access = authorize_research_access(roots, research_grant, consumer_deadline=consumer_deadline)
    if access.grant["data_kind"] == "real" and allow_real_prices is not True:
        raise ResearchBuildError("This consumer does not support personal ETF price exploration")
    lake = market_lake(roots.data)
    # The market lock keeps new protection declarations from racing the
    # verified bounds. Individual owner/source liveness is checked per open.
    with legacy_v1.writer_lock(lake), research_grant_lock(roots):
        access.checkpoint()
        records = native_daily_records(lake, before_read=access.checkpoint)
        record = next((r for r in records if r["name"] == name and r["cycle_id"] == cycle_id
                       and r["authorization"]["workspace_ref"] == access.grant["workspace_ref"]
                       and r["authorization"]["grant_id"] == access.key), None)
        if record is None or record["scope"] != NATIVE_CYCLE or record["data_kind"] != access.grant["data_kind"]:
            raise ResearchBuildError("No ETF cycle with this exact current authority")
        auth = record["authorization"]
        manifest = access.read_build(auth["build_id"], cycle_reference=True)
        selected = access.selection(manifest["selection"], **auth["selection"])
        if auth != _authorization(access, manifest, auth["build_id"], selected, len(record["warmup"])):
            raise ResearchBuildError("ETF cycle authorization no longer matches its Build")
        days = record["warmup"] + record["development"]
        _protect(days, protected_sessions(records + daily_records(lake)))
        yield NativeETFDiscovery(access, record, _discovery_bounds(selected, days))


def project_native_etf_cycle(roots, args, selection):
    _check_name(args.name)
    if args.label_from is not None or args.horizon is not None:
        raise ResearchBuildError("Native ETF Discovery projections do not issue label windows")
    with native_etf_discovery(roots, args.name, args.cycle, args.research_grant, allow_real_prices=True) as view:
        return view.observations(**selection)
