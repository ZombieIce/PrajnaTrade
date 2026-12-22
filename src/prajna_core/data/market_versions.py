"""Private operator publication. Only the final immutable manifest constitutes a version."""

import json
import os
import re
import stat
from collections.abc import Callable
from hashlib import file_digest, sha256
from itertools import groupby
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.acquisition import AcquisitionIssue, AcquisitionRejected
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.daily_package import check_local_origin, decode_daily
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.workspace.roots import contains_root
from prajna_core.workspace.storage import validate_private_directory
from prajna_core.workspace.upgrade import safe_directory


def validate_market_path(data_root: Path) -> None:
    """Path-only guard; operators additionally validate configured workspace roots."""
    data = data_root.absolute()
    reserved = {".prajna", "prajnastrategies", "prajnatrade", ".venv", ".."}
    if any(part.casefold() in reserved for part in data.parts):
        raise ValueError("Expected a direct data root outside workspace metadata and reserved assets")
    lake = data / "market_data"
    safe_directory(lake)
    validate_private_directory(data)
    validate_private_directory(lake)


def validate_market_file(path: Path, *, missing_ok: bool = False) -> None:
    """Same object boundary on publish, read, reuse and storage maintenance."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing_ok:
            return
        raise
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        raise ValueError("Expected a private, unlinked ordinary market file")


def market_lake(data_root: Path, *, create: bool = False) -> Path:
    """Resolve the private daily store before any trusted operator access."""
    validate_market_path(data_root)
    data = legacy_v1.store_root(data_root, create=create)
    lake = legacy_v1.store_root(data / "market_data", create=create)
    validate_market_file(lake / ".writer.lock", missing_ok=True)
    return lake


def _key(group: str, fingerprint: str) -> str:
    sha256_text(fingerprint, group)
    return f"{group}/{fingerprint[:2]}/{fingerprint}"


class MarketObjectPathError(ValueError):
    """An individual market object's location failed the existing storage guards."""


class ConcurrentMarketAcquisition(ValueError):
    """The exact acquisition request was committed by a different writer."""


class MarketObjectIntegrityError(ValueError):
    """The existing content-addressed object's bytes disagree with the write."""


class MarketObjectIOError(OSError):
    """I/O failed while locating or writing an individual market object."""

    def __init__(self, error: OSError):
        super().__init__(*error.args)
        self.filename = error.filename
        self.filename2 = error.filename2


def _object(lake: Path, key: str) -> Path:
    path = lake / key
    try:
        safe_directory(path.parent)
        validate_market_file(path, missing_ok=True)
    except ValueError as error:
        raise MarketObjectPathError(str(error)) from error
    except OSError as error:
        raise MarketObjectIOError(error) from error
    return path


def _archive_disagrees(lake: Path, key: str, raw: bytes) -> bool:
    # Corroborate the known legacy conflict with the actual protected object.
    # Read only the expected size plus one byte, and never replace the old bytes.
    path = _object(lake, key)
    expected = memoryview(raw)
    width = 1024 * 1024
    try:
        with path.open("rb") as file:
            for offset in range(0, len(expected), width):
                chunk = expected[offset:offset + width]
                if file.read(len(chunk)) != chunk:
                    return True
            return bool(file.read(1))
    except FileNotFoundError:
        return False
    except OSError as error:
        raise MarketObjectIOError(error) from error


def _archive(lake: Path, key: str, raw: bytes) -> None:
    _object(lake, key)
    try:
        legacy_v1.archive_raw(lake, raw, key)
    except OSError as error:
        raise MarketObjectIOError(error) from error
    except ValueError as error:
        if (type(error) is ValueError and str(error) == f"Raw evidence hash mismatch at {key}."
                and _archive_disagrees(lake, key, raw)):
            raise MarketObjectIntegrityError(str(error)) from error
        raise


def _checked(lake: Path, group: str, fingerprint: str) -> bytes:
    target = _object(lake, _key(group, fingerprint))
    return legacy_v1.checked_bytes(target, fingerprint, group)


# Shared immutable market storage primitives. Callers must already hold the owner lock for writes.
market_object = _object
market_key = _key
read_market_object = _checked
archive_market_object = _archive


def _verify(lake: Path, group: str, fingerprint: str) -> None:
    """Hash without materializing a source file or decoding an unselected partition."""
    path = _object(lake, _key(group, fingerprint))
    if not path.is_file():
        raise ValueError(f"Missing {group} evidence")
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != fingerprint:
            raise ValueError(f"Hash mismatch in {group}")


def _verify_part(lake, part, *, before_read=None):
    if before_read is not None:
        before_read()
    _verify(lake, "daily_parquet", part["sha256"])
    if "clock_id" in part:
        if before_read is not None:
            before_read()
        _verify(lake, "daily_clocks", part["clock_id"])


def _clocks(lake, part):
    if "clock_id" not in part:
        return {}
    return json.loads(_checked(lake, "daily_clocks", part["clock_id"]))["symbols"]


def _attach_clocks(lake, part, rows):
    clocks = _clocks(lake, part)
    for row in rows:
        if row["symbol"] in clocks:
            row["_clocks"] = {k: v for k, v in clocks[row["symbol"]].items() if k in row}


def field_clock(row, field):
    """First release and (for a correction/backfill) receipt, not a later recheck."""
    return tuple(row.get("_clocks", {}).get(field, (row["available_at"], None)))


def require_retained_parquet_refs(data_root, fingerprints):
    """Check physical retention of scoped reference targets without opening market bytes."""
    lake = market_lake(data_root)
    for fingerprint in set(fingerprints):
        path = _object(lake, _key("daily_parquet", fingerprint))
        try:
            size = path.lstat().st_size
        except FileNotFoundError as exc:
            raise MarketObjectIntegrityError("Missing daily partition") from exc
        if size == 0:
            raise MarketObjectIntegrityError("A referenced daily partition is not retained")


