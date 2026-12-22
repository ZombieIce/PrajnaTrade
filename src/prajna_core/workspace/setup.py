"""Pinned, additive V2 workspace setup; never switches an existing checkout."""

import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tomllib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from .migration import migration_plan
from .preflight import isolation_precheck
from .roots import WorkspaceRoots, contains_root, read_workspace_state, resolve_workspace
from .storage import (
    open_existing_directory,
    pending_storage,
    private_storage,
    validate_private_directory,
)
from .upgrade import (
    CLIENTS,
    DISCOVERY,
    FACTOR,
    OLD_RESEARCH,
    OPERATORS,
    RETIRED_ROUTES,
    RETRO,
    UNIVERSE,
    V2_SKILLS,
    activate,
    atomic_write,
    discovery_upgrade,
    registrations,
    release_directory,
    runtime_directory,
    safe_directory,
    stage,
    staged_generation,
)

DEFAULT_REPOSITORY = "https://github.com/ZombieIce/PrajnaTrade.git"


def _run(args: list[str], *, cwd: Path, env: dict[str, str] | None = None) -> str:
    completed = subprocess.run(
        args,
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        timeout=600,
    )
    if completed.returncode:
        raise ValueError(f"{args[0]} failed ({completed.returncode}): {completed.stderr.strip()}")
    return completed.stdout.strip()


def _git(platform: Path, *args: str) -> str:
    return _run(["git", "--no-optional-locks", "-C", str(platform), *args], cwd=platform)


def _roots_hash(roots: WorkspaceRoots) -> str:
    return hashlib.sha256(json.dumps(roots.to_json(), sort_keys=True).encode()).hexdigest()


def _validate_placement(roots: WorkspaceRoots) -> None:
    for path in (roots.root, roots.platform, roots.strategies, roots.data, roots.environment):
        safe_directory(path)
    if any((parent / ".git").exists() for parent in (roots.root, *roots.root.parents)):
        raise ValueError(f"Outer research workspace must be outside Git: {roots.root}")
    paths = (roots.platform, roots.strategies, roots.data, roots.environment)
    for index, first in enumerate(paths):
        if contains_root(first, roots.root):
            raise ValueError(f"Asset root cannot contain the outer workspace: {first}")
        for second in paths[index + 1 :]:
            if contains_root(first, second) or contains_root(second, first):
                raise ValueError(f"Workspace roots must not overlap: {first}, {second}")
    for path in (roots.strategies, roots.data):
        if any(
            (parent / "src/prajna_core").is_dir() and (parent / "pyproject.toml").is_file()
            for parent in (path, *path.parents)
        ):
            raise ValueError(f"Private assets must be outside the platform: {path}")
    if any((parent / ".git").exists() for parent in (roots.data, *roots.data.parents)):
        raise ValueError(f"Shared Data Lake must be outside Git: {roots.data}")
    if staged_generation(roots) is None and roots.environment.resolve() != (roots.root / ".venv").resolve():
        raise ValueError(f"Workspace environment must be {roots.root / '.venv'}")


def _checked_workspace_state(roots: WorkspaceRoots, fingerprint: str | None = None) -> dict:
    _validate_placement(roots)
    safe_directory(roots.state_path.parent)
    if roots.state_path.is_symlink() or (
        roots.state_path.exists() and not roots.state_path.is_file()
    ):
        raise ValueError(f"Path conflict: {roots.state_path}")
    if roots.state_path.exists():
        info = roots.state_path.lstat()
        if info.st_uid != os.geteuid() or info.st_nlink != 1 or info.st_mode & 0o022:
            raise ValueError(f"Review ownership and permissions of setup metadata: {roots.state_path}")
        # Older pins predate this drift check. Keep those records readable.
        state = read_workspace_state(roots.root)
        installation = state.get("installation", {})
        if "roots_sha256" in installation and installation["roots_sha256"] != (fingerprint or _roots_hash(roots)):
            raise ValueError(f"Managed roots changed; restore the recorded paths: {roots.state_path}")
        return state
    return {}


def validate_workspace_roots(roots: WorkspaceRoots) -> None:
    _checked_workspace_state(roots)


