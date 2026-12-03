"""Durable text-file replacement for generated reports."""

import fcntl
import os
import stat
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path


def write_text_atomic(
    path: str | Path,
    text: str,
    *,
    mode: int | None = None,
    reject_symlink: bool = False,
    require_unlinked: bool = False,
    sync_directory: bool = True,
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
        if sync_directory:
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


def publish_report(
    path: Path,
    render: Callable[[], str],
    *,
    mode: int | None = None,
    directory_mode: int | None = None,
    new_directory_mode: int | None = None,
    validate: Callable[[Path], None] | None = None,
) -> None:
    """Read, render and atomically publish a report under its per-target lock."""
    destination = path.absolute()
    directory = destination.parent

    def check_destination() -> None:
        if validate is not None:
            validate(destination)
        if directory.is_symlink():
            raise ValueError("Report directory cannot be a symbolic link.")
        try:
            info = destination.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Report output must be an unlinked regular file.")

    check_destination()
    if new_directory_mode is None:
        directory.mkdir(mode=directory_mode or 0o755, parents=True, exist_ok=True)
    else:
        for parent in (*reversed(directory.parents), directory):
            if not parent.is_dir():
                parent.mkdir(mode=new_directory_mode, exist_ok=True)
    if directory_mode is not None and stat.S_IMODE(directory.stat().st_mode) != directory_mode:
        raise ValueError(f"Report directory must have mode {directory_mode:04o}.")
    check_destination()

    lock = directory / f".{destination.name}.lock"
    descriptor = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or not os.path.samestat(info, lock.lstat())
        ):
            raise ValueError("Report lock must be an unlinked regular file.")
        check_destination()
        html = render()
        check_destination()
        # The synced temporary file is complete before replacement. Replacement
        # is the commit point and the last fallible publication step.
        write_text_atomic(
            destination, html, mode=mode, reject_symlink=True, require_unlinked=True,
            sync_directory=False,
        )
    finally:
        os.close(descriptor)


def refresh_report(
    path: Path,
    render: Callable[[], str],
    *,
    mode: int | None = None,
    directory_mode: int | None = None,
    new_directory_mode: int | None = None,
    validate: Callable[[Path], None] | None = None,
) -> None:
    """Publish a post-commit report without changing the primary CLI receipt."""
    try:
        publish_report(
            path, render, mode=mode, directory_mode=directory_mode,
            new_directory_mode=new_directory_mode, validate=validate,
        )
    except Exception as error:
        print(f"Could not refresh report {path}: {error}", file=sys.stderr)