def verify_dated_partitions(data_root, manifest):
    """Preflight an update before its candidate can recreate missing base objects."""
    lake = market_lake(data_root)
    for part in manifest["partitions"]:
        if part["date"] is not None:
            _verify_part(lake, part)


def _partitions(rows: dict):
    for name, records in rows.items():
        if name in ("daily", "status", "observations"):
            for day, batch in groupby(records, key=lambda r: r["date"]):
                yield name, day, list(batch)
        else:
            yield name, None, records


def _native_table(records: list[dict], data_kind: str) -> pa.Table:
    # Explicit nullable types: all-null flags and prices must not change their type.
    types = {"delisting_period": pa.bool_(), "st": pa.bool_(), "suspended": pa.bool_(), "volume": pa.int64(),
             "open_exchanges": pa.list_(pa.string())}
    schema = pa.schema([(name, types.get(name, pa.string())) for name in sorted(records[0])])
    schema = schema.with_metadata({"scope": "market_data_version", "data_kind": data_kind})
    return pa.Table.from_pylist(records, schema=schema)


def _parquet(records: list[dict], data_kind: str) -> bytes:
    buffer = pa.BufferOutputStream()
    pq.write_table(_native_table(records, data_kind), buffer)
    return buffer.getvalue().to_pybytes()


# Disabled until the default consumer can use independently verified member files.
# Only isolated synthetic rehearsals override this writer policy.
WRITE_MEMBER_ONLY = False
WRITE_CONTIGUOUS_MEMBERS = False
_MEMBER_STORAGE = "personal_etf_member_v1"


def member_source(manifest):
    if "etf_storage" not in manifest:
        return False
    from prajna_core.data.etf_field_evidence import personal_field_scope

    capture = manifest.get("acquisition")
    if (manifest["etf_storage"] != _MEMBER_STORAGE or manifest["schema"] != "cn-daily-v1"
            or not capture or "personal_daily" not in capture["coverage"]
            or not personal_field_scope(capture["plan"], manifest["license"]["reference"])
            or len(capture["plan"]["codes"]) != 1):
        raise ValueError("Invalid ETF member storage scope")
    return True


def _logical_digest(name, day, records):
    return digest({"storage": _MEMBER_STORAGE, "table": name, "date": day, "records": records})


def verify_native_partitions(
    data_root: Path, manifest: dict, rows: dict, *, before_read: Callable[[], None] | None = None,
) -> None:
    """Match each original partition to its native rows; Parquet byte encodings may vary."""
    lake = market_lake(data_root)
    logical = member_source(manifest)
    for part, (name, day, batch) in zip(manifest["partitions"], _partitions(rows), strict=True):
        if (part["table"] != name or part["date"] != day
                or type(part["count"]) is not int or part["count"] != len(batch)):
            raise ValueError("Invalid native partition index")
        if before_read is not None:
            before_read()
        if logical and name in ("daily", "status"):
            if part["sha256"] != _logical_digest(name, day, batch):
                raise ValueError("ETF row digest differs from the retained source")
            continue
        raw = _checked(lake, "daily_parquet", part["sha256"])
        actual = pq.ParquetFile(pa.BufferReader(raw)).read(use_threads=False)
        expected = _native_table(batch, manifest["data_kind"])
        if actual.schema.metadata != expected.schema.metadata or not actual.equals(expected):
            raise ValueError("Partition does not match its native schema and evidence")


def read_import_rejection(data_root: Path, rejection_id: str) -> dict:
    return json.loads(_checked(market_lake(data_root), "daily_rejections", rejection_id))


def _version_header(lake: Path, version_id: str) -> dict:
    manifest = json.loads(_checked(lake, "daily_versions", version_id))
    if (not isinstance(manifest, dict) or manifest.get("scope") != "market_data_version"
            or manifest.get("schema") not in {"cn-daily-v1", "cn-fields-v1"}):
        raise ValueError("Expected a daily market data version")
    return manifest


def read_version_header(data_root: Path, version_id: str) -> dict:
    """Read the immutable manifest without dereferencing any of its objects."""
    return _version_header(market_lake(data_root), version_id)


def read_daily_version_header(data_root: Path, version_id: str) -> dict:
    """Read only daily metadata for authorization; never read a bound payload."""
    manifest = read_version_header(data_root, version_id)
    if manifest["schema"] != "cn-daily-v1" or {"share_approval_id", "share_directory_version"} & manifest.keys():
        raise ValueError("Expected a daily market data version")
    return manifest


def _verify_payload(lake, manifest):
    for source in manifest.get("source_sha256s", [manifest["package_sha256"]]):
        _verify(lake, "daily_sources", source)
    if member_source(manifest):
        verify_etf_source(lake.parent, manifest)
        return
    for part in manifest["partitions"]:
        _verify_part(lake, part)


def verify_etf_source(data, manifest):
    """Full owner-side custody check, including a staged source without a handoff."""
    from prajna_core.data.acquisition import verify_minimal_capture

    verify_minimal_capture(data, manifest)
    raw = _checked(market_lake(data), "daily_sources", manifest["package_sha256"])
    warnings = manifest["acquisition"]["coverage"].get("precision_warnings", ())
    expected, rows = decode_daily(raw, precision_warnings=warnings)
    if digest({k: manifest[k] for k in expected}) != digest(expected):
        raise ValueError("ETF source metadata mismatch")
    verify_native_partitions(data, manifest, rows)
    return rows