@dataclass(frozen=True)
class RunWorkspaceBinding:
    """Expected root names only. A physical sample is never retained between calls."""

    roots: WorkspaceRoots
    _fingerprint: str = field(init=False, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "_fingerprint", _roots_hash(self.roots))

    def current_owner(self) -> str:
        validate_private_directory(self.roots.state_path.parent)
        state = _checked_workspace_state(self.roots, self._fingerprint)
        return _owner_from_state(self.roots, state, self._fingerprint)


def owner_workspace_reference(roots: WorkspaceRoots) -> str:
    """Local owner reference for grants, not a portable credential or setup install check."""
    validate_private_directory(roots.state_path.parent)
    validate_workspace_roots(roots)
    state = read_workspace_state(roots.root)
    return _owner_from_state(roots, state, _roots_hash(roots))


def _owner_from_state(roots, state, fingerprint):
    if state.get("roots") != roots.to_json() or state.get("installation", {}).get("roots_sha256") != fingerprint:
        raise ValueError("Fixed grants require the current recorded workspace roots")
    return _physical_reference(roots.root, fingerprint)


def _physical_reference(root: Path, fingerprint: str) -> str:
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o022:
            raise ValueError("Expected a direct owner-managed workspace")
        anchor = (info.st_uid, info.st_dev, info.st_ino, fingerprint)
        return hashlib.sha256(json.dumps(anchor).encode()).hexdigest()
    finally:
        os.close(fd)


@contextmanager
def workspace_state_lock(roots: WorkspaceRoots):
    """Serialize activation, revocation and cycle declarations. Acquire grant locks first."""
    import fcntl

    fd = open_existing_directory(roots.state_path.parent)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _generation_packet(path: Path) -> bytes:
    """Read only direct, owner-controlled setup metadata, never a supplied path."""
    validate_private_directory(path.parent)
    parent = open_existing_directory(path.parent)
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path.name, flags, dir_fd=parent), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                    or info.st_mode & 0o022 or info.st_size > 1024 * 1024):
                raise ValueError("Unsafe workspace generation metadata")
            raw = stream.read(info.st_size + 1)
            if len(raw) != info.st_size:
                raise ValueError("Workspace generation metadata changed")
            return raw
    finally:
        os.close(parent)


def _decode_generation(raw: bytes) -> dict:
    def unique_keys(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError("Ambiguous workspace generation metadata")
        return fields

    return json.loads(raw, object_pairs_hook=unique_keys)


def _predecessor_digest(state: dict) -> str | None:
    digest = state.get("previous_state_sha256")
    return digest if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest) else None


def _grant_revocation_status(roots: WorkspaceRoots, state: dict) -> dict:
    direct = "initial" if roots.environment == roots.root / ".venv" else "unbound"
    if _predecessor_digest(state) is not None:
        direct = "recorded"
    return {
        "direct_predecessor": direct,
        "guidance": (
            "A supporting setup runner records the direct predecessor on confirmed upgrade. "
            "An older runner, including one upgrading into this release, does not. "
            "A later upgrade does not backfill earlier unbound links. "
            "A recorded binding is checked when needed for revocation; it does not authorize research. "
            "An unbound link cannot prove complete history. A frozen local ETF portfolio "
            "may instead match its existing owner and grant independently."
        ),
    }


def previous_revocation_owner(roots: WorkspaceRoots, reference: str) -> bool:
    """Match a prior grant for revocation only, via the exact prefix to its owner."""
    return reference in _previous_owner_references(roots)


def previous_overlap_owners(roots: WorkspaceRoots) -> frozenset[str] | None:
    """Metadata-only attribution, never permission. None means incomplete history."""
    try:
        return frozenset(_previous_owner_references(roots))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        # A verified prefix can suffice for revocation, never for a total.
        return None


def previous_portfolio_owners(roots: WorkspaceRoots) -> Iterator[str]:
    """Owner-reference candidates for matching an exact local grant, not a history total."""
    try:
        yield from _previous_owner_references(roots, legacy_hints=True)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return


