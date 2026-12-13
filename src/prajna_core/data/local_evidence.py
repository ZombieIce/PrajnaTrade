"""Shared local operator evidence limits, independent of dataset or grant."""

from pathlib import Path

from prajna_core.workspace.upgrade import safe_directory

_LIMIT = 32 * 1024 * 1024


def read_local_packet(path: Path, label: str) -> bytes:
    """Bound the read before parsing. The caller must still verify the digest and kind."""
    path = path.absolute()
    safe_directory(path.parent)
    if ".." in path.parts or path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"Expected a local {label} file")
    with path.open("rb") as f:
        raw = f.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ValueError(f"Invalid {label} size")
    return raw