def read_version_manifest(data_root: Path, version_id: str) -> dict:
    """Verify the manifest and any bound share input; callers check the selected payload."""
    lake = market_lake(data_root)
    manifest = _version_header(lake, version_id)
    if "share_approval_id" in manifest or "share_directory_version" in manifest:
        if (manifest["schema"] != "cn-fields-v1" or manifest.get("pack") != "universe"
                or not {"share_approval_id", "share_directory_version"} <= manifest.keys()):
            raise ValueError("Invalid report binding")
        approval = read_pack_receipt(data_root, manifest["share_approval_id"])
        if approval != share_approval({
            "scope": "share_report_publication_v1", "directory_version": manifest["share_directory_version"],
            "sha256": manifest["package_sha256"], "source": manifest["source"],
            "license_reference": manifest["license"]["reference"], "data_kind": manifest["data_kind"],
        }):
            raise ValueError("Mismatched report authorization")
        # One typed edge, never recursive: an equivalent directory or the
        # paired event's healthy directory cannot replace the approved input.
        directory = _version_header(lake, manifest["share_directory_version"])
        if (directory["schema"] != "cn-daily-v1" or directory["data_kind"] != manifest["data_kind"]
                or {"share_approval_id", "share_directory_version"} & directory.keys()):
            raise ValueError("Invalid report directory")
        _verify_payload(lake, directory)
    return manifest


def _partition_rows(lake, part, columns, symbols=None, *, use_threads=False):
    raw = _checked(lake, "daily_parquet", part["sha256"])
    table = pq.ParquetFile(pa.BufferReader(raw)).read(columns=columns, use_threads=use_threads)
    if symbols is not None and part["table"] != "calendar":
        table = table.filter(pc.is_in(table["symbol"], value_set=symbols))
    return table.to_pylist()


def reject_etf_precision_outside_history(manifest):
    binding = manifest.get("acquisition", {})
    if "precision_replay_of" in binding or binding.get("coverage", {}).get("precision_warnings"):
        raise ValueError("Personal ETF precision evidence is for historical Discovery only")


def read_market_version(
    data_root: Path, version_id: str, *, interval: DateRange | None = None,
    columns: dict[str, list[str] | None] | None = None, symbols: list[str] | None = None,
    with_clocks: bool = False, use_threads: bool = True,
    before_read: Callable[[], None] | None = None, allow_personal_precision=False,
) -> tuple[dict, dict]:
    """Trusted reads; warned ETF prices require explicit private-history custody."""

    lake = market_lake(data_root)
    # The guarded daily path cannot follow implicit report-directory bindings.
    header = read_version_manifest if before_read is None else read_daily_version_header
    manifest = header(data_root, version_id)
    if manifest["schema"] != "cn-daily-v1":
        raise ValueError("Expected a daily market data version")
    if not allow_personal_precision:
        reject_etf_precision_outside_history(manifest)
    if member_source(manifest):
        raise ValueError("Use the frozen member view for this ETF source")
    for source in manifest.get("source_sha256s", [manifest["package_sha256"]]):
        if before_read is not None:
            before_read()
        _verify(lake, "daily_sources", source)
    wanted = pa.array(symbols, type=pa.string()) if symbols is not None else None
    rows = {name: [] for name in manifest["counts"]}
    for part in manifest["partitions"]:
        if interval and part["date"] and not interval.start <= part["date"] <= interval.end:
            continue
        if columns is not None and part["table"] not in columns:
            continue
        selected = columns[part["table"]] if columns is not None else None
        if selected == []:
            _verify_part(lake, part, before_read=before_read)
            continue
        if before_read is not None:
            before_read()
        batch = _partition_rows(lake, part, selected, wanted, use_threads=use_threads)
        if "clock_id" in part:
            if before_read is not None:
                before_read()
            if with_clocks:
                _attach_clocks(lake, part, batch)
            else:
                _verify(lake, "daily_clocks", part["clock_id"])
        rows[part["table"]].extend(batch)
    return manifest, rows


# An immutable package digest is not a provider signature or a grant of rights.
SOURCE_ASSURANCE = "declaration_only"


def source_assurance(manifest):
    if "acquisition" not in manifest:
        return SOURCE_ASSURANCE
    return "synthetic_capture" if manifest["data_kind"] == "synthetic" else "isolated_public_sdk"


ACQUISITION_BINDINGS = frozenset({"daily_acquisitions", "daily_acquisition_commits"})


def acquisition_link(data_root: Path, group: str, request_id: str) -> str | None:
    """Read one link or durable witness, never list unrelated versions."""
    if group not in ACQUISITION_BINDINGS:
        raise ValueError("Unexpected acquisition binding group")
    sha256_text(request_id, "request_id")
    if not (data_root / "market_data").exists():
        return None
    path = _object(market_lake(data_root), _key(group, request_id))
    if not path.exists():
        return None
    raw = read_local_packet(path, "acquisition binding")
    if len(raw) != 64:
        raise ValueError("Malformed acquisition binding; restore the exact evidence")
    return sha256_text(raw.decode("ascii"), "acquisition version ID")


def is_acquisition_receipt(receipt):
    return (isinstance(receipt, dict) and receipt.get("scope") == "daily_acquisition"
            and receipt.get("status") == "recorded")


def _pack_receipts(data_root, *, strict):
    """Stream immutable receipt objects. Only acquisition recovery can ignore corrupt evidence."""
    if not (data_root / "market_data").exists():
        return
    receipts = market_lake(data_root) / "pack_receipts"
    safe_directory(receipts)
    if not receipts.exists():
        return
    for shard in receipts.iterdir():
        if not re.fullmatch("[0-9a-f]{2}", shard.name):
            if strict:
                raise ValueError("Unexpected receipt shard; inspect storage")
            continue
        safe_directory(shard)
        for path in shard.iterdir():
            if not re.fullmatch(shard.name + "[0-9a-f]{62}", path.name):
                if strict and not re.fullmatch(r"tmp[a-z0-9_]{8}", path.name):
                    raise ValueError("Unexpected pack receipt; inspect storage")
                continue
            try:
                validate_market_file(path)
                raw = read_local_packet(path, "pack receipt")
                if sha256(raw).hexdigest() != path.name:
                    raise ValueError("Pack receipt digest mismatch")
                receipt = json.loads(raw)
                if strict and canonical_json(receipt).encode("ascii") != raw:
                    raise ValueError("Noncanonical pack receipt")
            except (OSError, ValueError, RecursionError):
                if strict:
                    raise ValueError("Cannot verify receipt inventory; inspect storage") from None
                continue
            yield receipt


