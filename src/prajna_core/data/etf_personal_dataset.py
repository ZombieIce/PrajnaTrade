"""Source intake for new personal ETF datasets; not authority to read observations."""

import fcntl
import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, replace
from dataclasses import field as data_field
from datetime import date, datetime
from functools import cached_property
from threading import get_ident
from typing import TYPE_CHECKING
from unicodedata import normalize

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.daily_builds import daily_selection, read_build_manifest
from prajna_core.data.daily_cycles import (
    check_shared_cycle_schedule,
    daily_records,
    protect_legacy_replay,
    protected_sessions,
)
from prajna_core.data.etf_decision_control import (
    ControlBinding,
    DecisionStopped,
    bind_controls,
    decision_control,
)
from prajna_core.data.etf_evidence_refs import (
    FieldEvidencePermissionError,
    evidence_deadline,
    field_read_scope,
    require_current_evidence,
)
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE
from prajna_core.data.etf_handoff import (
    check_view_bindings,
    publish_frozen_subset_reference,
    publish_frozen_subset_reference_locked,
    read_field_handoff_headers,
    read_independent_headers,
    read_migrated_view,
)
from prajna_core.data.etf_research_builds import (
    assess_native_etf_facts,
    materialize_native_etf_cells,
    member_requests,
    selected_native_etf_objects,
    selected_native_etf_partitions,
)
from prajna_core.data.etf_research_cycle_plan import checked_calendar, plan_split, scoped_sessions
from prajna_core.data.etf_research_cycles import native_etf_coverage, native_etf_planning_evidence
from prajna_core.data.etf_scoring_window import ScoringWindowError, scoring_sessions
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.market_storage import current_market_owner_and_lake, validate_market_roots
from prajna_core.data.market_versions import (
    ETF_DATASET_BUILD_SCHEMA,
    MarketObjectIntegrityError,
    archive_build_locked,
    market_lake,
    member_source,
    read_pack_receipt,
    require_retained_parquet_refs,
)
from prajna_core.data.native_cycle_guard import (
    PERSONAL_DATASET_CYCLE,
    PERSONAL_DATASET_ORIGIN,
    PERSONAL_DATASET_RECORDS,
    CycleProtectionError,
    append_personal_dataset_cycle,
    inherited_personal_split,
    personal_dataset_origin_record,
    shared_native_cycle_records,
)
from prajna_core.data.standard_selection import selected_etf_symbols
from prajna_core.market.pit import observed_signal_clock
from prajna_core.workspace.roots import WorkspaceRoots, read_workspace_state
from prajna_core.workspace.setup import (
    RunWorkspaceBinding,
    owner_workspace_reference,
    previous_overlap_owners,
    verified_discovery_entry,
    workspace_state_lock,
)
from prajna_core.workspace.storage import open_existing_directory, validate_private_directory

if TYPE_CHECKING:
    from prajna_core.data.etf_frozen_layout import FrozenLayout

_NEW_WORKSPACE = "Use a fresh managed workspace with its own private ETF data root"
_SOURCE_SCHEMA = "personal_etf_dataset_source_v1"
_SOURCE = "baostock-public-daily"
_PURPOSE = "historical_discovery"
_FIELDS = ("etf_close", "etf_open", "suspended")
_CUT_SCOPE = "personal_etf_dataset_cut_v1"
_NO_DATASET = "No unique verified personal ETF dataset matches this selection"


class DatasetIntakeError(ValueError):
    """A safe operator diagnostic, without file paths or private record details."""


class _WithdrawnSource(DatasetIntakeError):
    """A verified withdrawal excludes this scope from candidate selection."""


@dataclass(frozen=True)
class _DatasetIntake:
    roots: WorkspaceRoots
    name: str
    owner: str
    lake: tuple[int, int]
    symbols: tuple[str, ...]
    dates: DateRange
    data_kind: str = "real"
    fixture_recipe: str | None = None
    independent_history: dict | None = None

    def origin(self):
        return {"schema": PERSONAL_DATASET_ORIGIN, "owner": self.owner, "lake": list(self.lake),
                "data_kind": self.data_kind, "fixture_recipe": self.fixture_recipe}


def normalize_personal_dataset_name(value):
    """Canonicalize a user-supplied personal basket name for every formal operator."""
    name = normalize("NFC", value).strip()
    if (not 1 <= len(name) <= 64 or not any(c.isalnum() for c in name)
            or any(not (c.isalnum() or c in " .·_-") for c in name)):
        raise DatasetIntakeError("Use a short ETF dataset name with letters, numbers or separators")
    return name


def _lake_identity(roots):
    return _directory_identity(market_lake(roots.data))


def _directory_identity(lake):
    fd = open_existing_directory(lake)
    try:
        stat = os.fstat(fd)
        return stat.st_dev, stat.st_ino
    finally:
        os.close(fd)


def _local_origin(request):
    return request.roots.state_path.parent / PERSONAL_DATASET_RECORDS / "origin.json"


def _origin_owner(roots, record, active, *, verify_installation=False):
    if record["owner"] == active:
        return active
    # The origin is the stable dataset owner; a staged generation only
    # supplies identity evidence. It does not grant source rights.
    predecessors = previous_overlap_owners(roots)
    if predecessors is None or record["owner"] not in predecessors:
        raise DatasetIntakeError(_NEW_WORKSPACE)
    if verify_installation:
        verified_discovery_entry(roots, read_workspace_state(roots.root))
    return record["owner"]


def _check_origin(request, run=None, *, expected_owner=None, batch_owner=None):
    roots = request.roots
    if run is None:
        validate_market_roots(roots)
        active = owner_workspace_reference(roots)
        identity = _lake_identity(roots)
    else:
        if run.binding.roots != roots:
            raise DatasetIntakeError(_NEW_WORKSPACE)
        active, lake = current_market_owner_and_lake(run.binding)
        identity = _directory_identity(lake)
    if expected_owner is not None and active != expected_owner:
        raise DatasetIntakeError("Changed active Validation owner")
    if identity != request.lake or _legacy_research_exists(roots):
        raise DatasetIntakeError(_NEW_WORKSPACE)
    origin = _local_origin(request)
    validate_private_directory(origin.parent)
    record = personal_dataset_origin_record(market_lake(roots.data) if run is None else lake)
    # Inside a locked metadata batch the predecessor relation is checked
    # at entry and exit. Still sample the active root, lake and origin each time.
    if batch_owner is not None and active != batch_owner:
        raise DatasetIntakeError(_NEW_WORKSPACE)
    if (record is None or (batch_owner is None and _origin_owner(roots, record, active) != request.owner)
            or any(record[key] != value for key, value in request.origin().items())):
        raise DatasetIntakeError(_NEW_WORKSPACE)
    return record


def _withdrawals(request, origin):
    folder = _local_origin(request).parent
    expected = set(origin["withdrawals"])
    observed = set()
    entries = []
    for path in folder.glob("withdrawn-*.json"):
        record = json.loads(read_local_packet(path, "ETF source withdrawal", limit=131072))
        key = digest(record)
        if (key not in expected or path.name != f"withdrawn-{key}.json"
                or record.get("scope") != "personal_etf_source_withdrawal_v1"
                or record.get("owner") != request.owner):
            raise DatasetIntakeError("Cannot verify ETF source withdrawals")
        observed.add(key)
        entries.append(record)
    if observed != expected:
        raise DatasetIntakeError("Cannot verify ETF source withdrawals")
    return entries


def _require_named_source_rights(request, run=None):
    _check_withdrawals(request, _check_origin(request, run))


def _check_withdrawals(request, origin):
    symbols = set(request.symbols)
    for record in _withdrawals(request, origin):
        for shard in record["shards"]:
            bounds = DateRange(**shard["interval"])
            if (symbols & set(shard["symbols"])
                    and request.dates.start <= bounds.end and bounds.start <= request.dates.end):
                raise _WithdrawnSource("ETF dataset source permission is not current")


def _check_named_intake(request):
    _require_named_source_rights(request)
    shared_native_cycle_records(market_lake(request.roots.data))
    if request.independent_history is None and any(
            row["name"] == request.name and row.get("independent_history") is not None
            for _, row in _source_rows(request)):
        raise DatasetIntakeError("Independent ETF dataset name requires its original confirmation")


def verify_named_dataset_intake(request):
    """Caller holds the existing history intake lock for the complete source operation."""
    roots = request.roots
    with legacy_v1.writer_lock(market_lake(roots.data)), workspace_state_lock(roots):
        _check_named_intake(request)


def _legacy_research_exists(roots):
    # Presence only. Never open a legacy credential or receipt. The first
    # reservation separately requires an empty market lake.
    state = roots.state_path.parent
    return any((state / name).exists() or (state / name).is_symlink()
               for name in ("etf-research", "etf-portfolio-reports", "etf-threshold-reports"))


def _write(path, body):
    legacy_v1.write_text_atomic(path, canonical_json(body) + "\n", mode=0o600,
                                reject_symlink=True, require_unlinked=True)


@contextmanager
def _intake_lock(lake):
    fd = open_existing_directory(lake)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def begin_dataset_intake(roots, args, *, symbols):
    """Bind an explicit official acquisition request to the live local owner before transfer."""
    if (args.mode != "execute" or not args.personal_research or args.version is not None
            or args.replay_precision is not None):
        raise DatasetIntakeError("Use --dataset with an explicit --execute --personal-research request")
    name = normalize_personal_dataset_name(args.dataset)
    dates = DateRange(args.start, args.end)
    if date.fromisoformat(dates.end) >= datetime.now(legacy_v1.CN_TZ).date():
        raise DatasetIntakeError("Only settled history through yesterday is supported")
    symbols = tuple(selected_etf_symbols(symbols))
    return _begin_intake(roots, name, dates, symbols, data_kind="real", fixture_recipe=None)


def _begin_intake(roots, name, dates, symbols, *, data_kind, fixture_recipe):
    if roots.data != roots.root / "PrajnaData":
        raise DatasetIntakeError(_NEW_WORKSPACE)
    try:
        owner = owner_workspace_reference(roots)
        verified_discovery_entry(roots, read_workspace_state(roots.root))
        request = _DatasetIntake(roots, name, owner, _lake_identity(roots), symbols, dates, data_kind, fixture_recipe)
        origin = _local_origin(request)
        lake = market_lake(roots.data)
        # History and this origin reservation share the existing per-lake
        # intake lock. No provider call is made while holding the setup lock.
        with _intake_lock(lake), workspace_state_lock(roots):
            if not origin.parent.exists() and not origin.parent.is_symlink():
                if _legacy_research_exists(roots) or any(lake.iterdir()):
                    raise DatasetIntakeError(_NEW_WORKSPACE)
                origin.parent.mkdir(mode=0o700)
                _write(origin, {**request.origin(), "freeze": None, "withdrawals": []})
            else:
                record = personal_dataset_origin_record(lake)
                if record is None:
                    raise DatasetIntakeError(_NEW_WORKSPACE)
                request = replace(request, owner=_origin_owner(roots, record, owner_workspace_reference(roots)))
            _check_origin(request)
    except (ValueError, OSError, KeyError, RuntimeError) as exc:
        raise DatasetIntakeError(_NEW_WORKSPACE) from exc
    return request


def record_personal_dataset_fixture(roots, name, recipe):
    """Admit only the product's named deterministic engineering fixture."""
    from prajna_core.data.etf_handoff import publish_personal_fixture
    from prajna_core.data.etf_personal_fixture import (
        FIXTURE_NAMES,
        fixture_symbols,
        fixture_windows,
    )

    if recipe not in FIXTURE_NAMES:
        raise DatasetIntakeError("Select the supported personal ETF synthetic fixture recipe")
    windows = fixture_windows(recipe)
    request = _begin_intake(roots, normalize_personal_dataset_name(name), DateRange(windows[0][0], windows[-1][1]),
                            fixture_symbols(recipe), data_kind="synthetic", fixture_recipe=recipe)

    def current():
        _require_named_source_rights(request)

    with _intake_lock(market_lake(roots.data)):
        verify_named_dataset_intake(request)
        retained = _fixture_source_version(request)
        if retained is None:
            result = publish_personal_fixture(roots, before_read=current, recipe=recipe)
            if result["status"] != "recorded" or result["data_kind"] != "synthetic" or result["requests"] != 0:
                raise DatasetIntakeError("Cannot verify the recorded personal ETF fixture")
            retained = result["etf_handoff_version"]
        source = record_dataset_source(request, retained)
    return {"scope": "personal_etf_fixture_intake_v1", "status": "recorded", "data_kind": "synthetic",
            "source_version_id": source["source_version_id"], "requests": 0, "dataset_source": source,
            "formal_validation_eligible": False, "shadow_eligible": False}


def _fixture_source_version(request):
    origin = _check_origin(request)
    versions = set()
    for path in _local_origin(request).parent.glob("source-*.json"):
        row = json.loads(read_local_packet(path, "dataset source", limit=16384))
        if (path != _source_path(request, digest(row)) or row.get("schema") != _SOURCE_SCHEMA
                or row.get("owner") != request.owner or row.get("data_kind") != "synthetic"):
            raise DatasetIntakeError("Cannot verify the local ETF fixture sources")
        versions.add(sha256_text(row["source_version_id"], "ETF fixture version"))
    if len(versions) > 1 or (not versions and origin["freeze"] is not None):
        raise DatasetIntakeError("Cannot verify the retained personal ETF fixture source")
    # After any cut, reuse authenticated metadata only. Never run the source
    # publisher's full archive verification on a repeated fixture command.
    return next(iter(versions), None)


def record_dataset_source(request, source_version_id):
    """Pin only the version returned by the official named history intake."""
    roots = request.roots
    version = sha256_text(source_version_id, "ETF source version")
    source = _verify_source(request, version)
    key, body = source.key, source.body
    path = _source_path(request, key)
    with legacy_v1.writer_lock(market_lake(roots.data)), workspace_state_lock(roots):
        _check_named_intake(request)
        source.check_rights()
        if path.exists() or path.is_symlink():
            if json.loads(read_local_packet(path, "dataset source", limit=16384)) != body:
                raise DatasetIntakeError("Cannot verify the existing dataset source record")
        else:
            _write(path, body)
    return {
        "scope": _SOURCE_SCHEMA, "status": "recorded", "name": request.name, "source": body["source"],
        "data_kind": body["data_kind"], "source_id": key, "source_version_id": version, "symbols": list(request.symbols),
        "ready_for_discovery": False,
    }


def _frozen_parent(records, version):
    matching = [r for r in records if r.get("scope") == PERSONAL_DATASET_CYCLE and r["version_id"] == version]
    if len(matching) != 1:
        raise DatasetIntakeError("Choose the exact source version of one existing frozen ETF dataset")
    return matching[0]


def _verify_subset_members(source, parent, selection, symbols, eligible, compact):
    """Authenticate only admitted cells of explicitly member-backed source shards."""
    from prajna_core.data.etf_members import materialize
    from prajna_core.data.etf_subset_member_refs import subset_member_indexes

    data = source.request.roots.data
    pins = subset_member_indexes(
        data, parents=[source.body["source_version_id"]], interval=source.stored["plan"]["interval"],
        symbols=symbols, workspace_ref=source.request.owner, warmup=parent["warmup"],
        development=parent["development"], validation=parent["validation"], checkpoint=source.checkpoint,
    )
    if not pins or pins != {s: source.stored["member_indexes"][s] for s in symbols}:
        raise ValueError("Missing frozen parent member binding")
    selected = _narrow(selection, symbols=list(symbols))
    _, _, objects = _assessment(source, selected, eligible)
    scoped = {key: cells for key, cells in objects.items() if key[0] in compact}
    materialize(data, {**source.stored, "member_indexes": pins}, scoped, source.checkpoint)


