"""Native ETF cycles: frozen metadata first, protected dates never read."""

import re
from contextlib import contextmanager
from dataclasses import dataclass, replace

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_builds import read_build_manifest
from prajna_core.data.daily_cycles import (
    check_shared_cycle_schedule,
    daily_records,
    protect_legacy_replay,
    protected_sessions,
)
from prajna_core.data.etf_basket_windows import inherited_sessions
from prajna_core.data.etf_events import session_issue, share_events
from prajna_core.data.etf_research_builds import (
    authorize_research_access,
    check_legacy_research_grant,
)
from prajna_core.data.etf_research_cycle_plan import checked_calendar, plan_split, scoped_sessions
from prajna_core.data.etf_research_grants import (
    ResearchBuildError,
    grant_expiry,
    prior_development_grant,
    research_grant_lock,
    verify_prior_grant,
)
from prajna_core.data.etf_volume_projection import NativeETFVolumeDiscovery
from prajna_core.data.market_versions import (
    market_lake,
)
from prajna_core.data.native_cycle_guard import (
    PERSONAL_DATASET_CYCLE,
    native_cycle_index,
    shared_native_cycle_records,
)
from prajna_core.data.native_cycle_guard import CycleProtectionError as CycleProtectionError
from prajna_core.data.research_cycles import append_cycle
from prajna_core.market.pit import observed_signal_clock
from prajna_core.workspace.setup import (
    owner_workspace_reference,
    portfolio_boundary_owner_candidates,
    previous_overlap_owners,
    previous_portfolio_owners,
    workspace_state_lock,
)

NATIVE_CYCLE = "native_etf_daily_cycle_v1"
_PROJECTION = "native_etf_discovery_reference_v1"
_DISCOVERY_FIELDS = {"etf_close", "etf_open", "suspended"}
_FLAGS = {digest({"value": value, "unit": "flag"}): value for value in (False, True)}


def _check_name(name):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", name):
        raise ResearchBuildError("Expected a lower-case ETF cycle name")


def _authorization(access, manifest, build_id, selection, warmup, inherit_cycle=None):
    if (not selection["symbols"] or (selection["symbols"] != access.stored["plan"]["etf_symbols"]
            and not (inherit_cycle and access.grant["purpose"] == "historical_discovery"
                     and set(selection["symbols"]) <= set(access.grant["selection"]["symbols"])))):
        raise ResearchBuildError("A native ETF cycle requires all authorized basket symbols")
    return {
        "build_id": build_id, "version_id": manifest["version_id"], "grant_id": access.key,
        "workspace_ref": access.grant["workspace_ref"], "purpose": manifest["purpose"],
        "calendar_sha256": manifest["calendar_sha256"], "evidence_plan_id": manifest["evidence_plan_id"],
        "selection": selection, "warmup_sessions": warmup, "clock": observed_signal_clock(),
        "allow_l3": manifest["allow_l3"],
        **({"inherit_cycle": sha256_text(inherit_cycle, "original cycle")} if inherit_cycle is not None else {}),
    }


def _axis(auth):
    selection = auth["selection"]
    return (auth["workspace_ref"], auth["version_id"], selection["start"], selection["end"], selection["as_of"],
            tuple(selection["symbols"]))


def _protect(days, protected):
    if protected.intersection(days):
        raise CycleProtectionError("ETF cycle request overlaps protected sessions")


def _protect_new(data_root, schedule, native, legacy):
    try:
        check_shared_cycle_schedule(schedule, native + legacy)
        protect_legacy_replay(data_root, legacy, schedule["validation"])
    except CycleProtectionError:
        raise CycleProtectionError("ETF cycle request overlaps protected sessions") from None


def _session_state(cells, event, has_previous):
    # Use only previously admitted flag fingerprints; do not open partitions,
    # infer a value from an absent status or count a mark as a price field.
    issue = session_issue(
        has_open="etf_open" in cells, has_close="etf_close" in cells,
        suspended=_FLAGS.get(cells.get("suspended")), has_previous=has_previous, event=event,
    )
    return issue, issue in (None, "confirmed_halt", "missing_open")


def _require_boundary_source(access, auth, records, *, reopening=False):
    """A coincident cut cannot substitute for verified provenance after upgrade."""
    if "inherit_cycle" in auth:
        return
    if "date_view" in access.stored["plan"]:
        raise CycleProtectionError("An ETF date view requires the original Discovery cut")
    if not records:
        return
    selected = auth["selection"]
    previous = previous_overlap_owners(access.roots)
    owners = {auth["workspace_ref"]} | (previous or set())
    if access.portfolio and previous is None:
        owners.update(previous_portfolio_owners(access.roots))
    for record in records:
        prior = record["authorization"]
        other = prior["selection"]
        if (record["data_kind"] != access.grant["data_kind"]
                or ((reopening or previous is not None) and prior["workspace_ref"] not in owners)
                or selected["start"] > other["end"] or other["start"] > selected["end"]):
            continue
        if selected == other and prior["workspace_ref"] in owners:
            # This exact basket was valid before later extensions. An
            # independently issued grant may still use it after an upgrade.
            return
        if other["symbols"] != selected["symbols"] and not set(other["symbols"]).isdisjoint(selected["symbols"]):
            raise CycleProtectionError("An overlapping ETF basket needs an explicit source cycle")