def precision_successor_manifests(data_root, predecessors):
    """Find relevant immutable successors even when every lookup record is missing."""
    lake = market_lake(data_root)
    versions = lake / "daily_versions"
    safe_directory(versions)
    if not versions.exists():
        return {}
    found = {}
    for prefix in versions.iterdir():
        safe_directory(prefix)
        if not re.fullmatch(r"[0-9a-f]{2}", prefix.name):
            raise ValueError("Unexpected market version shard; inspect storage")
        for path in prefix.iterdir():
            if re.fullmatch(r"tmp[a-z0-9_]{8}", path.name):
                continue
            if not re.fullmatch(prefix.name + r"[0-9a-f]{62}", path.name):
                raise ValueError("Unexpected market version; inspect storage")
            header = _version_header(lake, path.name)
            if parent := header.get("acquisition", {}).get("precision_replay_of"):
                if parent in predecessors and found.setdefault(parent, path.name) != path.name:
                    raise ValueError("Conflicting precision successors; restore exact custody")
    return found


def unreceipted_personal_acquisitions(data_root, reference, known_versions):
    """Detect a crash after immutable publication, before the separate receipt."""
    if not (data_root / "market_data").exists():
        return
    lake = market_lake(data_root)
    links = {}
    for group in ACQUISITION_BINDINGS:
        path = lake / group
        safe_directory(path)
        if not path.exists():
            continue
        for prefix in path.iterdir():
            safe_directory(prefix)
            if not re.fullmatch("[0-9a-f]{2}", prefix.name):
                raise ValueError("Invalid acquisition binding shard")
            for entry in prefix.iterdir():
                if re.fullmatch(r"tmp[a-z0-9_]{8}", entry.name):
                    continue
                key = sha256_text(entry.name, "acquisition request")
                pin = acquisition_link(data_root, group, key)
                if not pin or not key.startswith(prefix.name) or links.setdefault(key, pin) != pin:
                    raise ValueError("Incomplete acquisition link; restore custody before updating")
    for request, version in links.items():
        if version not in known_versions:
            header = _version_header(lake, version)
            if header["data_kind"] == "real" and header["license"]["reference"] == reference:
                binding = header["acquisition"]
                if binding["request_id"] != request:
                    raise ValueError("Acquisition witness belongs to a different request")
                yield version, binding["plan"]


def personal_etf_inventory(data_root, reference):
    """Find only native custody receipts, not packages, user files or editable pointers."""
    for receipt in _pack_receipts(data_root, strict=True):
        if not isinstance(receipt, dict) or receipt.get("data_kind") != "real":
            continue
        if is_acquisition_receipt(receipt) and receipt["retention"]["reference"] == reference:
            if "field_evidence_id" in receipt:
                yield digest(receipt), receipt
        elif receipt.get("scope") == "etf_calendar_closed_v1" and receipt["retention"]["reference"] == reference:
            yield digest(receipt), receipt
        elif (receipt.get("scope") == "etf_field_evidence_handoff_v1"
              and receipt["plan"]["archive_reference"] == reference):
            yield digest(receipt), receipt


def require_independent_filing(data_root, source_id):
    """Exclude typed filing evidence from legacy independent-file evaluation."""
    _require_independent_original(data_root, source_id, family="filing")


def require_independent_action(data_root, source_id):
    """Exclude typed action evidence from legacy independent-file evaluation."""
    _require_independent_original(data_root, source_id, family="action")


def _require_independent_original(data_root, source_id, *, family):
    lake = market_lake(data_root)
    if _object(lake, _key("universe_sources", source_id)).exists():
        raise ValueError(f"Managed {family} evidence; use --{family}-version for review only")
    # Losing the original does not erase the family-specific approval. The
    # same strict journal iterator also detects corruption across families.
    for receipt in _pack_receipts(data_root, strict=True):
        if not isinstance(receipt, dict) or not isinstance(receipt.get("scope"), str):
            raise ValueError("Invalid pack receipt; inspect storage")
        if receipt["scope"] == f"{family}_input_approval_v1":
            plan = receipt.get("plan")
            if not isinstance(plan, dict) or digest(plan) != receipt.get("plan_id"):
                raise ValueError(f"Invalid {family} approval; inspect storage")
            key = plan.get("sha256")
        elif receipt["scope"] == f"{family}_publication_v1":
            key = receipt.get(f"{family}_sha256")
        else:
            continue
        if sha256_text(key, f"{family} digest") == source_id:
            raise ValueError(f"Managed {family} evidence; restore the exact version for review")


def _receipt_binding(data_root, request_id):
    """Recovery for old publications whose only surviving binding is a receipt."""
    matches = set()
    for receipt in _pack_receipts(data_root, strict=False):
        if is_acquisition_receipt(receipt) and receipt.get("request_id") == request_id:
            matches.add(sha256_text(receipt.get("version_id"), "receipt version ID"))
    if len(matches) > 1:
        raise ValueError("Conflicting acquisition receipts; inspect the original evidence")
    return next(iter(matches), None)


def acquired_version_id(data_root: Path, request_id: str) -> str | None:
    """Resolve the pinned acquisition binding without opening any payload."""
    version_ids = {item for group in ACQUISITION_BINDINGS
                   if (item := acquisition_link(data_root, group, request_id)) is not None}
    if len(version_ids) > 1:
        raise ValueError("Conflicting acquisition bindings; restore the exact evidence")
    return next(iter(version_ids), None) or _receipt_binding(data_root, request_id)