def portfolio_boundary_owner_candidates(roots: WorkspaceRoots) -> frozenset[str]:
    """Find same-root owners to check against an exact live grant and frozen cycle.

    An old writer may have omitted the digest. A recorded but invalid
    digest (or any damaged generation) invalidates this candidate set.
    This neither grants access nor supplies a verified overlap total.
    """
    try:
        return frozenset(_previous_owner_references(roots, legacy_hints=True))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return frozenset()


def _previous_owner_references(roots: WorkspaceRoots, *, legacy_hints=False) -> Iterator[str]:
    """Yield each owner reference; strict traversal verifies every link.

    Legacy hints are only candidates for a separate exact grant match and
    never contribute to verified historical attribution.
    """
    releases = release_directory(roots)
    state = _decode_generation(_generation_packet(roots.state_path))
    repository = state["repository"]
    seen = set()
    current = roots
    while True:
        fingerprint = _roots_hash(current)
        revision = state["revision"]
        if (type(state["schema_version"]) is not int or state["schema_version"] != 1
                or not repository or state["repository"] != repository
                or not re.fullmatch(r"[0-9a-f]{40}", revision)
                or state["roots"] != current.to_json()
                or state["installation"]["roots_sha256"] != fingerprint
                or fingerprint in seen):
            raise ValueError("Invalid workspace generation")
        seen.add(fingerprint)
        if current != roots:
            if any(not p.is_absolute() or ".." in p.parts for p in (current.platform, current.environment)):
                raise ValueError("Invalid generation roots")
            _validate_placement(current)
        initial = current.environment == roots.root / ".venv"
        generation = staged_generation(current)
        if initial:
            if ("previous_state" in state or "previous_state_sha256" in state
                    or current.platform.is_relative_to(releases)):
                raise ValueError("Invalid initial workspace generation")
        elif (generation is None or generation.parent != releases or not generation.name.startswith(revision + "-")):
            raise ValueError("Invalid workspace generation path")
        if current != roots:
            yield _physical_reference(roots.root, fingerprint)
        if initial:
            return
        saved = generation / "previous.json"
        expected = _predecessor_digest(state)
        if state.get("previous_state") != str(saved):
            raise ValueError("Missing bound workspace upgrade link")
        # Old setup writes this fixed private path but no digest. Its paths
        # are only hints for matching an independently stored exact grant
        # rooted in the same physical workspace, never an overlap total.
        legacy = legacy_hints and "previous_state_sha256" not in state
        if expected is None and not legacy:
            raise ValueError("Missing bound workspace upgrade link")
        raw = _generation_packet(saved)
        if not legacy and hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("Workspace upgrade link mismatch")
        state = _decode_generation(raw)
        prior = state["roots"]
        current = replace(roots, platform=Path(prior["platform"]), environment=Path(prior["environment"]))


def _platform_check(roots: WorkspaceRoots, repository: str, revision: str) -> dict:
    actual = _git(roots.platform, "rev-parse", "HEAD")
    if actual != revision:
        raise ValueError(
            f"Platform revision mismatch: required={revision}; actual={actual}; switch manually"
        )
    origin = _git(roots.platform, "remote", "get-url", "origin")
    if origin.rstrip("/").removesuffix(".git") != repository.rstrip("/").removesuffix(".git"):
        raise ValueError(f"Platform repository mismatch: required={repository}; actual={origin}")
    if (
        Path(_git(roots.platform, "rev-parse", "--show-toplevel")).resolve()
        != roots.platform.resolve()
    ):
        raise ValueError(f"Not a platform checkout root: {roots.platform}")
    if _git(roots.platform, "status", "--porcelain", "--untracked-files=normal"):
        raise ValueError(
            f"Platform checkout has local changes; leave them intact: {roots.platform}"
        )
    for name in ("pyproject.toml", "uv.lock"):
        if not (roots.platform / name).is_file():
            raise ValueError(f"Pinned platform is missing {name}: {roots.platform}")
    return {"repository": origin, "required_revision": revision, "actual_revision": actual}