def record_offline_subset(roots, name, parent_version, symbols, dates):
    """Register an independent strict subset of one frozen source, not another acquisition."""
    name = normalize_personal_dataset_name(name)
    parent_version = sha256_text(parent_version, "frozen ETF parent version")
    anchor = _checked_anchor(roots, name)  # Never initialize a fresh owner on an offline request.
    request = replace(anchor, symbols=tuple(selected_etf_symbols(symbols)), dates=dates)
    lake = market_lake(roots.data)
    with _intake_lock(lake):
        verify_named_dataset_intake(request)
        shared = shared_native_cycle_records(lake)
        parent = _frozen_parent(shared, parent_version)
        source = _load_source(roots, parent["dataset_name"], key=parent["source_id"])
        if (source.request.data_kind != "real" or "date_view" in source.stored["plan"]
                or source.body["source_version_id"] != parent_version or dates != source.request.dates
                or not set(request.symbols) < set(source.request.symbols)):
            raise DatasetIntakeError("Choose a strict subset and the exact archive interval of its frozen ETF parent")
        selection, _ = _verified_frozen_parts(roots, source, parent, shared)
        # The verified parent already classified each ETF on this exact path; a
        # confirmed suspension is not a data gap and does not create an opening price.
        if any(issue["reason"] != "confirmed_halt" for symbol in request.symbols
               for issue in parent["coverage"][symbol].get("session_issues", ())):
            raise DatasetIntakeError("ETF subset has incomplete frozen Development evidence; no transfer attempted")
        eligible = set(parent["warmup"] + parent["development"])
        members = {s["version_id"] for s in source.stored["shards"] if set(s["securities"]) <= set(request.symbols)}
        compact = {v for v in members if member_source(source.headers[v])}
        try:
            require_retained_parquet_refs(roots.data, (p["sha256"] for version in members - compact
                                          for p in source.headers[version]["partitions"]
                                          if p["date"] in eligible and p["table"] in {"daily", "status"}))
            if compact:
                _verify_subset_members(source, parent, selection, request.symbols, eligible, compact)
        except FieldEvidencePermissionError as exc:
            raise DatasetIntakeError("ETF evidence permission revoked or expired") from exc
        except DatasetIntakeError:
            raise
        except MarketObjectIntegrityError as exc:
            raise DatasetIntakeError("ETF subset archive is incomplete or unsafe; restore the original archive") from exc
        except ValueError as exc:
            raise DatasetIntakeError("Cannot verify the frozen ETF subset scope or evidence") from exc
        if any(row["name"] == name for _, row in _source_rows(request)):
            # Even after an installation change, re-read the same immutable owner-bound view.
            existing = _load_source(roots, name)
            if (existing.request != request
                    or existing.stored["plan"].get("date_view", {}).get("parents") != [parent_version]):
                raise DatasetIntakeError("The named ETF source already exists with a different selection")
            version = existing.body["source_version_id"]
        else:
            version = publish_frozen_subset_reference(roots, request.symbols, dates, parent_version, source.checkpoint)
        result = record_dataset_source(request, version)
        return {"scope": "etf_history_v1", "status": "recorded", "requests": 0, "transfers": [],
                "data_kind": request.data_kind, "symbols": list(request.symbols), "interval": dates.to_json(),
                "etf_handoff_version": version, "dataset_source": result, "ready_for_discovery": False,
                "formal_validation_eligible": False, "shadow_eligible": False}


def _source_path(request, key):
    return _local_origin(request).with_name(f"source-{sha256_text(key, 'ETF source record')}.json")


def _verify_source(request, version, *, price_bindings=None):
    def current():
        _check_origin(request)

    if request.data_kind == "synthetic":
        stored, headers, receipts, source, archive = _verify_fixture_source(request, version, current)
    elif request.data_kind == "real" and request.fixture_recipe is None:
        stored, headers, receipts = read_field_handoff_headers(request.roots, version, current, price_bindings=price_bindings)
        source, archive = _SOURCE, PERSONAL_ARCHIVE
    else:
        raise DatasetIntakeError("Cannot verify the personal ETF source kind")
    return _source_from_headers(request, version, stored, headers, receipts, source, archive)


def _source_from_headers(request, version, stored, headers, receipts, source, archive):
    plan = stored["plan"]
    if (plan["data_kind"] != request.data_kind or plan["archive_reference"] != archive
            or plan["interval"] != request.dates.to_json() or tuple(plan["etf_symbols"]) != request.symbols
            or not headers or any(header["source"] != source or header["price_basis"] != "unadjusted"
                                  or header["license"] != {"reference": archive,
                                                           "scope": "private_research_and_archive"}
                                  for header in headers.values())):
        raise DatasetIntakeError("The verified history does not match this dataset source selection")
    deadline = evidence_deadline(receipts.values())
    body = {
        "schema": _SOURCE_SCHEMA, "name": request.name, "owner": request.owner, "source": source,
        "purpose": _PURPOSE, "source_version_id": version, "data_kind": request.data_kind,
        "archive_reference": archive, "symbols": list(request.symbols),
        "interval": plan["interval"], "evidence_plan_id": stored["plan_id"],
        "calendar_sha256": stored["calendar_sha256"],
        "source_deadline": deadline.isoformat() if deadline is not None else None,
    }
    if request.independent_history is not None:
        body["independent_history"] = request.independent_history
    return _PinnedSource(request, digest(body), body, stored, headers, receipts, deadline)


def _checked_fixture_recipe(request):
    from prajna_core.data.etf_personal_fixture import (
        FIXTURE_NAMES,
        fixture_symbols,
        fixture_windows,
    )

    recipe = request.fixture_recipe
    if recipe not in FIXTURE_NAMES:
        raise DatasetIntakeError("Cannot verify the fixed personal ETF fixture selection")
    windows = fixture_windows(recipe)
    if request.symbols != fixture_symbols(recipe) or request.dates != DateRange(windows[0][0], windows[-1][1]):
        raise DatasetIntakeError("Cannot verify the fixed personal ETF fixture selection")
    return recipe


def _verify_fixture_source(request, version, current):
    from prajna_core.data.etf_personal_fixture import (
        FIXTURE_ARCHIVE,
        FIXTURE_EVIDENCE_PURPOSE,
        FIXTURE_SOURCE,
        verify_fixture_windows,
    )

    recipe = _checked_fixture_recipe(request)
    stored, headers, receipts = read_field_handoff_headers(request.roots, version, current,
                                                         purpose=FIXTURE_EVIDENCE_PURPOSE)
    if not verify_fixture_windows(recipe, (header["acquisition"]["plan"] for header in headers.values())):
        raise DatasetIntakeError("Cannot verify the fixed personal ETF fixture source")
    return stored, headers, receipts, FIXTURE_SOURCE, FIXTURE_ARCHIVE


@dataclass(frozen=True)
class _RunReadContext:
    """Fixed expectations inside a locked named view; no previous reads or decisions."""
    binding: RunWorkspaceBinding
    source_bytes: bytes
    controls: ControlBinding | None = None
    independent_evidence: tuple[str, str] | None = None  # Exact scope digest and admitted evidence digest.


@dataclass(frozen=True)
class _RegisteredSource:
    request: _DatasetIntake
    key: str
    body: dict


@dataclass(frozen=True)
class _PinnedSource(_RegisteredSource):
    stored: dict
    headers: dict
    receipts: dict
    deadline: datetime | None
    run: _RunReadContext | None = None
    parent_freeze_digest: str | None = None
    original_layout: tuple | None = None
    original_parent: "_PinnedSource | None" = None
    view_bindings: tuple | None = None
    freeze_digest: str | None = None

    def bind_original_layout(self):
        """Pin a migrated source at admission, including the exact parent of a date view."""
        from prajna_core.data.etf_members import layout

        if "member_indexes" in self.stored:
            return self
        parents = self.stored["plan"].get("date_view", {}).get("parents", [self.body["source_version_id"]])
        if len(parents) != 1:
            return self
        version, = parents
        pins = layout(self.request.roots.data, version)
        if pins is None:
            return self
        return replace(self, original_layout=(version, tuple(sorted(pins.items()))))

    def check_rights(self):
        require_current_evidence(self.deadline)
        # Withdrawal of a physical source shard applies to every alias or
        # replacement that still depends on that shard.
        _require_named_source_rights(self.request, self.run)
        self.checked_parent()

    def checked_parent(self):
        binding = self.request.independent_history
        if binding is not None:
            if not isinstance(binding, dict):
                raise DatasetIntakeError("Invalid independent ETF history binding")
            parent_key = sha256_text(binding.get("parent_source_id"), "independent ETF parent source")
            path = _source_path(self.request, parent_key)
            raw = read_local_packet(path, "ETF parent source", limit=16384)
            parent = json.loads(raw)
            if (digest(parent) != parent_key or parent.get("owner") != self.request.owner
                    or parent.get("source_version_id") != binding.get("parent_version_id")
                    or parent.get("independent_history") is not None):
                raise DatasetIntakeError("Independent ETF parent source changed")
            return path.name, raw
        return None

    def checkpoint(self):
        self.check_rights()
        self.check_registration()

    def check_registration(self):
        if self.original_layout is not None:
            from prajna_core.data.etf_members import layout

            version, pins = self.original_layout
            if layout(self.request.roots.data, version) != dict(pins):
                raise DatasetIntakeError("Changed original ETF source layout")
        path = _source_path(self.request, self.key)
        raw = read_local_packet(path, "dataset source", limit=16384)
        if self.run is not None and raw == self.run.source_bytes:
            return
        if json.loads(raw) != self.body:
            raise DatasetIntakeError("The original ETF dataset source changed")

    @cached_property
    def by_session(self):
        indexed = {}
        for version, receipt in self.receipts.items():
            origin = receipt["field_evidence"]
            for fact in origin["cells"]:
                matches = indexed.setdefault(fact["session"], {})
                shard = matches.setdefault(version, {**receipt, "field_evidence": {**origin, "cells": []}})
                shard["field_evidence"]["cells"].append(fact)
        return indexed

    def assess(self, selection):
        receipts = self.receipts
        if selection["start"] == selection["end"]:
            receipts = self.by_session.get(selection["start"], {})
        return assess_native_etf_facts(self.stored, receipts, selection,
                                       data_kind=self.body["data_kind"], purpose=_PURPOSE, allow_l3=True)


def _checked_anchor(roots, name):
    if roots.data != roots.root / "PrajnaData":
        raise DatasetIntakeError(_NEW_WORKSPACE)
    active = owner_workspace_reference(roots)
    record = personal_dataset_origin_record(market_lake(roots.data))
    if record is None:
        raise DatasetIntakeError(_NEW_WORKSPACE)
    owner = _origin_owner(roots, record, active, verify_installation=True)
    anchor = _DatasetIntake(roots, name, owner, _lake_identity(roots), (), DateRange("2000-01-01", "2000-01-01"),
                            record["data_kind"], record["fixture_recipe"])
    _check_origin(anchor)
    return anchor


def _source_rows(anchor, *, key=None):
    folder = _local_origin(anchor).parent
    paths = [_source_path(anchor, key)] if key is not None else sorted(folder.glob("source-*.json"))
    for path in paths:
        row = json.loads(read_local_packet(path, "dataset source", limit=16384))
        source_key = digest(row)
        if (path != _source_path(anchor, source_key) or row.get("schema") != _SOURCE_SCHEMA
                or row.get("owner") != anchor.owner or row.get("data_kind") != anchor.data_kind):
            raise DatasetIntakeError("Cannot verify the local ETF dataset source index")
        yield source_key, row


def _registration(anchor, key, version=None):
    if version is not None:
        version = sha256_text(version, "ETF source version")
    matches = [(k, row) for k, row in _source_rows(anchor, key=key)
               if row["name"] == anchor.name and (version is None or version == row["source_version_id"])]
    if len(matches) != 1:
        raise DatasetIntakeError(_NO_DATASET)
    key, row = matches[0]
    request = _DatasetIntake(anchor.roots, anchor.name, anchor.owner, anchor.lake, tuple(selected_etf_symbols(row["symbols"])),
                             DateRange(**row["interval"]), anchor.data_kind, anchor.fixture_recipe,
                             row.get("independent_history"))
    return _RegisteredSource(request, key, row)


def _admit_migrated(registered, version, parent_id, pins, controls):
    """Use the sealed parent registration and the child's own field evidence under both locks."""
    from prajna_core.data.daily_package import package_instant

    request = registered.request
    roots = request.roots
    lake = market_lake(roots.data)
    shared = shared_native_cycle_records(lake)
    parent = _frozen_parent(shared, parent_id)
    registration, _ = _report_source(replace(request, name=parent["dataset_name"]), parent, shared)
    if (registration.key != request.independent_history["parent_source_id"]
            or registration.body["source_version_id"] != parent_id or registration.request.independent_history):
        raise DatasetIntakeError("Changed independent ETF parent registration")
    run = _RunReadContext(RunWorkspaceBinding(roots), (canonical_json(registered.body) + "\n").encode("ascii"), controls)
    active = run.binding.current_owner()
    deadlines = [package_instant(r.body["source_deadline"], "source deadline")
                 for r in (registered, registration) if r.body["source_deadline"] is not None]
    deadline = min(deadlines, default=None)

    def current(*, boundary=False):
        origin = _check_origin(request, run, batch_owner=None if boundary else active)
        if boundary and run.binding.current_owner() != active:
            raise DatasetIntakeError("Changed ETF owner during admission")
        _check_withdrawals(registration.request, origin)
        _check_withdrawals(request, origin)
        if not controls.matches(_source_path(request, registered.key)):
            raise DatasetIntakeError("Changed ETF controls during admission")
        require_current_evidence(deadline)

    current(boundary=True)
    child, stored, bindings = read_migrated_view(roots, version, parent_id, current)
    current(boundary=True)
    source = _source_from_headers(request, version, *child, _SOURCE, PERSONAL_ARCHIVE)
    if (source.key != registered.key or source.body != registered.body
            or stored["plan_id"] != registration.body["evidence_plan_id"]
            or stored["calendar_sha256"] != registration.body["calendar_sha256"]
            or stored["plan"]["etf_symbols"] != list(registration.request.symbols)):
        raise DatasetIntakeError("Changed registered ETF handoff")
    # The parent is only an archive reference. Do not give this child a
    # projection or read authority over the parent's other members.
    original = _PinnedSource(registration.request, registration.key, registration.body, stored, {}, {}, deadline)
    source = replace(source, run=run, original_parent=original, original_layout=(parent_id, tuple(sorted(pins.items()))),
                     parent_freeze_digest=digest(parent), view_bindings=bindings, deadline=deadline)
    _verified_independent_schedule(source, shared, daily_records(lake))
    source.checkpoint()
    return source


def _load_source(roots, name, *, version=None, key=None, withdrawn=False, confirming=None, price=None, price_bindings=None):
    # Verify private ownership and the origin anchor before enumerating names.
    # The named price caller already verified this anchor under both locks.
    anchor, controls = price if price is not None else (_checked_anchor(roots, name), None)
    if anchor.roots != roots or anchor.name != name:
        raise DatasetIntakeError("Invalid ETF source anchor")
    registered = _registration(anchor, key, version)
    request, key, row = registered.request, registered.key, registered.body
    version = sha256_text(row["source_version_id"], "ETF source version")
    if price and request.independent_history is not None:
        from prajna_core.data.etf_members import layout

        parent_id = sha256_text(request.independent_history.get("parent_version_id"), "ETF parent")
        pins = layout(roots.data, parent_id)
        if pins is not None:
            return _admit_migrated(registered, version, parent_id, pins, controls)
        run = _RunReadContext(RunWorkspaceBinding(roots), (canonical_json(row) + "\n").encode("ascii"))
        child = read_independent_headers(roots, version, parent_id, lambda: _check_origin(request, run))
        source = _source_from_headers(request, version, *child, _SOURCE, PERSONAL_ARCHIVE).bind_original_layout()
        if source.original_layout:
            raise DatasetIntakeError("Changed original ETF source layout")
    else:
        source = _verify_source(request, version, price_bindings=price_bindings)
    if source.key != key or source.body != row:
        raise DatasetIntakeError("The original ETF dataset source changed")
    if not withdrawn and source.request.independent_history is not None:
        lake = market_lake(roots.data)
        shared = shared_native_cycle_records(lake, confirming=confirming)
        _, original = _verified_independent_schedule(source, shared, daily_records(lake))
        parent = _frozen_parent(shared, original.body["source_version_id"])
        source = replace(source, parent_freeze_digest=digest(parent))
    if not withdrawn:
        source.checkpoint()
    return source


