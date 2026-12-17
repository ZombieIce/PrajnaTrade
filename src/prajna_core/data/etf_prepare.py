"""Owner-side ETF preview or explicit preparation under one existing research grant.

These entry points never issue or widen authority, fetch market history or open
market partitions. Only preparation may pin a content-addressed read list and
publish an atomic native cycle. A retry after interruption reuses those identities.
"""

from argparse import Namespace

from prajna_core.data.etf_research_builds import authorize_research_access
from prajna_core.data.etf_research_cycles import freeze_native_etf_cycle, preview_native_etf_cycle
from prajna_core.data.etf_research_grants import ResearchBuildError
from prajna_core.data.market_versions import archive_build

_FIELDS = ("etf_close", "etf_open", "suspended")


def preview_etf_discovery(roots, *, name, research_grant, warmup=120, inherit_cycle=None, renew_from=None):
    """Return only authorized Discovery bounds. No Build, grant or cycle creation."""
    return _prepare(roots, name, research_grant, warmup, inherit_cycle, renew_from, publish=False)


def prepare_etf_discovery(roots, *, name, research_grant, warmup=120, inherit_cycle=None, renew_from=None):
    """Pin once; a previously frozen cut is never shifted to fit a longer warmup."""
    return _prepare(roots, name, research_grant, warmup, inherit_cycle, renew_from, publish=True)


def _prepare(roots, name, key, warmup, inherit_cycle, renew_from, *, publish):
    if type(warmup) is not int or warmup < 0:
        raise ResearchBuildError("Expected a nonnegative common ETF warmup")
    access = authorize_research_access(roots, key, portfolio=True)
    grant = access.grant
    if grant["purpose"] != "historical_discovery":
        raise ResearchBuildError("Expected historical ETF Discovery authority")
    selected = access.selection(grant["selection"], fields=_FIELDS)
    renewal = {"renew_from": renew_from} if renew_from is not None else {}
    plan, checkpoint = preview_native_etf_cycle(access, name, selected, warmup, inherit_cycle, **renewal)
    report = {
        "scope": "etf_discovery_preparation_v1", "data_kind": grant["data_kind"],
        "version_id": grant["version_id"], "formal_validation_eligible": False, "shadow_eligible": False,
    }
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