def _skill_names(roots: WorkspaceRoots, *, retro: bool = False) -> tuple[str, ...]:
    sources = roots.platform / ".github/skills"
    safe_directory(sources)
    saved = read_workspace_state(roots.root).get("installation", {}).get("skills", [])
    defaults = tuple(
        name for name in V2_SKILLS
        if name not in (UNIVERSE, FACTOR) or (sources / name).exists() or name in saved
    )
    # Repair and verification follow the pinned generation, never a new release by accident.
    if not (sources / DISCOVERY).exists() and (sources / OLD_RESEARCH).exists():
        defaults = ("prajna-data", OLD_RESEARCH, "prajna-define")
        if any((sources / name).exists() for name in OPERATORS):
            defaults += OPERATORS
    return (*defaults, RETRO) if retro or RETRO in saved else defaults


def _check_sources(sources: Path, names: tuple[str, ...]) -> None:
    for name in names:
        safe_directory(sources / name)
        skill = sources / name / "SKILL.md"
        if not skill.is_file() or skill.is_symlink():
            raise ValueError(f"Pinned platform is missing a direct V2 skill: {skill}")


def _skill_targets(roots: WorkspaceRoots, names: tuple[str, ...]) -> list[tuple[Path, Path]]:
    sources = roots.platform / ".github/skills"
    _check_sources(sources, names)
    targets = []
    for client in CLIENTS:
        directory = roots.root / client / "skills"
        safe_directory(directory)
        for name in names:
            target = sources / name
            link = directory / name
            if link.is_symlink() and link.resolve() == target.resolve():
                targets.append((link, target))
            elif link.exists() or link.is_symlink():
                raise ValueError(f"Skill path conflict: {link}; review manually; required target={target}")
            else:
                targets.append((link, target))
    return targets


def _skill_links(roots: WorkspaceRoots, *, create: bool, names: tuple[str, ...] = ()) -> dict:
    targets = _skill_targets(roots, names or _skill_names(roots))
    for link, target in targets:
        if not link.is_symlink():
            if not create:
                raise ValueError(f"Missing skill registration: {link}; required target={target}")
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(os.path.relpath(target, link.parent), target_is_directory=True)
    return {
        "status": "passed",
        "links": [str(link) for link, _ in targets],
        "clients": ["codex", "copilot"],
    }


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _layout_contract(platform: Path, revision: str) -> str:
    """Only the verified target commit can declare a legacy release."""
    module = "src/prajna_core/data/etf_layout_component.py"
    if not _git(platform, "ls-tree", "--name-only", revision, "--", module):
        return ""
    blob = subprocess.run(["git", "--no-optional-locks", "-C", str(platform), "cat-file", "blob",
                           f"{revision}:{module}"], capture_output=True, timeout=30)
    if blob.returncode or not blob.stdout:
        raise ValueError("Cannot verify target etf_layout_component.py")
    return hashlib.sha256(blob.stdout).hexdigest()


def _python_check(roots: WorkspaceRoots, revision: str) -> dict:
    if not roots.python.is_file() or not (roots.environment / "pyvenv.cfg").is_file():
        raise ValueError(f"Missing workspace Python environment: {roots.python}")
    source = """
import hashlib, importlib.metadata, importlib.util, json, pathlib, sys, tempfile
import prajna_core
packages = {d.metadata["Name"].lower().replace("_", "-"): d.version
            for d in importlib.metadata.distributions()}
if sys.argv[1]:
    path = pathlib.Path(prajna_core.__file__).resolve().parent / "data/etf_layout_component.py"
    spec = importlib.util.find_spec("prajna_core.data.etf_layout_component") if path.is_file() else None
    if (not spec or spec.origin != str(path) or not path.is_file() or path.is_symlink()
            or not path.resolve().is_relative_to(pathlib.Path(sys.argv[2]).resolve())
            or hashlib.sha256(path.read_bytes()).hexdigest() != sys.argv[1]):
        raise ValueError("Installed etf_layout_component.py does not match the target revision")
    # Do not execute an old bytecode cache in place of the checked source.
    with tempfile.TemporaryDirectory() as cache:
        sys.pycache_prefix = cache
        from prajna_core.data.etf_layout_component import supported_target, verified_component
        sys.pycache_prefix = None
    if supported_target():
        verified_component()
print(json.dumps({
    "prefix": sys.prefix, "base_prefix": sys.base_prefix,
    "version": list(sys.version_info[:3]), "executable": sys.executable,
    "module": str(pathlib.Path(prajna_core.__file__).resolve()),
    "packages": packages,
}))
"""
    expected = _layout_contract(roots.platform, revision)
    result = json.loads(_run([str(roots.python), "-I", "-B", "-c", source, expected, str(roots.environment)],
                             cwd=roots.root))
    if (
        Path(result["prefix"]).resolve() != roots.environment.resolve()
        or result["prefix"] == result["base_prefix"]
        or not Path(result["module"]).is_relative_to(roots.environment.resolve())
        or result["version"][:2] < [3, 12]
        or "prajnatrade" not in result["packages"]
    ):
        raise ValueError(
            f"Wrong target Python environment: {roots.python}; prefix={result['prefix']}"
        )
    return result


