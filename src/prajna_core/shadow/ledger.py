"""A trusted, append-only pair of simulated daily accounts per approved release and mode."""

import json
import os
import sqlite3
import stat
from contextlib import closing, contextmanager

from prajna_core.contracts.schema import canonical_json, digest


class ShadowLedger:
    def __init__(self, data, identity):
        self.identity = identity
        directory = data.resolve(strict=True)
        for name in ("shadow_ledgers", identity["strategy_id"], identity["release_id"], identity["mode"]):
            if not name or "/" in name or name in (".", ".."):
                raise ValueError("Invalid Shadow ledger identity")
            directory /= name
            directory.mkdir(mode=0o700, exist_ok=True)
            info = directory.lstat()
            if info.st_uid != os.geteuid() or info.st_mode != stat.S_IFDIR | 0o700:
                raise ValueError("Expected private Shadow directory; check prajna-setup verify")
        self.path = directory / "shadow.sqlite"
        if any(not item.is_file() or item.is_symlink() or item.stat().st_nlink != 1
               for item in directory.glob("shadow.sqlite*")):
            raise ValueError("Unsafe Shadow ledger file")

    @contextmanager
    def open(self):
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    day TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS no_rewrite BEFORE UPDATE ON sessions
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow day'); END;
                CREATE TRIGGER IF NOT EXISTS no_erase BEFORE DELETE ON sessions
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow day'); END;
            """)
            yield db

    def days(self):
        result = []
        prior = digest(self.identity)
        if not self.path.exists():
            return result, prior
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            for day, fingerprint, payload in db.execute("SELECT * FROM sessions ORDER BY day"):
                row = json.loads(payload)
                if day != row["date"] or digest([prior, row]) != fingerprint:
                    raise ValueError("Invalid simulated ledger sequence or release binding")
                result.append(row)
                prior = fingerprint
        return result, prior

    def append(self, prior, row):
        # Both sides and all explicit state commit together. A concurrent
        # writer must re-read, not apply another decision to a stale account.
        fingerprint = digest([prior, row])
        with self.open() as db, db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute("SELECT day, fingerprint FROM sessions ORDER BY day DESC LIMIT 1").fetchone()
            if (last and row["date"] <= last[0]) or (last[1] if last else digest(self.identity)) != prior:
                raise ValueError("Another Shadow update committed; retry from the current ledger")
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (row["date"], fingerprint, canonical_json(row)))
        return fingerprint