def _with_boundary_authority(access, source):
    # Both independently issued grants must remain current through read/write,
    # including consumer checkpoints after the cycle context has been opened.
    expiry = grant_expiry(source.grant)
    deadlines = (access.consumer_deadline, source.consumer_deadline, source.deadline, expiry)
    return replace(access, consumer_deadline=min((d for d in deadlines if d is not None), default=None),
                   boundary_authority=source)


def _boundary(access, auth, records, protected):
    """Verify original custody, not a transfer of the original grant to the expanded basket."""
    original = next((r for r in records if r["cycle_id"] == auth["inherit_cycle"]), None)
    if original is None or (not access.portfolio and previous_overlap_owners(access.roots) is None):
        raise CycleProtectionError("Cannot verify the requested ETF boundary")
    prior = original["authorization"]
    old, new = prior["selection"], auth["selection"]
    owners = {auth["workspace_ref"]}
    if access.portfolio:
        owners.update(portfolio_boundary_owner_candidates(access.roots))
    if (original["scope"] != NATIVE_CYCLE or original["data_kind"] != access.grant["data_kind"]
            or prior["workspace_ref"] not in owners or prior["purpose"] != auth["purpose"]
            or old == new and prior["version_id"] == auth["version_id"]
            or auth["warmup_sessions"] < len(original["warmup"])):
        raise CycleProtectionError("Incompatible ETF boundary source")
    # Workspace generations nominate an owner only. The original exact
    # grant and Build below still independently prove this frozen boundary.
    source = authorize_research_access(access.roots, prior["grant_id"], portfolio=access.portfolio)
    manifest = source.read_build(prior["build_id"], cycle_reference=True)
    selected = source.selection(manifest["selection"], **old)
    if prior != _authorization(source, manifest, prior["build_id"], selected, len(original["warmup"]),
                               prior.get("inherit_cycle")):
        raise CycleProtectionError("Inconsistent original ETF history")
    # A new handoff must share the original physical references for common members.
    # A new suffix or additional members need not belong to the old version.
    linked = set(source.stored["plan"]["etf_symbols"]) & set(access.stored["plan"]["etf_symbols"])
    required = {s["version_id"] for s in source.stored["shards"] if linked.intersection(s["securities"])
                and source.headers[s["version_id"]]["interval"]["end"] >= new["start"]
                and source.headers[s["version_id"]]["interval"]["start"] <= new["end"]}
    if not required or not required <= set(access.stored["plan"]["versions"]):
        raise CycleProtectionError("Inconsistent original ETF versions")
    approved = original["warmup"] + original["development"]
    reserved = original["validation"]
    _protect(approved, protected)
    if "inherit_cycle" in prior:
        # Only preceding records may be ancestors. This also bounds recursion
        # and rejects cycles or substitutions of subsequently written records.
        available, protected_cut, source = _boundary(source, prior, records[:records.index(original)], protected)
        if not approved or approved != available[-len(approved):] or reserved != protected_cut:
            raise CycleProtectionError("Inherited ETF boundary differs from its source")
        # A later listing in the parent did not revoke already-open root dates.
        # A subset can price these using its *own* current grant and holdings.
        approved = available
    _current_projection(source, original)
    original_calendar = checked_calendar(source.stored, source.headers)
    current_calendar = checked_calendar(access.stored, access.headers)
    admitted = inherited_sessions(original_calendar, current_calendar, approved, new)
    source.checkpoint()
    return admitted, reserved, _with_boundary_authority(access, source)


def _verify_inheritance(access, record, records, protected):
    auth = record["authorization"]
    if "inherit_cycle" not in auth:
        return access
    allowed, reserved, access = _boundary(access, auth, records, protected)
    days = record["warmup"] + record["development"]
    if (not days or days != allowed[-len(days):] or record["validation"] != reserved):
        raise CycleProtectionError("Inherited ETF boundary differs from its source")
    access.checkpoint()
    return access