def _initial_selection(source):
    interval = source.body["interval"]
    return {
        "symbols": list(source.request.symbols), "fields": list(_FIELDS), **interval,
        "as_of": f"{interval['end']}T15:31:00+08:00",
    }


def _narrow(original, **requested):
    dimensions = {
        "universe": {"symbols": original["symbols"]}, "fields": original["fields"],
        "interval": {k: original[k] for k in ("start", "end")}, "as_of": original["as_of"],
    }
    return daily_selection(dimensions, **requested)


def _assessment(source, selected, allowed):
    source.checkpoint()
    admitted, gaps = source.assess(selected)
    if any(row["session"] not in allowed for row in admitted + gaps):
        raise DatasetIntakeError("ETF dataset selection would leave its frozen Development window")
    requests = selected_native_etf_objects(admitted, source.headers, source.receipts)
    return admitted, gaps, requests


def _plan_initial(source, selected, shared, legacy, warmup, split):
    dates = scoped_sessions(checked_calendar(source.stored, source.headers), selected)
    protected = protected_sessions(shared + legacy)
    if source.request.independent_history is not None:
        if warmup != 120:
            raise DatasetIntakeError("Independent ETF history requires its original 120-session warmup")
        return _verified_independent_schedule(source, shared, legacy)[0]
    if view := source.stored["plan"].get("date_view"):
        # A subset cannot acquire earlier history merely because its late-listed peers were omitted.
        version, = view["parents"]
        parent = _frozen_parent(shared, version)
        required_days = parent["warmup"] + parent["development"] + parent["validation"]
        if (warmup != len(parent["warmup"]) or not set(required_days) <= set(dates)
                or protected.intersection(parent["warmup"] + parent["development"])):
            raise DatasetIntakeError("The subset must inherit the exact authorized parent ETF sessions")
        return {"status": "planned", **{key: parent[key] for key in ("warmup", "development", "validation")}}

    def admitted(day):
        if day in protected:
            raise CycleProtectionError("ETF dataset would cross a protected cycle")
        return source.assess({**selected, "start": day, "end": day})[0]

    required = {(symbol, field) for symbol in selected["symbols"] for field in selected["fields"]}
    evidence = native_etf_planning_evidence(admitted, selected["symbols"], source.body["data_kind"])
    return plan_split(dates, required, warmup=warmup, evidence=evidence, **split)


def _check_shared_archive(source, first):
    # The founding handoff is custody metadata, not a grant to read that basket's bars.
    parent = source.original_parent
    original = (parent.stored if parent and first["version_id"] == parent.body["source_version_id"]
                else read_pack_receipt(source.request.roots.data, first["version_id"]))
    if original["plan"]["interval"] != source.stored["plan"]["interval"]:
        raise DatasetIntakeError("An inherited ETF basket requires the original archive interval")

    def versions(handoff):
        result = {}
        for shard in handoff["shards"]:
            for symbol in shard["securities"]:
                result.setdefault(symbol, set()).add(shard["version_id"])
        return result

    before, now = versions(original), versions(source.stored)
    common = before.keys() & now.keys()
    if not common or any(before[s] != now[s] for s in common):
        raise DatasetIntakeError("An inherited ETF basket requires the same archived shared securities")


def _history_coverage(source, selection, days, admitted, gaps):
    coverage = native_etf_coverage(selection, admitted, days, source.body["data_kind"])
    present = {(r["symbol"], r["session"], r["field"]) for r in admitted}
    absent = {(r["symbol"], r["session"], r["field"]): r for r in gaps}
    identities = {symbol: detail for shard in source.stored["shards"]
                  for symbol, detail in shard["securities"].items()}
    for symbol, summary in coverage.items():
        identity = identities[symbol]
        summary["listing"] = identity["listing"]
        summary["field_gaps"] = []
        for day in days:
            for field in selection["fields"]:
                key = (symbol, day, field)
                if key in present:
                    continue
                row = absent.get(key, {})
                if day < identity["listing"]:
                    reason = "pre_listing"
                elif identity["delisting"] is not None and day >= identity["delisting"]:
                    reason = "post_delisting"
                elif row.get("presence") == "untraded_placeholder":
                    reason = "untraded_placeholder"
                elif field == "suspended":
                    reason = "unknown_status"
                else:
                    reason = row.get("reason", "missing_observation")
                summary["field_gaps"].append({"session": day, "field": field, "reason": reason})
    return coverage


def preview_independent_history(roots, name, parent_version, symbols, dates, *, effective_start=None):
    """Check an independent potential basket from current parent metadata, never register it."""
    name = normalize_personal_dataset_name(name)
    parent_version = sha256_text(parent_version, "frozen ETF parent version")
    symbols = list(selected_etf_symbols(symbols))
    require_no_personal_dataset_lease()
    _checked_anchor(roots, name)
    lake = market_lake(roots.data)
    with _intake_lock(lake), legacy_v1.writer_lock(lake), workspace_state_lock(roots):
        report, _, _ = _plan_independent_history(roots, name, parent_version, symbols, dates,
                                                effective_start=effective_start)
        return report


def _independent_original_pins(original, symbols):
    """Resolve original archived member layout, never the parent's narrower frozen columns."""
    from prajna_core.data.etf_members import layout

    pins = original.stored.get("member_indexes")
    if pins is None:
        pins = layout(original.request.roots.data, original.body["source_version_id"])
    if pins is None:
        return None
    if not isinstance(pins, dict) or not set(symbols) <= pins.keys():
        raise DatasetIntakeError("Incomplete independent ETF original member indexes")
    return {symbol: sha256_text(pins[symbol], "original ETF member index") for symbol in sorted(symbols)}


def _verify_independent_storage(candidate, original, schedule):
    """Preflight only native objects named by the admitted W+D facts."""
    from prajna_core.data.etf_members import check_member_ranges

    selected = _frozen_selection(candidate, schedule)
    admitted, _ = candidate.assess(selected)
    requests, pins_by_day = selected_native_etf_partitions(admitted, candidate.headers, candidate.receipts)
    window = set(schedule["warmup"] + schedule["development"])
    if any(day not in window for _, day, _ in requests):
        raise DatasetIntakeError("Independent ETF history leaves its authorized window")
    compact = {version for version, _, _ in requests if member_source(candidate.headers[version])}
    try:
        pins = _independent_original_pins(original, candidate.request.symbols)
        if pins is not None:
            # The normal portfolio prefers the original member even when the
            # native store also retains its dated partitions.
            check_member_ranges(candidate.request.roots.data, pins, requests, original.checkpoint)
        elif compact:
            raise DatasetIntakeError("Missing independent ETF original member layout")
        require_retained_parquet_refs(candidate.request.roots.data, (
            pin for (version, _, _), pin in pins_by_day.items() if version not in compact))
    except DatasetIntakeError:
        raise
    except (ValueError, OSError) as exc:
        raise DatasetIntakeError("Independent ETF original archive range is unavailable") from exc
    original.checkpoint()
    candidate.check_rights()


def record_independent_history(roots, name, parent_version, symbols, dates, *, effective_start=None, confirm):
    """Confirm an independently named source; only the normal cut can freeze it."""
    name = normalize_personal_dataset_name(name)
    parent_version = sha256_text(parent_version, "frozen ETF parent version")
    confirm = sha256_text(confirm, "independent ETF history confirmation")
    symbols = list(selected_etf_symbols(symbols))
    require_no_personal_dataset_lease()
    _checked_anchor(roots, name)
    lake = market_lake(roots.data)
    with _intake_lock(lake), legacy_v1.writer_lock(lake), workspace_state_lock(roots):
        anchor = _checked_anchor(roots, name)
        matches = [(key, row) for key, row in _source_rows(anchor) if row["name"] == name]
        if matches:
            if len(matches) != 1:
                raise DatasetIntakeError("Conflicting independent ETF dataset name")
            candidate = _load_source(roots, name, key=matches[0][0])
            binding = candidate.request.independent_history
            if (binding is None or digest(binding) != confirm or binding["parent_version_id"] != parent_version
                    or candidate.request.symbols != tuple(symbols) or candidate.request.dates != dates
                    or effective_start not in (None, binding["effective_start"])):
                raise DatasetIntakeError("Independent ETF dataset name has a different binding")
        else:
            _, binding, original = _plan_independent_history(roots, name, parent_version, symbols, dates,
                                                           effective_start=effective_start)
            if binding is None or digest(binding) != confirm:
                raise DatasetIntakeError("Independent ETF history changed; preview again before confirmation")
            request = replace(anchor, symbols=tuple(symbols), dates=dates, independent_history=binding)
            _check_named_intake(request)
            version = publish_frozen_subset_reference_locked(roots, symbols, dates, parent_version, original.checkpoint)
            candidate = _verify_source(request, version)
        shared = shared_native_cycle_records(lake)
        schedule, original = _verified_independent_schedule(candidate, shared, daily_records(lake))
        _verify_independent_storage(candidate, original, schedule)
        _check_named_intake(candidate.request)
        original.checkpoint()
        candidate.check_rights()
        if not matches:
            if any(row["name"] == name for _, row in _source_rows(anchor)):
                raise DatasetIntakeError("Independent ETF dataset name changed before confirmation")
            _write(_source_path(candidate.request, candidate.key), candidate.body)
        candidate.checkpoint()
        return {"scope": _SOURCE_SCHEMA, "status": "recorded", "name": name, "symbols": symbols,
                "data_kind": candidate.body["data_kind"], "source_id": candidate.key,
                "source_version_id": candidate.body["source_version_id"], "preview_id": confirm,
                "requests": 0, "transfers": [], "ready_for_discovery": False,
                "formal_validation_eligible": False, "shadow_eligible": False}


def _independent_history_binding(source, parent, founding, previous, name, symbols, schedule, evidence_id):
    """Bind precisely the current independent W/D/V plan, without observing V payload."""
    return {
        "scope": "personal_etf_independent_history_binding_v1", "name": name, "owner": source.request.owner,
        "lake": list(source.request.lake), "symbols": list(symbols), "interval": source.request.dates.to_json(),
        "parent_source_id": source.key, "parent_version_id": source.body["source_version_id"],
        "parent_dataset_id": parent["dataset_id"], "parent_cycle_id": parent["cycle_id"],
        "founding_cycle_id": founding["cycle_id"], "prior_cycle_id": previous["cycle_id"],
        "effective_start": schedule["warmup"][0],
        "schedule_sha256": digest({key: schedule[key] for key in ("warmup", "development", "validation")}),
        "evidence_sha256": evidence_id,
    }


def _independent_evidence_digest(admitted, gaps, window):
    def ordered(rows):
        return sorted((row for row in rows if row["session"] in window), key=canonical_json)

    return digest({"admitted": ordered(admitted), "gaps": ordered(gaps)})


def _independent_window_gaps(coverage, window):
    unresolved = set()
    for summary in coverage.values():
        halts = {issue["session"] for issue in summary.get("session_issues", ()) if issue["reason"] == "confirmed_halt"}
        unresolved.update(gap["session"] for gap in summary["field_gaps"]
                          if gap["session"] in window and gap["session"] not in halts)
        unresolved.update(issue["session"] for issue in summary.get("session_issues", ())
                          if issue["session"] in window and issue["reason"] != "confirmed_halt")
    return unresolved


def _independent_scope(source, selection, schedule):
    return digest({"source_id": source.key, "selection": selection,
                   "calendar": [schedule[k] for k in ("warmup", "development", "validation")]})


def _verified_independent_schedule(source, shared, legacy):
    """Recheck the immutable source binding without opening a protected price payload."""
    request, binding = source.request, source.request.independent_history
    if not isinstance(binding, dict) or binding.get("scope") != "personal_etf_independent_history_binding_v1":
        raise DatasetIntakeError("Invalid independent ETF history binding")
    parent_version = sha256_text(binding.get("parent_version_id"), "independent parent version")
    parent = _frozen_parent(shared, parent_version)
    founding = next(r for r in shared if r.get("scope") == PERSONAL_DATASET_CYCLE)
    prior = [r for r in shared if r["cycle_id"] == binding.get("prior_cycle_id")]
    if len(prior) != 1:
        raise DatasetIntakeError("Independent ETF history lost its original chain anchor")
    view = source.stored["plan"].get("date_view", {})
    if view.get("parents") != [parent_version] or source.request.data_kind != "real":
        raise DatasetIntakeError("Independent ETF history is not an exact original-parent view")
    anchor = (replace(request, name=parent["dataset_name"]) if source.view_bindings is not None
              else _checked_anchor(request.roots, parent["dataset_name"]))
    registration = _registration(anchor, parent["source_id"], parent_version)
    if registration.request.independent_history is not None:
        raise DatasetIntakeError("Independent ETF history cannot inherit another independent history")
    original = source.original_parent
    if original is None:
        original = _load_source(request.roots, parent["dataset_name"], key=parent["source_id"])
    else:
        if (original.key != registration.key or original.body != registration.body
                or original.request != registration.request):
            raise DatasetIntakeError("Changed independent ETF parent registration")
        original.checkpoint()
    if (original.key != binding.get("parent_source_id") or original.request.dates != request.dates
            or not set(request.symbols) <= set(original.request.symbols)
            or "date_view" in original.stored["plan"] or len(parent["warmup"]) != 120):
        raise DatasetIntakeError("Independent ETF history lost its original parent source")
    _check_shared_archive(source, founding)
    if source.view_bindings is not None or (
        source.run is not None and source.run.independent_evidence is not None and source.parent_freeze_digest
    ):
        # A migrated view has bound the parent at admission. For a legacy
        # layout, _load_source has just verified its original evidence again.
        # Reuse only the exact freeze, with fresh scope, rights and Build checks.
        _check_frozen_scope(request.roots, original, parent, shared)
        original.checkpoint()
        if digest(parent) != source.parent_freeze_digest:
            raise DatasetIntakeError("Independent ETF parent freeze changed")
        _check_registered_build(original, parent)
    else:
        _verified_frozen_parts(request.roots, original, parent, shared)
    cut = founding["development"][-1]
    selection = _initial_selection(source)
    calendar = scoped_sessions(checked_calendar(source.stored, source.headers), selection)
    start = binding.get("effective_start")
    if not isinstance(start, str) or start not in calendar or start > cut:
        raise DatasetIntakeError("Independent history requires its exact original start")
    window_days = [day for day in calendar if start <= day <= cut]
    validation = [day for day in calendar if day > cut]
    if (len(window_days) < 122 or window_days[-1] != cut or validation != founding["validation"]
            or validation != parent["validation"] or set(window_days).intersection(protected_sessions(shared + legacy))):
        raise DatasetIntakeError("Independent ETF history changed its protected boundary")
    schedule = {"status": "planned", "warmup": window_days[:120], "development": window_days[120:],
                "validation": validation}
    check_shared_cycle_schedule(schedule, shared + legacy)
    source.check_rights()
    selected = _frozen_selection(source, schedule)
    # Only the original full-history evidence for member layout lookup. All
    # parent, calendar, custody and live rights checks still run on each use.
    reviewed = source.run.independent_evidence if source.run is not None else None
    facts = _READ_FACTS.get()
    if facts is not None:
        key = source.request.lake, _independent_scope(source, selected, schedule)
    if reviewed is not None:
        scope, evidence_id = reviewed
        if scope != _independent_scope(source, selected, schedule):
            raise DatasetIntakeError("Independent ETF history scope changed")
    elif facts is not None and key in facts.history:
        evidence_id = facts.history[key]
    else:
        admitted, gaps = source.assess(selected)
        coverage = _history_coverage(source, selected, window_days, admitted, gaps)
        window = set(window_days)
        if _independent_window_gaps(coverage, window):
            raise DatasetIntakeError("Independent ETF history no longer has complete visible evidence")
        evidence_id = _independent_evidence_digest(admitted, gaps, window)
    expected = _independent_history_binding(original, parent, founding, prior[0], request.name,
                                            request.symbols, schedule, evidence_id)
    if expected != binding:
        raise DatasetIntakeError("Independent ETF history binding changed")
    original.checkpoint()
    source.check_rights()
    if facts is not None:
        facts.history[key] = evidence_id
    return schedule, original


