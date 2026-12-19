"""Owner-side ETF preview or explicit preparation under one existing research grant.

These entry points never issue or widen authority, fetch market history or open
market partitions. Only preparation may pin a content-addressed read list and
publish an atomic native cycle. A retry after interruption reuses those identities.
"""

from argparse import Namespace

from prajna_core.contracts.schema import sha256_text
from prajna_core.data.etf_research_builds import authorize_research_access
from prajna_core.data.etf_research_cycles import freeze_native_etf_cycle, preview_native_etf_cycle
from prajna_core.data.etf_research_grants import ResearchBuildError
from prajna_core.data.market_versions import archive_build

_FIELDS = ("etf_close", "etf_open", "suspended")


def preview_etf_discovery(roots, *, name, research_grant, warmup=120, inherit_cycle=None, renew_from=None,
                          symbols=None, split=None):
    """Return only authorized Discovery bounds. No Build, grant or cycle creation."""
    return _prepare(roots, name, research_grant, warmup, inherit_cycle, renew_from, symbols, publish=False,
                    split=split)


def prepare_etf_discovery(roots, *, name, research_grant, warmup=120, inherit_cycle=None, renew_from=None, symbols=None):
    """Pin once; a previously frozen cut is never shifted to fit a longer warmup."""
    return _prepare(roots, name, research_grant, warmup, inherit_cycle, renew_from, symbols, publish=True)


def _prepare(roots, name, key, warmup, inherit_cycle, renew_from, symbols, *, publish, split=None):
    # A preview option cannot authorize publishing. The existing writer
    # archives the Build before separately acquiring the cycle lock.
    if split and publish:
        raise ResearchBuildError("A proposed ETF split is read-only")
    if type(warmup) is not int or warmup < 0:
        raise ResearchBuildError("Expected a nonnegative common ETF warmup")
    access = authorize_research_access(roots, key, portfolio=True)
    grant = access.grant
    if grant["purpose"] != "historical_discovery":
        raise ResearchBuildError("Expected historical ETF Discovery authority")
    selected = access.selection(grant["selection"], fields=_FIELDS, symbols=symbols)
    renewal = {"renew_from": renew_from} if renew_from is not None else {}
    plan, checkpoint = preview_native_etf_cycle(access, name, selected, warmup, inherit_cycle, **renewal,
                                                **({"split": split} if split else {}))
    report = {
        "scope": "etf_discovery_preparation_v1", "data_kind": grant["data_kind"],
        "version_id": grant["version_id"], "formal_validation_eligible": False, "shadow_eligible": False,
    }
    if split:
        report.update(split_preview_only=True, advisory="Preview only. This cut is not frozen and cannot be run.")
    if plan["status"] != "planned":
        return {**report, **plan}
    original = plan["warmup"]
    days = original + plan["development"]
    # Old grants can have a shorter preheat. Only the beginning of the
    # *existing Discovery* may be reassigned to computation, never the end.
    count = max(len(original), warmup)
    if len(days) - count < 2:
        return {**report, "status": "partial", "reason": "insufficient_discovery_after_warmup"}
    reused = "cycle_id" in plan
    report.update(
        window=_window_summary(access, selected, plan["coverage"], days, count, inherit_cycle),
        name=plan["name"], status="planned", reused_cycle=reused, score_start=days[count],
        warmup=days[:count], development=days[count:],
        selection={**selected, "start": days[0], "end": days[-1]},
        boundary_source="inherited" if inherit_cycle else "frozen" if reused or plan.get("reuses_boundary") else "new",
        inherited_cycle_id=inherit_cycle, coverage=plan["coverage"],
        **{k: plan[k] for k in ("validation_overlap_status", "validation_overlap_count")},
    )
    if not publish:
        return report
    if not reused:
        # This exact read list has passed the common-anchor and physical
        # closure preflight. The native writer rechecks protection under lock.
        manifest = access.manifest(selected, cycle_reference=True)
        build = archive_build(roots.data, manifest, before_write=checkpoint)
        args = Namespace(name=name, research_grant=key, build=build, warmup=len(original), signal_cutoff=None)
        result = freeze_native_etf_cycle(roots, args, {}, reuse_alias=True, inherit_cycle=inherit_cycle, portfolio=True,
                                        **renewal)
        if result["status"] != "recorded" or any(result[k] != plan[k] for k in ("warmup", "development")):
            raise ResearchBuildError("ETF cycle changed during preparation; preview again")
        report.update(name=result["name"], reused_cycle=result["name"] != name,
                      **{k: result[k] for k in ("validation_overlap_status", "validation_overlap_count")})
        plan = result
    checkpoint()
    return {**report, "status": "recorded",
            **{k: plan[k] for k in ("build_id", "cycle_id", "frozen_id", "dev_snapshot_id")}}