def acquisition_request(plan, license_info, precision_replay_of=None):
    identity = {"plan": plan, "license": license_info}
    if precision_replay_of is not None:
        identity["precision_replay_of"] = sha256_text(precision_replay_of, "precision source version")
    return digest(identity)


def acquired_version(data_root: Path, request_id: str, *, allow_personal_precision=False,
                     expected_precision_receipt=None) -> dict | None:
    """Verify the exact published handoff, not the latest or a new fetch."""
    version_id = acquired_version_id(data_root, request_id)
    if version_id is None:
        return None
    lake = market_lake(data_root)
    if not _object(lake, _key("daily_versions", version_id)).exists():
        raise AcquisitionRejected(AcquisitionIssue.PUBLICATION_INCOMPLETE)
    manifest = read_daily_version_header(data_root, version_id)
    handoff = manifest.get("acquisition")
    if not isinstance(handoff, dict) or handoff.get("request_id") != request_id:
        raise ValueError("Acquisition binding points to a different request")
    plan, license_info = handoff.get("plan"), manifest.get("license")
    if (not isinstance(plan, dict) or not isinstance(license_info, dict)
            or digest(plan) != handoff.get("plan_id")
            or acquisition_request(plan, license_info, handoff.get("precision_replay_of")) != request_id):
        raise ValueError("Acquisition binding does not match its plan and grant")
    if not allow_personal_precision:
        reject_etf_precision_outside_history(manifest)
    if expected_precision_receipt is not None and handoff.get("precision_parent_receipt") != expected_precision_receipt:
        raise ValueError("Precision successor is tied to a different original receipt")
    _verify_payload(lake, manifest)
    return _report(manifest, version_id)


def _report(manifest: dict, version_id: str) -> dict:
    return {**{k: v for k, v in manifest.items() if k != "partitions"},
            "version_id": version_id, "status": "recorded", "formal_validation_eligible": False}


def read_field_version(data_root: Path, version_id: str, *, dimensions_only=False,
                       day: str | None = None, interval: DateRange | None = None,
                       symbols: list[str] | None = None) -> tuple[dict, dict]:
    """Reported snapshots only, not daily Build inputs or reconstructed values."""
    lake = market_lake(data_root)
    manifest = read_version_manifest(data_root, version_id)
    if manifest["schema"] != "cn-fields-v1":
        raise ValueError("Expected a field market data version")
    for source in manifest.get("source_sha256s", [manifest["package_sha256"]]):
        _verify(lake, "daily_sources", source)
    rows = {name: [] for name in manifest["counts"]}
    wanted = pa.array(symbols, type=pa.string()) if symbols is not None else None
    # Pairing and queued preflight need only dimensions. Keep these and
    # bound report reads off the process-wide Arrow pool on macOS.
    parallel = not dimensions_only and day is None and wanted is None and "share_approval_id" not in manifest
    for part in manifest["partitions"]:
        if interval and part["date"] and not interval.start <= part["date"] <= interval.end:
            continue
        if part["date"] and (dimensions_only or (day is not None and part["date"] != day)):
            continue
        raw = _checked(lake, "daily_parquet", part["sha256"])
        table = pq.ParquetFile(pa.BufferReader(raw)).read(use_threads=parallel)
        if wanted is not None and part["table"] != "calendar":
            table = table.filter(pc.is_in(table["symbol"], value_set=wanted))
        rows[part["table"]].extend(table.to_pylist())
    for row in rows["observations"]:
        row["value"] = json.loads(row["value"])
    return manifest, rows


def version_report(data_root: Path, version_id: str) -> dict:
    lake = market_lake(data_root)
    manifest = read_version_manifest(data_root, version_id)
    _verify_payload(lake, manifest)
    return _report(manifest, version_id)


def import_daily(data_root: Path, path: Path, expected_sha256: str, *,
                 etf_symbols: frozenset[str] | None = None,
                 source: str | None = None, license_reference: str | None = None,
                 expected_data_kind: str | None = None) -> dict:
    lake = market_lake(data_root, create=True)
    actual = None
    try:
        sha256_text(expected_sha256, "package_sha256")
        if contains_root(data_root, path):
            raise ValueError("Supply a daily package outside managed data")
        raw = read_local_packet(path, "daily package")
        actual = sha256(raw).hexdigest()
        if actual != expected_sha256:
            raise ValueError("Daily package SHA-256 mismatch")
        manifest, rows = decode_daily(raw)
        check_local_origin(manifest, source, license_reference, expected_data_kind)
        # Minimal archives the original bytes. Check the same decode before any
        # publication, never reopen a preflighted file or stash extra instruments.
        if etf_symbols is not None:
            actual_kinds = {s["symbol"]: s["security_type"] for s in rows["securities"]}
            if actual_kinds != dict.fromkeys(etf_symbols, "etf"):
                raise ValueError("Package must contain exactly the requested ETFs")
    except (ValueError, RecursionError) as exc:
        rejection = {"scope": "daily_import_rejection", "data_kind": "unverified",
                     "package_sha256": actual, "error": str(exc)[:256], "status": "error", "stage": "import-daily"}
        rejection_id = digest(rejection)
        with legacy_v1.writer_lock(lake):
            _archive(lake, _key("daily_rejections", rejection_id), canonical_json(rejection).encode("ascii"))
        return {**rejection, "rejection_id": rejection_id}
    return _publish(data_root, lake, raw, manifest, rows)


class PackRejected(ValueError):
    """Only rejected candidates may trigger an alternate source, never corruption of a published version."""


def archived_pack(data_root: Path, package_sha256: str) -> bytes | None:
    lake = market_lake(data_root, create=True)
    path = _object(lake, _key("daily_sources", package_sha256))
    return legacy_v1.checked_bytes(path, package_sha256, "pack source") if path.exists() else None


