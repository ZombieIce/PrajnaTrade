"""Owner-only, nonrecursive maintenance of the V2 private storage layout."""

import os
import stat
import sys
from pathlib import Path

from .roots import WorkspaceRoots


def _managed(roots: WorkspaceRoots) -> tuple[Path, ...]:
    return (
        roots.state_path.parent,
        roots.strategies,
        roots.data,
        *(roots.data / name for name in (
            "market_data", "trusted_store", "shadow_ledgers", "dev_snapshots",
            "research_runs", "research_receipts", "knowledge", "knowledge/store",
            "knowledge/published",
        )),
    )


def _directory(path: Path, *, create: bool) -> int:
    # Pin each component, including parents outside our managed set. Never
    # follow a replaced link between the ownership check and fchmod.
    if sys.platform == "darwin" and path.is_relative_to("/var"):
        path = Path("/private/var") / path.relative_to("/var")
    if ".." in path.parts:
        raise ValueError(f"Use a direct private directory without '..': {path}")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, mode=0o700, dir_fd=fd)
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_existing_directory(path: Path) -> int:
    """Pin a direct directory without creating it. The caller must close the descriptor."""
    return _directory(path.absolute(), create=False)


def _inspect(path: Path, *, create: bool = False) -> bool:
    try:
        fd = _directory(path, create=create)
    except FileNotFoundError:
        if create:
            raise
        return False
    except OSError as error:
        raise ValueError(
            f"Unsafe storage path: {path}; check access and replace any symlink or file "
            f"with a direct private directory: {error}"
        ) from error
    try:
        info = os.fstat(fd)
        if info.st_uid != os.geteuid():
            raise ValueError(f"Owner mismatch: {path}; run setup as the storage owner")
        mode = stat.S_IMODE(info.st_mode)
        if mode & 0o700 != 0o700 or mode & 0o7000:
            raise ValueError(f"Review special or restricted permissions at {path}; expected 0700")
        if create and mode != 0o700:
            os.fchmod(fd, 0o700)
        return mode == 0o700
    finally:
        os.close(fd)


def validate_private_directory(path: Path) -> None:
    """Preflight an existing private directory without creating or repairing it."""
    if path.exists() and not _inspect(path.absolute()):
        raise ValueError(f"Expected a private owner-managed directory (mode 0700): {path}")


def pending_storage(roots: WorkspaceRoots) -> list[Path]:
    """Report additive directory changes without performing any maintenance."""
    return [path for path in _managed(roots) if not _inspect(path)]


def private_storage(roots: WorkspaceRoots, *, repair: bool) -> dict:
    """Check the entire fixed layout before creating or tightening any directory."""
    pending = pending_storage(roots)
    if pending and not repair:
        raise ValueError(
            "Missing or non-private storage (expected 0700); run prajna-setup repair: "
            + ", ".join(map(str, pending))
        )
    for path in pending:
        _inspect(path, create=True)
    return {"status": "passed", "repaired": list(map(str, pending))}
