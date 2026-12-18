"""Trusted, offline provisioning of content-addressed strategy compute libraries."""

import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import sysconfig
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import cache
from importlib.machinery import EXTENSION_SUFFIXES, SOURCE_SUFFIXES
from importlib.metadata import distributions
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from prajna_core.contracts.schema import canonical_json, digest

DEFAULTS = ("numpy", "pandas", "polars", "scipy", "scikit-learn")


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


def _install(wheelhouse, requirements, target, available):
    """Only the operator can supply an approved wheelhouse. Never resolve from a package path."""
    directory = Path(wheelhouse).resolve(strict=True)
    if not directory.is_dir() or any(item.is_symlink() or not item.is_file() or item.suffix != ".whl"
                                     for item in directory.iterdir()):
        raise ValueError("Expected a local directory of approved wheels only")
    # uv can satisfy a wheel's dependencies from our existing pinned stack.
    # Provide only installed metadata in this disposable target, not code or a
    # writable link to site-packages. A replacement wheel gets its own RECORD.
    for name, dist in available.items():
        info = target / f"{name.replace('-', '_')}-{dist.version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(dist.read_text("METADATA"), encoding="utf-8")
    try:
        subprocess.run(
            ["uv", "--offline", "--no-config", "--no-cache", "--no-python-downloads",
             "pip", "install", "--python", sys.executable, "--target", str(target), "--no-index",
             "--find-links", str(directory), "--only-binary", ":all:", "--link-mode", "copy",
             "--", *requirements],
            cwd=target, env={"PATH": os.environ.get("PATH", "")}, timeout=120,
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("Offline dependency installation failed; check uv and approved wheels") from error


def _workspace_distributions():
    paths = {str(Path(sysconfig.get_path(key)).resolve()) for key in ("platlib", "purelib")}
    return distributions(path=sorted(paths))


def _workspace_stack():
    """Limit automatic resolution to platform dependencies, never arbitrary host packages."""
    installed = {canonicalize_name(d.name): d for d in _workspace_distributions()}
    return _closure(installed, (*DEFAULTS, "pyyaml", "packaging", "pyarrow", "jsonschema"))


def _closure(installed, requirements):
    selected, expanded = {}, set()
    todo = [Requirement(name) for name in requirements]
    while todo:
        request = todo.pop()
        name = canonicalize_name(request.name)
        dist = installed.get(name)
        if request.url or not dist or not dist.files or not request.specifier.contains(dist.version):
            raise ValueError(f"Missing or incompatible compute dependency: {name}; prepare with approved wheels")
        selected[name] = dist
        # A transitive requirement can activate additional edges even if its
        # base distribution has already been resolved elsewhere in the graph.
        for extra in ("", *sorted(request.extras)):
            if (name, extra) in expanded:
                continue
            expanded.add((name, extra))
            for entry in dist.requires or ():
                requires = Requirement(entry)
                if not requires.marker or requires.marker.evaluate({"extra": extra}):
                    todo.append(requires)
    return selected


def _recorded_files(name, dist):
    """Only wheel payloads: never bin launchers or interpreter startup hooks."""
    for file in dist.files:
        if (".." in file.parts or "__pycache__" in file.parts or file.suffix in (".pyc", ".pth")
                or file.name in {"RECORD", "INSTALLER", "REQUESTED", "direct_url.json", "uv_cache.json"}):
            continue
        source = Path(dist.locate_file(file))
        if file.is_absolute() or source.resolve() != source or not source.is_file():
            raise ValueError(f"Unsafe compute dependency file in {name}")
        yield file.as_posix(), source


def _resolved_files(requirements, additional, installed, defaults):
    for dist in distributions(path=[str(additional)]):
        if dist.read_text("RECORD") is not None:
            installed[canonicalize_name(dist.name)] = dist
    selected = _closure(installed, (*defaults, *requirements))
    files = {}
    for name, dist in selected.items():
        files.update(_recorded_files(name, dist))
    return {name: dist.version for name, dist in selected.items()}, files


def _check_runtime_imports(payload):
    """Do not bind a shadowed module or unrecorded executable under a wheel namespace."""
    suffixes = tuple((*SOURCE_SUFFIXES, *EXTENSION_SUFFIXES, ".pyc", ".pyo"))
    top_level = {}
    for rel, source in payload.items():
        path = Path(rel)
        if not source.name.endswith(suffixes):
            continue
        if len(path.parts) == 1:
            top_level.setdefault(path.name.split(".")[0], set()).add(source)
        else:
            package_root = source.parents[len(path.parts) - 2]
            if path.parts[0].isidentifier():
                top_level.setdefault(path.parts[0], set()).add(package_root)
    recorded = set(payload.values())
    for name, roots in top_level.items():
        spec = find_spec(name)
        if spec is None or (spec.origin is not None and Path(spec.origin).resolve() not in recorded):
            raise ValueError("The executable ETF runtime is shadowed")
        discovered = spec.submodule_search_locations
        if discovered is not None and {Path(path).resolve() for path in discovered} != roots:
            raise ValueError("The executable ETF runtime search paths changed")
        for root in roots:
            if not root.is_dir():
                continue
            for path in root.rglob("*"):
                if "__pycache__" in path.relative_to(root).parts:
                    continue  # Python-generated, source-backed bytecode is not a wheel executable.
                if path.name.endswith(suffixes) and (path.is_symlink() or path not in recorded):
                    raise ValueError("The ETF runtime contains an unrecorded executable")
    for name, module in tuple(sys.modules.items()):
        if module is None or name.partition(".")[0] not in top_level:
            continue
        origin = getattr(module, "__file__", None)
        if origin is not None and Path(origin).resolve() not in recorded:
            raise ValueError("The loaded ETF runtime does not match the installed executable origin")
        for path in getattr(module, "__path__", ()):
            physical = Path(path).resolve()
            if not any(physical.is_relative_to(root) for root in top_level[name.partition(".")[0]]):
                raise ValueError("The loaded ETF runtime search path is outside the verified installation")


def installed_strategy_runtime_identity(anchors: Mapping[str, Path]) -> str:
    """Fingerprint this interpreter, the installed engine and its native compute closure.

    Anchors bind actual callers and the restricted worker to this same installation.
    This content proof isn't a strategy-specific compute lock; validate those separately.
    """
    candidates = [dist for dist in _workspace_distributions() if canonicalize_name(dist.name) == "prajnatrade"]
    if len(candidates) != 1:
        raise ValueError("Use the noneditable installed PrajnaTrade runtime")
    stack = {**_workspace_stack(), "prajnatrade": candidates[0]}
    files, payload = {}, {}
    for name, dist in stack.items():
        if not dist.files or not dist.read_text("RECORD"):
            raise ValueError("Use the noneditable installed PrajnaTrade runtime")
        for key, source in _recorded_files(name, dist):
            if key in payload and payload[key] != source:
                raise ValueError("Ambiguous installed ETF runtime file")
            files[f"{name}/{key}"] = payload[key] = source
    engine = Path(__file__).resolve()
    required = {**anchors, "prajna_core/registry/compute.py": engine,
                "prajna_core/registry/_worker.py": engine.with_name("_worker.py")}
    if any(files.get(f"prajnatrade/{key}") != path.resolve() for key, path in required.items()):
        raise ValueError("Use the noneditable installed PrajnaTrade runtime")
    _check_runtime_imports(payload)
    return digest({"interpreter": _runtime(), "engine": _contents(files),
                   "versions": {name: installed.version for name, installed in stack.items()}})


def _store(root, *, create):
    root = root.resolve(strict=True)
    if any((parent / ".git").exists() for parent in (root, *root.parents)):
        raise ValueError("Compute environments require a private workspace outside Git")
    store = root / ".prajna/environments"
    for directory in (store.parent, store):
        if create:
            directory.mkdir(mode=0o700, exist_ok=True)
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


@cache
def _clonefile():
    if sys.platform == "darwin":
        clone = getattr(ctypes.CDLL(None), "clonefile", None)
        if clone:
            clone.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int)
            return clone
    return None