def archive_pack_receipt(data_root: Path, receipt: dict, *, before_write=None) -> str:
    lake = market_lake(data_root, create=True)
    fingerprint = digest(receipt)
    with legacy_v1.writer_lock(lake):
        if before_write is not None:
            before_write()
        _archive(lake, _key("pack_receipts", fingerprint), canonical_json(receipt).encode("ascii"))
    return fingerprint


def read_pack_receipt(data_root: Path, receipt_id: str) -> dict:
    return json.loads(_checked(market_lake(data_root), "pack_receipts", receipt_id))


def share_approval(plan):
    """Write-ahead evidence only. A prepared input is never a published version."""
    return {"scope": "share_input_approval_v1", "status": "prepared", "plan_id": digest(plan),
            "data_kind": plan["data_kind"], "directory_version": plan["directory_version"], "plan": plan}


def _prepare_input(lake, approval):
    _archive(lake, _key("pack_receipts", digest(approval)), canonical_json(approval).encode("ascii"))


def archive_share_events(data_root, raw, evidence, approval):
    return archive_original(data_root, raw, evidence, approval, evidence["event_sha256"])


def archive_original(data_root, raw, evidence, approval, source_id):
    """Only the final receipt commits; an interrupted plan may be resumed without deletion."""
    if (digest(approval) != evidence["approval_id"] or source_id != approval["plan"]["sha256"]
            or sha256(raw).hexdigest() != source_id):
        raise ValueError("Original evidence does not match its approval")
    lake = market_lake(data_root, create=True)
    identity = digest(evidence)
    commit = _key("pack_receipts", identity)
    with legacy_v1.writer_lock(lake):
        if _object(lake, commit).exists():
            _verify(lake, "pack_receipts", identity)
            _verify(lake, "pack_receipts", evidence["approval_id"])
            _verify(lake, "universe_sources", source_id)
        else:
            _prepare_input(lake, approval)
            archive_membership_locked(lake, raw)
            _archive(lake, commit, canonical_json(evidence).encode("ascii"))
    return identity


def import_pack(data_root: Path, raw: bytes, *, name, source, data_kind, scope_sha256, expected_sha256,
                acquisition=None, capture=None, share_plan=None, personal_history=False) -> dict:
    from prajna_core.data.pack_snapshot import decode_pack

    if len(raw) > 32 * 1024 * 1024 or sha256(raw).hexdigest() != expected_sha256:
        raise PackRejected("Snapshot integrity mismatch")
    try:
        warnings = acquisition["coverage"].get("precision_warnings", ()) if acquisition is not None else ()
        manifest, rows, summary = decode_pack(raw, name, source, data_kind, scope_sha256, precision_warnings=warnings)
    except (RecursionError, OverflowError, UnicodeError) as error:
        raise PackRejected("Malformed response") from error
    except ValueError as error:
        raise PackRejected(str(error)[:160]) from error
    lake = market_lake(data_root, create=True)
    if acquisition is not None:
        capture_id = sha256(capture).hexdigest()
        if capture_id != acquisition["capture_sha256"] or len(capture) != acquisition["capture_bytes"]:
            raise PackRejected("Capture integrity mismatch")
        manifest.update(acquisition=acquisition, source_sha256s=sorted({capture_id, expected_sha256}))
    if WRITE_MEMBER_ONLY and personal_history:
        manifest["etf_storage"] = _MEMBER_STORAGE
        member_source(manifest)
    approval = None
    if share_plan is not None:
        if name != "universe" or acquisition is not None:
            raise ValueError("Expected a local universe report")
        approval = share_approval(share_plan)
        manifest.update(share_approval_id=digest(approval), share_directory_version=share_plan["directory_version"])
    return {**_publish(data_root, lake, raw, manifest, rows, capture=capture, approval=approval), **summary}


def _publish(data_root, lake, raw, manifest, rows, *, capture=None, approval=None):
    parts = []
    blobs = {}
    for table, day, records in _partitions(rows):
        if member_source(manifest) and table in ("daily", "status"):
            parts.append({"table": table, "date": day, "sha256": _logical_digest(table, day, records),
                          "count": len(records)})
            continue
        blob = _parquet(records, manifest["data_kind"])
        fingerprint = sha256(blob).hexdigest()
        blobs[fingerprint] = blob
        parts.append({"table": table, "date": day, "sha256": fingerprint, "count": len(records)})
    manifest["partitions"] = parts
    version_id = digest(manifest)
    commit = _key("daily_versions", version_id)
    with legacy_v1.writer_lock(lake):
        request_id = None
        if capture is not None:
            handoff = manifest["acquisition"]
            request_id = handoff["request_id"]
            if existing := acquired_version(data_root, request_id, allow_personal_precision=True):
                if existing["version_id"] != version_id:
                    raise ConcurrentMarketAcquisition(
                        "Concurrent acquisition published; rerun to verify the existing handoff"
                    )
                return existing
            # Pin this one version before writing any payload. A crash after
            # this point cannot be mistaken for a never-seen request.
            _archive(lake, _key("daily_acquisition_commits", request_id), version_id.encode("ascii"))
        if _object(lake, commit).exists():
            version_report(data_root, version_id)
        else:
            if approval is not None:
                _prepare_input(lake, approval)
            if capture is not None:
                _archive(lake, _key("daily_sources", handoff["capture_sha256"]), capture)
            _archive(lake, _key("daily_sources", manifest["package_sha256"]), raw)
            for fingerprint, blob in blobs.items():
                _archive(lake, _key("daily_parquet", fingerprint), blob)
            _archive(lake, commit, canonical_json(manifest).encode("ascii"))
        if request_id:
            # Optional fast link only after the durable version. The earlier
            # witness still blocks any refetch if this link goes missing.
            _archive(lake, _key("daily_acquisitions", request_id), version_id.encode("ascii"))
    return _report(manifest, version_id)


