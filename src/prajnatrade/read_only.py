"""Strictly read-only SQLite access without creating or migrating a database."""

import sqlite3
import subprocess
import sys
from pathlib import Path


def _validate_logs(path: Path) -> None:
    wal = Path(f"{path}-wal")
    if wal.exists() and wal.stat().st_size:
        raise ValueError(f"Database has a non-empty WAL; checkpoint it before reporting: {path}")
    journal = Path(f"{path}-journal")
    if journal.exists() and journal.stat().st_size:
        raise ValueError(
            f"Database has a rollback journal; recover it using SQLite before reporting: {path}"
        )


def _active_writer(path: Path) -> bool:
    # SQLite's RESERVED byte is process-scoped; a separate process also detects
    # writers in the caller's own process without disturbing their locks.
    probe = """
import errno, fcntl, os, sys
for path, offset in ((sys.argv[1], 0x40000001), (sys.argv[1] + "-shm", 120)):
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        if offset == 120:
            continue
        raise
    try:
        fcntl.lockf(fd, fcntl.LOCK_SH | fcntl.LOCK_NB, 1, offset)
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EAGAIN):
            sys.exit(3)
        raise
    finally:
        os.close(fd)
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", probe, str(path)], capture_output=True, check=False
    )
    if result.returncode not in (0, 3):
        raise ValueError(f"Cannot check for an active writer: {path}")
    return result.returncode == 3


def connect(path: Path) -> sqlite3.Connection:
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Required database is missing: {path}")
    if _active_writer(path):
        raise ValueError(f"Database has an active writer; stop it and retry reporting: {path}")
    _validate_logs(path)
    connection = sqlite3.connect(
        path.as_uri() + "?mode=ro", uri=True, isolation_level=None,
    )
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("BEGIN")
        connection.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        if _active_writer(path):
            raise ValueError(
                f"Database has an active writer; stop it and retry reporting: {path}"
            )
        _validate_logs(path)
    except BaseException:
        connection.close()
        raise
    return connection
