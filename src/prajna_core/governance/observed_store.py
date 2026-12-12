"""Append-only operator records. No Validation payload belongs to a research run."""

import json
import os
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from prajna_core.contracts.schema import canonical_json, digest, sha256_text

from .observed_freeze import frozen_summary


class ObservedStore:
    def __init__(self, data: Path):
        root = data.resolve(strict=True) / "trusted_store"
        if any((parent / ".git").exists() for parent in (root, *root.parents)):
            raise ValueError("Validation records must stay outside Git")
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        if info.st_uid != os.geteuid() or info.st_mode != stat.S_IFDIR | 0o700:
            raise ValueError("Expected a direct private trusted_store; check prajna-setup verify")
        self.path = root / "observed-validation.sqlite3"
        if any(item.is_symlink() for item in root.glob(self.path.name + "*")):
            raise ValueError("Unsafe Validation store link")
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS frozen (
                    candidate_digest TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, bundle TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS uses (
                    authorization_id TEXT PRIMARY KEY,
                    candidate_digest TEXT NOT NULL REFERENCES frozen(candidate_digest),
                    started_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reports (
                    authorization_id TEXT PRIMARY KEY REFERENCES uses(authorization_id),
                    receipt_id TEXT UNIQUE NOT NULL, payload TEXT NOT NULL
                );
            """)
            for table in ("frozen", "uses", "reports"):
                for action in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{action}
                                  BEFORE {action} ON {table}
                                  BEGIN SELECT RAISE(ABORT, 'Immutable Validation record'); END;""")

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA recursive_triggers = ON")
        return db

    def freeze(self, bundle):
        identity = bundle["candidate"]["identity"]
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO frozen VALUES (?, ?, ?)",
                       (identity, digest(bundle), canonical_json(bundle)))
        return frozen_summary(self.bundle(identity))

    def bundle(self, identity):
        sha256_text(identity, "candidate_digest")
        with closing(self.connect()) as db:
            row = db.execute("SELECT fingerprint, bundle FROM frozen WHERE candidate_digest = ?", (identity,)).fetchone()
        if row is None:
            raise ValueError("Unknown frozen candidate")
        bundle = json.loads(row[1])
        candidate = dict(bundle["candidate"])
        if digest(bundle) != row[0] or candidate.pop("identity") != identity or digest(candidate) != identity:
            raise ValueError("Frozen candidate failed its identity check")
        return bundle

    def reserve(self, identity, authorization_id):
        """Commit one use before opening the Build. A retry retains the same authorization."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO uses VALUES (?, ?, ?)",
                       (authorization_id, identity, datetime.now(UTC).isoformat()))
            selected, = db.execute("SELECT candidate_digest FROM uses WHERE authorization_id = ?",
                                   (authorization_id,)).fetchone()
            if selected != identity:
                raise ValueError("Authorization already bound to another frozen candidate")
            return db.execute("SELECT receipt_id FROM reports WHERE authorization_id = ?",
                              (authorization_id,)).fetchone()

    def publish(self, report):
        receipt = digest(report)
        authorization_id = report["authorization_id"]
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR IGNORE INTO reports VALUES (?, ?, ?)",
                       (authorization_id, receipt, canonical_json(report)))
        return self.report(receipt)

    def report(self, receipt):
        sha256_text(receipt, "Validation receipt")
        with closing(self.connect()) as db:
            row = db.execute("""SELECT authorization_id, candidate_digest, payload FROM reports
                                JOIN uses USING(authorization_id) WHERE receipt_id = ?""", (receipt,)).fetchone()
        if row is None:
            raise ValueError("Unknown Validation receipt")
        report = json.loads(row[2])
        if (digest(report) != receipt or row[:2] != (report["authorization_id"], report["candidate_digest"])):
            raise ValueError("Invalid Validation receipt")
        key = "validation_receipt_id" if report["status"] == "completed" else "report_id"
        return {**report, key: receipt}
