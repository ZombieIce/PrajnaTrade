"""Durable text-file replacement for generated reports."""

import os
import stat
import tempfile
from pathlib import Path


def write_text_atomic(
    path: str | Path,
    text: str,
    *,
    mode: int | None = None,
    reject_symlink: bool = False,
    require_unlinked: bool = False,
) -> None:
    """Write UTF-8 text through a synced same-directory temporary file."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)

    def destination_info():
        try:
            return destination.lstat()
        except FileNotFoundError:
            return None

    info = destination_info()
    if reject_symlink and info is not None and stat.S_ISLNK(info.st_mode):
        raise ValueError("Report output cannot be a symbolic link.")
    if require_unlinked and info is not None and info.st_nlink != 1:
        raise ValueError("Controlled report output must be unlinked.")

    if mode is None:
        mode = (
            stat.S_IMODE(info.st_mode)
            if info is not None and stat.S_ISREG(info.st_mode)
            else 0o644
        )

    descriptor, staged_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent,
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as staged:
            os.fchmod(staged.fileno(), mode)
            staged.write(text)
            staged.flush()
            os.fsync(staged.fileno())

        latest = destination_info()
        if reject_symlink and latest is not None and stat.S_ISLNK(latest.st_mode):
            raise ValueError("Report output cannot be a symbolic link.")
        if require_unlinked and latest is not None and latest.st_nlink != 1:
            raise ValueError("Controlled report output must be unlinked.")
        os.replace(staged_name, destination)
        directory_fd = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except BaseException:
        try:
            os.unlink(staged_name)
        except FileNotFoundError:
            pass
        raise
