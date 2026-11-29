"""Strictly read-only SQLite access without creating or migrating a database."""

import sqlite3
from pathlib import Path


def connect(path: Path) -> sqlite3.Connection:
    path = path.resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Required database is missing: {path}")
    for suffix in ("-wal", "-journal"):
        journal = Path(f"{path}{suffix}")
        if journal.exists() and journal.stat().st_size:
            raise ValueError(f"Database has a pending journal; checkpoint before reporting: {path}")
    connection = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)
    connection.row_factory = sqlite3.Row
    return connection
