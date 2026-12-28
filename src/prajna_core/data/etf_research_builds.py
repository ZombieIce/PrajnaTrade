"""Scoped operator read lists over one published native ETF evidence release."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property

from prajna_core.contracts.schema import digest
from prajna_core.data.daily_builds import daily_selection, read_build_manifest
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_evidence_refs import evidence_deadline
from prajna_core.data.etf_handoff import check_date_view_owner, read_field_handoff_headers
from prajna_core.data.etf_research_cycle_plan import checked_calendar, scoped_sessions
from prajna_core.data.etf_research_grants import (
    ResearchBuildError,
    permitted,
    record_grant,
    require_handoff_fields,
    revoke,
    verify_legacy_cycle_scope,
)
from prajna_core.data.market_versions import (
    ETF_RESEARCH_BUILD_SCHEMA,
    archive_build,
    member_source,
    read_native_etf_partition,
    read_pack_receipt,
)
from prajna_core.data.native_cycle_guard import dedicated_personal_dataset_lake
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff, session_cutoff


def manage_research_grants(roots, args):
    if args.command == "revoke-etf-research":
        # Removing an existing owner's authority must not depend on market metadata.
        return revoke(roots, args.research_grant)
    if dedicated_personal_dataset_lake(roots.data):
        raise ResearchBuildError("Select a named ETF dataset in its original managed workspace")

    return record_grant(roots, args, read_field_handoff_headers, verify_scope=verify_legacy_cycle_scope)


def _bounds(selection):
    return {
        "universe": {"symbols": selection["symbols"]}, "fields": selection["fields"],
        "interval": {key: selection[key] for key in ("start", "end")}, "as_of": selection["as_of"],
    }


def _manifest(grant, key, selected, stored):
    return {
        "schema": ETF_RESEARCH_BUILD_SCHEMA, "scope": "daily_build", "version_id": grant["version_id"],
        "grant_id": key, "workspace_ref": grant["workspace_ref"], "purpose": grant["purpose"],
        "data_kind": grant["data_kind"], "archive_reference": grant["archive_reference"], "price_basis": "unadjusted",
        "selection": selected, "evidence_plan_id": stored["plan_id"], "calendar_sha256": stored["calendar_sha256"],
        "allow_l3": grant["allow_l3"], "decision_ready": False,
        "formal_validation_eligible": False, "shadow_eligible": False,
    }


def _price_assumption(fact, cutoff):
    # An economic event time is not publication, receipt, or permission
    # to use an end-of-day status at the opening auction.
    day = fact["session"]
    signal = observed_signal_cutoff(day, observed_signal_clock())
    effect = session_cutoff(day, opening=True) if fact["field"] == "etf_open" else signal.replace(minute=0)
    if (fact["historical"] != {"grade": "L3", "reason": "daily_price_exploration_assumption"}
            or fact["release"] != {"kind": "exploratory_assumption", "lower": None, "upper": None,
                                    "precision": "unknown", "basis": "daily_bar_after_close_for_exploration"}
            or fact["state"] != "observed" or fact["revision"] is not None or fact["replaces"] is not None
            or package_instant(fact["effective_at"], "economic effect") != effect):
        raise ResearchBuildError("Unexpected personal ETF evidence or timing")
    return "evidence_not_timely_for_requested_cutoff" if cutoff < signal else None


def _eligibility(fact, system, cutoff, *, data_kind, purpose, allow_l3):
    if not isinstance(fact["presence"], str) or not fact["presence"]:
        raise ResearchBuildError("Missing ETF observation state")
    if fact["presence"] not in ("present", "zero"):
        return fact["presence"]
    if purpose == "system_replay":
        if package_instant(system["received_at"], "native receipt") > cutoff:
            return "system_received_after_cutoff"
        if package_instant(system["queryable_observed_by"], "readback bound") > cutoff:
            return "system_queryability_not_proven_by_cutoff"
    grade = fact["historical"]["grade"]
    if grade not in ("L1", "L2", "L3"):
        reason = fact["historical"]["reason"]
        if not isinstance(reason, str) or not reason:
            raise ResearchBuildError("Missing ETF evidence qualification")
        return reason
    if data_kind == "real":
        return _price_assumption(fact, cutoff)
    if (package_instant(fact["effective_at"], "economic effect") > cutoff
            or package_instant(fact["release"]["upper"], "release bound") > cutoff):
        return "evidence_not_timely_for_requested_cutoff"
    if grade == "L3" and (purpose != "historical_discovery" or not allow_l3):
        return "exploration_permission_required"
    return None


def assess_native_etf_facts(stored, receipts, selected, *, data_kind, purpose, allow_l3):
    """Evaluate authenticated metadata; no source, partition, or receipt is opened here."""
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
            reason = _eligibility(fact, system, cutoff, data_kind=data_kind, purpose=purpose, allow_l3=allow_l3)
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
    if data_kind == "real":
        # A supplemental capture can fill an absent session. Do not issue
        # a second missing-row gap alongside its authoritative observation.
        supplied = {(r["symbol"], r["session"], r["field"]) for r in admitted + gaps
                    if r.get("presence") != "missing_row"}
        gaps = [r for r in gaps if not (r["presence"] == "missing_row"
                and (r["symbol"], r["session"], r["field"]) in supplied)]
    return admitted, gaps


def _table(field):
    return "status" if field == "suspended" else "daily"


def member_requests(admitted):
    """Group verified fields for member-index reads only. Daily reads need physical closure."""
    requests = defaultdict(lambda: defaultdict(dict))
    for row in admitted:
        field = row["field"]
        key = row["version_id"], row["session"], _table(field)
        fields = requests[key][row["symbol"]]
        column = field.removeprefix("etf_")
        if column in fields:
            raise ResearchBuildError("Duplicate admitted ETF observation")
        fields[column] = row
    return requests


def selected_native_etf_objects(admitted, headers, receipts):
    return selected_native_etf_partitions(admitted, headers, receipts)[0]


def selected_native_etf_partitions(admitted, headers, receipts):
    """Bind the exact selected partition ids while verifying physical closure."""
    requests = member_requests(admitted)
    # Check every object up front. Count/presence are bound by the #355
    # publication and #225 receipt, not a caller assertion or output filter.
    presence = defaultdict(lambda: defaultdict(set))
    for version, receipt in receipts.items():
        for fact in receipt["field_evidence"]["cells"]:
            key = version, fact["session"], _table(fact["field"])
            if key in requests:
                presence[key][fact["symbol"]].add(fact["presence"] != "missing_row")
    partitions = defaultdict(list)
    for version in {key[0] for key in requests}:
        for part in headers[version]["partitions"]:
            key = version, part["date"], part["table"]
            if key in requests:
                partitions[key].append(part)
    fingerprints = {}
    for (version, day, table), selected in requests.items():
        header = headers[version]
        symbols = presence[version, day, table]
        physical = {symbol for symbol, states in symbols.items() if states == {True}}
        parts = partitions[version, day, table]
        if (any(len(states) != 1 for states in symbols.values()) or len(parts) != 1
                or not physical <= {code[3:] for code in header["acquisition"]["plan"]["codes"]}
                or parts[0]["count"] != len(physical) or physical != set(selected)
                or len({frozenset(columns) for columns in selected.values()}) != 1):
            raise ResearchBuildError("ETF research request does not authorize the complete native partition")
        fingerprints[version, day, table] = parts[0]["sha256"]
    return requests, fingerprints


def _native_columns(requests, before_select=None):
    for key, fields in sorted(requests.items()):
        if before_select is not None:
            before_select()
        symbols = sorted(fields)
        yield key, fields, symbols, sorted(fields[symbols[0]])


def materialize_native_etf_cells(root, requests, checkpoint, kind, *, discovery_cached_header=False,
                                 volume_refs=None, volume_gaps=None, validation=False):
    """Materialize a trusted operator's physically closed selection, checking every open."""
    index = {}
    values = []
    read_options = {"discovery_cached_header": True} if discovery_cached_header else {}
    if validation:
        read_options = {"recheck_header": True}
    if validation and volume_refs is None:
        # The operator has already proved physical closure. Prepare the entire
        # in-memory request under one live check, before any object access.
        # Each prepared item enters at the reader's mandatory header check.
        checkpoint()
        plan = tuple(_native_columns(requests))
    else:
        plan = _native_columns(requests, checkpoint if validation else None)
    for (version, day, table), fields, symbols, columns in plan:
        extra = None if volume_refs is None else volume_refs.get((version, day, table))
        if extra is not None:
            if (kind != "real" or table != "daily" or len(symbols) != 1 or "close" not in columns
                    or "volume" in columns or volume_gaps is None
                    or extra["symbol"] != symbols[0] or extra["session"] != day
                    or extra["version_id"] != version):
                raise ResearchBuildError("Invalid supplemental ETF volume read")
            columns = sorted([*columns, "volume"])
        # The entire object's bytes are authorized for checksum verification.
        # Arrow decodes only eligible columns, with no post-read symbol filter.
        data = read_native_etf_partition(root, version, day, table, symbols,
                                         ["date", "symbol", "available_at", *columns], checkpoint, kind, index,
                                         **read_options,
                                         **({"expected_partition_sha256": extra["partition_sha256"]} if extra else {}))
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
            if extra is not None:
                close = fields[row["symbol"]]["close"]
                header, partition_index = index[version]
                part, = partition_index[("daily", day)]
                if (part["sha256"] != extra["partition_sha256"]
                        or close["record_id"] != extra["close_record_id"]
                        or header["units"].get("etf_volume") != "units"):
                    raise ResearchBuildError("Supplemental ETF volume source changed")
                volume = row.get("volume")
                if volume is None or volume == 0:
                    reason = "missing_volume" if volume is None else "zero_volume"
                    volume_gaps.append({**extra, "field": "etf_volume", "reason": reason, "presence": reason})
                elif type(volume) is not int or not 0 < volume < 2**63:
                    raise ResearchBuildError("Invalid native ETF volume in authorized daily partition")
                else:
                    value_hash = digest({"value": volume, "unit": "units"})
                    values.append({**close, "field": "etf_volume", "unit": "units", "value": volume,
                                   "value_sha256": value_hash,
                                   "record_id": digest({"basis": "same_authenticated_daily_partition_v1",
                                                        **extra, "value_sha256": value_hash}),
                                   "volume_source": extra})
        if validation:
            checkpoint()
    return values