def _plan_independent_history(roots, name, parent_version, symbols, dates, *, effective_start):
    """Caller holds the intake, writer and workspace locks; return only verified metadata."""
    lake = market_lake(roots.data)
    anchor = _checked_anchor(roots, name)
    freeze = _check_origin(anchor)["freeze"]
    if not isinstance(freeze, dict) or freeze["state"] != "recorded":
        raise DatasetIntakeError("Restore the original recorded ETF freeze before previewing history")
    shared = shared_native_cycle_records(lake)
    parent = _frozen_parent(shared, parent_version)
    source = _load_source(roots, parent["dataset_name"], key=parent["source_id"])
    if (source.body["source_version_id"] != parent_version or "date_view" in source.stored["plan"]
            or source.request.dates != dates or not set(symbols) <= set(source.request.symbols)
            or len(parent["warmup"]) != 120):
        raise DatasetIntakeError("Choose the original authorized ETF archive, explicit members and 120-session boundary")
    if any(row["name"] == name for _, row in _source_rows(anchor)):
        raise DatasetIntakeError("Independent ETF history preview is not an existing named dataset")
    _verified_frozen_parts(roots, source, parent, shared)
    founding = next(r for r in shared if r.get("scope") == PERSONAL_DATASET_CYCLE)
    _check_shared_archive(source, founding)
    if parent["validation"] != founding["validation"] or parent["development"][-1] != founding["development"][-1]:
        raise DatasetIntakeError("The ETF basket does not share the original Validation boundary and sessions")
    selection = _narrow(_initial_selection(source), symbols=symbols)
    calendar = scoped_sessions(checked_calendar(source.stored, source.headers), selection)
    cut = founding["development"][-1]
    visible = [day for day in calendar if day <= cut]
    legacy = daily_records(lake)
    if (not visible or visible[-1] != cut or [day for day in calendar if day > cut] != founding["validation"]
            or set(visible).intersection(protected_sessions(shared + legacy))):
        raise DatasetIntakeError("Independent history cannot cross or alter the original protected calendar")
    visible_selection = _narrow(selection, start=visible[0], end=cut, as_of=f"{cut}T15:31:00+08:00")
    admitted, gaps, _ = _assessment(source, visible_selection, set(visible))
    coverage = _history_coverage(source, visible_selection, visible, admitted, gaps)
    by_day = {day: [] for day in visible}
    for row in admitted:
        by_day[row["session"]].append(row)
    evidence = native_etf_planning_evidence(lambda day: by_day[day], symbols, source.body["data_kind"])
    required = {(symbol, field) for symbol in symbols for field in _FIELDS}
    anchor_checks = {}

    def observe(day, prior):
        found, issues = evidence(day, prior)
        anchor_checks[day] = (required - found, issues, prior)
        return found, issues

    if effective_start is not None and effective_start not in visible:
        raise DatasetIntakeError("Independent history requires an exact visible trading session")
    planned_calendar = calendar if effective_start is None else [day for day in calendar if day >= effective_start]
    schedule = plan_split(planned_calendar, required, warmup=120, evidence=observe,
                          **inherited_personal_split(founding))
    if effective_start is not None and (schedule["status"] != "planned" or schedule["warmup"][0] != effective_start):
        raise DatasetIntakeError("Independent history cannot start on the requested session")
    report = {"scope": "personal_etf_independent_history_preview_v1", "status": "partial",
              "data_kind": source.body["data_kind"], "proposed_name": name, "symbols": symbols,
              "source_version_id": parent_version, "parent_dataset_id": parent["dataset_id"],
              "archive_interval": dates.to_json(), "discovery_end": cut, "validation_sessions": len(parent["validation"]),
              "validation_calendar_digest": digest(parent["validation"]), "coverage": coverage,
              "requests": 0, "transfers": [], "market_payload_reads": 0, "registered": False,
              "ready_for_discovery": False, "formal_validation_eligible": False, "shadow_eligible": False}
    binding = None
    if schedule["status"] == "planned" and len(schedule["development"]) >= 2:
        if schedule["development"][-1] != cut or schedule["validation"] != parent["validation"]:
            raise DatasetIntakeError("Independent history changed the original protected calendar")
        check_shared_cycle_schedule(schedule, shared + legacy)
        warmup, development = schedule["warmup"], schedule["development"]
        before = visible[visible.index(warmup[0]) - 1] if warmup[0] != visible[0] else None
        missing, issues, prior = anchor_checks.get(before, (set(), {}, None))
        limiting = sorted({symbol for symbol, _ in missing if prior is None or issues.get(symbol) != "confirmed_halt"}
                          | {symbol for symbol, issue in issues.items() if issue == "missing_event_evidence"})
        window = set(warmup + development)
        unresolved = _independent_window_gaps(coverage, window)
        report.update(status="planned", effective_start=warmup[0],
                      metadata_coverage_status="partial" if unresolved else "complete",
                      unresolved_window_sessions=sorted(unresolved),
                      warmup={"start": warmup[0], "end": warmup[-1], "sessions": len(warmup)},
                      development={"start": development[0], "end": development[-1], "sessions": len(development)},
                      additional_scoring_sessions=len(development) - len(parent["development"]),
                      limiting_members=limiting)
        if not unresolved:
            evidence_id = _independent_evidence_digest(admitted, gaps, window)
            binding = _independent_history_binding(source, parent, founding, shared[-1], name, symbols, schedule,
                                                   evidence_id)
            report["preview_id"] = digest(binding)
    else:
        report.update(reason=schedule.get("reason", "insufficient_discovery_after_warmup"),
                      effective_start=None, additional_scoring_sessions=None,
                      metadata_coverage_status="partial",
                      limiting_members=sorted({symbol for missing, issues, _ in anchor_checks.values()
                                               for symbol in ({s for s, _ in missing} | set(issues))}))
    source.checkpoint()
    return report, binding, source


def _frozen_selection(source, schedule):
    warmup, development = schedule["warmup"], schedule["development"]
    days = warmup + development
    return _narrow(_initial_selection(source), start=days[0], end=days[-1],
                   as_of=f"{days[-1]}T15:31:00+08:00")


def _frozen_parts(source, schedule):
    days = schedule["warmup"] + schedule["development"]
    selected = _frozen_selection(source, schedule)
    facts = _assessment(source, selected, set(days))
    admitted, gaps, _ = facts
    coverage = native_etf_coverage(selected, admitted, days, source.body["data_kind"])
    evidence_id = digest({"admitted": admitted, "gaps": gaps})
    build, parts = _frozen_binding(source, schedule, selected, coverage, evidence_id)
    return build, parts, facts


def _frozen_binding(source, schedule, selected, coverage, evidence_id):
    warmup, development = schedule["warmup"], schedule["development"]
    build = {
        "schema": ETF_DATASET_BUILD_SCHEMA, "scope": "daily_build", "source_id": source.key,
        "version_id": source.body["source_version_id"], "owner": source.request.owner,
        "data_kind": source.body["data_kind"], "purpose": _PURPOSE, "selection": selected,
        "clock": observed_signal_clock(), "evidence_plan_id": source.body["evidence_plan_id"],
        "price_basis": "unadjusted", "formal_validation_eligible": False,
    }
    build_id = digest(build)
    frozen_id = digest({key: schedule[key] for key in ("warmup", "development", "validation")}
                       | {"calendar_sha256": source.body["calendar_sha256"]})
    reference = {
        "scope": "personal_etf_dataset_development_v1", "build_id": build_id, "frozen_id": frozen_id,
        "warmup": warmup, "dev_calendar": development, "selection": selected,
        "evidence_id": evidence_id,
    }
    snapshot = digest(reference)
    dataset = digest({"name": source.request.name, "source_id": source.key, "development": snapshot})
    return build, {
        "source_id": source.key, "workspace_ref": source.request.owner, "version_id": source.body["source_version_id"],
        "frozen_id": frozen_id, "dataset_id": dataset, "build_id": build_id, "dev_snapshot_id": snapshot,
        "coverage": coverage, "projection_reference": reference,
    }


def _cut_report(source, record):
    warmup, dev = record["warmup"], record["development"]
    return {
        **({"in_sample": True} if record.get("in_sample") else {}),
        "scope": _CUT_SCOPE, "status": record["status"], "dataset_name": source.request.name,
        "dataset_id": record["dataset_id"], "source_version_id": source.body["source_version_id"],
        "data_kind": source.body["data_kind"], "symbols": list(source.request.symbols),
        "warmup": {"start": warmup[0] if warmup else None, "sessions": len(warmup)},
        "development": {"start": dev[0], "end": dev[-1], "sessions": len(dev)},
        "validation_overlap_status": "unknown", "validation_overlap_count": None,
        "formal_validation_eligible": False, "shadow_eligible": False,
    }


def prepare_personal_dataset_cut(roots, name, *, warmup=120, split, source_version=None, confirm=None):
    """Reference-only preview and one confirmation for the initial fresh dataset cut."""
    name = normalize_personal_dataset_name(name)
    if (type(warmup) is not int or warmup < 0
            or set(split) - {"discovery_end", "holdout_years", "discovery_percent", "explore"}
            or "explore" in split and split["explore"] is not True):
        raise DatasetIntakeError("Choose a supported ETF dataset split and nonnegative warmup")
    if len(split) != 1:
        raise DatasetIntakeError("Choose exactly one ETF dataset split")
    if confirm is not None:
        sha256_text(confirm, "ETF cut confirmation")
    _checked_anchor(roots, name)
    lake = market_lake(roots.data)
    with _intake_lock(lake), legacy_v1.writer_lock(lake), workspace_state_lock(roots):
        source = _load_source(roots, name, version=source_version, confirming=confirm)
        shared = shared_native_cycle_records(lake, before_read=source.checkpoint, confirming=confirm)
        origin = _check_origin(source.request)
        existing = [r for r in shared if r.get("scope") == PERSONAL_DATASET_CYCLE]
        founding = existing[0] if existing else None
        matches = [r for r in existing if r["dataset_name"] == name or r["source_id"] == source.key]
        if matches:
            current, = matches
            if (current["source_id"] != source.key or current["split"] != split
                    or len(current["warmup"]) != warmup
                    or confirm not in (None, current["split_confirmation"])):
                raise DatasetIntakeError("The existing ETF cut is frozen; it cannot be replaced")
            _verified_frozen_parts(roots, source, current, shared)
            if origin["freeze"]["state"] == "pending":
                _write(_local_origin(source.request), {**origin, "freeze": {**origin["freeze"], "state": "recorded"}})
            return _cut_report(source, current)
        if founding:
            if split != inherited_personal_split(founding) or warmup != len(founding["warmup"]):
                raise DatasetIntakeError("The existing ETF cut is frozen; inherit the exact boundary and warmup")
            _check_shared_archive(source, founding)
        legacy = daily_records(lake)
        schedule = _plan_initial(source, _initial_selection(source), shared, legacy, warmup, split)
        if schedule["status"] != "planned" or len(schedule["development"]) < 2:
            return {"scope": _CUT_SCOPE, "status": "partial", "data_kind": source.body["data_kind"],
                    "reason": schedule.get("reason", "insufficient_discovery_after_warmup")}
        if founding and (schedule["development"][-1] != founding["development"][-1]
                         or schedule["validation"] != founding["validation"]):
            raise DatasetIntakeError("The ETF basket does not share the original Validation boundary and sessions")
        check_shared_cycle_schedule(schedule, shared + legacy)
        protect_legacy_replay(roots.data, legacy, schedule["validation"])
        build, parts, _ = _frozen_parts(source, schedule)
        previous = shared[-1]["cycle_id"] if shared else None
        token = digest({"scope": _CUT_SCOPE, "source_id": source.key, "dataset": parts["dataset_id"],
                        "split": split, "prior_cycle": previous})
        mode = {"in_sample": True} if split.get("explore") else {}
        if confirm is None:
            return {**_cut_report(source, {**schedule, **parts, **mode}), "preview_id": token}
        if token != confirm:
            raise DatasetIntakeError("ETF dataset cut changed; preview again before freezing")
        body = {
            **parts, **mode, **{part: schedule[part] for part in ("warmup", "development", "validation")},
            "scope": PERSONAL_DATASET_CYCLE, "name": "dataset_" + parts["dataset_id"][:20],
            "dataset_name": source.request.name, "data_kind": source.body["data_kind"],
            "status": "recorded", "previous_cycle_id": previous, "split": split,
            "split_confirmation": token, "formal_validation_eligible": False, "shadow_eligible": False,
        }
        if founding:
            body["origin_cycle_id"] = founding["cycle_id"]
        key = archive_build_locked(lake, build, before_write=source.checkpoint)
        if key != parts["build_id"]:
            raise DatasetIntakeError("ETF dataset Build identity changed")
        commitment = {"cycle_id": digest(body), "confirmation": token, "state": "pending"}
        _write(_local_origin(source.request), {**origin, "freeze": commitment})
        frozen = append_personal_dataset_cycle(lake, shared, body, before_write=source.checkpoint)
        _write(_local_origin(source.request), {**origin, "freeze": {**commitment, "state": "recorded"}})
        return _cut_report(source, frozen)


def _check_frozen_scope(roots, source, record, shared):
    if (record["workspace_ref"] != source.request.owner or record["dataset_name"] != source.request.name
            or record["source_id"] != source.key or record["data_kind"] != source.body["data_kind"]):
        raise DatasetIntakeError("ETF dataset freeze is not bound to the current workspace and source")
    days = set(record["warmup"] + record["development"])
    protected = protected_sessions(shared + daily_records(market_lake(roots.data)))
    if days.intersection(protected):
        raise CycleProtectionError("ETF dataset would cross a protected cycle")
    if source.request.independent_history is not None:
        expected = source.request.independent_history["schedule_sha256"]
        if digest({key: record[key] for key in ("warmup", "development", "validation")}) != expected:
            raise DatasetIntakeError("Independent ETF history freeze changed")


def _check_registered_build(source, record):
    """Recheck the on-disk Build against a verified immutable registration."""
    selection = _frozen_selection(source, record)
    evidence = sha256_text(record["projection_reference"]["evidence_id"], "ETF evidence")
    build, parts = _frozen_binding(source, record, selection, record["coverage"], evidence)
    _check_build(source.request.roots, record, build, parts)
    return selection


@dataclass
class _ReadFacts:
    freezes: set = data_field(default_factory=set)
    history: dict = data_field(default_factory=dict)


_READ_FACTS = ContextVar("personal_etf_read_facts", default=None)


@contextmanager
def personal_read_scope():
    """Share only immutable identifiers across fresh admissions in one operator call."""
    facts = _ReadFacts()
    token = _READ_FACTS.set(facts)
    try:
        with field_read_scope():
            yield
    finally:
        facts.freezes.clear()
        facts.history.clear()
        _READ_FACTS.reset(token)


def _verified_frozen_parts(roots, source, record, shared):
    _check_frozen_scope(roots, source, record, shared)
    # _load_source reauthenticated the actual headers, receipts and source.
    # Never infer a different selection, a Validation fact, or a live grant.
    reviewed = _READ_FACTS.get()
    if reviewed is not None:
        key = source.request.lake, source.key, digest(record)
        if key in reviewed.freezes:
            source.checkpoint()
            return _check_registered_build(source, record), None
    build, parts, facts = _frozen_parts(source, record)
    _check_build(roots, record, build, parts)
    if reviewed is not None:
        reviewed.freezes.add(key)
    return build["selection"], facts