def archive_build(data_root: Path, manifest: dict, *, before_write=None) -> str:
    """Publish a private read list with the same atomicity and identity as version evidence."""
    lake = market_lake(data_root)
    with legacy_v1.writer_lock(lake):
        return archive_build_locked(lake, manifest, before_write=before_write)


def archive_build_locked(lake: Path, manifest: dict, *, before_write=None) -> str:
    """Publish the read list while the caller holds the market writer lock."""
    build_id = digest(manifest)
    if before_write is not None:
        before_write()
    _archive(lake, _key("daily_builds", build_id), canonical_json(manifest).encode("ascii"))
    return build_id


ETF_BUILD_SCHEMA = "cn-etf-handoff-build-v1"
ETF_RESEARCH_BUILD_SCHEMA = "cn-etf-research-build-v1"
ETF_DATASET_BUILD_SCHEMA = "cn-etf-personal-dataset-build-v1"


def load_build(data_root: Path, build_id: str) -> dict:
    manifest = json.loads(_checked(market_lake(data_root), "daily_builds", build_id))
    if (not isinstance(manifest, dict) or manifest.get("schema") not in (
            "cn-daily-build-v1", ETF_BUILD_SCHEMA, ETF_RESEARCH_BUILD_SCHEMA, ETF_DATASET_BUILD_SCHEMA)
            or manifest.get("scope") != "daily_build"):
        raise ValueError("Expected a daily Build")
    return manifest


def audit_partitions(data_root, manifest, start, end, *, tables=None, with_clocks=False, use_threads=True):
    """After preflight decode only overlapping daily or sparse event partitions."""
    lake = market_lake(data_root)
    for part in manifest["partitions"]:
        day, name = part["date"], part["table"]
        if day is None or (tables is not None and name not in tables):
            continue
        if name == "observations" or start <= day <= end:
            raw = _checked(lake, "daily_parquet", part["sha256"])
            rows = pq.ParquetFile(pa.BufferReader(raw)).read(use_threads=use_threads).to_pylist()
            if with_clocks and "clock_id" in part:
                _attach_clocks(lake, part, rows)
            if name == "observations":
                for row in rows:
                    row["value"] = json.loads(row["value"])
            yield name, day, rows


def _revised_clocks(lake, prior, edits, patch):
    # A vendor replacement carries just one timestamp. Preserve any previously
    # observed cells it did not change. A timestamp-only change retimes all.
    clocks = _clocks(lake, prior)
    for old, row in edits:
        symbol = row["symbol"]
        fields = row.keys() - {"symbol", "date", "available_at"}
        changed = {k for k in fields if not old or old[k] != row[k]} or fields
        earlier = clocks.get(symbol, {})
        clocks[symbol] = {
            k: [row["available_at"], patch["collected_at"]] if k in changed
            else earlier.get(k, [old["available_at"], None])
            for k in fields
        }
    return {"scope": "daily_field_clocks", "data_kind": patch["data_kind"], "symbols": clocks}


def require_range_input(manifest):
    """A catalog range cannot carry independent approvals for inherited report partitions."""
    if "share_approval_id" in manifest or "share_directory_version" in manifest:
        raise ValueError(
            "Cannot update a directory-bound share report by range; publish a newly authorized full report "
            "with init-packs --pack universe --local-share-report"
        )


def publish_range(data_root, base, patch, calendar, start, end, checked_through, event_days, edits):
    """Replace a checked range atomically. Clock deltas never duplicate market values."""
    require_range_input(base)
    require_range_input(patch)
    lake = market_lake(data_root)
    previous = {(p["table"], p["date"]): p for p in base["partitions"]}
    clocks = {}
    parts = []
    for manifest, inside in ((base, False), (patch, True)):
        for part in manifest["partitions"]:
            if part["date"] and (start <= part["date"] <= end or part["date"] in event_days) == inside:
                # Retained history was not re-observed at the new collection.
                item = {"checked_at": manifest["collected_at"], **part}
                key = part["table"], part["date"]
                old = previous.get(key, {})
                if key in edits:
                    evidence = _revised_clocks(lake, old, edits[key], patch)
                    item["clock_id"] = digest(evidence)
                    clocks[item["clock_id"]] = canonical_json(evidence).encode("ascii")
                elif "clock_id" in old:
                    item["clock_id"] = old["clock_id"]
                parts.append(item)
    parts.sort(key=lambda item: (item["table"], item["date"]))
    parts.extend(p for p in patch["partitions"] if p["table"] == "securities")
    blob = _parquet(calendar, patch["data_kind"])
    fingerprint = sha256(blob).hexdigest()
    parts.append({"table": "calendar", "date": None, "sha256": fingerprint, "count": len(calendar)})
    counts = dict.fromkeys(patch["counts"], 0)
    for part in parts:
        counts[part["table"]] += part["count"]
    sources = set(base.get("source_sha256s", [base["package_sha256"]]))
    manifest = {
        **patch,
        "source_sha256s": sorted(sources | {patch["package_sha256"]}),
        "parent_version": digest(base),
        "replacement": {"start": start, "end": end},
        "checked_through": checked_through,
        "event_days": sorted(event_days),
        "interval": {"start": calendar[0]["date"], "end": calendar[-1]["date"]},
        "partitions": parts,
        "counts": counts,
    }
    manifest.pop("acquisition", None)
    version_id = digest(manifest)
    with legacy_v1.writer_lock(lake):
        _archive(lake, _key("daily_parquet", fingerprint), blob)
        for key, raw in clocks.items():
            _archive(lake, _key("daily_clocks", key), raw)
        _archive(lake, _key("daily_versions", version_id), canonical_json(manifest).encode("ascii"))
    return version_id


def archive_daily_projection(lake: Path, projection: dict) -> str:
    """Caller holds the market lock until the associated cycle is durable."""
    key = digest(projection)
    _archive(lake, _key("daily_projections", key), canonical_json(projection).encode("ascii"))
    return key