@dataclass(frozen=True)
class ETFResearchAccess:
    """Trusted authenticated operator context; never sent to a research worker."""

    roots: object
    key: str
    grant: dict
    stored: dict
    headers: dict
    receipts: dict
    deadline: object
    consumer_deadline: datetime | None = None
    boundary_authority: "ETFResearchAccess | None" = None
    portfolio: bool = False

    def checkpoint(self):
        if permitted(self.roots, self.key, source_deadline=self.deadline,
                     consumer_deadline=self.consumer_deadline, portfolio=self.portfolio) != self.grant:
            raise ResearchBuildError("ETF research authorization changed")
        if view := self.stored["plan"].get("date_view"):
            check_date_view_owner(self.roots, view["owner"])
        if self.boundary_authority is not None:
            self.boundary_authority.checkpoint()

    def selection(self, frozen, **requested):
        return daily_selection(_bounds(frozen), **requested)

    @cached_property
    def _by_session(self):
        # Index metadata once, never a payload. A multi-year listing gap
        # must not cause a full scan for every prefix date before the anchor.
        daily = defaultdict(dict)
        for version, receipt in self.receipts.items():
            body = receipt["field_evidence"]
            for fact in body["cells"]:
                shards = daily[fact["session"]]
                if version not in shards:
                    shards[version] = {**receipt, "field_evidence": {**body, "cells": []}}
                shards[version]["field_evidence"]["cells"].append(fact)
        return daily

    def assess(self, selected):
        receipts = self.receipts
        if selected["start"] == selected["end"]:
            receipts = self._by_session.get(selected["start"], {})
        policy = {key: self.grant[key] for key in ("data_kind", "purpose", "allow_l3")}
        return assess_native_etf_facts(self.stored, receipts, selected, **policy)

    def manifest(self, selected, *, cycle_reference=False):
        if self.grant["data_kind"] == "real" and not cycle_reference:
            raise ResearchBuildError("Personal ETF prices require a frozen research cycle")
        body = _manifest(self.grant, self.key, selected, self.stored)
        return {**body, "cycle_reference_only": True} if cycle_reference else body

    def read_build(self, build_id, *, cycle_reference=False):
        self.checkpoint()
        saved = read_build_manifest(self.roots.data, build_id)
        if (saved["schema"] != ETF_RESEARCH_BUILD_SCHEMA or saved["grant_id"] != self.key
                or saved["workspace_ref"] != self.grant["workspace_ref"] or saved["purpose"] != self.grant["purpose"]
                or saved["version_id"] != self.grant["version_id"]):
            raise ResearchBuildError("Build is not authorized by this exact research grant")
        frozen = self.selection(self.grant["selection"], **saved["selection"])
        manifest = self.manifest(frozen, cycle_reference=cycle_reference)
        if saved != manifest or digest(manifest) != build_id:
            raise ResearchBuildError("Research Build does not match the requested read type or pinned evidence")
        return manifest

    def eligible_objects(self, admitted):
        return selected_native_etf_objects(admitted, self.headers, self.receipts)

    def materialize(self, objects, *, before_read=None):
        def check():
            self.checkpoint()
            if before_read is not None:
                before_read()

        check()
        compact = {v for v in {key[0] for key in objects} if member_source(self.headers[v])}
        dated = {key: item for key, item in objects.items() if key[0] not in compact}
        values = materialize_native_etf_cells(
            self.roots.data, dated, check, self.grant["data_kind"],
            discovery_cached_header=self.portfolio and self.grant["purpose"] == "historical_discovery",
        )
        if compact:
            from prajna_core.data.etf_members import materialize_research

            # The authenticated date view names its exact original handoffs.
            # A shard can occur in overlapping parents. Read it only once.
            remaining = {key: item for key, item in objects.items() if key[0] in compact}
            view = self.stored["plan"].get("date_view")
            for parent in view["parents"] if view else (None,):
                check()
                report = read_pack_receipt(self.roots.data, parent) if parent else self.stored
                shards = {r["version_id"] for r in report["shards"]}
                selected = {k: remaining.pop(k) for k in list(remaining) if k[0] in shards}
                if selected:
                    values.extend(materialize_research(self.roots.data, report, selected, check))
                if not remaining:
                    break
            if remaining:
                raise ResearchBuildError("No original ETF member for selected shard")
        check()
        return values