def _check_build(roots, record, build, parts):
    if (any(record[key] != value for key, value in parts.items())
            or read_build_manifest(roots.data, record["build_id"]) != build):
        raise DatasetIntakeError("Cannot verify the original frozen ETF dataset and Build")


def _detach_member_rows(values):
    """Separate the returned rows from any nested evidence retained in the live view."""
    memo = {}
    for row in values:
        for key, value in row.items():
            if type(value) not in (str, int, float, bool, type(None)):
                row[key] = deepcopy(value, memo)


def _metadata(r, s, selection):
    return deepcopy({
        **{key: r[key] for key in ("name", "dataset_name", "dataset_id", "cycle_id", "frozen_id",
                                   "version_id", "build_id", "dev_snapshot_id", "data_kind", "coverage", "warmup")},
        **({"in_sample": True} if r.get("in_sample") else {}),
        "source_version_id": s["source_version_id"], "origin_cycle": r.get("origin_cycle_id", r["cycle_id"]),
        "purpose": _PURPOSE, "clock": observed_signal_clock(), "dev_calendar": r["development"],
        "selection": selection, "validation_overlap_status": "unknown", "validation_overlap_count": None,
        "calendar_sha256": s["calendar_sha256"], "evidence_plan_id": s["evidence_plan_id"],
    })


@dataclass(frozen=True)
class PersonalDatasetView:
    """An owner-bound Development-only view, alive only under its operator locks."""

    _source: _PinnedSource
    _record: dict
    _selection: dict
    _live: list
    _frozen_facts: tuple | None = None
    _layout: "FrozenLayout | None" = None
    _column_candidates: tuple = ()
    _column_owner: dict | None = None
    _member_bindings: dict = data_field(default_factory=dict, init=False, compare=False, repr=False)

    def _with_shared_columns(self):
        from prajna_core.data.etf_frozen_layout import shared_columns

        if not self._column_candidates:
            return self
        days = set(self._record["warmup"] + self._record["development"])
        owner, layout = shared_columns(self._source.request.roots.data, self._column_candidates,
                                       self._source.stored, self._selection, days, self.checkpoint)
        return replace(self, _layout=layout, _column_owner=owner)

    @property
    def metadata(self):
        self.checkpoint()
        return _metadata(self._record, self._source.body, self._selection)

    def income_scope(self):
        """Read-only, current Development income scope, never protected dates."""
        self.checkpoint()
        source, record = self._source, self._record
        request = source.request
        selected = list(self._selection["symbols"])
        days = list(record["warmup"] + record["development"])
        if (not days or self._selection["start"] != days[0] or self._selection["end"] != days[-1]
                or not set(selected) <= set(request.symbols)
                or record["version_id"] != source.body["source_version_id"]
                or record["data_kind"] != request.data_kind):
            raise DatasetIntakeError("Cannot verify the selected ETF income scope")
        recipe = request.fixture_recipe
        if request.data_kind == "synthetic":
            from prajna_core.data.etf_personal_fixture import fixture_symbols, fixture_windows

            windows = fixture_windows(recipe)
            if ("date_view" in source.stored["plan"] or not set(request.symbols) <= set(fixture_symbols(recipe))
                    or not windows[0][0] <= days[0] <= days[-1] <= windows[-1][1]):
                raise DatasetIntakeError("Cannot verify the selected synthetic ETF income companion")
        elif recipe is not None:
            raise DatasetIntakeError("A real ETF dataset cannot select a synthetic income companion")
        self.checkpoint()
        return {"source_version_id": source.body["source_version_id"], "symbols": selected, "days": days,
                "data_kind": request.data_kind, "fixture_recipe": recipe}

    def checkpoint(self):
        if not self._live:
            raise DatasetIntakeError("The ETF dataset scope is no longer open")
        self._source.checkpoint()
        if self._layout is not None:
            data = self._source.request.roots.data
            if self._column_owner is not None:
                from prajna_core.data.etf_frozen_layout import observe_frozen_layout

                if observe_frozen_layout(data, self._record) is not None:
                    raise DatasetIntakeError("Changed ETF target layout")
            self._layout.check(data, self._column_owner or self._record)
        if self._source.run and self._source.run.controls:
            self.check_control_binding()
            require_current_evidence(self._source.deadline)

    def layout_proof(self):
        self.checkpoint()
        if self._source.original_layout:
            version, indexes = self._source.original_layout
            return {"original_layout": digest({"source": version, "member_indexes": dict(indexes)})}
        return self._layout.proof() if self._layout else {}

    def can_scope_decisions(self):
        """Only an admitted, detached price projection can enter the memory ledger."""
        run = self._source.run
        return bool(run and run.controls and self._frozen_facts is not None)

    def check_control_binding(self):
        source = self._source
        if source.run and source.run.controls:
            path = _source_path(source.request, source.key)
            if not source.run.controls.matches(path):
                raise DecisionStopped("Changed ETF decision control binding")

    def decision_checkpoint(self):
        """Authorization failures must leave the trial unpublished even if the next check succeeds."""
        try:
            self.checkpoint()
        except (ValueError, OSError) as error:
            raise DecisionStopped("Cannot confirm the ETF decision boundary") from error

    @contextmanager
    def decision_scope(self):
        """Only the in-memory ledger may use the narrow control check."""
        self.decision_checkpoint()
        source = self._source
        request = source.request
        try:
            origin = _check_origin(request, source.run)
            parent = source.checked_parent()
        except (ValueError, OSError) as error:
            raise DecisionStopped("Cannot confirm the ETF decision origin") from error
        if (source.run is None or source.run.controls is None or origin["withdrawals"]
                or (parent is not None and source.run.controls.parent is None)):
            # A view with incomplete physical pins must retain full decision checks.
            yield self.decision_checkpoint
        else:
            def current():
                if not self._live:
                    raise DatasetIntakeError("Closed ETF decision scope")
                require_current_evidence(source.deadline)

            path = _local_origin(request)
            expected = {path.name: (canonical_json(origin) + "\n").encode("ascii"),
                        _source_path(request, source.key).name: source.run.source_bytes}
            if parent is not None:
                expected[parent[0]] = parent[1]
            with decision_control(path.parent, expected, current, source.run.controls) as check:
                yield check
        self.decision_checkpoint()

    def factor_volume_view(self):
        """Keep the original Development boundary and require signed volume for the actual window."""
        self.checkpoint()
        source = self._source
        date_view = source.stored["plan"].get("date_view")
        if (source.request.data_kind != "real"
                or date_view is not None and "etf_volume" not in date_view["fields"]
                or not any(self._volume_header(h) for h in source.headers.values())):
            raise DatasetIntakeError("Missing etf_volume permission on this named ETF freeze")
        selected = {**self._selection, "fields": ["etf_close", "etf_volume", "suspended"]}
        return replace(self, _selection=selected, _frozen_facts=None)

    @staticmethod
    def _volume_header(header):
        return (member_source(header) and header["acquisition"]["coverage"]["personal_daily"].get(
            "development_fields") == ["etf_close", "etf_open", "etf_volume", "suspended"])

    def _volume_plan(self, selected, days):
        source = self._source
        admitted, gaps, objects = _assessment(source, selected, days)
        expected = {(s, day) for s in selected["symbols"] for day in days
                    if selected["start"] <= day <= selected["end"]}
        covered = {(r["symbol"], r["session"]) for r in admitted + gaps
                   if r["field"] == "etf_volume" and self._volume_header(source.headers[r["version_id"]])}
        if expected != covered:
            raise DatasetIntakeError("Missing etf_volume coverage for this version and Development interval")
        return admitted, gaps, objects

    def _plan(self, use_members=False, /, **requested):
        self.checkpoint()
        selected = _narrow(self._selection, **requested)
        days = set(self._record["warmup"] + self._record["development"])
        if "etf_volume" in selected["fields"]:
            return selected, self._volume_plan(selected, days)
        # Only the fact set already verified for this exact locked view.
        # Never retain rights, a successful read, or a parent plan on a scoring view.
        if self._frozen_facts is not None and selected == self._selection:
            self._source.checkpoint()
            return selected, self._frozen_facts
        if (use_members and set(selected["symbols"]) < set(self._selection["symbols"])
                and selected["as_of"] == self._selection["as_of"] and self._column_owner is None
                and (report := self._member_report()) is not None):
            # A multi-symbol daily partition is indivisible. Narrow only the
            # verified metadata for an independently addressed member file.
            from prajna_core.data.etf_members import check_member_ranges

            self._source.checkpoint()
            admitted, gaps = self._source.assess(selected)
            if any(row["session"] not in days for row in admitted + gaps):
                raise DatasetIntakeError("ETF selection exceeds frozen Development")
            objects = member_requests(admitted)
            check_member_ranges(self._source.request.roots.data, report["member_indexes"], objects, self.checkpoint)
            return selected, (admitted, gaps, objects)
        return selected, _assessment(self._source, selected, days)

    def for_scoring(self, start, end):
        """Narrow this live projection; it cannot grant a day, replace a cut or read a quote."""
        self.checkpoint()
        r = self._record
        warm, dev = scoring_sessions(r["warmup"], r["development"], start, end)
        dates = warm + dev
        selected, facts = self._plan(start=dates[0], end=end, as_of=f"{end}T15:31:00+08:00")
        admitted, _, _ = facts
        coverage = native_etf_coverage(selected, admitted, dates, r["data_kind"])
        # Reclassify from the *local* prefix. Do not borrow a prior mark from
        # the parent portfolio or silently advance the first complete session.
        issues = {(symbol, row["session"]): row["reason"] for symbol, stats in coverage.items()
                  for row in stats.get("session_issues", [])}
        seen = {(row["symbol"], row["session"], row["field"]) for row in admitted}
        if any(issues.get((symbol, day)) != "confirmed_halt" and (
                issues.get((symbol, day)) or any((symbol, day, field) not in seen for field in selected["fields"]))
               for symbol in selected["symbols"] for day in dates):
            raise ScoringWindowError("Requested ETF history lacks complete coverage or a confirmed marked halt.")
        local = replace(self, _selection=selected, _frozen_facts=facts if self.can_scope_decisions() else None,
                        _record={**r, "warmup": warm, "development": dev, "coverage": coverage})
        return local._with_shared_columns()

    def evidence(self, **selection):
        _, facts = self._plan(True, **selection)
        admitted, gaps, _ = facts
        evidence = (self._record["projection_reference"]["evidence_id"]
                    if facts is self._frozen_facts and self._selection == self._record["projection_reference"]["selection"]
                    else digest({"admitted": admitted, "gaps": gaps}))
        return {"evidence_id": evidence,
                "exploration_only": any(row["grade"] == "L3" for row in admitted)}

    def check_admitted_inputs(self):
        """Recheck dependencies of a migrated price run, including before atomic publication."""
        source = self._source
        if source.view_bindings is None:
            return
        self.checkpoint()
        roots = source.request.roots
        if self._member_bindings:
            from prajna_core.data.etf_members import check_member_bindings

            check_member_bindings(roots.data, self._member_bindings)
        shared = shared_native_cycle_records(market_lake(roots.data))
        if source.parent_freeze_digest is not None:
            parent = _frozen_parent(shared, source.original_layout[0])
            if digest(parent) != source.parent_freeze_digest:
                raise DatasetIntakeError("ETF parent freeze changed")
            if source.original_parent is not None:
                source.original_parent.checkpoint()
                _check_frozen_scope(roots, source.original_parent, parent, shared)
                _check_registered_build(source.original_parent, parent)
            else:
                _report_source(replace(source.request, name=parent["dataset_name"]), parent, shared)
        # Two named subsets can legitimately share a handoff version.
        matches = [r for r in shared if r.get("scope") == PERSONAL_DATASET_CYCLE and r["source_id"] == source.key]
        if len(matches) != 1 or digest(matches[0]) != source.freeze_digest:
            raise DatasetIntakeError("ETF child freeze changed")
        record = matches[0]
        _check_frozen_scope(roots, source, record, shared)
        _check_registered_build(source, record)
        check_view_bindings(roots, source.view_bindings, source.headers, source.stored["plan"])
        self.checkpoint()

    def _member_report(self, *, original=False, checkpoint=None):
        from prajna_core.data.etf_frozen_layout import frozen_layout
        from prajna_core.data.etf_members import layout

        source = self._source
        report = source.stored
        # An activated original is authoritative for every window. A Development
        # layout is only a compatibility source for an unconverted archive.
        if source.original_layout is not None:
            original = True
        if self._layout is not None and not original:
            frozen = dict(self._layout.indexes)
        else:
            frozen = None if original else frozen_layout(source.request.roots.data, self._record)
        kind = "frozen_columns" if frozen is not None else "member_file"
        if frozen is not None:
            pins = frozen
        elif "member_indexes" in report:
            pins = report["member_indexes"]
        elif source.request.independent_history is not None:
            data = source.request.roots.data
            if source.view_bindings is not None:
                self.check_admitted_inputs()
                original_source = source.original_parent
            else:
                lake = market_lake(data)
                _, original_source = _verified_independent_schedule(source, shared_native_cycle_records(lake), daily_records(lake))
            pins = _independent_original_pins(original_source, source.request.symbols)
            if pins is None:
                if source.original_layout or any(member_source(header) for header in source.headers.values()):
                    raise DatasetIntakeError("Missing independent ETF original member layout")
                return None
        else:
            if source.original_layout:
                pins = None if "date_view" in report["plan"] else dict(source.original_layout[1])
            else:
                pins = layout(source.request.roots.data, source.body["source_version_id"])
            if pins is None and "date_view" in report["plan"]:
                from prajna_core.data.etf_subset_member_refs import subset_member_indexes

                # Keep verified source and freeze internals here. The original
                # reference, unlike the live scoring window, preserves the parent cut.
                plan, ref = report["plan"], self._record["projection_reference"]
                if set(source.request.symbols) != set(plan["etf_symbols"]):
                    raise DatasetIntakeError("ETF subset does not match its authorized members")
                resolved = subset_member_indexes(
                    source.request.roots.data, parents=plan["date_view"]["parents"], interval=plan["interval"],
                    symbols=source.request.symbols, workspace_ref=self._record["workspace_ref"],
                    warmup=ref["warmup"], development=ref["dev_calendar"], validation=self._record["validation"],
                    checkpoint=checkpoint or self.checkpoint, prefer_frozen=not original, with_layout=True,
                )
                if resolved is not None:
                    pins, kind = resolved
            if pins is None:
                if source.original_layout or any(member_source(header) for header in source.headers.values()):
                    raise DatasetIntakeError("Missing required member layout")
                return None
        if source.original_layout:
            expected = dict(source.original_layout[1])
            if any(pins.get(symbol) != expected.get(symbol) for symbol in source.request.symbols):
                raise DatasetIntakeError("Changed original ETF source indexes")
        if not isinstance(pins, dict) or not set(self._selection["symbols"]) <= pins.keys():
            raise DatasetIntakeError("Incomplete ETF member index binding")
        if source.request.fixture_recipe is not None:
            from prajna_core.data.etf_personal_fixture import fixture_member_coverage

            # Prove coverage on the original pinned handoff, never on a
            # synthetic overlay that already includes the resolved legacy pins.
            status = fixture_member_coverage(report, source.headers, source.receipts)
            if "member_indexes" in report or "coverage_status" in report:
                if report.get("coverage_status") != status:
                    raise DatasetIntakeError("Invalid bundled ETF coverage")
            else:
                report = {**report, "coverage_status": status}
        return {**report, "member_indexes": pins, "read_layout": kind}

    def _portfolio_parts(self, objects):
        """Assign entire admitted requests before opening either physical source."""
        if "etf_volume" in self._selection["fields"]:
            return ((self._member_report(original=True), objects),)
        report = self._member_report()
        if self._column_owner is None:
            return ((report, objects),)
        first = self._column_owner["warmup"][0]
        if first <= self._selection["start"]:
            return ((report, objects),)
        earlier, columns = {}, {}
        for key, fields in objects.items():
            (earlier if key[1] < first else columns)[key] = fields
        return ((self._member_report(original=True), earlier), (report, columns))

    @staticmethod
    def _layout_name(parts):
        return "+".join(report["read_layout"] if report else "daily_partitions" for report, _ in parts)

    def portfolio_layout(self):
        """Report the current data path without opening any price bytes."""
        from prajna_core.data.etf_members import check_member_ranges, check_member_targets

        self.checkpoint()
        data = self._source.request.roots.data
        bindings = self._member_bindings if self._source.original_layout else None
        check_ranges = self._column_owner is not None or self._source.original_layout is not None
        parts = self._portfolio_parts(self._frozen_facts[2] if check_ranges and self._frozen_facts else None)
        for report, requests in parts:
            if report is None:
                continue
            if requests is not None:
                check_member_ranges(data, report["member_indexes"], requests, self.checkpoint, bindings=bindings)
            else:
                check_member_targets(data, report["member_indexes"], self._selection["symbols"], self.checkpoint,
                                     bindings=bindings)
        return self._layout_name(parts)

    def member_observations(self, **selection):
        """Trusted operator API for a single-file source, scoped by this live view."""
        from prajna_core.data.etf_members import materialize

        _, (_, _, objects) = self._plan(True, **selection)
        parts = self._portfolio_parts(objects)
        if any(report is None and portion for report, portion in parts):
            raise DatasetIntakeError("No published member files for this source")
        rows = []
        for report, portion in parts:
            if portion:
                rows.extend(materialize(self._source.request.roots.data, report, portion, self.checkpoint))
        _detach_member_rows(rows)
        return rows

    def portfolio_projection(self, *, expected_layout=None, **selection):
        """Use committed member files for a named portfolio, never fall back on read failure."""
        return self._projection(selection, prefer_members=True, expected_layout=expected_layout)

    def observations(self, **selection):
        return self._projection(selection, prefer_members=False)

    def _projection(self, selection, *, prefer_members, expected_layout=None):
        from prajna_core.data.etf_members import materialize

        selected, (admitted, gaps, objects) = self._plan(prefer_members, **selection)
        r = self._record
        data = self._source.request.roots.data
        compact = any(member_source(self._source.headers[v]) for v in {key[0] for key in objects})
        if prefer_members or compact:
            parts = self._portfolio_parts(objects)
        else:
            parts = ((self._member_report(original=True), objects),)
        if expected_layout is not None and self._layout_name(parts) != expected_layout:
            raise DatasetIntakeError("The selected ETF layout changed after preview")
        if (prefer_members and set(selected["symbols"]) < set(self._selection["symbols"])
                and any(report is None and portion for report, portion in parts)):
            # A changed member binding must never allow a partial daily read.
            selected_native_etf_objects(admitted, self._source.headers, self._source.receipts)
        values = []
        for report, portion in parts:
            if not portion:
                continue
            if report is None:
                values.extend(materialize_native_etf_cells(data, portion, self.checkpoint,
                                                            r["data_kind"], discovery_cached_header=True))
            elif prefer_members and self._source.original_layout:
                values.extend(materialize(data, report, portion, self.checkpoint, bindings=self._member_bindings))
            else:
                values.extend(materialize(data, report, portion, self.checkpoint))
        self.checkpoint()
        if any(report is None for report, _ in parts):
            values.sort(key=lambda item: (item["session"], item["symbol"], item["field"]))
        _detach_member_rows(values)
        return {
            "scope": "native_etf_discovery_projection_v1", "status": "completed",
            **{key: r[key] for key in ("cycle_id", "frozen_id", "build_id", "version_id", "data_kind")},
            "purpose": _PURPOSE, "clock": observed_signal_clock(), "selection": deepcopy(selected),
            "warmup": [day for day in r["warmup"] if selected["start"] <= day <= selected["end"]],
            "dev_calendar": [day for day in r["development"] if selected["start"] <= day <= selected["end"]],
            "exploration_only": any(row["grade"] == "L3" for row in admitted),
            "formal_validation_eligible": False, "shadow_eligible": False,
            "observations": values,
            "gaps": deepcopy(gaps),
        }