def _exact_renewal(access, auth, records, protected, *, allow_upgrade, renew_from=None):
    if "inherit_cycle" in auth:
        if renew_from is not None:
            raise CycleProtectionError("An inherited ETF cut requires its exact original binding")
        return None
    owners = {auth["workspace_ref"]}
    if allow_upgrade and records and auth["purpose"] == "historical_discovery":
        lineage = previous_overlap_owners(access.roots)
        if access.portfolio and lineage is None:
            lineage = previous_portfolio_owners(access.roots)
        if lineage is None:
            raise CycleProtectionError("Cannot prove original ETF workspace lineage")
        owners.update(lineage)
    exact = auth.keys() - {"build_id", "grant_id", "warmup_sessions", "workspace_ref"}
    previous = next((r for r in reversed(records) if r["data_kind"] == access.grant["data_kind"]
                     and (renew_from is None or r["cycle_id"] == renew_from)
                     and r["authorization"]["workspace_ref"] in owners
                     and r["authorization"]["grant_id"] != access.key
                     and set(r["authorization"]) == set(auth)
                     and all(r["authorization"][k] == auth[k] for k in exact)), None)
    if previous is None:
        if renew_from is not None:
            raise CycleProtectionError("The selected ETF renewal source could not be verified")
        # Don't use an unverified match as evidence that the cut is new.
        if access.portfolio and previous_overlap_owners(access.roots) is None and any(
            r["data_kind"] == access.grant["data_kind"] and set(r["authorization"]) == set(auth)
            and all(r["authorization"][k] == auth[k] for k in exact)
            for r in records
        ):
            raise CycleProtectionError("Cannot prove original ETF workspace lineage")
        return None
    prior = previous["authorization"]
    _require_boundary_source(access, prior, records[:records.index(previous)], reopening=access.portfolio)
    if auth["purpose"] == "historical_discovery":
        # Only the current grant authorizes evidence checks. A former grant's
        # expiry doesn't move the cut or entitle anyone to use its old Build.
        verify_prior_grant(access.roots, prior["grant_id"], prior["workspace_ref"], access.grant)
        reference = access.manifest(auth["selection"], cycle_reference=True)
        reference.update(grant_id=prior["grant_id"], workspace_ref=prior["workspace_ref"])
        if (digest(reference) != prior["build_id"]
                or read_build_manifest(access.roots.data, prior["build_id"]) != reference
                or prior["warmup_sessions"] != len(previous["warmup"]) or previous["scope"] != NATIVE_CYCLE):
            raise ResearchBuildError("Inconsistent frozen ETF renewal source")
        _protect(previous["warmup"] + previous["development"], protected)
        _current_projection(access, previous)
        return previous, access
    source = authorize_research_access(access.roots, prior["grant_id"])
    lifetime = {"issued_at", "expires_at"}
    if source.grant.keys() != access.grant.keys() or any(
        source.grant[k] != access.grant[k] for k in access.grant.keys() - lifetime
    ):
        raise ResearchBuildError("ETF grant renewal does not match the exact original authority")
    reference = source.read_build(prior["build_id"], cycle_reference=True)
    if prior != _authorization(source, reference, prior["build_id"], auth["selection"], len(previous["warmup"])):
        raise ResearchBuildError("Inconsistent frozen ETF renewal source")
    _protect(previous["warmup"] + previous["development"], protected)
    _current_projection(source, previous)
    return previous, _with_boundary_authority(access, source)


def _new_cycle_plan(access, auth, records, protected, *, allow_renewal, renew_from=None, split=None):
    if access.portfolio and auth["workspace_ref"] != owner_workspace_reference(access.roots):
        raise CycleProtectionError("A prior ETF grant can only reopen its original frozen study")
    renewed = _exact_renewal(access, auth, records, protected, allow_upgrade=allow_renewal, renew_from=renew_from)
    if renewed is not None:
        if split:
            raise CycleProtectionError("A new split cannot replace an existing ETF renewal boundary")
        previous, access = renewed
        original_warmup = len(previous["warmup"])
        if not allow_renewal and auth["warmup_sessions"] != original_warmup:
            raise ResearchBuildError("ETF cycle dates and warmup are already frozen")
        auth = {**auth, "warmup_sessions": original_warmup}
        schedule = {k: previous[k] for k in ("warmup", "development", "validation")}
        return access, auth, {**schedule, "status": "planned"}, True
    _require_boundary_source(access, auth, records)
    boundary = None
    if "inherit_cycle" in auth:
        days, reserved, access = _boundary(access, auth, records, protected)
        boundary = (days, reserved)
    return access, auth, _schedule(access, auth, records, protected, boundary=boundary, split=split), False


def _schedule(access, auth, records, protected, *, boundary=None, split=None):
    selected = auth["selection"]
    warmup = auth["warmup_sessions"]
    required = {(symbol, field) for symbol in selected["symbols"] for field in selected["fields"]}
    previous = next((r for r in records if _axis(r["authorization"]) == _axis(auth)), None)
    if split and (previous is not None or boundary is not None):
        raise CycleProtectionError("A new split cannot replace a frozen ETF boundary")

    def admitted(day):
        _protect((day,), protected)
        rows, _ = access.assess({**selected, "start": day, "end": day})
        return rows

    def eligible(day):
        return {(row["symbol"], row["field"]) for row in admitted(day)}

    uses_marks = auth["purpose"] == "historical_discovery" and set(selected["fields"]) == _DISCOVERY_FIELDS
    evidence = native_etf_planning_evidence(admitted, selected["symbols"], access.grant["data_kind"],
                                           uses_marks=uses_marks)

    if boundary is not None and previous is None:
        days, reserved = boundary
        return plan_split(days, required, warmup=warmup, evidence=evidence, inherited_validation=reserved)
    if previous is not None:
        if previous["authorization"].get("inherit_cycle") != auth.get("inherit_cycle"):
            raise CycleProtectionError("ETF boundary source already pinned")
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
    return plan_split(days, required, warmup=warmup, evidence=evidence, **(split or {}))


