"""Scoped operator read lists over one published native ETF evidence release."""

from collections import defaultdict

from prajna_core.contracts.schema import digest
from prajna_core.data.daily_builds import daily_selection, read_build_manifest
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_evidence_refs import evidence_deadline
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


def _table(field):
    return "status" if field == "suspended" else "daily"


def _selected_objects(admitted, headers, receipts):
    """Require authorization for every symbol and decoded column on a physical object."""
    requests = defaultdict(lambda: defaultdict(dict))
    for row in admitted:
        field = row["field"]
        key = row["version_id"], row["session"], _table(field)
        fields = requests[key][row["symbol"]]
        column = field.removeprefix("etf_")
        if column in fields:
            raise ResearchBuildError("Duplicate admitted ETF observation")
        fields[column] = row

    # Check every object up front. Count/presence are bound by the #355
    # publication and #225 receipt, not a caller assertion or output filter.
    presence = defaultdict(lambda: defaultdict(set))
    for version, receipt in receipts.items():
        for fact in receipt["field_evidence"]["cells"]:
            key = version, fact["session"], _table(fact["field"])
            if key in requests:
                presence[key][fact["symbol"]].add(fact["presence"] != "missing_row")
    for (version, day, table), selected in requests.items():
        header = headers[version]
        symbols = presence[version, day, table]
        physical = {symbol for symbol, states in symbols.items() if states == {True}}
        parts = [part for part in header["partitions"] if part["table"] == table and part["date"] == day]
        if (any(len(states) != 1 for states in symbols.values()) or len(parts) != 1
                or not physical <= {code[3:] for code in header["acquisition"]["plan"]["codes"]}
                or parts[0]["count"] != len(physical) or physical != set(selected)
                or len({frozenset(columns) for columns in selected.values()}) != 1):
            raise ResearchBuildError("ETF research request does not authorize the complete native partition")
    return requests


def _read_cells(root, requests, checkpoint):
    values = []
    for (version, day, table), fields in sorted(requests.items()):
        symbols = sorted(fields)
        columns = sorted(fields[symbols[0]])
        # The entire object's bytes are authorized for checksum verification.
        # Arrow decodes only eligible columns, with no post-read symbol filter.
        data = read_native_etf_partition(root, version, day, table, symbols,
                                         ["date", "symbol", "available_at", *columns], checkpoint)
        if (len(data) != len(symbols) or sorted(row["symbol"] for row in data) != symbols
                or any(row["date"] != day for row in data)):
            raise ResearchBuildError("Missing or mismatched native ETF observation")
        for row in sorted(data, key=lambda item: item["symbol"]):
            for column, fact in sorted(fields[row["symbol"]].items()):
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

    def authority(source_deadline=None):
        if permitted(roots, key, source_deadline=source_deadline) != grant:
            raise ResearchBuildError("ETF research authorization changed")

    # Source rights are checked using ONLY the authenticated grant, before
    # looking at any requested (possibly foreign/cached) Build metadata.
    stored, headers, receipts = read_field_handoff_headers(roots, grant["version_id"], authority)
    deadline = evidence_deadline(receipts.values())

    def checkpoint():
        authority(deadline)

    checkpoint()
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

    manifest = _manifest(grant, key, frozen, stored)
    if not create and (saved != manifest or digest(manifest) != args.build):
        raise ResearchBuildError("Research Build does not match its pinned evidence")
    admitted, gaps = _assess(stored, receipts, selected, grant)
    checkpoint()
    if not admitted:
        return {**manifest, "status": "partial", "reason": "no_qualified_observation",
                "selection": selected, "gaps": gaps}
    requests = _selected_objects(admitted, headers, receipts)
    values = _read_cells(roots.data, requests, checkpoint)
    checkpoint()
    if create:
        build_id = archive_build(roots.data, manifest, before_write=checkpoint)
        return {**manifest, "status": "recorded", "build_id": build_id, "gaps": gaps}
    return {**manifest, "scope": "etf_research_build_read_v1", "status": "completed", "selection": selected,
            "observations": values, "gaps": gaps}