@dataclass(frozen=True)
class _Preview:
    """A single sealed selection, without a quote, subwindow or execution API."""
    _source: _PinnedSource
    _record: dict
    _selection: dict
    _live: list
    _layout: "FrozenLayout"

    def checkpoint(self):
        if not self._live:
            raise DatasetIntakeError("Closed personal ETF preview")
        source = self._source
        source.checkpoint()
        self._layout.check(source.request.roots.data, self._record)
        path = _source_path(source.request, source.key)
        if not source.run.controls.matches(path):
            raise DatasetIntakeError("Changed ETF preview controls")
        require_current_evidence(source.deadline)

    def layout_proof(self):
        self.checkpoint()
        return self._layout.proof() if self._layout else {}

    @property
    def metadata(self):
        self.checkpoint()
        return _metadata(self._record, self._source.body, self._selection)

    def evidence(self, **selection):
        self.checkpoint()
        if _narrow(self._selection, **selection) != self._selection:
            raise DatasetIntakeError("Preview requires the original ETF selection")
        return {"evidence_id": self._record["projection_reference"]["evidence_id"]}

    def portfolio_layout(self):
        from prajna_core.data.etf_members import check_member_targets

        check_member_targets(self._source.request.roots.data, dict(self._layout.indexes),
                             self._selection["symbols"], self.checkpoint)
        return "frozen_columns"


def _price_preview(source, record, shared, live, layout):
    """Reuse the child freeze only after the full source and its parent custody have been checked."""
    roots = source.request.roots
    source.checkpoint()
    _check_frozen_scope(roots, source, record, shared)
    selected = _frozen_selection(source, record)
    days = record["warmup"] + record["development"]
    calendar = checked_calendar(source.stored, source.headers)
    if scoped_sessions(calendar, selected) != days:
        raise DatasetIntakeError("ETF price preview calendar changed")
    coverage = record["coverage"]
    if (record["status"] != "recorded" or source.stored.get("coverage_status") != "complete"
            or set(coverage) != set(selected["symbols"])):
        return None
    for entry in coverage.values():
        issues = entry.get("session_issues", [])
        if (entry["sessions"] != len(days) or len({issue["session"] for issue in issues}) != len(issues)
                or any(issue["reason"] != "confirmed_halt" or issue["session"] not in days for issue in issues)
                or entry["complete_sessions"] + len(issues) != len(days)):
            return None
    evidence = sha256_text(record["projection_reference"]["evidence_id"], "ETF evidence")
    build, parts = _frozen_binding(source, record, selected, coverage, evidence)
    _check_build(roots, record, build, parts)
    return _Preview(source, record, selected, live, layout)


def _open_record(roots, anchor, record, shared, live, price_action):
    from prajna_core.data.etf_frozen_layout import observe_frozen_layout

    layout = controls = independent = None
    candidates = ()
    if price_action and anchor.data_kind == "real" and anchor.fixture_recipe is None:
        path = _source_path(anchor, record["source_id"])
        _, body = next(_source_rows(anchor, key=record["source_id"]))
        independent = body.get("independent_history")
        if independent is not None and not isinstance(independent, dict):
            raise DatasetIntakeError("Invalid independent ETF history binding")
        parent = _source_path(anchor, independent.get("parent_source_id")).name if independent is not None else None
        controls = bind_controls(path.parent, path.name, parent)
    price = (anchor, controls) if controls and independent is not None else None
    bindings = {} if controls and independent is None else None
    source = _load_source(roots, anchor.name, key=record["source_id"], price=price, price_bindings=bindings)
    if source.original_layout is None:
        source = source.bind_original_layout()
    if bindings is not None:
        if bool(bindings) != bool(source.original_layout):
            raise DatasetIntakeError("Changed original ETF source layout")
        if bindings:
            pins = tuple(bindings.items())
            check_view_bindings(roots, pins, source.headers, source.stored["plan"])
            parent_id = source.original_layout[0]
            parent = _frozen_parent(shared, parent_id) if parent_id != record["version_id"] else None
            source = replace(source, view_bindings=pins, parent_freeze_digest=digest(parent) if parent else None)
    if source.view_bindings is not None:
        source = replace(source, freeze_digest=digest(record))
    if controls is not None and not source.original_layout:
        observed = observe_frozen_layout(roots.data, record)
        if observed is not None and observed.committed:
            layout = observed
        elif (observed is None and source.request.independent_history is not None
              and not any(member_source(header) for header in source.headers.values())):
            # _load_source authenticated this exact parent and the child's own
            # custody, calendar and evidence. Do not inherit its economic cut.
            independent = source.request.independent_history
            parent_freeze = _frozen_parent(shared, independent["parent_version_id"])
            if parent_freeze["source_id"] != independent["parent_source_id"]:
                raise DatasetIntakeError("Independent ETF parent changed")
            candidates = (parent_freeze,) + tuple(
                row for row in shared if row.get("scope") == PERSONAL_DATASET_CYCLE
                and row is not record and row is not parent_freeze and row["workspace_ref"] == anchor.owner
            )
    if controls is not None and not controls.matches(path):
        raise DatasetIntakeError("Changed ETF controls during admission")
    run = _RunReadContext(RunWorkspaceBinding(roots), (canonical_json(source.body) + "\n").encode("ascii"), controls)
    if layout is not None and price_action == "preview":
        summary = _price_preview(replace(source, run=run), record, shared, live, layout)
        if summary is not None:
            return summary
    selection, facts = _verified_frozen_parts(roots, source, record, shared)
    if controls is not None and source.request.independent_history is not None:
        # _load_source just verified this version's sorted intake digest. The
        # projection digest uses a different order and is never substituted.
        evidence_id = source.request.independent_history["evidence_sha256"]
        run = replace(run, independent_evidence=(_independent_scope(source, selection, record), evidence_id))
    view = PersonalDatasetView(replace(source, run=run), record, selection, live,
                               facts if controls else None, layout, candidates)
    return view._with_shared_columns()


@dataclass(frozen=True)
class _ReportView:
    """A current report binding only. No projection, strategy or market access."""
    _sources: tuple[_RegisteredSource, ...]
    _record: dict
    _selection: dict
    _controls: ControlBinding
    _live: list
    prior_owner: bool

    def checkpoint(self):
        from prajna_core.data.daily_package import package_instant

        if not self._live:
            raise DatasetIntakeError("Closed personal ETF report")
        deadlines = []
        for source in self._sources:
            _require_named_source_rights(source.request)
            _key, body = next(_source_rows(source.request, key=source.key))
            deadline = body["source_deadline"]
            if deadline is not None:
                deadlines.append(package_instant(deadline, "source deadline"))
        child = self._sources[0]
        if not self._controls.matches(_source_path(child.request, child.key)):
            raise DatasetIntakeError("Changed ETF report registration")
        require_current_evidence(min(deadlines, default=None))

    @property
    def metadata(self):
        self.checkpoint()
        return _metadata(self._record, self._sources[0].body, self._selection)

    def evidence(self, **selection):
        self.checkpoint()
        if _narrow(self._selection, **selection) != self._selection:
            raise DatasetIntakeError("Expected the frozen report scope")
        return {"evidence_id": self._record["projection_reference"]["evidence_id"]}


def _report_source(anchor, record, shared):
    """Match the sealed source registration, protective calendar and original Build."""
    from prajna_core.data.etf_personal_fixture import (
        FIXTURE_ARCHIVE,
        FIXTURE_SOURCE,
    )

    source = _registration(anchor, record["source_id"])
    request, body = source.request, source.body
    if request.data_kind == "synthetic":
        _checked_fixture_recipe(request)
        expected = FIXTURE_SOURCE, FIXTURE_ARCHIVE
    elif request.data_kind == "real" and request.fixture_recipe is None:
        expected = _SOURCE, PERSONAL_ARCHIVE
    else:
        raise DatasetIntakeError("Unknown ETF report source")
    if ((body["source"], body["archive_reference"]) != expected or body["purpose"] != _PURPOSE
            or record["status"] != "recorded"):
        raise DatasetIntakeError("Unexpected ETF report scope")
    _check_frozen_scope(request.roots, source, record, shared)
    return source, _check_registered_build(source, record)


def _open_report(anchor, record, shared, live):
    source, selection = _report_source(anchor, record, shared)
    sources = (source,)
    path = _source_path(anchor, source.key)
    parent_name = None
    binding = source.request.independent_history
    if binding is not None:
        parent = _frozen_parent(shared, binding["parent_version_id"])
        if (binding["scope"] != "personal_etf_independent_history_binding_v1"
                or parent["dataset_id"] != binding["parent_dataset_id"]
                or parent["cycle_id"] != binding["parent_cycle_id"] or parent["source_id"] != binding["parent_source_id"]):
            raise DatasetIntakeError("Changed ETF report parent")
        original, _ = _report_source(replace(anchor, name=parent["dataset_name"]), parent, shared)
        if original.request.independent_history is not None:
            raise DatasetIntakeError("Unexpected ETF parent history")
        parent_name = _source_path(anchor, original.key).name
        sources += (original,)
    return _ReportView(sources, record, selection, bind_controls(path.parent, path.name, parent_name),
                       live, anchor.owner != owner_workspace_reference(anchor.roots))


_ACTIVE_PERSONAL_VIEWS = ContextVar("active_personal_dataset_views", default=False)


def require_no_personal_dataset_lease():
    """Reject lock-order inversion, not an authorization or source proof."""
    if _ACTIVE_PERSONAL_VIEWS.get():
        raise DatasetIntakeError("A personal dataset source lease is already active")


@contextmanager
def _personal_views(roots, versions, *, price_action=None, reports_only=False):
    require_no_personal_dataset_lease()
    for name in versions:
        _checked_anchor(roots, name)
    lake = market_lake(roots.data)
    with legacy_v1.writer_lock(lake), workspace_state_lock(roots):
        shared = shared_native_cycle_records(lake)
        live, views = [True], {}
        token = _ACTIVE_PERSONAL_VIEWS.set(True)
        try:
            for name, version in versions.items():
                anchor = _checked_anchor(roots, name)
                owner = anchor.owner
                records = [r for r in shared if r.get("scope") == PERSONAL_DATASET_CYCLE
                           and r["workspace_ref"] == owner and r["dataset_name"] == name
                           and version in (None, r["dataset_id"])]
                if len(records) != 1:
                    raise DatasetIntakeError(_NO_DATASET)
                record, = records
                if reports_only:
                    views[name] = _open_report(anchor, record, shared, live)
                else:
                    views[name] = _open_record(roots, anchor, record, shared, live, price_action)
            yield views
        finally:
            live.clear()
            _ACTIVE_PERSONAL_VIEWS.reset(token)


def personal_development_choices(roots, *, name, symbols, start, end, data_kind):
    """Only reveal matching labels and bounds under the current owner and source."""
    from prajna_core.data.daily_package import package_instant

    def check_candidate(source):
        _require_named_source_rights(source.request)
        deadline = source.body["source_deadline"]
        require_current_evidence(package_instant(deadline, "source deadline") if deadline is not None else None)

    require_no_personal_dataset_lease()
    label = normalize_personal_dataset_name(name) if name is not None else None
    anchor = _checked_anchor(roots, label or "selection")
    lake = market_lake(roots.data)
    matches = {}
    with legacy_v1.writer_lock(lake), workspace_state_lock(roots):
        shared = shared_native_cycle_records(lake)
        for row in shared:
            if (row.get("scope") != PERSONAL_DATASET_CYCLE or row["data_kind"] != data_kind
                    or row["workspace_ref"] != anchor.owner or label not in (None, row["dataset_name"])
                    or any(day is not None and day not in row["development"] for day in (start, end))
                    or symbols and not set(symbols) <= set(row["projection_reference"]["selection"]["symbols"])):
                continue
            candidate = replace(anchor, name=row["dataset_name"])
            source = _registration(candidate, row["source_id"])
            try:
                check_candidate(source)
                binding = source.request.independent_history
                if binding is not None:
                    parent = _frozen_parent(shared, binding["parent_version_id"])
                    check_candidate(_registration(replace(anchor, name=parent["dataset_name"]), parent["source_id"]))
            except (FieldEvidencePermissionError, _WithdrawnSource):
                continue
            matches[row["dataset_id"]] = row["dataset_name"], {k: row[k] for k in ("dataset_id", "development")}
    return matches