def _discovery_bounds(selected, days):
    return {**selected, "start": days[0], "end": days[-1]}


def _assessment(access, selected, allowed):
    admitted, gaps = access.assess(selected)
    if any(row["session"] not in allowed for row in admitted + gaps):
        raise ResearchBuildError("ETF projection left its frozen Discovery scope")
    return admitted, gaps


def native_etf_planning_evidence(admitted, symbols, data_kind, *, uses_marks=True):
    """Compose calendar anchor evidence solely from the authorized prefix facts."""
    marks = {}

    def evidence(day, prior):
        rows = admitted(day)
        found = {(row["symbol"], row["field"]) for row in rows}
        if not uses_marks:
            return found, {}
        if prior is None:
            marks.clear()
        terms = share_events(symbols, [prior, day] if prior else [day], data_kind=data_kind)
        events = {e["symbol"]: e for e in terms if e["effective_date"] == day}
        current = {symbol: {} for symbol in symbols}
        for row in rows:
            current[row["symbol"]][row["field"]] = row["value_sha256"]
        issues = {}
        for symbol, cells in current.items():
            issue, marks[symbol] = _session_state(cells, events.get(symbol), marks.get(symbol, False))
            if issue is not None:
                issues[symbol] = issue
        return found, issues

    return evidence


def native_etf_coverage(selected, admitted, days, data_kind):
    """Only count already admitted fields. This is not a claim of tradability."""
    present = {s: {f: {} for f in selected["fields"]} for s in selected["symbols"]}
    for row in admitted:
        present[row["symbol"]][row["field"]][row["session"]] = row["value_sha256"]
    terms = share_events(selected["symbols"], days, data_kind=data_kind)
    events = {(e["symbol"], e["effective_date"]): e for e in terms}
    totals = {}
    for symbol, fields in present.items():
        complete = set.intersection(*(set(by_day) for by_day in fields.values()))
        totals[symbol] = {
            "first_session": min(complete, default=None), "last_session": max(complete, default=None),
            "sessions": len(days), "complete_sessions": len(complete),
            "missing_fields": {field: len(days) - len(found) for field, found in fields.items()},
        }
        if fields.keys() == _DISCOVERY_FIELDS:
            has_previous = False
            for day in days:
                cells = {f: values[day] for f, values in fields.items() if day in values}
                issue, has_previous = _session_state(cells, events.get((symbol, day)), has_previous)
                if issue:
                    totals[symbol].setdefault("session_issues", []).append({"session": day, "reason": issue})
    return totals


def _projection_plan(access, authorization, schedule, *, coverage=None):
    warmup, dev = schedule["warmup"], schedule["development"]
    days = warmup + dev
    selected = _discovery_bounds(authorization["selection"], days)
    admitted, gaps = _assessment(access, selected, set(days))
    access.eligible_objects(admitted)  # Prove physical closure without opening any object.
    if coverage is not None:
        # Operator-only summary; do not change any prior frozen identity.
        coverage.update(native_etf_coverage(selected, admitted, days, access.grant["data_kind"]))
    return {
        "scope": _PROJECTION, "data_kind": access.grant["data_kind"], "authorization": authorization,
        "frozen_id": digest({key: schedule[key] for key in ("warmup", "development", "validation")}
                            | {key: authorization[key] for key in ("calendar_sha256", "version_id")}),
        "dev_calendar": dev, "warmup": warmup, "selection": selected,
        "assessment_id": digest({"admitted": admitted, "gaps": gaps}),
        "exploration_only": any(row["grade"] == "L3" for row in admitted),
        "formal_validation_eligible": False, "shadow_eligible": False,
    }


def _current_projection(access, record, *, coverage=None):
    access.checkpoint()
    # Coverage is an opt-in operator summary; ordinary lease-bound reads
    # retain the original three-argument planning contract.
    if coverage is None:
        expected = _projection_plan(access, record["authorization"], record)
    else:
        expected = _projection_plan(access, record["authorization"], record, coverage=coverage)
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
    # Personal research counts shared dates across baskets. Synthetic scopes
    # remain exact even when the owner renews a grant after an upgrade.
    exact = set() if kind == "real" else auth.keys() - {"workspace_ref", "grant_id", "build_id"}
    days = set(validation)
    count = sum(
        row["data_kind"] == kind and row["authorization"]["workspace_ref"] in owners
        and all(row["authorization"].get(key) == auth[key] for key in exact)
        and not days.isdisjoint(row["validation"])
        for row in records
    )
    return {"validation_overlap_status": "known", "validation_overlap_count": count}


def _overlap_summary(roots, records, record, *, portfolio=False):
    keys = ("validation_overlap_status", "validation_overlap_count")
    if portfolio and previous_overlap_owners(roots) is None:
        return {"validation_overlap_status": "unknown", "validation_overlap_count": None}
    if all(k in record for k in keys):
        return {k: record[k] for k in keys}
    return _overlap(roots, records[:records.index(record)], record["authorization"], record["data_kind"],
                    record["validation"])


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