def load_daily_projection(lake: Path, key: str) -> dict:
    """Trusted use only, after resolving a cycle's authorization."""
    return json.loads(_checked(lake, "daily_projections", key))


def revision_partitions(data_root: Path, update: dict, *, dates=None, symbols=None):
    """Verify both snapshots; decode only replacements inside the requested cut."""
    lake = market_lake(data_root)

    def checked_parts(identity):
        version = read_version_manifest(data_root, identity)
        for source in version.get("source_sha256s", [version["package_sha256"]]):
            _verify(lake, "daily_sources", source)
        parts = {}
        for part in version["partitions"]:
            _verify_part(lake, part)
            day = part["date"]
            if not day or (dates is not None and day not in dates):
                continue
            if part["table"] == "observations" or day <= update["previous_settled"]:
                parts[part["table"], day] = part
        return parts

    def rows(part):
        if part is None:
            return {}
        raw = _checked(lake, "daily_parquet", part["sha256"])
        table = pq.ParquetFile(pa.BufferReader(raw)).read()
        if symbols is not None:
            table = table.filter(pc.is_in(table["symbol"], value_set=pa.array(sorted(symbols))))
        values = table.to_pylist()
        if "clock_id" in part:
            _attach_clocks(lake, part, values)
        return {(r["symbol"], r.get("field")): r for r in values}

    before = checked_parts(update["base"])
    if update["version_id"] == update["base"]:
        return
    after = checked_parts(update["version_id"])
    if before.keys() - after.keys():
        raise ValueError("Missing revised partition")
    for key, latest in sorted(after.items()):
        original = before.get(key, {})
        if original.get("sha256") != latest["sha256"] or original.get("clock_id") != latest.get("clock_id"):
            table, day = key
            yield ({"table": table, "date": day, "before": original.get("sha256"), "after": latest["sha256"]},
                   rows(original or None), rows(latest))


def archive_membership(data_root: Path, raw: bytes) -> str:
    """Publish validated membership intervals or whole snapshots under the daily market lock."""
    lake = market_lake(data_root, create=True)
    with legacy_v1.writer_lock(lake):
        return archive_membership_locked(lake, raw)


def archive_membership_locked(lake: Path, raw: bytes) -> str:
    """Publish a validated membership dependency while the caller holds the market writer lock."""
    key = sha256(raw).hexdigest()
    _archive(lake, _key("universe_sources", key), raw)
    return key


def membership_source(data_root: Path, identity: str, *, verify_only=False) -> bytes | None:
    lake = market_lake(data_root)
    if verify_only:
        _verify(lake, "universe_sources", identity)
        return None
    return _checked(lake, "universe_sources", identity)


def discovery_pins(version: dict, sessions) -> dict:
    """Index immutable per-date objects, recording absence separately from a missing file."""
    pins = {day: {"daily": None, "status": None} for day in sorted(sessions)}
    for part in version["partitions"]:
        day, table = part["date"], part["table"]
        if day in pins:
            if table not in pins[day] or pins[day][table] is not None:
                raise ValueError("Expected unique daily Discovery shard")
            pins[day][table] = part
    return pins


def verify_projection_pins(data_root: Path, pins: dict, before_read) -> None:
    """Recheck Discovery's backing partitions, not the unsplit original or held-out shards."""
    lake = market_lake(data_root)
    for day in pins.values():
        for part in day.values():
            if part is not None:
                _verify_part(lake, part, before_read=before_read)



def read_discovery_open_pins(data_root: Path, pins: dict, symbols, before_read) -> dict:
    """Read only preauthorized synthetic endpoint shards; no whole-version or latest lookup."""
    lake = market_lake(data_root)
    wanted = pa.array(sorted(symbols), type=pa.string())
    rows = {}
    for day, parts in pins.items():
        for table, column in (("daily", "open"), ("status", "suspended")):
            part = parts[table]
            if part is None:
                continue
            if "clock_id" in part or part["date"] != day or part["table"] != table:
                raise ValueError("Expected original, dated synthetic endpoint shards")
            before_read()
            rows[day, column] = _partition_rows(lake, part, ["date", "symbol", "available_at", column], wanted)
    return rows


def read_native_etf_partition(data_root, version_id, day, table, symbols, columns, before_read, kind, index,
                              *, discovery_cached_header=False):
    """Pin a header once per operator read; recheck authority and bytes for every eligible partition."""
    # A Discovery index hit only consults metadata already verified in this
    # read. There is still a fresh checkpoint directly before every payload.
    check_header = not discovery_cached_header or version_id not in index
    if check_header:
        before_read()
    if version_id not in index:
        header = read_daily_version_header(data_root, version_id)
        partitions = {}
        for part in header["partitions"]:
            if part["table"] in ("daily", "status"):
                partitions.setdefault((part["table"], part["date"]), []).append(part)
        index[version_id] = (header, partitions)
    header, partitions = index[version_id]
    if (kind not in ("synthetic", "real") or header["data_kind"] != kind
            or header["acquisition"]["plan"]["asset"] != "etf"
            or header["acquisition"]["plan"]["profile"] != "minimal" or table not in ("daily", "status")):
        if not check_header:
            before_read()  # Preserve authorization failure ahead of invalid-selection diagnostics.
        raise ValueError("Expected one authorized native ETF daily partition")
    if member_source(header):
        raise ValueError("Use the frozen member view for this ETF source")
    parts = partitions.get((table, day), [])
    if (len(parts) != 1 or "clock_id" in parts[0] or parts[0]["count"] != len(symbols)
            or not set(symbols) <= {code[3:] for code in header["acquisition"]["plan"]["codes"]}):
        if not check_header:
            before_read()
        raise ValueError("Missing fully authorized native ETF partition")
    before_read()
    return _partition_rows(market_lake(data_root), parts[0], columns)
