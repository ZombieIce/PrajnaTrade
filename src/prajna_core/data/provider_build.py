"""V2 provider Build writer and archive replay over public V1 storage primitives."""

import json
import tempfile
from collections.abc import Callable, Generator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json

_RECORDS = "provider_builds"


class ProviderBuildWriter:
    """Storage operations for one provider sync, under the data root's writer lock."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._acquisitions: list[dict] = []

    @property
    def root(self) -> Path:
        return self._root

    @property
    def acquisitions(self) -> tuple[dict, ...]:
        """Captured raw-response receipts in this writer scope, in acquisition order."""
        return tuple(self._acquisitions)

    def import_evidence(self, source: Path, descriptors: list[dict]) -> list[legacy_v1.Evidence]:
        def archive(raw: bytes, path: str) -> None:
            legacy_v1.archive_raw(self._root, raw, path)

        return inspect_supporting_evidence(source, descriptors, archive=archive)

    def archive(self, descriptor: dict, raw: bytes, collected_at: str) -> dict:
        receipt = legacy_v1.archive_acquisition(self._root, descriptor, raw, collected_at)
        self._acquisitions.append(receipt)
        return {field: receipt[field] for field in ("sha256", "archive_path")}

    def archived(self, receipt: dict) -> bytes:
        """Return verified bytes of an earlier acquisition in this data root."""
        return _checked_archive(self._root, receipt)

    def price_evidence(self, descriptor: dict, raw: bytes, collected_at: str) -> legacy_v1.Evidence:
        if legacy_v1.evidence_instant(descriptor["available_at"], "available_at") > legacy_v1.evidence_instant(
            collected_at, "collected_at",
        ):
            raise ValueError("Evidence availability must be at or before collection.")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("A provider replay response must be a JSON object.")
        receipt = legacy_v1.archive_acquisition(self._root, {"kind": "price_archive", **descriptor}, raw, collected_at)
        metadata = {**receipt, "identity_version": "content-v1"}
        return legacy_v1.Evidence({"id": legacy_v1.evidence_id(metadata), **metadata}, payload)

    def publish(
        self, request: dict, evidence: list[legacy_v1.Evidence], start: str, through: str, *,
        validate: Callable[[dict, dict], None],
    ) -> dict:
        """Validate the replayed Build before V1 publishes it, then link its acquisitions."""
        ordered = sorted_evidence(evidence)
        rows, quality = legacy_v1.replay(
            request["stock_pool"], ordered, data_kind=request["data_kind"],
            market_start=start, market_through=through,
        )
        validate(rows, quality)
        build_id = legacy_v1.publish_build(
            self._root, request, ordered, market_start=start, market_through=through, content_identity=True,
        )
        _write_record(self._root, build_id, self._acquisitions)
        return {"status": "synced", "data_kind": request["data_kind"], "build_id": build_id}


def _read_archive_file(source: Path, value: object, field: str) -> tuple[bytes, dict]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Evidence {field} must be a nonempty archived path.")
    raw = (source.parent / value).read_bytes()
    sha = sha256(raw).hexdigest()
    return raw, {"sha256": sha, "archive_path": legacy_v1.raw_archive_path(sha)}


def inspect_supporting_evidence(
    source: Path, descriptors: list[dict], *, archive: Callable[[bytes, str], None] | None = None,
) -> list[legacy_v1.Evidence]:
    """Resolve and validate content IDs from local originals; without a sink this is a read-only operation."""
    if not descriptors:
        raise ValueError("Sync input requires an evidence array.")
    evidence = []
    required = {"kind", "source", "available_at", "collected_at", "path"}
    optional = {"provider", "request", "original_path", "source_role"}
    for row in descriptors:
        if (not isinstance(row, dict) or not required <= row.keys() or row.keys() - required - optional
                or not all(isinstance(row[key], str) and row[key].strip() for key in required)):
            raise ValueError("Supporting evidence requires kind, source, available_at, collected_at and an archived path.")
        kind = row["kind"]
        if "provider" in row or "request" in row:
            if (not isinstance(row.get("provider"), str) or not row["provider"].strip()
                    or not isinstance(row.get("request"), dict) or kind not in legacy_v1.MARKET_EVIDENCE_KINDS):
                raise ValueError("Provider evidence requires a market kind, provider and request object.")
        elif kind not in legacy_v1.EVIDENCE_KINDS:
            raise ValueError(f"Unsupported archived evidence kind {kind!r}.")
        if "original_path" in row and kind not in legacy_v1.ACTION_KINDS:
            raise ValueError("original_path is supported for corporate-action announcements.")
        if "source_role" in row and (kind != "dividend_announcement"
                                    or row["source_role"] not in (legacy_v1.ISSUER_ANNOUNCEMENT, legacy_v1.VENDOR)):
            raise ValueError("Dividend source_role must be issuer_announcement or vendor.")
        if (legacy_v1.evidence_instant(row["available_at"], "available_at")
                > legacy_v1.evidence_instant(row["collected_at"], "collected_at")):
            raise ValueError("Evidence availability must be at or before collection.")
        raw, ref = _read_archive_file(source, row["path"], "path")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("A replay response must be a JSON object.")
        metadata = {**{key: value for key, value in row.items() if key not in ("path", "original_path")},
                    **ref, "identity_version": "content-v1"}
        if "original_path" in row:
            original, metadata["original"] = _read_archive_file(source, row["original_path"], "original_path")
            if archive is not None:
                archive(original, metadata["original"]["archive_path"])
        if archive is not None:
            archive(raw, ref["archive_path"])
        evidence.append(legacy_v1.Evidence({"id": legacy_v1.evidence_id(metadata), **metadata}, payload))
    return sorted_evidence(evidence)


@contextmanager
def provider_build_writer(root: Path) -> Generator[ProviderBuildWriter, None, None]:
    root = legacy_v1.store_root(root, create=True)
    with legacy_v1.writer_lock(root):
        yield ProviderBuildWriter(root)


def provider_acquisitions(root: Path, build_id: str) -> list[dict]:
    """Return the verified raw acquisition receipts that produced a provider Build."""
    root = legacy_v1.store_root(root)
    legacy_v1.build_path(root, build_id)
    try:
        record = json.loads((root / _RECORDS / f"{build_id}.json").read_bytes())
    except FileNotFoundError as error:
        raise ValueError("Build does not contain a provider acquisition archive.") from error
    if not isinstance(record, dict) or record.get("build_id") != build_id or not isinstance(
        record.get("acquisitions"), list,
    ):
        raise ValueError(f"Invalid provider acquisition record for Build {build_id}.")
    for receipt in record["acquisitions"]:
        _checked_archive(root, receipt)
    return record["acquisitions"]


def rebuild_provider_build(source_root: Path, replay_root: Path, build_id: str) -> dict:
    """Replay a frozen provider Build into a separate data root without network access.

    The replay is first reproduced in a private scratch root; only a manifest that is
    identical to the frozen one is then published into ``replay_root``.
    """
    source = legacy_v1.store_root(source_root)
    if replay_root.resolve() == source:
        raise ValueError("Archive replay requires a separate data root.")
    manifest = _read_manifest(source, build_id)
    acquisitions = provider_acquisitions(source, build_id)
    evidence = legacy_v1.archived_evidence(source, manifest)
    with tempfile.TemporaryDirectory(prefix="prajna-provider-rebuild-") as scratch:
        staged = Path(scratch) / "data"
        _restore(source, staged, manifest, acquisitions, evidence)
        if _read_manifest(staged, build_id) != manifest:
            raise ValueError(f"Archived evidence did not reproduce Build {build_id}.")
    return _restore(source, replay_root, manifest, acquisitions, evidence)


def _restore(
    source: Path, destination: Path, manifest: dict, acquisitions: list[dict], evidence: list[legacy_v1.Evidence],
) -> dict:
    build_id = manifest["build_id"]
    destination = legacy_v1.store_root(destination, create=True)
    with legacy_v1.writer_lock(destination):
        for item in manifest["evidence"]:
            for ref in (item, item.get("original")):
                if ref is not None:
                    legacy_v1.archive_raw(destination, _checked_archive(source, ref), ref["archive_path"])
        for receipt in acquisitions:
            descriptor = {
                key: value for key, value in receipt.items() if key not in ("collected_at", "sha256", "archive_path")
            }
            restored = legacy_v1.archive_acquisition(
                destination, descriptor, _checked_archive(source, receipt), receipt["collected_at"],
            )
            if restored != receipt:
                raise ValueError(f"Archived acquisition did not reproduce for Build {build_id}.")
        restored_id = legacy_v1.publish_build(
            destination, manifest, evidence, market_start=manifest["market_start"],
            market_through=manifest["market_through"], content_identity=True,
        )
        if restored_id != build_id:
            raise ValueError(f"Archived evidence did not reproduce Build {build_id}.")
        _write_record(destination, build_id, acquisitions)
    return {"status": "synced", "data_kind": manifest["data_kind"], "build_id": build_id}


def _write_record(root: Path, build_id: str, acquisitions: list[dict]) -> None:
    # Content identity excludes collection provenance, so the first record for a Build is kept.
    path = root / _RECORDS / f"{build_id}.json"
    if not path.exists():
        record = {"schema_version": 1, "build_id": build_id, "acquisitions": acquisitions}
        legacy_v1.write_text_atomic(path, canonical_json(record) + "\n", mode=0o600)


def _read_manifest(root: Path, build_id: str) -> dict:
    try:
        manifest = json.loads((legacy_v1.build_path(root, build_id) / "manifest.json").read_bytes())
    except FileNotFoundError as error:
        raise ValueError(f"Build {build_id} has no manifest.") from error
    if (
        not isinstance(manifest, dict) or manifest.get("build_id") != build_id
        or legacy_v1.build_identity(manifest) != build_id
    ):
        raise ValueError(f"Build {build_id} manifest hash mismatch.")
    return manifest


def _checked_archive(root: Path, ref: dict) -> bytes:
    sha = ref["sha256"]
    if legacy_v1.raw_archive_path(sha) != ref["archive_path"]:
        raise ValueError("Invalid acquisition archive path.")
    return legacy_v1.checked_bytes(root / ref["archive_path"], sha, f"archived acquisition {sha}")


def sorted_evidence(evidence: list[legacy_v1.Evidence]) -> list[legacy_v1.Evidence]:
    """Enforce unique receipt identities and return a stable order for replay."""
    by_id = {item.metadata["id"]: item for item in evidence}
    if len(by_id) != len(evidence):
        raise ValueError("Duplicate provider replay evidence.")
    return [by_id[key] for key in sorted(by_id)]