def _scan(roots: WorkspaceRoots) -> dict:
    try:
        from prajna_core.registry.packages import scan_packages

        packages = scan_packages(roots.strategies)
    except (ValueError, ImportError) as error:
        raise ValueError(f"Strategy scan failed at {roots.strategies}: {error}") from error
    return {
        "status": "passed",
        "strategy_ids": [package.manifest.strategy_id for package in packages],
    }


def _install(
    roots: WorkspaceRoots, repository: str, revision: str, names: tuple[str, ...], interpreter: str | None,
    *, extras: list[str] | None = None,
) -> tuple[dict, dict]:
    if extras is None:
        project = tomllib.loads((roots.platform / "pyproject.toml").read_text(encoding="utf-8"))
        optional = project["project"].get("optional-dependencies", {})
        # Older targets without a source extra keep their original installation contract.
        extras = ["ml4t", "source"] if "source" in optional else ["ml4t"]
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(roots.environment)}
    env.pop("VIRTUAL_ENV", None)
    _run(
        [
            "uv",
            "--no-config",
            "sync",
            "--locked",
            "--no-default-groups",
            "--no-editable",
            *(flag for extra in extras for flag in ("--extra", extra)),
            "--project",
            str(roots.platform),
            "--python",
            interpreter or sys.executable,
        ],
        cwd=roots.platform,
        env=env,
    )
    python = _python_check(roots, revision)
    state = {
        "schema_version": 1,
        "repository": repository,
        "revision": revision,
        "roots": roots.to_json(),
        "installation": {
            "roots_sha256": _roots_hash(roots),
            "lock_sha256": _hash(roots.platform / "uv.lock"),
            "project_sha256": _hash(roots.platform / "pyproject.toml"),
            "packages": python["packages"],
            "extras": extras,
            "skills": list(names),
        },
    }
    return state, python


def initialize(args: argparse.Namespace) -> dict:
    roots = resolve_workspace(
        args.workspace,
        platform_root=args.platform_root,
        strategies_root=args.strategies_root,
        data_root=args.data_root,
    )
    validate_workspace_roots(roots)
    if roots.environment.exists() and not (roots.environment / "pyvenv.cfg").is_file():
        raise ValueError(f"Path conflict: not a virtual environment: {roots.environment}")
    state = read_workspace_state(roots.root)
    repository = args.repository or state.get("repository", DEFAULT_REPOSITORY)
    revision = args.revision or state.get("revision")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError(
            "First init requires --revision with a full lowercase 40-character commit SHA"
        )
    if state and (revision != state["revision"] or repository != state["repository"]):
        raise ValueError(
            f"Workspace pin mismatch: required={state['revision']}; requested={revision}; "
            "use prajna-setup upgrade to review a version change",
        )
    # Reinitializing a recorded pin repairs that installation, not its dependency scope.
    extras = state.get("installation", {}).get("extras", ["ml4t"]) if state else None
    if state and extras not in (["ml4t"], ["ml4t", "source"]):
        raise ValueError("Recorded workspace has unsupported installation extras")
    roots.root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not roots.platform.exists():
        _run(
            ["git", "clone", "--no-checkout", "--", repository, str(roots.platform)], cwd=roots.root
        )
        _git(roots.platform, "checkout", "--detach", revision)
    platform = _platform_check(roots, repository, revision)
    names = _skill_names(roots, retro=args.with_retro)
    _skill_targets(roots, names)
    storage = private_storage(roots, repair=True)
    strategies = _scan(roots)
    previous = state
    state, python = _install(roots, repository, revision, names, args.python, extras=extras)
    for key in ("previous_state", "previous_state_sha256", "previous_strategies"):
        if key in previous:
            state[key] = previous[key]
    skills = _skill_links(roots, create=True, names=names)
    roots.state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with workspace_state_lock(roots):
        if read_workspace_state(roots.root) != previous:
            raise ValueError("Workspace state changed during installation")
        atomic_write(roots.state_path, (json.dumps(state, indent=2, sort_keys=True) + "\n").encode())
    return {
        "status": "ready",
        "workspace": str(roots.root),
        "roots": roots.to_json(),
        "platform": platform,
        "python": python,
        "skills": skills,
        "strategies": strategies,
        "storage": storage,
        "dependencies": {"status": "passed", **state["installation"]},
    }