def _cut_confirmation(name, auth, split, document, previous_cycle_id):
    return digest({
        "scope": "etf_cut_confirmation_v1", "name": name, "authorization": auth,
        "split_choice": split, "snapshot": digest(document), "previous_cycle_id": previous_cycle_id,
    })


def _require_cut_confirmation(record, name, auth, split, preview_id):
    if (preview_id is None or record["name"] != name or auth != record["authorization"]
            or len(record["development"]) < 2
            or record.get("split_confirmation") != preview_id
            or _cut_confirmation(name, auth, split, record["projection_reference"],
                                 record["previous_cycle_id"]) != preview_id):
        raise CycleProtectionError("A new split cannot replace an existing frozen ETF boundary")


def preview_native_etf_cycle(access, name, selected, warmup, inherit_cycle=None, *, renew_from=None, split=None,
                             confirm_cut=False, preview_id=None):
    """Authenticate a proposed reference without publishing a Build or opening price objects."""
    _check_name(name)
    if confirm_cut and not split:
        raise ResearchBuildError("Expected an exact cut selection")
    if split and (inherit_cycle is not None or renew_from is not None):
        raise CycleProtectionError("A new split cannot replace an inherited ETF boundary")
    selected = access.selection(access.grant["selection"], **selected)
    coverage = {}
    manifest = access.manifest(selected, cycle_reference=True)
    auth = _authorization(access, manifest, digest(manifest), selected, warmup, inherit_cycle)
    lake = market_lake(access.roots.data)
    with legacy_v1.writer_lock(lake), research_grant_lock(access.roots):
        access.checkpoint()
        shared = shared_native_cycle_records(lake, before_read=access.checkpoint)
        records = [r for r in shared if r.get("scope") != PERSONAL_DATASET_CYCLE]
        legacy = daily_records(lake)
        protected = protected_sessions(shared + legacy)
        # A different run name must not manufacture an alias or another split.
        # Reuse only a Build on this exact grant, selection and source.
        same = next((r for r in records if r["name"] == name
                     and r["authorization"]["workspace_ref"] == auth["workspace_ref"]), None)
        existing = same or next((r for r in records if r["authorization"]["build_id"] == auth["build_id"]
                                 and r["authorization"]["selection"] == selected), None)
        if existing is not None:
            if split:
                _require_cut_confirmation(existing, name, auth, split, preview_id if confirm_cut else None)
            if renew_from is not None:
                source, access = _exact_renewal(access, auth, records, protected, allow_upgrade=True,
                                                renew_from=renew_from)
                if source["frozen_id"] != existing["frozen_id"]:
                    raise CycleProtectionError("The existing reference differs from the selected ETF cut")
            if existing["authorization"] != {**auth, "warmup_sessions": len(existing["warmup"])}:
                raise ResearchBuildError("ETF cycle name is already frozen")
            _protect(existing["warmup"] + existing["development"], protected)
            access.read_build(auth["build_id"], cycle_reference=True)
            _require_boundary_source(access, auth, records[:records.index(existing)], reopening=access.portfolio)
            access = _verify_inheritance(access, existing, records, protected)
            _current_projection(access, existing, coverage=coverage)
            if confirm_cut:
                return ({"status": "recorded", "warmup": existing["warmup"], "development": existing["development"],
                         "name": name, "cycle_id": existing["cycle_id"]}, access.checkpoint)
            return ({
                **{k: existing[k] for k in ("name", "cycle_id", "frozen_id", "dev_snapshot_id", "warmup", "development")},
                **_overlap_summary(access.roots, records, existing, portfolio=access.portfolio),
                "build_id": auth["build_id"], "status": "planned", "coverage": coverage,
            }, access.checkpoint)
        access, auth, schedule, renewal = _new_cycle_plan(
            access, auth, records, protected, allow_renewal=True, renew_from=renew_from, split=split,
        )
        if schedule["status"] != "planned":
            access.checkpoint()
            return schedule, access.checkpoint
        if confirm_cut and len(schedule["development"]) < 2:
            access.checkpoint()
            return {"status": "partial", "reason": "insufficient_discovery_after_warmup"}, access.checkpoint
        _protect_new(access.roots.data, schedule, shared, legacy)
        document = _projection_plan(access, auth, schedule, coverage=coverage)
        confirmation = ({"preview_id": _cut_confirmation(name, auth, split, document,
                                                          shared[-1]["cycle_id"] if shared else None)}
                        if confirm_cut else {})
        # The actual overlap guard above still runs. Speculative cut choices
        # do not receive an inventory of prior protected usage.
        summary = ({"validation_overlap_status": "unknown", "validation_overlap_count": None} if split
                   else _overlap(access.roots, records, auth, access.grant["data_kind"], schedule["validation"]))
        access.checkpoint()
        return ({
            "status": "planned", "name": name, "warmup": schedule["warmup"], "coverage": coverage,
            "development": schedule["development"], "reuses_boundary": renewal, **summary, **confirmation,
        }, access.checkpoint)


