"""Offline, operator-only maintenance of daily market evidence, never research grants."""

import hashlib
import os
import shutil
import stat
import tempfile
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.daily_builds import read_build_manifest
from prajna_core.data.market_versions import daily_market_root, read_version_manifest
from prajna_core.workspace.roots import WorkspaceRoots
from prajna_core.workspace.setup import validate_workspace_roots
from prajna_core.workspace.upgrade import safe_directory


def _check_file(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        raise ValueError("Expected a private, unlinked ordinary market file")


def _verify_directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
        raise ValueError("Expected a direct owner-managed market directory")


def _inventory(lake: Path) -> dict[Path, str]:
    files = {}
    for group in lake.iterdir():
        if not group.name.startswith("daily_"):
            continue
        _verify_directory(group)
        for shard in group.iterdir():
            _verify_directory(shard)
            for path in shard.iterdir():
                _check_file(path)
                with path.open("rb") as stream:
                    fingerprint = hashlib.file_digest(stream, "sha256").hexdigest()
                if path.name != fingerprint or shard.name != fingerprint[:2]:
                    raise ValueError("Hash mismatch in daily market storage")
                files[path.relative_to(lake)] = fingerprint
    if not files:
        raise ValueError("No daily market evidence to maintain")
    return files


def _references(root: Path, files: dict[Path, str]) -> dict:
    def require(group: str, fingerprint: str) -> str:
        sha256_text(fingerprint, group)
        if Path(group, fingerprint[:2], fingerprint) not in files:
            raise ValueError(f"Missing {group} evidence")
        return fingerprint

    builds, versions, kinds = {}, {}, set()
    for key in files:
        if key.parts[0] == "daily_builds":
            build = read_build_manifest(root, key.name)
            builds[key.name] = require("daily_versions", build["version_id"])
        elif key.parts[0] == "daily_versions":
            version = read_version_manifest(root, key.name)
            kinds.add(version["data_kind"])
            versions[key.name] = {
                "source": require("daily_sources", version["package_sha256"]),
                "partitions": [require("daily_parquet", part["sha256"]) for part in version["partitions"]],
            }
    return {
        "build_versions": builds, "version_inputs": versions, "data_kinds": sorted(kinds),
        "data_kind": next(iter(kinds)) if len(kinds) == 1 else "mixed" if kinds else "unverified",
    }


def _paths(roots, operation, target, archive, expected):
    validate_workspace_roots(roots)
    if operation == "restore":
        if target is not None or archive is None:
            raise ValueError("Restore needs --from and --sha256, not --to")
        sha256_text(expected, "backup snapshot")
    elif archive is not None or expected is not None:
        raise ValueError("--from and --sha256 are only for restore")
    elif operation in {"backup", "migrate"}:
        if target is None:
            raise ValueError("Supply a new external data root with --to")
    elif operation != "space" or target is not None:
        raise ValueError("Unexpected storage operation or destination")
    else:
        return roots.data, None

    other = (archive or target).expanduser().absolute()
    # The source workspace's pin must remain intact. Check external root
    # boundaries separately, not by changing that workspace's recorded paths.
    safe_directory(other)
    for path in (roots.data, roots.platform, roots.strategies, roots.environment, roots.state_path.parent):
        if other.resolve().is_relative_to(path.resolve()) or path.resolve().is_relative_to(other.resolve()):
            raise ValueError("Storage roots must not overlap")
    if any((parent / ".git").exists() for parent in (other, *other.parents)):
        raise ValueError("Market storage must be outside Git")
    source, destination = (other, roots.data) if archive else (roots.data, other)
    if destination.exists():
        raise ValueError("Storage destination must be new; never overwrite or merge evidence")
    return source, destination


def _transfer(lake: Path, files: dict[Path, str], destination: Path) -> None:
    # Stage on the destination filesystem. Never reuse an existing tree,
    # remove the source, or switch a workspace pin.
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".market-") as scratch:
        copied = daily_market_root(Path(scratch), create=True)
        (copied / ".writer.lock").touch(mode=0o600)
        for key in files:
            out = copied / key
            out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with (lake / key).open("rb") as stream, out.open("xb") as target:
                os.fchmod(target.fileno(), 0o600)
                shutil.copyfileobj(stream, target)
                target.flush()
                os.fsync(target.fileno())
        if _inventory(copied) != files:
            raise ValueError("Staged snapshot differs from source")
        destination.mkdir(mode=0o700)
        copied.rename(destination / "market_data")


def market_storage(roots: WorkspaceRoots, operation: str, target: Path | None = None,
                   archive: Path | None = None, expected: str | None = None) -> dict:
    source, destination = _paths(roots, operation, target, archive, expected)
    lake = daily_market_root(source)
    _verify_directory(source)
    _verify_directory(lake)
    _check_file(lake / ".writer.lock")
    with legacy_v1.writer_lock(lake):
        files = _inventory(lake)
        snapshot = digest({str(path): value for path, value in files.items()})
        if expected is not None and snapshot != expected:
            raise ValueError("Backup snapshot SHA-256 mismatch")
        report = {
            "scope": "daily_market_storage", "status": "completed", "operation": operation,
            "snapshot_sha256": snapshot,
            "protected_bytes": sum((lake / path).stat().st_size for path in files),
            "reclaimable_bytes": 0,
            **_references(source, files),
        }
        if destination:
            _transfer(lake, files, destination)
            report.update(data_root=str(destination), source_retained=True, workspace_changed=False)
        return report
