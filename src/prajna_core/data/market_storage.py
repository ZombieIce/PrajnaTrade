"""Offline, operator-only maintenance of daily market evidence, never research grants."""

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_builds import read_build_manifest
from prajna_core.data.etf_build_refs import check_etf_build_link, check_etf_handoff_links
from prajna_core.data.etf_evidence_refs import SCOPE as FIELD_HANDOFF_SCOPE
from prajna_core.data.etf_evidence_refs import evidence_plan, verify_precision_parent
from prajna_core.data.market_versions import (
    ACQUISITION_BINDINGS,
    ETF_BUILD_SCHEMA,
    ETF_DATASET_BUILD_SCHEMA,
    ETF_RESEARCH_BUILD_SCHEMA,
    MarketObjectPathError,
    acquisition_link,
    is_acquisition_receipt,
    market_lake,
    member_source,
    read_daily_version_header,
    read_pack_receipt,
    read_version_header,
    read_version_manifest,
    validate_market_file,
    validate_market_path,
    verify_etf_source,
)
from prajna_core.data.native_cycle_guard import (
    PERSONAL_DATASET_CYCLE,
    shared_native_cycle_records,
    verify_archived_personal_cycles,
)
from prajna_core.data.research_cycles import read_cycle_index
from prajna_core.workspace.roots import WorkspaceRoots, contains_root
from prajna_core.workspace.setup import RunWorkspaceBinding, validate_workspace_roots
from prajna_core.workspace.upgrade import safe_directory

# A prefix is not authority to copy or remove a user's files.
_OBJECTS = frozenset({
    "etf_frozen_commits", "etf_frozen_links", "etf_layout_commits", "etf_layout_links", "etf_layouts", "etf_members", "etf_indexes", "daily_sources", "daily_versions", "daily_parquet", "daily_builds",
    "daily_rejections", "daily_projections", "daily_clocks", "pack_receipts", "universe_sources",
}) | ACQUISITION_BINDINGS


def _verify_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError("Expected a direct owner-managed market directory")