def _copy(source, target):
    # Isolate file modes and later writes, but let APFS share unchanged blocks.
    # A hardlink would change or expose the operator's installed distribution.
    clone = _clonefile()
    if clone and clone(os.fsencode(source), os.fsencode(target), 0) == 0:
        return
    shutil.copyfile(source, target)


def _publish(destination, lock, files):
    with TemporaryDirectory(dir=destination.parent) as temporary:
        stage = Path(temporary)
        library = stage / "lib"
        library.mkdir()
        for name, source in files.items():
            target = library / name
            target.parent.mkdir(parents=True, exist_ok=True)
            _copy(source, target)
            target.chmod(0o400)
        record = stage / "lock.json"
        record.write_text(canonical_json(lock) + "\n")
        record.chmod(0o400)
        for directory, _, _ in stage.walk(top_down=False):
            directory.chmod(0o500)
        try:
            stage.rename(destination)
        except OSError:
            if not destination.exists():
                raise
            return True  # Another preparer won the race. Verify it before use.
        return False


def _check(path, mode):
    info = path.lstat()
    if info.st_uid != os.geteuid() or info.st_mode != mode:
        raise ValueError("Unsafe or writable compute environment")


@dataclass(frozen=True, slots=True)
class ComputeEnvironment:
    root: Path
    key: str
    scope: str = "strategy_compute"

    def verify(self, package):
        """A frozen request may never silently fall back to the current workspace stack."""
        if not re.fullmatch(r"[0-9a-f]{64}", self.key):
            raise ValueError("Invalid compute environment lock")
        try:
            folder = _store(self.root, create=False) / self.key
            _check(folder, stat.S_IFDIR | 0o500)
            _check(folder / "lock.json", stat.S_IFREG | 0o400)
            lock = json.loads((folder / "lock.json").read_text())
            if (digest(lock) != self.key or lock["scope"] != self.scope or lock["runtime"] != _runtime()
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
            return library, lock
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ValueError(
                f"Compute environment lock {self.key} unavailable or incompatible; restore the original "
                "locked directory and interpreter, not a newly resolved version"
            ) from error


def _raise(error):
    raise error


def prepare_library(root: Path, package, *, scope, environment_lock=None, wheelhouse=None):
    """Seal a scoped runtime. Strategies include the platform stack; factors only their closure."""
    if scope not in ("strategy_compute", "factor_compute"):
        raise ValueError("Unknown compute scope")
    defaults = DEFAULTS if scope == "strategy_compute" else ()
    if environment_lock is not None:
        if wheelhouse is not None:
            raise ValueError("A frozen lock cannot be re-resolved with new wheels")
        key, reused = environment_lock, True
    else:
        requests = _requests(package)
        store = _store(root, create=True)
        with TemporaryDirectory(dir=store) as temporary:
            additional = Path(temporary)
            installed = _workspace_stack()
            if wheelhouse is not None and requests:
                _install(wheelhouse, requests, additional, installed)
            versions, files = _resolved_files(requests, additional, installed, defaults)
            lock = {
                "scope": scope, "data_kind": "configuration",
                "runtime": _runtime(), "packages": versions, "requirements": requests,
                "contents": _contents(files),
            }
            key = digest(lock)
            destination = store / key
            reused = destination.exists() or _publish(destination, lock, files)
    environment = ComputeEnvironment(root.resolve(strict=True), key, scope)
    _, lock = environment.verify(package)
    return environment, {"status": "ready", "environment_lock": key, "reused": reused, **lock}


def prepare_environment(root: Path, package, *, environment_lock=None, wheelhouse=None):
    """Return a lock-bound Strategy Package and an operator receipt, without importing strategy code."""
    environment, receipt = prepare_library(root, package, scope="strategy_compute",
                                           environment_lock=environment_lock, wheelhouse=wheelhouse)
    bound = replace(package, environment=environment)
    return bound, {"strategy_code_identity": bound.identity().to_json(), **receipt}