def _snapshots(roots: WorkspaceRoots) -> dict:
    """Verify operator split receipts and materialized projections without rebuilding them."""
    from prajna_core.adapters.ml4t_research import ML4TResearchAdapter
    from prajna_core.data.history_receipts import read_snapshot_receipt

    dev = roots.data.resolve() / "dev_snapshots"
    expected = {p.name for p in dev.iterdir() if re.fullmatch("[0-9a-f]{64}", p.name)}
    lake = roots.data / "market_data"
    directories = [lake / name / "snapshot_receipts" for name in ("auto_history", "observed_history")]
    for directory in directories:
        safe_directory(directory)
    for directory in directories:
        if not directory.exists():
            continue
        for path in directory.iterdir():
            if not re.fullmatch(r"[0-9a-f]{64}\.json", path.name):
                continue
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Expected a direct snapshot receipt: {path}")
            try:
                receipt = read_snapshot_receipt(roots.data, path.stem)
                identity = receipt["dev_snapshot_id"]
                if not re.fullmatch("[0-9a-f]{64}", identity):
                    raise ValueError("Invalid projection ID")
                expected.add(identity)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise ValueError(f"Check snapshot receipt {path}: {error}") from error
    for identity in sorted(expected):
        try:
            ML4TResearchAdapter(dev / identity, expected_id=identity)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, AttributeError) as error:
            raise ValueError(f"Check saved projection {dev / identity}: {error}") from error
    return {"verified": len(expected)}


def _check_installation(roots, state, python):
    installation = state.get("installation", {})
    for filename, key in (("uv.lock", "lock_sha256"), ("pyproject.toml", "project_sha256")):
        if _hash(roots.platform / filename) != installation.get(key):
            raise ValueError(f"Installed dependency input changed: {roots.platform / filename}")
    if not python.get("packages"):
        raise ValueError(f"Cannot inspect dependencies in target environment: {roots.python}")
    if python["packages"] != installation.get("packages"):
        raise ValueError(
            f"Installed packages differ from locked installation: {roots.environment}"
        )
    return {
        "lock_sha256": installation["lock_sha256"],
        "installer": "uv sync --locked",
        "extras": installation.get("extras", []),
    }


def verified_discovery_entry(roots: WorkspaceRoots, state: dict) -> Path:
    """Verify the recorded checkout and packages before returning its installed Discovery entry."""
    _platform_check(roots, state["repository"], state["revision"])
    _check_installation(roots, state, _python_check(roots, state["revision"]))
    entry = roots.environment / "bin/prajna-discovery"
    if entry.is_symlink() or not entry.is_file() or not os.access(entry, os.X_OK):
        raise ValueError("Missing recorded Discovery executable; no fallback installation selected")
    return entry