def _fingerprint(path: Path) -> str:
    validate_market_file(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _archive_files(group: Path):
    _verify_directory(group)
    for shard in group.iterdir():
        _verify_directory(shard)
        if not re.fullmatch("[0-9a-f]{2}", shard.name):
            raise ValueError("Unexpected daily archive shard")
        yield from shard.iterdir()


def _preflight_precision_lineage(root: Path, lake: Path) -> None:
    group = lake / "daily_versions"
    if not os.path.lexists(group):
        return
    for path in _archive_files(group):
        if not re.fullmatch("[0-9a-f]{64}", path.name) or path.parent.name != path.name[:2]:
            continue  # Inventory performs filesystem and object-integrity checks.
        meta = read_version_header(root, path.name)
        if "precision_replay_of" in meta.get("acquisition", {}):
            verify_precision_parent(root, meta)


def _preflight_etf_builds(root: Path, lake: Path) -> None:
    group = lake / "daily_builds"
    if not os.path.lexists(group):
        return
    for path in _archive_files(group):
        if not re.fullmatch("[0-9a-f]{64}", path.name) or path.parent.name != path.name[:2]:
            continue  # Inventory checks scratch and rejects malformed filenames.
        build = read_build_manifest(root, path.name)
        if build["schema"] == ETF_BUILD_SCHEMA:
            check_etf_build_link(root, path.name, build, read_pack_receipt(root, build["version_id"]))


def _inventory(lake: Path) -> tuple[dict[Path, str], dict[Path, str]]:
    files, temporary = {}, {}
    for group in lake.iterdir():
        if group.name == "daily_cycles":
            _verify_directory(group)
            native = group / "native-etf"
            dirs = [group]
            if os.path.lexists(native):
                _verify_directory(native)
                dirs.append(native)
                for pin in native.glob("personal-*.pin"):
                    files[pin.relative_to(lake)] = _fingerprint(pin)
            for index in dirs:
                for record in index.glob("*.json"):
                    # Only the numbered append-only index is managed.
                    if not re.fullmatch(r"[0-9]{8}-[0-9a-f]{64}\.json", record.name):
                        raise ValueError("Unexpected daily cycle index entry")
                    files[record.relative_to(lake)] = _fingerprint(record)
            continue
        if group.name not in _OBJECTS:
            continue
        for path in _archive_files(group):
            fingerprint = _fingerprint(path)
            key = path.relative_to(lake)
            if re.fullmatch(r"tmp[a-z0-9_]{8}", path.name):
                temporary[key] = fingerprint
            elif (group.name == "etf_members" and path.name == fingerprint + ".parquet"
                  and path.parent.name == fingerprint[:2]):
                files[key] = fingerprint
            elif path.name == fingerprint and path.parent.name == fingerprint[:2]:
                files[key] = fingerprint
            elif (group.name in ACQUISITION_BINDINGS | {"etf_layout_commits", "etf_layout_links", "etf_frozen_links", "etf_frozen_commits"} and re.fullmatch("[0-9a-f]{64}", path.name)
                  and path.parent.name == path.name[:2]):
                files[key] = fingerprint
            else:
                raise ValueError("Hash mismatch in daily market storage")
    if not files:
        raise ValueError("No daily market evidence to maintain")
    # Immutable references use digest keys only. Even in the writer's own
    # scratch namespace, retain every sole copy. Never infer safety by age.
    duplicates = {}
    for key, fingerprint in temporary.items():
        if key.with_name(fingerprint) in files:
            duplicates[key] = fingerprint
        else:
            files[key] = fingerprint
    return files, duplicates


def _clean(lake: Path, duplicates: dict[Path, str]) -> None:
    for key, fingerprint in duplicates.items():
        scratch = lake / key
        safe_directory(scratch.parent)
        if _fingerprint(scratch.with_name(fingerprint)) != fingerprint or _fingerprint(scratch) != fingerprint:
            raise ValueError("Writer scratch or retained object changed; inspect storage")
        scratch.unlink()


def _verify_member_publication(root, receipt, *, migrated=None):
    """Validate committed member-only and mixed handoffs against their retained inputs."""
    from prajna_core.data.etf_members import collect, verify_members

    plan = receipt["plan"]
    if "date_view" in plan:
        return
    headers = [read_daily_version_header(root, version) for version in plan["versions"]]
    if migrated is None and not any(member_source(header) for header in headers):
        return
    members = {}
    for header in headers:
        collect(members, verify_etf_source(root, header), plan)
    verify_members(root, receipt["member_indexes"] if migrated is None else migrated, members)


def _verify_named_cycle(root, record, require):
    build = read_build_manifest(root, require("daily_builds", record["build_id"]))
    projection = record["projection_reference"]
    if (record["status"] != "recorded" or build["schema"] != ETF_DATASET_BUILD_SCHEMA
            or build["version_id"] != require("pack_receipts", record["version_id"])
            or build["source_id"] != record["source_id"] or build["owner"] != record["workspace_ref"]
            or build["data_kind"] != record["data_kind"] or projection["selection"] != build["selection"]
            or digest(projection) != record["dev_snapshot_id"] or projection["build_id"] != record["build_id"]
            or projection["warmup"] != record["warmup"] or projection["dev_calendar"] != record["development"]
            or projection["frozen_id"] != record["frozen_id"]):
        raise ValueError("Invalid named ETF freeze evidence")


def _references(root: Path, files: dict[Path, str], *, restoring=False) -> dict:
    def require(group: str, fingerprint: str) -> str:
        sha256_text(fingerprint, group)
        if Path(group, fingerprint[:2], fingerprint) not in files:
            raise ValueError(f"Missing {group} evidence")
        return fingerprint

    cycles = {}
    for record in read_cycle_index(root / "market_data" / "daily_cycles"):
        if record["scope"] != "daily_cycle" or record["status"] != "recorded":
            raise ValueError("Invalid daily cycle evidence")
        if "membership_source" in record["authorization"]:
            require("universe_sources", record["authorization"]["membership_source"])
        for identity in record["authorization"].get("membership_sources", []):
            require("universe_sources", identity)
        cycles[record["cycle_id"]] = {
            "build": require("daily_builds", record["authorization"]["build_id"]),
            "projection": require("daily_projections", record["dev_snapshot_id"]),
        }
    # Preserve native references in storage copies, without adding private
    # native cycle IDs or held-out metadata to the legacy operator report.
    lake = root / "market_data"
    if restoring:
        # A verified snapshot has no live workspace or entitlement of its own.
        directory = lake / "daily_cycles" / "native-etf"
        records = read_cycle_index(directory)
        verify_archived_personal_cycles(directory, records)
    else:
        records = shared_native_cycle_records(lake)
    for record in records:
        if record["scope"] == PERSONAL_DATASET_CYCLE:
            _verify_named_cycle(root, record, require)
            continue
        if record["scope"] != "native_etf_daily_cycle_v1" or record["status"] != "recorded":
            raise ValueError("Invalid native ETF cycle evidence")
        require("daily_builds", record["authorization"]["build_id"])
        projection = record["projection_reference"]
        if (digest(projection) != record["dev_snapshot_id"] or projection["authorization"] != record["authorization"]
                or projection["frozen_id"] != record["frozen_id"]):
            raise ValueError("Invalid native ETF projection references")
    comparisons, acquisitions, claims = {}, {}, {}
    builds, versions, receipts, kinds = {}, {}, {}, set()
    prepared, accepted, filing_plans, action_plans, nav_plans = {}, set(), {}, {}, {}

    def bind(request_id, version_id):
        sha256_text(request_id, "acquisition request")
        target = require("daily_versions", version_id)
        if acquisitions.setdefault(request_id, target) != target:
            raise ValueError("Conflicting acquisition bindings")

    def require_members(pins):
        for symbol, pin in pins.items():
            require("etf_indexes", pin)
            index = json.loads((root / "market_data" / "etf_indexes" / pin[:2] / pin).read_bytes())
            member = sha256_text(index["file"], "ETF member")
            if (index["symbol"] != symbol
                    or files.get(Path("etf_members", member[:2], member + ".parquet")) != member):
                raise ValueError("Missing ETF member evidence")

    for key in files:
        group = key.parts[0]
        if group == "etf_layout_commits":
            if files.get(Path("etf_layout_links", key.parent.name, key.name)) != files[key]:
                raise ValueError("Missing committed ETF source layout")
            continue
        if group == "etf_frozen_commits":
            if files.get(Path("etf_frozen_links", key.parent.name, key.name)) != files[key]:
                raise ValueError("Missing committed ETF layout")
            continue
        if group == "etf_frozen_links":
            layout_id = require("etf_layouts", (root / "market_data" / key).read_text(encoding="ascii"))
            frozen = json.loads((root / "market_data/etf_layouts" / layout_id[:2] / layout_id).read_bytes())
            identity = frozen["binding"]
            if frozen["schema"] != "etf_frozen_layout_v1" or identity["dataset_id"] != key.name:
                raise ValueError("Invalid frozen member layout")
            require("pack_receipts", identity["version_id"])
            require("daily_builds", identity["build_id"])
            require_members(frozen["member_indexes"])
            continue
        if group == "etf_layout_links":
            from prajna_core.data.etf_members import layout

            require("pack_receipts", key.name)
            pins = layout(root, key.name)
            receipt = read_pack_receipt(root, key.name)
            if (not pins or "member_indexes" in receipt or receipt["scope"] != FIELD_HANDOFF_SCOPE
                    or "date_view" in receipt["plan"]):
                raise ValueError("Unexpected legacy ETF layout")
            require_members(pins)
            _verify_member_publication(root, receipt, migrated=pins)
            continue
        if group in ACQUISITION_BINDINGS and re.fullmatch("[0-9a-f]{64}", key.name):
            bind(key.name, acquisition_link(root, group, key.name))
        if key.name != files[key]:  # Not a content-addressed publication.
            continue
        if key.parts[0] == "pack_receipts":
            receipt = read_pack_receipt(root, key.name)
            require_members(receipt.get("member_indexes", {}))
            kinds.add(receipt["data_kind"])
            if is_acquisition_receipt(receipt):
                bind(receipt["request_id"], receipt["version_id"])
            ids = {item["version_id"] for pack in receipt.get("packs", {}).values()
                   for item in pack if "version_id" in item}
            ids.update(receipt[field] for field in ("base", "patch_version", "version_id") if field in receipt)
            if receipt.get("scope") == "action_input_approval_v1":
                action_plans[key.name] = receipt["plan_id"]
                ids.add(receipt["plan"]["directory_version"])
            if receipt.get("scope") == "action_publication_v1":
                require("universe_sources", receipt["action_sha256"])
                accepted.add(require("pack_receipts", receipt["approval_id"]))
                ids.add(receipt["directory_version"])
            if receipt.get("scope") == "nav_input_approval_v1":
                nav_plans[key.name] = receipt["plan_id"]
                ids.add(receipt["plan"]["price_version"])
            if receipt.get("scope") == "nav_publication_v1":
                require("universe_sources", receipt["nav_sha256"])
                ids.add(receipt["price"]["version_id"])
                accepted.add(require("pack_receipts", receipt["approval_id"]))
            if receipt.get("scope") == "filing_input_approval_v1":
                filing_plans[key.name] = receipt["plan_id"]
            if receipt.get("scope") == "filing_publication_v1":
                require("universe_sources", receipt["filing_sha256"])
                accepted.add(require("pack_receipts", receipt["approval_id"]))
            if receipt.get("scope") == "membership_publication_v1":
                require("universe_sources", receipt["snapshot_id"])
            if receipt.get("scope") == "etf_input_handoff_v1":
                check_etf_handoff_links(root, receipt)
                ids.update(receipt["plan"]["versions"])
            if receipt.get("scope") == FIELD_HANDOFF_SCOPE:
                plan = receipt["plan"]
                refs = plan["field_references"]
                if (digest(plan) != receipt["plan_id"]
                        or evidence_plan(plan, plan["evidence_purpose"], refs) != plan):
                    raise ValueError("Invalid synthetic ETF field handoff reference plan")
                _verify_member_publication(root, receipt)
                for parent in plan.get("date_view", {}).get("parents", []):
                    require("pack_receipts", parent)
                for calendar in plan.get("closed_calendar_refs", []):
                    require("pack_receipts", calendar)
                for ref in refs:
                    require("pack_receipts", ref["receipt_id"])
                    upstream = read_pack_receipt(root, ref["receipt_id"])
                    if (not is_acquisition_receipt(upstream) or upstream["version_id"] != ref["version_id"]
                            or digest(upstream["field_evidence"]) != ref["field_evidence_id"]):
                        raise ValueError("Missing or inconsistent ETF field handoff reference")
                    ids.add(ref["version_id"])
            if receipt.get("scope") == "etf_increment_v1":
                require("pack_receipts", receipt["plan"]["base"])
                require("pack_receipts", receipt["etf_handoff_version"])
            if receipt.get("scope") == "standard_input_handoff_v1":
                plan = receipt["plan"]
                require("pack_receipts", plan["selected_standard"])
                for shard in plan["stock_shards"]:
                    require("pack_receipts", shard["event_version"])
                    ids.update((shard["version_id"], shard["report_version"]))
                ids.update(item["version_id"] for item in plan["etf_prices"])
            if receipt.get("scope") == "selected_standard_references_v1":
                plan = receipt["plan"]
                require("pack_receipts", plan["stock"]["version"])
                ids.update(item["version_id"] for item in plan["etf_prices"])
            if receipt.get("scope") == "standard_window_history_v1":
                for window in receipt["plan"]["windows"]:
                    require("pack_receipts", window["standard_version"])
            if receipt.get("scope") == "standard_mainboard_references_v1":
                plan = receipt["plan"]
                require("pack_receipts", plan["daily_collection"])
                for shard in plan["shards"]:
                    ids.add(shard["directory_version"])
                    if shard["events"] is not None:
                        require("pack_receipts", shard["events"]["event_version"])
                    if shard["report"] is not None:
                        ids.add(shard["report"]["version_id"])
            if receipt.get("scope") == "share_input_approval_v1":
                prepared[key.name] = receipt["plan_id"]
                ids.add(receipt["directory_version"])
            if receipt.get("scope") == "share_event_publication_v1":
                require("universe_sources", receipt["event_sha256"])
                accepted.add(require("pack_receipts", receipt["approval_id"]))
                ids.add(receipt["directory_version"])
            if receipt.get("scope") == "daily_revision_comparison":
                ids.add(receipt["original_version"])
                cycle = cycles.get(receipt["cycle_id"])
                if cycle != {"build": receipt["build_id"], "projection": receipt["original_result_id"]}:
                    raise ValueError("Missing original daily comparison inputs")
                comparisons[key.name] = {
                    **cycle, "cycle": receipt["cycle_id"],
                    "update": require("pack_receipts", receipt["update_receipt"]),
                }
            receipts[key.name] = sorted(require("daily_versions", item) for item in ids)
        elif key.parts[0] == "daily_builds":
            build = read_build_manifest(root, key.name)
            etf = build["schema"] in (ETF_BUILD_SCHEMA, ETF_RESEARCH_BUILD_SCHEMA, ETF_DATASET_BUILD_SCHEMA)
            group = "pack_receipts" if etf else "daily_versions"
            builds[key.name] = require(group, build["version_id"])
            if build["schema"] == ETF_DATASET_BUILD_SCHEMA:
                field = read_pack_receipt(root, build["version_id"])
                if field["scope"] != FIELD_HANDOFF_SCOPE or field["plan_id"] != build["evidence_plan_id"]:
                    raise ValueError("Missing named ETF Build evidence")
            if build["schema"] == ETF_RESEARCH_BUILD_SCHEMA:
                field = read_pack_receipt(root, build["version_id"])
                if (field["scope"] != FIELD_HANDOFF_SCOPE or field["plan_id"] != build["evidence_plan_id"]
                        or field["calendar_sha256"] != build["calendar_sha256"]):
                    raise ValueError("Missing pinned ETF research Build evidence")
        elif key.parts[0] == "daily_versions":
            version = read_version_manifest(root, key.name)
            kinds.add(version["data_kind"])
            if "share_approval_id" in version:
                accepted.add(require("pack_receipts", version["share_approval_id"]))
            if "acquisition" in version:
                claims[key.name] = sha256_text(version["acquisition"]["request_id"], "acquisition request")
            logical = member_source(version)
            if logical:
                verify_etf_source(root, version)
            versions[key.name] = {
                "source": require("daily_sources", version["package_sha256"]),
                "sources": [require("daily_sources", item) for item in
                            version.get("source_sha256s", [version["package_sha256"]])],
                "partitions": [require("daily_parquet", part["sha256"]) for part in version["partitions"]
                               if not logical or part["table"] not in ("daily", "status")],
                "field_clocks": [require("daily_clocks", p["clock_id"])
                                 for p in version["partitions"] if "clock_id" in p],
            }
    if any(claims.get(version) != request for request, version in acquisitions.items()):
        raise ValueError("Invalid acquisition binding")
    if any(acquisitions.get(request) != version for version, request in claims.items()):
        raise ValueError("Missing acquisition binding; restore the exact evidence")
    return {
        "cycle_inputs": cycles, "comparison_inputs": comparisons, "acquisition_inputs": acquisitions,
        "pending_action_plans": sorted(action_plans[k] for k in action_plans.keys() - accepted),
        "pending_nav_plans": sorted(nav_plans[k] for k in nav_plans.keys() - accepted),
        "pending_filing_plans": sorted(filing_plans[k] for k in filing_plans.keys() - accepted),
        "pending_share_plans": sorted(prepared[k] for k in prepared.keys() - accepted),
        "receipt_versions": receipts, "build_versions": builds, "version_inputs": versions, "data_kinds": sorted(kinds),
        "data_kind": next(iter(kinds)) if len(kinds) == 1 else "mixed" if kinds else "unverified",
    }


def validate_market_roots(roots: WorkspaceRoots) -> None:
    """All daily operator entry points must agree on maintainable roots."""
    validate_workspace_roots(roots)
    validate_market_path(roots.data)
    _require_separate_data(roots)


def _require_separate_data(roots):
    if contains_root(roots.state_path.parent, roots.data):
        raise ValueError("Data root must be outside workspace metadata")


def current_market_owner_and_lake(binding: RunWorkspaceBinding) -> tuple[str, Path]:
    """One current root sample for a scoped reader; never a source permission."""
    owner = binding.current_owner()  # Includes full current workspace placement and state.
    lake = market_lake(binding.roots.data)  # Includes validate_market_path and writer-lock file checks.
    _require_separate_data(binding.roots)
    return owner, lake


def _paths(roots, operation, target, archive, expected):
    validate_market_roots(roots)
    if operation == "restore":
        if target is not None or archive is None:
            raise ValueError("Restore needs --from and --sha256, not --to")
        sha256_text(expected, "backup snapshot")
    elif archive is not None or expected is not None:
        raise ValueError("--from and --sha256 are only for restore")
    elif operation in {"backup", "migrate"}:
        if target is None:
            raise ValueError("Supply a new external data root with --to")
    elif operation not in {"space", "cleanup"} or target is not None:
        raise ValueError("Unexpected storage operation or destination")
    else:
        return roots.data, None

    other = (archive or target).expanduser().absolute()
    # The source workspace's pin must remain intact. Check external root
    # boundaries separately, not by changing that workspace's recorded paths.
    validate_market_path(other)
    for path in (roots.data, roots.platform, roots.strategies, roots.environment, roots.state_path.parent):
        if contains_root(other, path) or contains_root(path, other):
            raise ValueError("Storage roots must not overlap")
    if any((parent / ".git").exists() or (parent / "src/prajna_core").is_dir()
           for parent in (other, *other.parents)):
        raise ValueError("Market storage must be outside Git and the platform")
    source, destination = (other, roots.data) if archive else (roots.data, other)
    if destination.exists():
        raise ValueError("Storage destination must be new; never overwrite or merge evidence")
    return source, destination


def _transfer(lake: Path, files: dict[Path, str], destination: Path) -> None:
    # Stage on the destination filesystem. Never reuse an existing tree,
    # remove the source, or switch a workspace pin.
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".market-") as scratch:
        copied = market_lake(Path(scratch), create=True)
        (copied / ".writer.lock").touch(mode=0o600)
        for key in files:
            out = copied / key
            out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (lake / key).open("rb") as stream, out.open("xb") as target:
                os.fchmod(target.fileno(), 0o600)
                shutil.copyfileobj(stream, target)
                target.flush()
                os.fsync(target.fileno())
        if _inventory(copied) != (files, {}):
            raise ValueError("Staged snapshot differs from source")
        destination.mkdir(mode=0o700)
        _verify_directory(destination)
        legacy_v1.store_root(destination)
        copied.rename(destination / "market_data")


