"""One atomic version index per scope. Only the owner writes declarations."""

import fcntl
import json
import os
from contextlib import contextmanager

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.factor.definitions import BUILTINS
from prajna_core.registry.packages import MAX_PACKAGE_BYTES, MAX_PACKAGE_FILES
from prajna_core.workspace.roots import contains_root
from prajna_core.workspace.storage import validate_private_directory
from prajna_core.workspace.upgrade import safe_directory


def workspace_registry(roots):
    validate_market_roots(roots)
    base = roots.root / "PrajnaFactors"
    for other in (roots.data, roots.platform, roots.strategies, roots.environment):
        if contains_root(base, other) or contains_root(other, base):
            raise ValueError("Factor registry must be separate from other assets")
    safe_directory(base)
    validate_private_directory(base)
    return base


def checked_file(path):
    if path.is_symlink() or (path.exists() and (
        not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_uid != os.geteuid()
    )):
        raise ValueError("Unsafe factor file")
    return path


def catalog(base):
    if base is None:
        return {"versions": {name: [digest(body)] for name, body in BUILTINS.items()}, "aliases": {}}
    path = checked_file(base / "registry.json")
    if not path.exists():
        return {"versions": {}, "aliases": {}}
    record = json.loads(path.read_bytes())
    if not isinstance(record, dict) or record.pop("checksum", None) != digest(record):
        raise ValueError("Factor registry checksum mismatch")
    return record


def _check_package_budget(base, updates):
    # Count directory entries too, as the external Strategy Package reader does.
    pending = {**updates}
    entries, size = int(not base.exists()), 0
    for directory, dirs, files in base.parent.walk(on_error=_fail_walk):
        dirs[:] = [name for name in dirs if name not in {".git", "__pycache__", "releases"}]
        entries += len(dirs) + len(files)
        for name in files:
            path = directory / name
            if path in pending:
                size += len(pending.pop(path))
            else:
                size += path.stat().st_size
    if entries + len(pending) > MAX_PACKAGE_FILES or size + sum(map(len, pending.values())) > MAX_PACKAGE_BYTES:
        raise ValueError("Private definition would exceed Strategy Package sealing limits")


def _fail_walk(error):
    raise error


@contextmanager
def edit(base, definition, *, private):
    if base is None:
        raise ValueError("Built-in factors are read-only")
    # Do not put a lock file in the package: even a rejected edit would change its seal.
    if not private:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(base.parent if private else base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        index = catalog(base)
        yield index
        record = canonical_json({**index, "checksum": digest(index)})
        target = base / "registry.json"
        if private:
            updates = {target: record}
            if definition is not None:
                updates[base / digest(definition)] = canonical_json(definition)
            _check_package_budget(base, updates)
        base.mkdir(mode=0o700, exist_ok=True)
        validate_private_directory(base)
        if definition is not None:
            publish(base, definition)
        legacy_v1.write_text_atomic(
            target, record, mode=0o600, reject_symlink=True, require_unlinked=True,
        )
    finally:
        os.close(fd)


def publish(base, definition, *, before_archive=None):
    version = digest(definition)
    raw = canonical_json(definition).encode("ascii")
    checked_file(base / version)
    if before_archive is not None:
        before_archive()
    legacy_v1.archive_raw(base, raw, version)
    return version


def read_definition(base, name, version):
    if base is None:
        return json.loads(canonical_json(BUILTINS[name]))
    path = checked_file(base / sha256_text(version, "definition version"))
    return json.loads(legacy_v1.checked_bytes(path, version, "factor definition"))


def study_archive(roots, *, create=False):
    workspace_registry(roots)
    directory = roots.data / "factor_studies"
    safe_directory(directory)
    validate_private_directory(directory)
    legacy_v1.store_root(roots.data, create=create)
    return legacy_v1.store_root(directory, create=create)