def check_legacy_research_grant(roots, key, *, consumer_deadline=None, portfolio=False):
    """Reject a missing or foreign grant before opening the cycle lock or shared metadata."""
    if dedicated_personal_dataset_lake(roots.data):
        raise ResearchBuildError("Select a named ETF dataset in its original managed workspace")
    return permitted(roots, key, consumer_deadline=consumer_deadline, portfolio=portfolio)


def authorize_research_access(roots, key, *, consumer_deadline=None, portfolio=False):
    grant = check_legacy_research_grant(roots, key, consumer_deadline=consumer_deadline, portfolio=portfolio)

    def authority():
        if permitted(roots, key, consumer_deadline=consumer_deadline, portfolio=portfolio) != grant:
            raise ResearchBuildError("ETF research authorization changed")

    # Source rights are checked using ONLY the authenticated grant, before
    # looking at any requested (possibly foreign/cached) Build metadata.
    stored, headers, receipts = read_field_handoff_headers(roots, grant["version_id"], authority)
    require_handoff_fields(stored["plan"], grant["purpose"], grant["selection"]["fields"])
    if any(grant[key] != stored["plan"][key] for key in ("data_kind", "archive_reference")):
        raise ResearchBuildError("ETF research grant no longer matches the source")
    for version, receipt in receipts.items():
        body = receipt["field_evidence"]
        if (body["data_kind"] != grant["data_kind"] or body["license"]["reference"] != grant["archive_reference"]
                or body["source"] != headers[version]["source"] or body["clock"] != observed_signal_clock()):
            raise ResearchBuildError("ETF research evidence does not match the authorized source")
    access = ETFResearchAccess(roots, key, grant, stored, headers, receipts, evidence_deadline(receipts.values()),
                               consumer_deadline=consumer_deadline, portfolio=portfolio)
    access.checkpoint()
    verify_legacy_cycle_scope(roots, before_read=access.checkpoint)
    return access