def market_storage(roots: WorkspaceRoots, operation: str, target: Path | None = None,
                   archive: Path | None = None, expected: str | None = None) -> dict:
    source, destination = _paths(roots, operation, target, archive, expected)
    lake = market_lake(source)
    _verify_directory(source)
    _verify_directory(lake)
    validate_market_file(lake / ".writer.lock")
    with legacy_v1.writer_lock(lake):
        try:
            # Authenticate composite Build links and their time bounds before
            # opening raw captures or parquet to compute the snapshot hashes.
            _preflight_precision_lineage(source, lake)
            _preflight_etf_builds(source, lake)
        except (MarketObjectPathError, OSError, KeyError, TypeError, IndexError,
                AttributeError, RecursionError, OverflowError) as error:
            raise ValueError("Malformed market evidence; restore the original snapshot") from error
        files, duplicates = _inventory(lake)
        snapshot = digest({str(path): value for path, value in files.items()})
        if expected is not None and snapshot != expected:
            raise ValueError("Backup snapshot SHA-256 mismatch")
        try:
            references = _references(source, files, restoring=operation == "restore")
        except (KeyError, TypeError, AttributeError, RecursionError) as error:
            raise ValueError("Malformed market evidence; restore the original snapshot") from error
        report = {
            "scope": "daily_market_storage", "status": "completed", "operation": operation,
            "snapshot_sha256": snapshot,
            "protected_bytes": sum((lake / path).stat().st_size for path in files),
            "reclaimable_bytes": sum((lake / key).stat().st_size for key in duplicates),
            **references,
        }
        if operation == "cleanup":
            _clean(lake, duplicates)
            report["reclaimed_bytes"] = report.pop("reclaimable_bytes")
        if destination:
            _transfer(lake, files, destination)
            report.update(data_root=str(destination), source_retained=True, workspace_changed=False)
        return report