def freeze_native_etf_cycle(roots, args, selection, *, reuse_alias=False, inherit_cycle=None, portfolio=False,
                            renew_from=None, split=None, preview_id=None):
    _check_name(args.name)
    if (bool(split) != (preview_id is not None)
            or split and (not portfolio or inherit_cycle is not None or renew_from is not None)):
        raise ResearchBuildError("Expected a confirmed new ETF cut under the current owner")
    warmup = 0 if args.warmup is None else args.warmup
    if warmup < 0 or args.signal_cutoff not in (None, "15:31"):
        raise ResearchBuildError("Native ETF cycles require the original Shanghai 15:31 boundary and nonnegative warmup")
    access = authorize_research_access(roots, args.research_grant, portfolio=portfolio)
    manifest = access.read_build(args.build, cycle_reference=True)
    selected = access.selection(manifest["selection"], **selection)
    auth = _authorization(access, manifest, args.build, selected, warmup, inherit_cycle)
    lake = market_lake(roots.data)
    # Market → grant → setup (same suffix as revocation). Pin the verified
    # generation through publication, retaining the final deadline check.
    with legacy_v1.writer_lock(lake), research_grant_lock(roots), workspace_state_lock(roots):
        access.checkpoint()
        directory = native_cycle_index(lake)
        shared = shared_native_cycle_records(lake, before_read=access.checkpoint)
        records = [r for r in shared if r.get("scope") != PERSONAL_DATASET_CYCLE]
        legacy = daily_records(lake)
        protected = protected_sessions(shared + legacy)
        same_name = next((r for r in records if r["name"] == args.name
                          and r["authorization"]["workspace_ref"] == auth["workspace_ref"]), None)
        if same_name is not None and same_name["authorization"] != auth:
            raise ResearchBuildError("ETF cycle name is already frozen")
        alias = same_name or next((r for r in records if r["authorization"] == auth), None)
        if alias is not None:
            if split:
                _require_cut_confirmation(alias, args.name, auth, split, preview_id)
            if renew_from is not None:
                source, access = _exact_renewal(access, auth, records, protected, allow_upgrade=True,
                                                renew_from=renew_from)
                if source["frozen_id"] != alias["frozen_id"]:
                    raise CycleProtectionError("The existing reference differs from the selected ETF cut")
            _protect(alias["warmup"] + alias["development"], protected)
            if reuse_alias or same_name is None:
                _require_boundary_source(access, auth, records[:records.index(alias)], reopening=access.portfolio)
            access = _verify_inheritance(access, alias, records, protected)
            document = _current_projection(access, alias)
            if same_name is not None or reuse_alias:
                if split:
                    access.checkpoint()
                    return {"status": "recorded", "cycle_id": alias["cycle_id"], "reused_cycle": True}
                summary = _overlap_summary(roots, records, alias, portfolio=access.portfolio)
                access.checkpoint()
                return _cycle_report(alias | summary)
            schedule = {key: alias[key] for key in ("warmup", "development", "validation")}
            _protect_new(roots.data, schedule, shared, legacy)
        else:
            access, auth, schedule, _ = _new_cycle_plan(
                access, auth, records, protected, allow_renewal=reuse_alias, renew_from=renew_from, split=split,
            )
            if schedule["status"] != "planned":
                access.checkpoint()
                return {"scope": NATIVE_CYCLE, "data_kind": access.grant["data_kind"], **schedule}
            if split and len(schedule["development"]) < 2:
                access.checkpoint()
                return {"scope": NATIVE_CYCLE, "data_kind": access.grant["data_kind"], "status": "partial",
                        "reason": "insufficient_discovery_after_warmup"}
            _protect_new(roots.data, schedule, shared, legacy)
            document = _projection_plan(access, auth, schedule)
        previous_cycle_id = shared[-1]["cycle_id"] if shared else None
        if split and _cut_confirmation(args.name, auth, split, document, previous_cycle_id) != preview_id:
            raise ResearchBuildError("ETF cut changed before publication; preview again")
        snapshot = digest(document)
        overlap = _overlap(roots, records, auth, access.grant["data_kind"], schedule["validation"])
        record = append_cycle(directory, shared, {
            **{key: schedule[key] for key in ("warmup", "development", "validation")},
            "scope": NATIVE_CYCLE, "status": "recorded", "name": args.name, "data_kind": access.grant["data_kind"],
            "authorization": auth, "dev_snapshot_id": snapshot, "frozen_id": document["frozen_id"],
            "projection_reference": document,
            "previous_cycle_id": previous_cycle_id,
            **({"split_confirmation": preview_id} if split else {}),
            **overlap, "exploration_only": document["exploration_only"],
            "formal_validation_eligible": False, "shadow_eligible": False,
        }, before_write=access.checkpoint)
        if split:
            return {"status": "recorded", "cycle_id": record["cycle_id"], "reused_cycle": False}
        return _cycle_report(record)