@contextmanager
def open_price_portfolio(roots, dataset_name, *, preview, version_id=None):
    """Open a price-only Discovery command. Summary previews require the whole freeze."""
    name = normalize_personal_dataset_name(dataset_name)
    if version_id is not None:
        sha256_text(version_id, "ETF dataset version")
    action = "preview" if preview else "run"
    with field_read_scope(), _personal_views(roots, {name: version_id}, price_action=action) as views:
        yield views[name]


@contextmanager
def open_personal_report(roots, dataset_name, *, version_id=None):
    """Read a named report under its current registration without admitting a new run."""
    name = normalize_personal_dataset_name(dataset_name)
    if version_id is not None:
        sha256_text(version_id, "ETF dataset version")
    with _personal_views(roots, {name: version_id}, reports_only=True) as views:
        yield views[name]


@contextmanager
def open_personal_discovery(roots, dataset_name, *, version_id=None):
    """Never grant the strategy process a source root, holdout data, or raw file path."""
    name = normalize_personal_dataset_name(dataset_name)
    if version_id is not None:
        sha256_text(version_id, "ETF dataset version")
    with _personal_views(roots, {name: version_id}) as views:
        yield views[name]


def _validation_reference(view):
    view.checkpoint()
    source, record = view._source, view._record
    calendar = scoped_sessions(checked_calendar(source.stored, source.headers), _initial_selection(source))
    return _registered_validation_reference(source, record, calendar=calendar)


def _registered_validation_reference(source, record, *, calendar=None):
    if record.get("in_sample"):
        raise DatasetIntakeError("An in-sample exploration has no reserved Validation sessions")
    cut = {key: list(record[key]) for key in ("warmup", "development", "validation")}
    calendar_id = source.body["calendar_sha256"]
    days = cut["warmup"] + cut["development"] + cut["validation"]
    if (not days or not cut["validation"]
            or (calendar is not None and days != [day for day in calendar if days[0] <= day <= days[-1]])
            or digest({**cut, "calendar_sha256": calendar_id}) != record["frozen_id"]):
        raise DatasetIntakeError("Cannot verify the original frozen ETF Validation calendar")
    return {
        "scope": "personal_etf_validation_reference_v1", "owner": source.request.owner,
        "dataset_name": source.request.name, "dataset_id": record["dataset_id"], "source_id": source.key,
        "source_version_id": source.body["source_version_id"], "cycle_id": record["cycle_id"],
        "origin_cycle_id": record.get("origin_cycle_id", record["cycle_id"]),
        "frozen_id": record["frozen_id"], "build_id": record["build_id"],
        "calendar_sha256": calendar_id, "dev_snapshot_id": record["dev_snapshot_id"],
        "data_kind": record["data_kind"], "symbols": list(source.request.symbols), **cut,
    }


def verify_personal_validation_report(roots, reference):
    """Check a saved report against the current registrations. Never issue a live read capability."""
    parent = reference.get("parent")
    refs = (reference, parent) if parent is not None else (reference,)
    versions = {normalize_personal_dataset_name(ref["dataset_name"]): sha256_text(ref["dataset_id"], "ETF freeze")
                for ref in refs}
    if (len(versions) != len(refs) or reference["origin_cycle_id"] != refs[-1]["cycle_id"]
            or refs[-1]["origin_cycle_id"] != refs[-1]["cycle_id"]
            or (parent is not None and reference["cycle_id"] == parent["cycle_id"])):
        raise DatasetIntakeError("Named report requires the exact original parent")
    with _personal_views(roots, versions, reports_only=True) as views:
        owner = owner_workspace_reference(roots)
        for ref in refs:
            view = views[ref["dataset_name"]]
            view.checkpoint()
            actual = _registered_validation_reference(view._sources[0], view._record)
            if parent is not None and ref is reference:
                actual["parent"] = parent
            if actual != ref:
                raise DatasetIntakeError("Named report source and original parent differ")
        if owner_workspace_reference(roots) != owner:
            raise DatasetIntakeError("Changed ETF report owner")
        for view in views.values():
            view.checkpoint()


def _shard_members(source):
    members = {}
    for shard in source.stored["shards"]:
        for symbol in shard["securities"]:
            members.setdefault(symbol, set()).add(shard["version_id"])
    return members


def _verify_validation_inheritance(child, parent, child_ref, parent_ref):
    if (parent_ref["cycle_id"] != parent_ref["origin_cycle_id"]
            or child_ref["origin_cycle_id"] != parent_ref["cycle_id"]
            or child_ref["cycle_id"] == parent_ref["cycle_id"]
            or child_ref["owner"] != parent_ref["owner"] or child_ref["data_kind"] != parent_ref["data_kind"]
            or not set(child_ref["symbols"]) < set(parent_ref["symbols"])
            or child._source.request.dates != parent._source.request.dates
            or child_ref["calendar_sha256"] != parent_ref["calendar_sha256"]
            or child_ref["development"][-1] != parent_ref["development"][-1]
            or child_ref["validation"] != parent_ref["validation"]
            or len(child_ref["warmup"]) != len(parent_ref["warmup"])):
        raise DatasetIntakeError("ETF Validation child does not inherit the exact original parent cut")
    child_members, parent_members = _shard_members(child._source), _shard_members(parent._source)
    if (set(child_members) != set(child_ref["symbols"])
            or any(child_members[s] != parent_members.get(s) for s in child_ref["symbols"])):
        raise DatasetIntakeError("ETF Validation child does not retain the original parent source objects")


_ACTIVE_VALIDATION_REFERENCE = ContextVar("active_personal_validation_reference", default=None)
# The context holds only an opaque, identity-keyed capability. No caller can
# supply a tuple/callback or a freshly constructed object and become its issuer.
# Only the checked Data opener below registers a capability, and it is removed
# before leaving its actual source locks. Even a copied context cannot renew it.
_ISSUED_VALIDATION_REFERENCES = {}


def require_active_personal_validation_reference(roots, reference):
    """Check the Data-owned, exact current reference without accepting a caller lease."""
    capability = _ACTIVE_VALIDATION_REFERENCE.get()
    active = _ISSUED_VALIDATION_REFERENCES.get(capability) if type(capability) is object else None
    if (active is None or active[:2] != (roots, get_ident())
            or active[2] != digest(reference)):
        raise DatasetIntakeError("An exact active checked personal Validation reference is required")
    active[3]()


@contextmanager
def checked_personal_validation_reference(roots, reference, *, finalize=None):
    """Reopen or reuse exact verified custody; writes finish under the owning source locks."""
    if finalize is not None and not callable(finalize):
        raise DatasetIntakeError("Expected a Validation transaction finalizer")
    if _ACTIVE_VALIDATION_REFERENCE.get() is not None:
        if finalize is not None:
            raise DatasetIntakeError("A Validation write requires its own source transaction")
        require_active_personal_validation_reference(roots, reference)
        yield
        require_active_personal_validation_reference(roots, reference)
        return
    parent = reference.get("parent", {})
    with _validation_views(roots, reference["dataset_name"], reference["dataset_id"],
                           parent.get("dataset_name"), parent.get("dataset_id"),
                           finalize=finalize) as (_, actual, _):
        if actual != reference:
            raise DatasetIntakeError("The frozen personal Validation reference differs from the current source")
        require_active_personal_validation_reference(roots, reference)
        yield
        require_active_personal_validation_reference(roots, reference)


def _validation_supply_binding(child, founding):
    """Pin the independently verified supply registration, distinct from the original cut."""
    source = child._source
    binding = source.request.independent_history
    if (source.parent_freeze_digest is None or source.request.data_kind != "real"
            or binding.get("scope") != "personal_etf_independent_history_binding_v1"
            or binding.get("founding_cycle_id") != founding._record["cycle_id"]):
        return None
    # _load_source verified the schedule and supplying freeze, and checked_parent
    # verifies the exact parent digest, kind of link, owner and version. Keep
    # only those original bytes as an expectation, never a permission.
    name, raw = source.checked_parent()
    path = _local_origin(source.request).with_name(name)
    return path, raw, bind_controls(path.parent, path.name)


def _paired_validation_check(views, owner):
    """One fresh common origin per checkpoint under both source locks."""
    if len(views) != 2:
        return None
    child, parent = views.values()
    if (parent._source.request.independent_history is not None
            or any(v._layout is not None or v._source.run is None or v._source.run.controls is not None
                   for v in (child, parent))):
        return None
    first, second = child._source, parent._source
    request = first.request
    if request.roots != second.request.roots or request.origin() != second.request.origin():
        return None
    path = _source_path(request, first.key)
    try:
        controls = bind_controls(path.parent, path.name, _source_path(second.request, second.key).name)
        supply = None
        if request.independent_history is not None:
            supply = _validation_supply_binding(child, parent)
            if supply is None:
                return None
    except DecisionStopped:
        return None  # Nonstandard controls require the original individual checks.

    def check():
        if not child._live or not parent._live:
            raise DatasetIntakeError("Closed ETF Validation source")
        require_current_evidence(first.deadline)
        origin = _check_origin(request, first.run, expected_owner=owner)
        _check_withdrawals(request, origin)
        if supply is not None:
            archive_path, expected, archive_controls = supply
            if read_local_packet(archive_path, "ETF parent source", limit=16384) != expected:
                raise DatasetIntakeError("Changed independent Validation controls")
        first.check_registration()
        require_current_evidence(second.deadline)
        _check_withdrawals(second.request, origin)
        second.check_registration()
        # Neither a changed commitment nor a byte-identical replacement may
        # pass between the two independent source observations.
        try:
            if not controls.matches(path) or _lake_identity(request.roots) != request.lake:
                raise DatasetIntakeError("Changed paired Validation controls")
            if supply is not None and not archive_controls.matches(archive_path):
                raise DatasetIntakeError("Changed independent Validation controls")
        except DecisionStopped as error:
            raise DatasetIntakeError("Changed paired Validation controls") from error

    return check


@contextmanager
def _validation_views(roots, dataset_name, version_id, parent_dataset_name, parent_version_id, *, finalize=None):
    if _ACTIVE_VALIDATION_REFERENCE.get() is not None:
        raise DatasetIntakeError("A personal dataset source lease is already active")
    name = normalize_personal_dataset_name(dataset_name)
    version = sha256_text(version_id, "exact ETF dataset version")
    if (parent_dataset_name is None) != (parent_version_id is None):
        raise DatasetIntakeError("Supply both exact parent ETF identities or neither")
    requested = {name: version}
    if parent_dataset_name is not None:
        parent_name = normalize_personal_dataset_name(parent_dataset_name)
        parent_version = sha256_text(parent_version_id, "exact parent ETF dataset version")
        if parent_name == name or parent_version == version:
            raise DatasetIntakeError("Name distinct exact child and original parent freezes")
        requested[parent_name] = parent_version
    with _personal_views(roots, requested) as views:
        view = views[name]
        reference = _validation_reference(view)
        if reference["dataset_id"] != version:
            raise DatasetIntakeError("Validation must name the exact selected ETF freeze")
        if parent_dataset_name is None:
            if reference["origin_cycle_id"] != reference["cycle_id"]:
                raise DatasetIntakeError("Validation of a child requires both exact child and original parent identities")
        else:
            parent = views[parent_name]
            parent_ref = _validation_reference(parent)
            if parent_ref["dataset_id"] != parent_version:
                raise DatasetIntakeError("Validation must name the exact original parent ETF freeze")
            _verify_validation_inheritance(view, parent, reference, parent_ref)
            reference["parent"] = parent_ref

        def checkpoint():
            for pinned in views.values():
                pinned.checkpoint()

        checkpoint()
        # The source opener has already verified the exact original owner or
        # its official predecessor lineage, source, cut and parent. Keep that
        # origin distinct from the current installed workspace owner.
        owner = owner_workspace_reference(roots)
        thread = get_ident()
        live = True

        paired = _paired_validation_check(views, owner)

        def current():
            if not live or thread != get_ident():
                raise DatasetIntakeError("The personal Validation reference is no longer open or current")
            if paired is not None:
                paired()
                return
            if owner_workspace_reference(roots) != owner:
                raise DatasetIntakeError("The personal Validation reference is no longer open or current")
            checkpoint()

        capability = object()
        _ISSUED_VALIDATION_REFERENCES[capability] = (roots, thread, digest(reference), current)
        token = _ACTIVE_VALIDATION_REFERENCE.set(capability)
        try:
            yield view, reference, current
            current()
            if finalize is not None:
                if paired is not None:
                    checkpoint()  # Keep full per-source checks at the commit boundary.
                    paired()  # Also catch a replacement during those individual reads.
                finalize()
        finally:
            live = False
            del _ISSUED_VALIDATION_REFERENCES[capability]
            _ACTIVE_VALIDATION_REFERENCE.reset(token)


@contextmanager
def open_personal_validation_reference(roots, dataset_name, *, version_id,
                                       parent_dataset_name=None, parent_version_id=None):
    """Operator-only original freeze or verified strict child; no quote access."""
    with _validation_views(roots, dataset_name, version_id, parent_dataset_name, parent_version_id) as (
            _, reference, checkpoint):
        yield reference, checkpoint


@contextmanager
def open_personal_validation_reference_for_admission(roots, dataset_name, *, version_id, finalize,
                                                     parent_dataset_name=None, parent_version_id=None):
    """Real version admission only: finish its transaction after final checked source, under the same locks.

    The finalizer is called only on a successful close, not a grant or source
    assertion. No quote is read. Normal Validation reference calls are unchanged.
    """
    if not callable(finalize):
        raise DatasetIntakeError("Expected an admission transaction finalizer")
    with _validation_views(roots, dataset_name, version_id, parent_dataset_name, parent_version_id,
                           finalize=finalize) as (_, reference, checkpoint):
        if reference["data_kind"] != "real":
            raise DatasetIntakeError("Real version admission requires a real named source")
        yield reference, checkpoint


def _validation_projection(roots, view, reference, binding, checkpoint):
    from prajna_core.data.etf_events import share_events

    count = len(reference["warmup"])
    previous = reference["development"][-count:] if count else []
    if (len(previous) != count or binding["warmup"] != previous
            or binding["validation"] != reference["validation"]):
        raise DatasetIntakeError("Validation requires the original adjacent warmup and exact frozen scoring calendar")
    days = previous + reference["validation"]
    if days != sorted(set(days)):
        raise DatasetIntakeError("Invalid exact ETF Validation sessions")
    source = view._source
    selected = _narrow(_initial_selection(source), start=days[0], end=days[-1], as_of=f"{days[-1]}T15:31:00+08:00")
    kind = reference["data_kind"]
    if selected["symbols"] != reference["symbols"] or selected["fields"] != list(_FIELDS):
        raise DatasetIntakeError("Validation ETF members or fields differ from the confirmed parent selection")
    checkpoint()
    admitted, gaps = assess_native_etf_facts(
        source.stored, source.receipts, selected, data_kind=kind, purpose="historical_validation",
        allow_l3=kind == "real",
    )
    allowed_days = set(days)
    if any(row["session"] not in allowed_days for row in admitted + gaps):
        raise DatasetIntakeError("Validation ETF assessment leaves the authorized dates")
    coverage = native_etf_coverage(selected, admitted, days, kind)
    if any(issue["reason"] != "confirmed_halt" for row in coverage.values()
           for issue in row.get("session_issues", ())):
        raise DatasetIntakeError("Validation ETF evidence incomplete: missing quote, status or share-event terms")
    requests, fingerprints = selected_native_etf_partitions(admitted, source.headers, source.receipts)
    checkpoint()
    report = view._member_report(original=True, checkpoint=checkpoint) if kind == "real" else None
    if report is not None:
        from prajna_core.data.etf_members import materialize

        if report["read_layout"] != "member_file":
            raise DatasetIntakeError("Missing original ETF Validation supply indexes")
        rows = materialize(roots.data, report, requests, checkpoint)
    else:
        if any(member_source(source.headers[v]) for v, _, _ in requests):
            raise DatasetIntakeError("Missing original ETF Validation supply indexes")
        require_retained_parquet_refs(roots.data, fingerprints.values())
        checkpoint()
        rows = materialize_native_etf_cells(roots.data, requests, checkpoint, kind, validation=True)
    values = [{**row, "restriction": "ordinary_validation_price_proxy_only"} if row["grade"] == "L3" else row
              for row in rows]
    events = share_events(reference["symbols"], days, data_kind=kind)
    checkpoint()
    return {
        "scope": "native_etf_validation_projection_v1", "status": "completed",
        "purpose": "historical_validation", "data_kind": kind, "clock": observed_signal_clock(),
        **{key: reference[key] for key in ("cycle_id", "frozen_id", "build_id", "source_version_id")},
        "version_id": reference["source_version_id"], "selection": selected,
        "warmup": previous, "dev_calendar": reference["validation"],
        "observations": sorted(values, key=lambda row: (row["session"], row["symbol"], row["field"])),
        "gaps": gaps, "share_events": events, "formal_validation_eligible": False, "shadow_eligible": False,
        "candidate_digest": binding["candidate_digest"], "authorization_id": binding["authorization_id"],
    }