def prepare_etf_cut(roots, *, name, research_grant, warmup=120, split, preview_id=None):
    """Preview or confirm one exact new cut. Build and Cycle are independent publications."""
    if type(warmup) is not int or warmup < 0 or not split:
        raise ResearchBuildError("Expected a split and nonnegative common ETF warmup")
    if preview_id is not None:
        sha256_text(preview_id, "ETF cut preview ID")
    access = authorize_research_access(roots, research_grant, portfolio=True)
    grant = access.grant
    if grant["purpose"] != "historical_discovery":
        raise ResearchBuildError("Expected historical ETF Discovery authority")
    selected = access.selection(grant["selection"], fields=_FIELDS)
    plan, checkpoint = preview_native_etf_cycle(access, name, selected, warmup,
                                                split=split, confirm_cut=True, preview_id=preview_id)
    report = {"scope": "etf_cut_preparation_v1", "data_kind": grant["data_kind"], "version_id": grant["version_id"],
              "formal_validation_eligible": False, "shadow_eligible": False}
    if plan["status"] == "partial":
        return {**report, "status": "partial", "reason": plan["reason"]}
    days = plan["development"]
    if len(days) < 2:
        return {**report, "status": "partial", "reason": "insufficient_discovery_after_warmup"}
    report.update(status=plan["status"], name=plan["name"], symbols=selected["symbols"],
                  window={"warmup_start": plan["warmup"][0] if plan["warmup"] else None,
                          "score_start": days[0], "score_end": days[-1]},
                  warmup_sessions=len(plan["warmup"]), scoring_sessions=len(days))
    recorded = {"advisory": "Frozen cut recorded; no strategy ran. Use etf preview, then etf run, to run separately."}
    if plan["status"] == "recorded":
        checkpoint()
        return {**report, **recorded, "cycle_id": plan["cycle_id"], "reused_cycle": True}
    if preview_id is None:
        return {**report, "preview_id": plan["preview_id"], "advisory": (
            "Check this authorized data version, ETF basket, warmup and actual Discovery start and end. "
            "Stop if any item cannot be independently verified. To freeze this cut without running a strategy, "
            "repeat the same freeze-cut request with its preview ID. To run later, use etf preview and etf run separately."
        )}
    if plan["preview_id"] != preview_id:
        raise ResearchBuildError("ETF cut changed; preview again before freezing")
    manifest = access.manifest(selected, cycle_reference=True)
    # Exactly the existing, independent Build publisher and authority checkpoint.
    # A complete Build remains reusable if the subsequent cycle cannot be recorded.
    build = archive_build(roots.data, manifest, before_write=checkpoint)
    args = Namespace(name=name, research_grant=research_grant, build=build, warmup=warmup, signal_cutoff=None)
    result = freeze_native_etf_cycle(roots, args, {}, reuse_alias=True, portfolio=True, split=split, preview_id=preview_id)
    if result["status"] != "recorded":
        raise ResearchBuildError("ETF cut not recorded; preview again")
    checkpoint()
    return {**report, **recorded, "status": "recorded", **{k: result[k] for k in ("cycle_id", "reused_cycle")}}


def _window_summary(access, selected, coverage, days, count, inherited):
    members = {}
    for shard in access.stored["shards"]:
        for symbol, identity in shard["securities"].items():
            if symbol in coverage:
                members[symbol] = {
                    "listing_date": identity["listing"], "first_complete_session": coverage[symbol]["first_session"],
                }
    limiting = sorted(symbol for symbol, dates in members.items()
                      if selected["start"] < dates["listing_date"] == days[0])
    reasons = []
    if limiting:
        reasons.append("selected_member_listing")
    elif days[0] > selected["start"]:
        reasons.append("first_joint_eligible_session_within_original_open_scope")
    if inherited:
        reasons.append("bounded_by_original_open_scope")
    if days[-1] < selected["end"]:
        reasons.append("end_limited_by_frozen_or_available_sessions")
    if count:
        reasons.append("compute_only_warmup")
    return {"warmup_start": days[0] if count else None, "score_start": days[count],
            "score_end": days[-1], "reasons": reasons, "listing_limiting_members": limiting,
            "authorized_interval": {k: selected[k] for k in ("start", "end")}, "selected_members": members}


def register_remembered_history(roots, report, start, end):
    """Data owner only: register a verified release if personal Discovery intent already exists."""
    from prajna_core.data.etf_research_builds import manage_research_grants
    from prajna_core.data.etf_research_grants import has_etf_discovery_preference
    from prajna_core.data.etf_research_preferences import ETFPreferenceError

    try:
        if not has_etf_discovery_preference(roots):
            return None
        entry = manage_research_grants(roots, Namespace(
            command="authorize-etf-research", research_purpose="historical_discovery", allow_l3=True,
            etf_handoff_version=report["etf_handoff_version"], symbols=report["symbols"], fields=list(_FIELDS),
            start=start, end=end, as_of=end + "T15:31:00+08:00", expires_at=None,
            reuse_etf_discovery_preference=True,
        ))
    except (ETFPreferenceError, ResearchBuildError) as exc:
        # The physical archive can be usable without any Discovery permission.
        return {"status": "blocked", "reason": str(exc)}
    return {k: entry[k] for k in ("status", "grant_id")}