def verify(args: argparse.Namespace) -> dict:
    roots = resolve_workspace(args.workspace)
    validate_workspace_roots(roots)
    state = read_workspace_state(roots.root)
    if not state:
        raise ValueError(f"Workspace is not initialized: {roots.state_path}")
    checks = {}

    def check(name, operation):
        try:
            checks[name] = {"status": "passed", **operation()}
        except (ValueError, OSError, ImportError, subprocess.TimeoutExpired) as error:
            checks[name] = {"status": "failed", "error": str(error)}

    check("platform", lambda: _platform_check(roots, state["repository"], state["revision"]))
    if checks["platform"]["status"] == "passed":
        check("python", lambda: _python_check(roots, state["revision"]))
    else:
        checks["python"] = {"status": "blocked", "error": "Verify the target revision first"}

    check("dependencies", lambda: _check_installation(roots, state, checks["python"]))
    check("storage", lambda: private_storage(roots, repair=False))
    if checks["storage"]["status"] == "passed":
        check("snapshots", lambda: _snapshots(roots))
    else:
        checks["snapshots"] = {"status": "blocked", "error": "Check private storage first"}
    check("skills", lambda: _skill_links(roots, create=False))
    check("strategies", lambda: _scan(roots))
    check("isolation", isolation_precheck)
    failed = any(value["status"] == "failed" for value in checks.values())
    unavailable = checks["isolation"]["status"] == "unavailable"
    return {
        "schema_version": 1,
        "status": "failed"
        if failed
        else "blocked"
        if args.require_isolation and unavailable
        else "ready",
        "discovery_ready": not failed and not unavailable,
        "workspace": str(roots.root),
        "roots": roots.to_json(),
        "checks": checks,
        "grant_revocation": _grant_revocation_status(roots, state),
    }


def repair(args: argparse.Namespace) -> dict:
    """Recover managed directories and links without reinstalling or rewriting state."""
    roots = resolve_workspace(args.workspace)
    validate_workspace_roots(roots)
    state = read_workspace_state(roots.root)
    if not state:
        raise ValueError(f"Workspace is not initialized: {roots.state_path}; run init first")
    _platform_check(roots, state["repository"], state["revision"])
    _skill_targets(roots, _skill_names(roots))
    storage = private_storage(roots, repair=True)
    _skill_links(roots, create=True)
    receipt = verify(args)
    receipt["repaired_storage"] = storage["repaired"]
    return receipt


def upgrade(args: argparse.Namespace) -> dict:
    """Stage a new runtime without moving old Python scripts, locks or checkout paths."""
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        raise ValueError("Upgrade requires a full lowercase 40-character commit SHA")
    roots = resolve_workspace(args.workspace)
    validate_workspace_roots(roots)
    state = read_workspace_state(roots.root)
    if not state or not state.get("installation"):
        raise ValueError(f"Missing installation evidence: {roots.state_path}")
    before = _generation_packet(roots.state_path)
    if _decode_generation(before) != state or state["roots"] != roots.to_json():
        raise ValueError("Workspace state changed while preparing upgrade")
    repository = state["repository"]
    _platform_check(roots, repository, state["revision"])
    names, changes = registrations(roots, state, args.with_retro)
    pending = pending_storage(roots)
    if roots.state_path.parent in pending:
        raise ValueError("Restore private setup metadata with prajna-setup repair before upgrading")
    strategies, edits = migration_plan(roots, args.migrate_strategy)
    receipt = {
        "status": "preview",
        "from_revision": state["revision"],
        "to_revision": args.revision,
        "register": list(names),
        "remove": [str(link) for link in changes if link.name in RETIRED_ROUTES],
        "discovery": discovery_upgrade(roots, changes),
        "preserve": roots.to_json(),
        "new_generation_under": str(release_directory(roots)),
        "new_runtime_under": str(runtime_directory(roots)),
        "repair_storage": list(map(str, pending)),
        "strategies": strategies,
        "grant_revocation": _grant_revocation_status(roots, state),
    }
    if not args.confirm:
        return receipt
    with stage(roots, args.revision) as (staged, check_runtime_binding):
        saved = staged.platform.parent / "previous.json"
        atomic_write(saved, before)
        _run(["git", "clone", "--no-local", "--no-checkout", "--", repository, str(staged.platform)],
             cwd=roots.root)
        _git(staged.platform, "checkout", "--detach", args.revision)
        _platform_check(staged, repository, args.revision)
        _check_sources(staged.platform / ".github/skills", names)
        check_runtime_binding()
        new, _ = _install(staged, repository, args.revision, names, args.python)
        check_runtime_binding(installed=True)
        new["previous_state"] = str(saved)
        new["previous_state_sha256"] = hashlib.sha256(before).hexdigest()
        if edits:
            archive = saved.parent / "previous_strategies"
            for edit in edits:
                edit.archive(archive)
            new["previous_strategies"] = receipt["previous_strategies"] = str(archive)
        _platform_check(staged, repository, args.revision)
        check_runtime_binding(installed=True)
        private_storage(roots, repair=True)
        _snapshots(roots)
        after = (json.dumps(new, indent=2, sort_keys=True) + "\n").encode()
        with workspace_state_lock(roots):
            check_runtime_binding(installed=True)
            if _generation_packet(saved) != before:
                raise ValueError("Previous setup snapshot changed before activation")
            activate(roots, staged, changes, before, after, edits)
        return {
            **receipt, "status": "ready", "previous_state": str(saved),
            "roots": staged.to_json(), "python": str(staged.python),
            "grant_revocation": _grant_revocation_status(staged, new),
        }


