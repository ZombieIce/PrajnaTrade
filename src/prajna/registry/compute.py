"""Verify the operator's frozen compute library offline. Never resolve or install dependencies."""

import hashlib
import json
import os
import platform
import stat
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from prajna.contracts.schema import digest, sha256_text


def _runtime():
    return {
        "python": sys.version,
        "implementation": sys.implementation.name,
        "abi": sysconfig.get_config_var("SOABI"),
        "platform": sysconfig.get_platform(),
        "machine": platform.machine(),
        "executable_sha256": _hash(Path(sys.executable)),
    }


def _hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _requests(package):
    declarations = set()
    for line in package.sources.get("requirements.txt", b"").decode().splitlines():
        if not (line := line.strip()) or line.startswith("#"):
            continue
        message = "Declare compute dependencies as distribution names and version ranges only"
        try:
            request = Requirement(line)
        except InvalidRequirement:
            raise ValueError(message) from None
        if request.url or request.marker or request.extras:
            raise ValueError(message)
        declarations.add(canonicalize_name(request.name) + str(request.specifier))
    return sorted(declarations)


def _store(root):
    root = root.resolve(strict=True)
    if any((parent / ".git").exists() for parent in (root, *root.parents)):
        raise ValueError("Compute environments require a private workspace outside Git")
    store = root / ".prajna/environments"
    for directory in (store.parent, store):
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            raise ValueError(f"Expected a direct, operator-owned directory: {directory}")
        # A standalone defaults.json can predate Setup. Its parent may be
        # readable, never writable by others. Do not change user permissions.
        allowed = 0o700
        if directory == store.parent and not (directory / "workspace.json").exists():
            allowed = 0o755
        mode = stat.S_IMODE(info.st_mode)
        if mode & ~allowed or mode & 0o700 != 0o700:
            raise ValueError(f"Unsafe compute storage permissions: {directory}; check prajna-setup verify")
    return store


def _contents(files):
    return digest({name: _hash(path) for name, path in files.items()})


def _check(path, mode):
    info = path.lstat()
    if info.st_uid != os.geteuid() or info.st_mode != mode:
        raise ValueError("Unsafe or writable compute environment")


@dataclass(frozen=True, slots=True)
class ComputeEnvironment:
    root: Path
    key: str

    def __post_init__(self):
        sha256_text(self.key, "compute environment lock")

    def verify(self, package):
        """A frozen request may never silently fall back to the current workspace stack."""
        try:
            folder = _store(self.root) / self.key
            _check(folder, stat.S_IFDIR | 0o500)
            _check(folder / "lock.json", stat.S_IFREG | 0o400)
            lock = json.loads((folder / "lock.json").read_text())
            if (digest(lock) != self.key or lock["scope"] != "strategy_compute" or lock["runtime"] != _runtime()
                    or lock["requirements"] != _requests(package)):
                raise ValueError("Compute lock differs from runtime or declaration")
            library = folder / "lib"
            files = {}
            _check(library, stat.S_IFDIR | 0o500)
            for directory, dirs, names in library.walk(on_error=_raise):
                for name in dirs:
                    _check(directory / name, stat.S_IFDIR | 0o500)
                for name in names:
                    path = directory / name
                    _check(path, stat.S_IFREG | 0o400)
                    files[str(path.relative_to(library))] = path
            if _contents(files) != lock["contents"]:
                raise ValueError("Compute environment content changed")
            return library
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ValueError(
                f"Compute environment lock {self.key} unavailable or incompatible; restore the original "
                "locked directory and interpreter, not a newly resolved version"
            ) from error


def _raise(error):
    raise error