@contextmanager
def read_personal_validation_projection(roots, authority, *, finalize=None):
    """Reserved governance operator read; never called by the Discovery view.

    The governance owner verifies the actual active reservation and operator;
    this function accepts no caller-supplied dates, reference or checkpoint.
    Hold the original source locks throughout replay and report disclosure.
    """
    from copy import deepcopy

    from prajna_core.governance.named_authority_reader import reserved_named_binding

    # Route only using the immutable reserved candidate and grant. The
    # actual Data lease and exact current source are checked before any payload.
    binding = deepcopy(reserved_named_binding(roots, authority))
    if (binding.keys() != {"reference", "warmup", "validation", "candidate_digest", "authorization_id",
                           "operator", "mode", "data_kind"}
            or binding["mode"] not in ("ordinary", "personal_validation")
            or binding["data_kind"] not in ("real", "synthetic")
            or binding["mode"] == "ordinary" and binding["data_kind"] != "synthetic"):
        raise DatasetIntakeError("Only verified synthetic ordinary or personal ETF Validation authority is supported")
    if finalize is not None and (binding["mode"] != "personal_validation" or not callable(finalize)):
        raise DatasetIntakeError("Only personal Validation may finalize the operator report transaction")
    ref = binding["reference"]
    if ref["scope"] != "personal_etf_validation_reference_v1" or ref["data_kind"] != binding["data_kind"]:
        raise DatasetIntakeError("Validation authority differs from the verified ETF data reference")
    parent = ref.get("parent", {})
    with _validation_views(roots, ref["dataset_name"], ref["dataset_id"],
                           parent.get("dataset_name"), parent.get("dataset_id"), finalize=finalize) as (view, reference, _):
        if reference != ref:
            raise DatasetIntakeError("Validation authority differs from the current frozen ETF parent or child")

        def checkpoint():
            if reserved_named_binding(roots, authority) != binding:
                raise DatasetIntakeError("ETF Validation authority changed or is no longer reserved")
            require_active_personal_validation_reference(roots, reference)

        checkpoint()
        projection = _validation_projection(roots, view, reference, binding, checkpoint)
        yield projection, checkpoint
        checkpoint()


@contextmanager
def open_personal_discoveries(roots, dataset_names):
    """Hold all named authorizations simultaneously; no cross-basket grant is inferred."""
    if not isinstance(dataset_names, (list, tuple)):
        raise DatasetIntakeError("Select distinct named ETF datasets")
    names = [normalize_personal_dataset_name(n) for n in dataset_names]
    if not names or len(set(names)) != len(names):
        raise DatasetIntakeError("Select distinct named ETF datasets")
    with _personal_views(roots, dict.fromkeys(names)) as views:
        if len({view.metadata["origin_cycle"] for view in views.values()}) != 1:
            raise DatasetIntakeError("The selected ETF datasets do not belong to one frozen research cycle")
        yield views


def withdraw_personal_dataset_source(roots, name, *, source_version=None):
    """Revoke the identified source shards across aliases without erasing any records."""
    name = normalize_personal_dataset_name(name)
    _checked_anchor(roots, name)
    lake = market_lake(roots.data)
    with _intake_lock(lake), legacy_v1.writer_lock(lake), workspace_state_lock(roots):
        source = _load_source(roots, name, version=source_version, withdrawn=True)
        origin_path = _local_origin(source.request)
        origin = _check_origin(source.request)
        _withdrawals(source.request, origin)
        shards = [
            {"version": version, "interval": header["interval"],
             "symbols": sorted(code[3:] for code in header["acquisition"]["plan"]["codes"])}
            for version, header in sorted(source.headers.items())
        ]
        body = {"scope": "personal_etf_source_withdrawal_v1", "owner": source.request.owner, "shards": shards}
        key = digest(body)
        if key not in origin["withdrawals"]:
            path = origin_path.with_name(f"withdrawn-{key}.json")
            _write(origin_path, {**origin, "withdrawals": sorted([*origin["withdrawals"], key])})
            _write(path, body)
        return {"scope": "personal_etf_source_withdrawal_v1", "status": "completed", "dataset_name": name}

def _matching_original_indexes(source):
    """Indexes are hints only. The target archive must independently prove all contents."""
    from prajna_core.data.etf_handoff import member_inputs
    from prajna_core.data.etf_members import layout

    data = source.request.roots.data
    wanted = {symbol: member_inputs(source.stored, symbol) for symbol in source.request.symbols}
    pins = {}
    for _, row in _source_rows(source.request):
        if (row["interval"] != source.body["interval"] or row.get("independent_history")
                or row["source_version_id"] == source.body["source_version_id"]):
            continue
        selected = (wanted.keys() & set(row["symbols"])) - pins.keys()
        if not selected:
            continue
        source.checkpoint()
        version = row["source_version_id"]
        report = read_pack_receipt(data, version)
        if "date_view" in report["plan"]:
            continue
        same = {s for s in selected if member_inputs(report, s) == wanted[s]}
        if same:
            existing = report.get("member_indexes") or layout(data, version)
            if existing is not None:
                pins.update({s: existing[s] for s in same})
    return pins


def _sample_append_sessions(source, updated):
    if (updated.request.symbols != source.request.symbols
            or updated.request.dates.start != source.request.dates.start
            or updated.request.dates.end <= source.request.dates.end):
        raise DatasetIntakeError("Expected the same sample with a later archive end")
    previous = source.stored["plan"]["field_references"]
    plan = updated.stored["plan"]
    if ("date_view" in plan or updated.request.independent_history or updated.body["purpose"] != source.body["purpose"]
            or not all(ref in plan["field_references"] for ref in previous)):
        raise DatasetIntakeError("Sample history is not an exact append")
    available = scoped_sessions(checked_calendar(updated.stored, updated.headers), _initial_selection(updated))
    # Previously closed dates cannot acquire new observations. A
    # certified weekend extension advances only the calendar boundary.
    # Compare full calendars. Prelisting days can precede the frozen
    # common price anchor and must never enter the read window.
    prefix = [d for d in available if d <= source.request.dates.end]
    if prefix != source.stored["exchange_sessions"]:
        raise DatasetIntakeError("Sample calendar changed")
    return available


def organize_named_source(roots, name, version, symbols, dates):
    """Archive-owner maintenance. Never return observations or project a protected study."""
    from prajna_core.data.etf_handoff import read_etf_handoff
    from prajna_core.data.etf_members import organize_locked

    require_no_personal_dataset_lease()
    name = normalize_personal_dataset_name(name)
    version = sha256_text(version, "ETF archive version")
    lake = market_lake(roots.data)
    with _intake_lock(lake), legacy_v1.writer_lock(lake), workspace_state_lock(roots):
        shared = shared_native_cycle_records(lake)
        records = [r for r in shared if r.get("scope") == PERSONAL_DATASET_CYCLE and r["dataset_name"] == name]
        if len(records) != 1:
            raise DatasetIntakeError("Expected one original ETF freeze")
        record, = records
        first = _load_source(roots, name, version=record["version_id"], key=record["source_id"])
        _check_frozen_scope(roots, first, record, shared)
        _check_registered_build(first, record)
        source = first
        identity = {"dataset_id": record["dataset_id"]}
        if version != record["version_id"]:
            if (not record.get("in_sample") or record["validation"] or first.request.independent_history
                    or "date_view" in first.stored["plan"]):
                raise DatasetIntakeError("Expected the exact frozen ETF source version")
            source = _load_source(roots, name, version=version)
            available = _sample_append_sessions(first, source)
            if protected_sessions(shared + daily_records(lake)).intersection(available):
                raise DatasetIntakeError("Sample history includes protected sessions")
            identity = {"sample_origin_dataset_id": record["dataset_id"]}

        def checkpoint():
            if first is not source:
                first.checkpoint()
            source.checkpoint()

        request = source.request
        if (request.data_kind != "real" or request.independent_history or "date_view" in source.stored["plan"]
                or request.dates != dates or tuple(selected_etf_symbols(symbols)) != request.symbols
                or source.stored.get("coverage_status") != "complete"):
            raise DatasetIntakeError("Expected the complete original ETF archive and interval")
        members = {}
        read_etf_handoff(roots, version, symbols=list(request.symbols), start=dates.start, end=dates.end,
                         expected_data_kind="real", archive_reference=PERSONAL_ARCHIVE,
                         evidence_purpose=source.stored["plan"]["evidence_purpose"],
                         before_read=checkpoint, legacy_members=members)
        if "member_indexes" not in source.stored:
            organize_locked(roots.data, version, members, checkpoint, lambda: _matching_original_indexes(source))
        checkpoint()
        return {"scope": "etf_history_v1", "status": "recorded", "requests": 0, "transfers": [],
                "etf_handoff_version": version, **identity, "layout": "member_file"}


def organize_named_history(roots, name, symbols, dates):
    """Re-use an existing verified frozen intake without acquiring or changing its cut."""
    from prajna_core.data.etf_frozen_layout import (
        commit_layout,
        frozen_layout,
        publish_frozen,
        recovery_pins,
    )
    from prajna_core.data.etf_members import contiguous_members, materialize

    with open_personal_discovery(roots, name) as view:
        source, record = view._source, view._record
        if (source.request.data_kind != "real" or source.request.dates != dates
                or tuple(selected_etf_symbols(symbols)) != source.request.symbols
                or source.stored.get("coverage_status") != "complete"):
            raise DatasetIntakeError("Expected the exact complete frozen ETF source and interval")
        _, (_, _, objects) = view._plan()
        repair = recovery_pins(roots.data, record)
        if source.original_layout and repair is None:
            # Explicit maintenance must compare and preserve an older
            # Development commitment, never repoint it to the full archive.
            repair = frozen_layout(roots.data, record)
        report = view._member_report(original=repair is not None)
        if report is None:
            values = materialize_native_etf_cells(roots.data, objects, view.checkpoint, record["data_kind"],
                                                  discovery_cached_header=True)
        else:
            values = materialize(roots.data, report, objects, view.checkpoint)
        if repair is not None:
            recovered = materialize(roots.data, {**source.stored, "member_indexes": repair}, objects, view.checkpoint)
            if sorted(values, key=digest) != sorted(recovered, key=digest):
                raise DatasetIntakeError("Frozen ETF recovery differs from source evidence")
            commit_layout(roots.data, record, repair, view.checkpoint)
        elif frozen_layout(roots.data, record) is None:
            pins = report["member_indexes"] if report is not None else None
            if pins and contiguous_members(roots.data, pins, view.checkpoint):
                # Binding a Development cut never widens the approved read map.
                commit_layout(roots.data, record, pins, view.checkpoint)
            else:
                publish_frozen(roots.data, record, source.stored, objects, values, view.checkpoint)
        else:
            commit_layout(roots.data, record, report["member_indexes"], view.checkpoint)
        view.checkpoint()
        return {"scope": "etf_history_v1", "status": "recorded", "requests": 0, "transfers": [],
                "etf_handoff_version": record["version_id"], "dataset_id": record["dataset_id"],
                "frozen_id": record["frozen_id"], "symbols": list(source.request.symbols),
                "interval": dates.to_json(), "layout": "etf_frozen_layout_v1"}


@contextmanager
def open_sample_history(roots, name, symbols, *, expected=None):
    """Original sample marks only. Never a forward, account or Validation authority."""
    name = normalize_personal_dataset_name(name)
    with open_price_portfolio(roots, name, version_id=expected[1] if expected else None, preview=False) as view:
        version = view._source.body["source_version_id"]
        dataset = view._record["dataset_id"]
        if expected is not None and expected != (version, dataset):
            raise DatasetIntakeError("Changed original ETF price sample")
        first = view._source
        if (first.request.symbols != tuple(sorted(symbols))
                or first.request.independent_history or "date_view" in first.stored["plan"]
                or not view._record.get("in_sample") or view._record["validation"]):
            raise DatasetIntakeError("Expected the original, explicitly in-sample ETF price selection")
        lake = market_lake(roots.data)
        protected = protected_sessions(shared_native_cycle_records(lake) + daily_records(lake))
        # Follow only the same explicitly registered personal series. A later
        # acquisition on its own, a correction, or a wider basket is not an append.
        source = first
        original = first.request.dates
        rows = sorted((row["interval"]["end"], key) for key, row in _source_rows(first.request)
                      if row["name"] == name and row["symbols"] == list(first.request.symbols)
                      and row["interval"]["start"] == original.start and row["interval"]["end"] > original.end)
        initial = view._record["warmup"] + view._record["development"]
        month = initial[0][:7]
        days = [d for d in initial if d[:7] == month]
        additions = [(first, days)]
        for _, key in rows:
            if source.request.dates.end[:7] > month:
                break
            updated = _load_source(roots, name, key=key)
            available = _sample_append_sessions(source, updated)
            new = [d for d in available if d > source.request.dates.end and d[:7] == month]
            if new:
                additions.append((updated, new))
                days = days + new
            source = updated
        if protected.intersection(days):
            raise DatasetIntakeError("Sample history includes protected sessions")
        from prajna_core.data.etf_members import layout

        migrated = {}
        approved = []
        for item, dates in additions:
            if item.stored.get("coverage_status") != "complete":
                raise DatasetIntakeError("Expected complete personal ETF member publications")
            if "member_indexes" not in item.stored:
                identity = item.body["source_version_id"]
                pins = layout(roots.data, identity)
                if not pins or set(pins) != set(item.request.symbols):
                    raise DatasetIntakeError("Expected complete personal ETF member publications")
                migrated[identity] = pins
                item = replace(item, stored={**item.stored, "member_indexes": pins})
            approved.append((item, tuple(dates)))
        approved = tuple(approved)

        def current():
            view.checkpoint()
            for item, _ in additions[1:]:
                item.checkpoint()
            for identity, pins in migrated.items():
                if layout(roots.data, identity) != pins:
                    raise DatasetIntakeError("Changed ETF sample source layout")

        def read(item, sessions, guard):
            from prajna_core.data.etf_members import materialize

            current()
            if (not sessions or list(sessions) != sorted(set(sessions))
                    or any(day[:7] != month for day in sessions)
                    or not any(item is source and set(sessions) <= set(dates) for source, dates in approved)):
                raise DatasetIntakeError("Unapproved ETF sample session")
            selected = _narrow(_initial_selection(item), fields=["etf_close", "suspended"],
                               start=sessions[0], end=sessions[-1])
            _, gaps, objects = _assessment(item, selected, set(sessions))
            if gaps:
                raise DatasetIntakeError("Incomplete sample close or status")

            def checkpoint():
                guard()
                current()

            return materialize(roots.data, item.stored, objects, checkpoint)

        current()
        yield version, dataset, approved, current, read
        current()