def main(argv: list[str] | None = None, *, locate_etf=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    if locate_etf is not None:
        locate = commands.add_parser("locate-etf", help="Locate a registered, pinned ETF Discovery installation")
        selection = locate.add_mutually_exclusive_group()
        selection.add_argument("--symbols", nargs="+", help="Exact authorized ETF basket")
        selection.add_argument("--asset-count", type=int, choices=range(1, 17), help="ETF count, excluding cash")
    init = commands.add_parser("init", help="Initialize or repair a compatible pinned workspace")
    init.add_argument(
        "--workspace", help="Outer root; default PRAJNA_WORKSPACE_DIR, metadata, or cwd"
    )
    init.add_argument("--with-retro", action="store_true", help="Register optional prajna-retro")
    init.add_argument("--repository", help=f"Pinned repository; default {DEFAULT_REPOSITORY}")
    init.add_argument(
        "--revision", help="Full commit SHA; required on first init, then recorded pin"
    )
    init.add_argument("--platform-root", help="Default PrajnaTrade under outer root")
    init.add_argument("--strategies-root", help="Existing compatible Strategy Workspace")
    init.add_argument("--data-root", help="Existing compatible Shared Data Lake")
    init.add_argument(
        "--python", help="Interpreter for the outer .venv; default invoking interpreter"
    )
    verify_parser = commands.add_parser(
        "verify", help="Read-only JSON verification with synthetic OS probes"
    )
    verify_parser.add_argument(
        "--workspace", help="Outer root; default PRAJNA_WORKSPACE_DIR, metadata, or cwd"
    )
    verify_parser.add_argument(
        "--require-isolation",
        action="store_true",
        help="Exit nonzero if OS isolation is unavailable",
    )
    repair_parser = commands.add_parser(
        "repair", help="Restore private directories and missing skill links at the recorded pin"
    )
    repair_parser.add_argument("--workspace", help="Outer root; default PRAJNA_WORKSPACE_DIR, metadata or cwd")
    repair_parser.set_defaults(require_isolation=False)
    update = commands.add_parser("upgrade", help="Preview or explicitly activate a new release")
    update.add_argument("--workspace")
    update.add_argument("--revision", required=True, help="Full reviewed target commit SHA")
    update.add_argument("--python", help="Interpreter for the new environment")
    update.add_argument("--with-retro", action="store_true")
    update.add_argument(
        "--migrate-strategy", action="append", default=[], metavar="ID",
        help="Make the effective date axis explicit for this editable legacy strategy (repeatable)",
    )
    update.add_argument("--confirm", action="store_true", help="Stage and activate; default preview only")
    args = parser.parse_args(argv)
    try:
        handler = {"init": initialize, "verify": verify, "repair": repair, "upgrade": upgrade, "locate-etf": locate_etf}
        receipt = handler[args.command](args)
    except (ValueError, OSError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"status": "failed", "error": str(error)}, sort_keys=True))
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] in ("ready", "preview") else 1
