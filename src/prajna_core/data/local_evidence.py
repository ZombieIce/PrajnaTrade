"""Shared local operator evidence limits, independent of dataset or grant."""

import os
import stat
from pathlib import Path

from prajna_core.workspace.storage import open_existing_directory

_LIMIT = 32 * 1024 * 1024


def require_external_original(path: Path) -> None:
    """Reject direct archive inputs even for operators without a workspace or using a custom root."""
    for parent in path.resolve().parents:
        if parent.name.casefold() == "universe_sources" and parent.parent.name.casefold() == "market_data":
            raise ValueError("Supply independent evidence outside the managed originals archive")


def read_local_packet(path: Path, label: str, *, limit: int = _LIMIT) -> bytes:
    """Bound the read before parsing. The caller must still verify the digest and kind."""
    if not 0 < limit <= _LIMIT:
        raise ValueError("Invalid packet limit")
    path = path.absolute()
    # A separate Path check can race replacement of a parent or the file.
    try:
        parent = open_existing_directory(path.parent)
        try:
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(os.open(path.name, flags, dir_fd=parent), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError
                raw = stream.read(limit + 1)
        finally:
            os.close(parent)
    except (OSError, ValueError):
        raise ValueError(f"Expected a direct, unlinked local {label} file") from None
    if len(raw) > limit:
        raise ValueError(f"Invalid {label} size")
    return raw
