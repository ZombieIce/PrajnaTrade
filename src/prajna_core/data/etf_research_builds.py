"""Scoped operator read lists over one published native ETF evidence release."""

from collections import defaultdict

from prajna_core.contracts.schema import digest
from prajna_core.data.daily_builds import daily_selection, read_build_manifest
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_evidence_refs import evidence_deadline, require_current_evidence
from prajna_core.data.etf_handoff import read_field_handoff_headers
from prajna_core.data.etf_research_grants import ResearchBuildError, permitted, record_grant, revoke
from prajna_core.data.market_versions import (
    ETF_RESEARCH_BUILD_SCHEMA,
    archive_build,
    read_native_etf_partition,
)
from prajna_core.market.pit import observed_signal_cutoff


def manage_research_grants(roots, args):
    if args.command == "revoke-etf-research":
        return revoke(roots, args.research_grant)
    return record_grant(roots, args, read_field_handoff_headers)


def _bounds(selection):
    return {
        "universe": {"symbols": selection["symbols"]}, "fields": selection["fields"],
        "interval": {key: selection[key] for key in ("start", "end")}, "as_of": selection["as_of"],
    }


def _manifest(grant, key, selected, stored):
    return {
        "schema": ETF_RESEARCH_BUILD_SCHEMA, "scope": "daily_build", "version_id": grant["version_id"],
        "grant_id": key, "workspace_ref": grant["workspace_ref"], "purpose": grant["purpose"],
        "data_kind": "synthetic", "archive_reference": "fixture-v1", "price_basis": "unadjusted",
        "selection": selected, "evidence_plan_id": stored["plan_id"], "calendar_sha256": stored["calendar_sha256"],
        "allow_l3": grant["allow_l3"], "decision_ready": False,
        "formal_validation_eligible": False, "shadow_eligible": False,
    }


def _eligibility(fact, system, purpose, allow_l3, cutoff):
    if fact["presence"] not in ("present", "zero"):
        return fact["presence"]
    if purpose == "system_replay":
        if package_instant(system["received_at"], "native receipt") > cutoff:
            return "system_received_after_cutoff"
        if package_instant(system["queryable_observed_by"], "readback bound") > cutoff:
            return "system_queryability_not_proven_by_cutoff"
    grade = fact["historical"]["grade"]
    if grade not in ("L1", "L2", "L3"):
        return fact["historical"]["reason"]
    if (package_instant(fact["effective_at"], "economic effect") > cutoff
            or package_instant(fact["release"]["upper"], "release bound") > cutoff):
        return "evidence_not_timely_for_requested_cutoff"
    if grade == "L3" and (purpose != "historical_discovery" or not allow_l3):
        return "exploration_permission_required"
    return None


def _assess(stored, receipts, selected, grant):
    ceiling = package_instant(selected["as_of"], "Build availability cutoff")
    references = {ref["version_id"]: ref for ref in stored["plan"]["field_references"]}
    admitted, gaps = [], []
    for version, receipt in receipts.items():
        body = receipt["field_evidence"]
        system = receipt["field_evidence_observation"]["system"]
        for fact in body["cells"]:
            symbol, day, field = (fact[k] for k in ("symbol", "session", "field"))
            if (symbol not in selected["symbols"] or field not in selected["fields"]
                    or not selected["start"] <= day <= selected["end"]):
                continue
            cutoff = min(ceiling, observed_signal_cutoff(day, body["clock"]))
            reason = _eligibility(fact, system, grant["purpose"], grant["allow_l3"], cutoff)
            row = {**references[version], "symbol": symbol, "session": day, "field": field, "unit": fact["unit"],
                   "cutoff": cutoff.isoformat(), "source": body["source"], "license": body["license"]}
            if reason is not None:
                gaps.append({**row, "reason": reason, "presence": fact["presence"]})
            else:
                row.update({k: fact[k] for k in ("record_id", "effective_at", "release", "revision", "state",
                                                  "value_sha256", "replaces")})
                exploratory = fact["historical"]["grade"] == "L3"
                row.update(system=system, grade=fact["historical"]["grade"], reason=fact["historical"]["reason"],
                           restriction="discovery_exploration_only" if exploratory else "synthetic_operator_evidence_only")
                if exploratory:
                    row["limitations"] = ["original_release_or_revision_chain_unverified"]
                admitted.append(row)
    return admitted, gaps


def _read_cells(root, admitted, checkpoint):
    # Group only the truly eligible fields for each symbol/date/table. Never
    # open a sibling partition, calendar, directory or unsplit SDK capture.
    selected = defaultdict(dict)
    for row in admitted:
        column = row["field"].removeprefix("etf_")
        table = "status" if column == "suspended" else "daily"
        key = row["version_id"], row["session"], table, row["symbol"]
        if column in selected[key]:
            raise ResearchBuildError("Duplicate admitted ETF observation")
        selected[key][column] = row
    values = []
    for (version, day, table, symbol), fields in sorted(selected.items()):
        data = read_native_etf_partition(root, version, day, table, [symbol],
                                         ["date", "symbol", "available_at", *sorted(fields)], checkpoint)
        if len(data) != 1 or data[0]["date"] != day or data[0]["symbol"] != symbol:
            raise ResearchBuildError("Missing or mismatched native ETF observation")
        row = data[0]
        for column, fact in sorted(fields.items()):
            value = row[column]
            if (value is None
                    or package_instant(row["available_at"], "native receipt") != package_instant(
                        fact["system"]["received_at"], "recorded receipt")
                    or digest({"value": value, "unit": fact["unit"]}) != fact["value_sha256"]):
                raise ResearchBuildError("Native ETF observation does not match its immutable evidence")
            values.append({**fact, "value": value})
    return values


def operate_research_build(roots, args, selection):
    key = args.research_grant
    grant = permitted(roots, key)

    def authority():
        if permitted(roots, key) != grant:
            raise ResearchBuildError("ETF research authorization changed")

    create = args.command == "build-daily"
    if not create:
        saved = read_build_manifest(roots.data, args.build)
        if (saved["schema"] != ETF_RESEARCH_BUILD_SCHEMA or saved["grant_id"] != key
                or saved["workspace_ref"] != grant["workspace_ref"] or saved["purpose"] != grant["purpose"]
                or saved["version_id"] != grant["version_id"]):
            raise ResearchBuildError("Build is not authorized by this exact research grant")
        frozen = daily_selection(_bounds(grant["selection"]), **saved["selection"])
    else:
        frozen = daily_selection(_bounds(grant["selection"]), **selection)
    selected = daily_selection(_bounds(frozen), **selection)

    stored, _, receipts = read_field_handoff_headers(roots, grant["version_id"], authority)
    manifest = _manifest(grant, key, frozen, stored)
    if not create and (saved != manifest or digest(manifest) != args.build):
        raise ResearchBuildError("Research Build does not match its pinned evidence")
    admitted, gaps = _assess(stored, receipts, selected, grant)
    deadline = evidence_deadline(receipts.values())

    def checkpoint():
        authority()
        require_current_evidence(deadline)

    checkpoint()
    if not admitted:
        return {**manifest, "status": "partial", "reason": "no_qualified_observation",
                "selection": selected, "gaps": gaps}
    values = _read_cells(roots.data, admitted, checkpoint)
    checkpoint()
    if create:
        build_id = archive_build(roots.data, manifest, before_write=checkpoint)
        return {**manifest, "status": "recorded", "build_id": build_id, "gaps": gaps}
    return {**manifest, "scope": "etf_research_build_read_v1", "status": "completed", "selection": selected,
            "observations": values, "gaps": gaps}
