"""Publication boundary for operator-only reports with protected evidence."""

import os
import re
import stat
from collections.abc import Callable, Sequence
from pathlib import Path

from prajnatrade.isolation import sandbox_read_roots
from prajnatrade.report_io import publish_report, refresh_report

# Store markers also protect recognizable evidence belonging to a different
# store than the one supplying the report.
_STORE_MARKERS = (
    "queries.sqlite",
    "research-loop-rounds", "research-loop-validations", "research-loop-reviews",
    "research-loop-revalidations", "research-loop-admissions", "research-loop-evidence",
    "research-kickoffs", "research-kickoffs-by-campaign", "validation-details",
    "validation-locks", "holdout-locks",
)
_RECORD_NAMES = re.compile(r"(?:[0-9a-f]{64}(?:\.json)?|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})")


def _looks_like_store(path: Path) -> bool:
    if any(_info(path / marker) is not None for marker in _STORE_MARKERS):
        return True
    # These directory names also occur in ordinary workspaces. Require an
    # evidence ID before treating another store's generic name as reserved.
    for name in ("plans", "authorizations", "records", "releases", "audit", "rejections"):
        directory = path / name
        info = _info(directory)
        if info is not None and stat.S_ISDIR(info.st_mode):
            try:
                if any(_RECORD_NAMES.fullmatch(item.name) for item in directory.iterdir()):
                    return True
            except PermissionError:
                if name in ("audit", "rejections"):
                    continue
                raise
    return False


def _info(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _inside(path: Path, root: Path) -> bool:
    if path.is_relative_to(root):
        return True
    # Case-insensitive volumes can address the same directory with different
    # spelling. Compare existing ancestors by inode as well as by spelling.
    root_info = _info(root)
    return root_info is not None and any(
        os.path.samestat(root_info, info)
        for part in (path, *path.parents) if (info := _info(part)) is not None
    )


def _is_project(path: Path) -> bool:
    return any(_info(parent / ".prajnatrade") is not None for parent in (path, *path.parents))


def _validate_destination(
    path: Path, store: Path, project: Path | None, agent_roots: Sequence[Path],
) -> None:
    if not store.is_dir():
        raise ValueError(f"Trusted report store does not exist: {store}")
    if path.name.startswith("."):
        raise ValueError("Controlled report output cannot use a reserved dotfile name.")
    directories = []
    for part in (*reversed(path.parents), path):
        info = _info(part)
        if info is None:
            continue
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(f"Controlled report path contains a symbolic link: {part}")
        if part != path:
            directories.append((part, info))

    destination = path.resolve()
    project_root = project.resolve() if project is not None else None
    agent_paths = [root.resolve() for root in agent_roots]
    sandbox_paths = [root.resolve() for root in sandbox_read_roots()]
    for protected_path, label in ((destination, "output"), (store, "store")):
        if _is_project(protected_path if label == "store" else protected_path.parent) or (
            project_root is not None and _inside(protected_path, project_root)
        ):
            raise ValueError(f"Controlled report {label} is inside a research project.")
        if any(_inside(protected_path, root) for root in agent_paths):
            raise ValueError(f"Controlled report {label} is inside an agent-accessible path.")
        if any(_inside(protected_path, root) for root in sandbox_paths):
            raise ValueError(f"Controlled report {label} is inside a strategy sandbox read root.")

    if any(_info(parent / ".git") is not None for parent in destination.parents):
        raise ValueError("Controlled report output is inside a Git working tree.")

    for part, info in directories:
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid not in (0, os.geteuid())
            or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)
        ):
            raise ValueError(f"Controlled report directory is not operator-controlled: {part}")

    store_info = _info(store)
    for parent in destination.parents:
        if _info(parent / "manifest.json") is not None and len(parent.name) == 64:
            raise ValueError("Controlled report output is inside trusted snapshot evidence.")
        parent_info = _info(parent)
        is_source = parent == store or (
            store_info is not None and parent_info is not None
            and os.path.samestat(store_info, parent_info)
        )
        if is_source or _looks_like_store(parent):
            _check_store_destination(destination, parent)


def _check_store_destination(path: Path, store: Path) -> None:
    reports = store / "reports"
    if path in (store, reports) or not _inside(path, reports):
        raise ValueError("Controlled report output is inside trusted evidence outside reports/.")
    info = _info(reports)
    if info is not None and (
        info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError(f"Controlled report directory must be operator-owned with mode 0700: {reports}")


def _publication_options(store: Path, project: Path | None, agent_roots: Sequence[Path]) -> dict:
    return {
        "mode": 0o600,
        "new_directory_mode": 0o700,
        "validate": lambda destination: _validate_destination(destination, store.resolve(), project, agent_roots),
    }


def publish_controlled_report(
    path: Path,
    render: Callable[[], str],
    *,
    store: Path,
    project: Path | None = None,
    agent_roots: Sequence[Path] = (),
) -> None:
    """Publish under a path lock after validating the operator destination."""
    publish_report(path, render, **_publication_options(store, project, agent_roots))


def refresh_controlled_report(
    path: Path,
    render: Callable[[], str],
    *,
    store: Path,
    project: Path | None = None,
    agent_roots: Sequence[Path] = (),
) -> None:
    """Refresh an operator report without changing the primary command's result."""
    refresh_report(path, render, **_publication_options(store, project, agent_roots))
