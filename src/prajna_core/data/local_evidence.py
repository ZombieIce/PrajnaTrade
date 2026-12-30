"""Shared local operator evidence limits, independent of dataset or grant."""

import os
import stat
from pathlib import Path

from prajna_core.workspace.storage import open_existing_directory

PRICE_FIELDS = ("etf_open", "etf_close", "suspended")
_LIMIT = 32 * 1024 * 1024


def price_version(window):
    """Renewal changes current access, not the identity of an admitted price window."""
    from prajna_core.contracts.schema import digest

    return digest(dict(window, expires=None))


def require_external_original(path: Path) -> None:
    """Reject direct archive inputs even for operators without a workspace or using a custom root."""
    for parent in path.resolve().parents:
        if parent.name.casefold() == "universe_sources" and parent.parent.name.casefold() == "market_data":
            raise ValueError("Supply independent evidence outside the managed originals archive")


def read_local_packet_at(parent: int, name: str, label: str, *, limit: int = _LIMIT, private=False) -> bytes:
    """Bound a direct child read under an already pinned directory."""
    if not 0 < limit <= _LIMIT or name in ("", ".", "..") or "/" in name:
        raise ValueError("Invalid named packet or limit")
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(name, flags, dir_fd=parent), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or private and (
                    info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600)):
                raise ValueError
            raw = stream.read(limit + 1)
    except (OSError, ValueError):
        raise ValueError(f"Expected a direct, unlinked local {label} file") from None
    if len(raw) > limit:
        raise ValueError(f"Invalid {label} size")
    return raw


def read_local_packet(path: Path, label: str, *, limit: int = _LIMIT) -> bytes:
    """Bound the read before parsing. The caller must still verify the digest and kind."""
    path = path.absolute()
    try:
        parent = open_existing_directory(path.parent)
    except OSError:
        raise ValueError(f"Expected a direct, unlinked local {label} file") from None
    try:
        return read_local_packet_at(parent, path.name, label, limit=limit)
    finally:
        os.close(parent)


def daily_database_error(error=ValueError):
    """Keep DuckDB optional for commands that do not read a daily lake."""
    try:
        from duckdb import Error
    except ModuleNotFoundError as exc:
        if exc.name != "duckdb":
            raise
        raise error("This data root requires the prajnatrade[daily] installation.") from None
    return Error