@dataclass(frozen=True)
class NativeETFDiscovery:
    """Operator-held, current grant under the cycle and authorization locks."""

    _access: object
    _record: dict
    _selection: dict
    _origin_cycle: str

    @property
    def metadata(self):
        record = self._record
        auth = record["authorization"]
        return {
            "cycle_id": record["cycle_id"], "frozen_id": record["frozen_id"], "data_kind": record["data_kind"],
            "purpose": auth["purpose"], "build_id": auth["build_id"], "version_id": auth["version_id"],
            "clock": auth["clock"], "dev_calendar": record["development"], "warmup": record["warmup"],
            "dev_snapshot_id": record["dev_snapshot_id"], "evidence_plan_id": auth["evidence_plan_id"],
            "origin_cycle": self._origin_cycle,
            "calendar_sha256": auth["calendar_sha256"], "selection": self._selection,
        }

    @property
    def source_identity(self):
        """Current grant provenance needed to authenticate supplemental fields."""
        self.checkpoint()
        grant = self._access.grant
        return {**{k: grant[k] for k in ("version_id", "workspace_ref", "archive_reference",
                                         "data_kind", "purpose", "allow_l3")},
                "plan_id": self._access.stored["plan_id"]}

    @property
    def narrow_development(self):
        return False

    def checkpoint(self):
        self._access.checkpoint()

    def plan_cells(self, **selection):
        record = self._record
        days = record["warmup"] + record["development"]
        narrowed = self._access.selection(self._selection, **selection)
        document = _current_projection(self._access, record)
        admitted, gaps = _assessment(self._access, narrowed, set(days))
        objects = self._access.eligible_objects(admitted)
        return narrowed, document, admitted, gaps, objects

    def evidence(self, **selection):
        _, document, admitted, gaps, _ = self.plan_cells(**selection)
        return {
            "evidence_id": digest({"admitted": admitted, "gaps": gaps}),
            "exploration_only": document["exploration_only"],
        }

    def observations(self, **selection):
        narrowed, document, _, gaps, objects = self.plan_cells(**selection)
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
def native_etf_discovery(roots, name, cycle_id, research_grant, *, consumer_deadline=None, allow_real_prices=False,
                         portfolio=False, allow_volume_extension=False):
    _check_name(name)
    grant = check_legacy_research_grant(roots, research_grant, consumer_deadline=consumer_deadline, portfolio=portfolio)
    if grant["data_kind"] == "real" and allow_real_prices is not True:
        raise ResearchBuildError("This consumer does not support personal ETF price exploration")
    lake = market_lake(roots.data)
    # The market lock keeps new protection declarations from racing the
    # verified bounds. Individual owner/source liveness is checked per open.
    with legacy_v1.writer_lock(lake), research_grant_lock(roots):
        access = authorize_research_access(roots, research_grant, consumer_deadline=consumer_deadline, portfolio=portfolio)
        shared = shared_native_cycle_records(lake, before_read=access.checkpoint)
        records = [r for r in shared if r.get("scope") != PERSONAL_DATASET_CYCLE]
        record = next((r for r in records if r["name"] == name and r["cycle_id"] == cycle_id
                       and r["authorization"]["workspace_ref"] == access.grant["workspace_ref"]
                       and (r["authorization"]["grant_id"] == access.key or allow_volume_extension)), None)
        if record is None or record["scope"] != NATIVE_CYCLE or record["data_kind"] != access.grant["data_kind"]:
            raise ResearchBuildError("No ETF cycle with this exact current authority")
        auth = record["authorization"]
        extension = None
        if auth["grant_id"] != access.key:
            if not allow_volume_extension or access.grant["data_kind"] != "real":
                raise ResearchBuildError("No ETF cycle with this exact current authority")
            extension = access
            access = authorize_research_access(roots, auth["grant_id"], consumer_deadline=consumer_deadline,
                                               portfolio=portfolio)
        manifest = access.read_build(auth["build_id"], cycle_reference=True)
        selected = access.selection(manifest["selection"], **auth["selection"])
        if auth != _authorization(access, manifest, auth["build_id"], selected, len(record["warmup"]),
                                  auth.get("inherit_cycle")):
            raise ResearchBuildError("ETF cycle authorization no longer matches its Build")
        days = record["warmup"] + record["development"]
        protected = protected_sessions(shared + daily_records(lake))
        _protect(days, protected)
        if portfolio:
            _require_boundary_source(access, auth, records[:records.index(record)], reopening=True)
        access = _verify_inheritance(access, record, records, protected)
        ancestors = {r["cycle_id"]: r for r in records}
        origin = record
        while parent := origin["authorization"].get("inherit_cycle"):
            origin = ancestors[parent]  # _verify_inheritance checked every preceding record
        view = NativeETFDiscovery(access, record, _discovery_bounds(selected, days), origin["cycle_id"])
        if extension is not None:
            view = NativeETFVolumeDiscovery(view, extension)
        yield view



