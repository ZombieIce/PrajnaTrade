"""Use-scoped decision sensitivity, based solely on one checked Discovery export."""

from prajna_core.data.use_evidence import assessment, finding, use_report
from prajna_core.market.pit import observed_signal_cutoff
from prajna_core.universe.cycles import export_universe


def _rank_bound(step, missing):
    # k additional observations can move an observed ordinal down by at most k.
    # This bounds membership, not prices, equity weights or downstream NAV.
    take = step["take"]
    vulnerable = sorted(s for s, rank in step["ranks"].items() if take - len(missing) < rank <= take)
    return finding(
        "missing_rank_input", impact="bounded", field=step["field"], missing=missing,
        basis="insert_missing_before_observed_ordinals", take=take, max_entrants=min(take, len(missing)),
        possible_displacements=vulnerable, reference_count=step["reference_count"],
    )


def assess_universe(roots, name, cycle, day, coverage, *, strategy_id=None):
    if coverage not in ("declared", "full_market") or not day:
        raise ValueError("Expected one declared scope and Discovery date")
    source = export_universe(roots, name, cycle, day=day, strategy_id=strategy_id, include_directory=True)
    entry, = source["days"]
    selection = entry.get("selection") or {
        "steps": [{"basis": entry["membership_type"]}], "scope_count": entry["count"],
        "scope_members": [m["symbol"] for m in entry["members"]], "unknown": [],
        "as_of": observed_signal_cutoff(day, source["clock"]).isoformat(),
    }
    steps = selection["steps"]
    last = steps[-1]
    scope = selection["scope_members"]
    available = selection.get("status") != "blocked"
    findings = []
    if coverage == "full_market":
        findings.append(finding("unverified_market_denominator"))
    if source["directory_basis"] != "historical_intervals":
        findings.append(finding("unverified_directory"))
    elif entry["directory_unknown_count"]:
        findings.append(finding("unconfirmed_identities", count=entry["directory_unknown_count"]))
    dependencies = {"historical_membership"}
    for step in steps:
        dependencies.update(step.get("exclude", []))
        if "field" in step:
            dependencies.add(step["field"])
        if "series" in step or step.get("basis") in ("history", "referenced_membership", "positive_interval_signal"):
            findings.append(finding("unverified_external_coverage"))
        if step.get("field") == "total_market_cap" and step["reference_count"]:
            dependencies.update(("raw_close", "total_shares"))
            findings.append(finding("event_coverage_unverified"))
        if step.get("market") == "cn_main_board_filtered":
            if step["min_listing_days"]:
                dependencies.add("listing_days")
            missing = {k: sorted(set(v) - set(step["unknown"])) for k, v in step["missing"].items()}
            vetoes = {s: sorted(k for k, v in step["excluded_by"].items() if s in v)
                      for symbols in missing.values() for s in symbols}
            if vetoes:
                findings.append(finding("conclusive_exclusion", impact="none",
                                        missing={k: v for k, v in missing.items() if v},
                                        proven_exclusions=vetoes))
    independent = all(f["impact"] == "none" for f in findings)
    if not available:
        findings.append(finding(selection["reason"], missing=selection["unknown"]))
    elif selection["unknown"]:
        if len(steps) == 2 and not steps[0]["unknown"] and "ranks" in last:
            gap = _rank_bound(last, selection["unknown"])
            if independent:
                scope = gap["missing"] + gap["possible_displacements"]
            findings.append(gap)
        else:
            if independent and not any("order" in step for step in steps):
                scope = selection["unknown"]
            findings.append(finding("unresolved_selection", missing=selection["unknown"]))
    row = assessment(day, scope, last.get("id", "membership"), sorted(dependencies), available, findings)
    return use_report(source, "decision", [row], coverage=coverage, cutoff=selection["as_of"],
                      policy_inputs=selection.get("policy"), visible_count=selection["scope_count"])