def _register_cycle_reference(access, selected):
    manifest = access.manifest(selected, cycle_reference=True)
    calendar = checked_calendar(access.stored, access.headers)
    for day in scoped_sessions(calendar, selected):
        admitted, _ = access.assess({**selected, "start": day, "end": day})
        if admitted:
            build_id = archive_build(access.roots.data, manifest, before_write=access.checkpoint)
            return {**manifest, "status": "recorded", "build_id": build_id}
    access.checkpoint()
    return {**manifest, "status": "partial", "reason": "no_qualified_observation"}


def operate_research_build(roots, args, selection):
    access = authorize_research_access(roots, args.research_grant)
    create = args.command == "build-daily"
    if "date_view" in access.stored["plan"] and not (create and args.cycle_reference):
        raise ResearchBuildError("Use a cycle reference and the inherited Discovery cut for an ETF date view")
    if create:
        selected = access.selection(access.grant["selection"], **selection)
        if args.cycle_reference:
            return _register_cycle_reference(access, selected)
        manifest = access.manifest(selected)
    else:
        manifest = access.read_build(args.build)
        selected = access.selection(manifest["selection"], **selection)
    admitted, gaps = access.assess(selected)
    access.checkpoint()
    if not admitted:
        return {**manifest, "status": "partial", "reason": "no_qualified_observation",
                "selection": selected, "gaps": gaps}
    values = access.materialize(access.eligible_objects(admitted))
    if create:
        build_id = archive_build(roots.data, manifest, before_write=access.checkpoint)
        return {**manifest, "status": "recorded", "build_id": build_id, "gaps": gaps}
    return {**manifest, "scope": "etf_research_build_read_v1", "status": "completed", "selection": selected,
            "observations": values, "gaps": gaps}