@dataclass(frozen=True)
class NarrowNativeETFDiscovery(NativeETFDiscovery):
    """Current narrow owner lease over an immutable original Development cut."""

    @property
    def narrow_development(self):
        return True

    def plan_cells(self, **selection):
        self.checkpoint()
        record = self._record
        days = record["warmup"] + record["development"]
        narrowed = self._access.selection(self._selection, **selection)
        # The original snapshot is a provenance pin, not another authorization.
        document = record["projection_reference"]
        admitted, gaps = _assessment(self._access, narrowed, set(days))
        objects = self._access.eligible_objects(admitted)
        self.checkpoint()
        return narrowed, document, admitted, gaps, objects


@contextmanager
def narrow_native_etf_discovery(roots, name, cycle_id, research_grant, *,
                                consumer_deadline=None, allow_real_prices=False, requested_fields=None):
    """Read only close/status on the original, exact frozen Development axis."""
    _check_name(name)
    grant = check_legacy_research_grant(roots, research_grant, consumer_deadline=consumer_deadline,
                                        portfolio=requested_fields is not None)
    if grant["purpose"] != "historical_discovery" or (grant["data_kind"] == "real" and not allow_real_prices):
        raise ResearchBuildError("Expected explicitly authorized narrow historical ETF exploration")
    lake = market_lake(roots.data)
    with legacy_v1.writer_lock(lake), research_grant_lock(roots):
        access = authorize_research_access(roots, research_grant, consumer_deadline=consumer_deadline,
                                           portfolio=requested_fields is not None)
        shared = shared_native_cycle_records(lake, before_read=access.checkpoint)
        record = next((r for r in shared if r.get("scope") == NATIVE_CYCLE
                       and r["name"] == name and r["cycle_id"] == cycle_id), None)
        if not record:
            raise ResearchBuildError("Original frozen ETF cycle is unavailable")
        auth = record["authorization"]
        days = record["warmup"] + record["development"]
        selected = {**grant["selection"], "fields": ["etf_close", "suspended"]}
        supplemental = requested_fields is not None and "etf_volume" in requested_fields
        granted = grant["selection"]["fields"]
        if (requested_fields is None and selected != grant["selection"]
                or requested_fields is not None and (not set(requested_fields) <= set(granted)
                                                     or granted not in (selected["fields"], ["etf_close", "etf_volume", "suspended"]))):
            raise ResearchBuildError("Current Development field scope does not cover the requested fields")
        if (not days or auth["workspace_ref"] != grant["workspace_ref"]
                or auth["grant_id"] == research_grant or "inherit_cycle" in auth
                or record["data_kind"] != grant["data_kind"]
                or selected != {**_discovery_bounds(auth["selection"], days),
                                "fields": ["etf_close", "suspended"]}):
            raise ResearchBuildError("Narrow grant must exactly match the original frozen Development bounds")
        old = prior_development_grant(roots, auth["grant_id"], auth["workspace_ref"], grant)
        if access.selection(old["selection"], **auth["selection"]) != auth["selection"]:
            raise ResearchBuildError("Original frozen selection is not authorized by its historical grant")
        if access.selection(auth["selection"], **selected) != selected:
            raise ResearchBuildError("Current narrow grant is outside the original frozen selection")

        # Reconstruct the original Build from current authenticated source metadata.
        # Never open the historical grant as a current access or materialize its fields.
        manifest = access.manifest(auth["selection"], cycle_reference=True)
        manifest["grant_id"] = auth["grant_id"]
        expected_auth = _authorization(access, manifest, auth["build_id"], auth["selection"], len(record["warmup"]))
        expected_auth["grant_id"] = auth["grant_id"]
        if (digest(manifest) != auth["build_id"]
                or read_build_manifest(roots.data, auth["build_id"]) != manifest
                or expected_auth != auth):
            raise ResearchBuildError("Original ETF cycle differs from its immutable Build")
        _protect(days, protected_sessions(shared + daily_records(lake)))

        # Verify the old Development-only metadata reference, including its
        # source plan and assessment hashes. No market value is opened here.
        _current_projection(access, record)
        access.checkpoint()
        base = NarrowNativeETFDiscovery(access, record, selected, cycle_id)
        yield NativeETFVolumeDiscovery(base, access, narrow_basket=True) if supplemental else base


@contextmanager
def narrow_native_etf_volume_discovery(roots, name, cycle_id, price_grant, volume_grant, *, consumer_deadline):
    """Two independent current grants within the authenticated narrow cycle lease."""
    with narrow_native_etf_discovery(roots, name, cycle_id, price_grant,
                                     consumer_deadline=consumer_deadline, allow_real_prices=True) as base:
        access = authorize_research_access(roots, volume_grant, consumer_deadline=consumer_deadline)
        yield NativeETFVolumeDiscovery(base, access, narrow_basket=True)


def project_native_etf_cycle(roots, args, selection):
    _check_name(args.name)
    if args.label_from is not None or args.horizon is not None:
        raise ResearchBuildError("Native ETF Discovery projections do not issue label windows")
    with native_etf_discovery(roots, args.name, args.cycle, args.research_grant, allow_real_prices=True) as view:
        return view.observations(**selection)
