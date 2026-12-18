"""Append-only operator records. No Validation payload belongs to a research run."""

import json
import os
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.contracts import StrategyRelease
from prajna_core.contracts.schema import canonical_json, digest, sha256_text, text

from .observed_freeze import frozen_summary


def _warnings(bundle, uses):
    """Compare actual authorized sessions, never the endpoints of two date ranges."""
    calendar = bundle["candidate"]["data_snapshot"]["trading_calendar"]
    scoring = set(frozen_summary(bundle)["scoring_sessions"])
    development = set(calendar) - scoring
    warnings = []
    for use in uses:
        earlier = set(use["scoring_sessions"])
        if earlier & (scoring | development):
            warnings.append({
                "authorization_id": use["authorization_id"], "cycle_id": use["cycle_id"],
                "candidate_digest": use["candidate_digest"], "dates": sorted(earlier & scoring),
                "now_in_discovery": sorted(earlier & development),
            })
    return warnings


def _use_counts(summary, uses):
    lineage = summary["runtime_identity"].get("history_lineage")
    if lineage is None:
        return {"use_count": len(uses)}
    return {
        "history_lineage": lineage, "use_count": len(uses) if lineage == "known" else None,
        "recorded_local_use_count": len(uses),
        "recorded_local_candidate_count": len({use["candidate_digest"] for use in uses}),
    }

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
                CREATE TABLE IF NOT EXISTS operator_authorizations (
                    authorization_id TEXT PRIMARY KEY, candidate_digest TEXT NOT NULL REFERENCES frozen(candidate_digest)
                );
                CREATE TABLE IF NOT EXISTS authorization_revocations (
                    authorization_id TEXT PRIMARY KEY REFERENCES operator_authorizations(authorization_id)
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
                CREATE TABLE IF NOT EXISTS use_events (
                    authorization_id TEXT NOT NULL REFERENCES uses(authorization_id),
                    event TEXT NOT NULL, recorded_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS releases (
                    release_id TEXT PRIMARY KEY,
                    candidate_digest TEXT UNIQUE NOT NULL REFERENCES frozen(candidate_digest),
                    receipt_id TEXT UNIQUE NOT NULL REFERENCES reports(receipt_id),
                    admission_id TEXT UNIQUE NOT NULL, approved_by TEXT NOT NULL, approved_at TEXT NOT NULL
                );
            """)
            for table in ("frozen", "uses", "reports", "releases", "operator_authorizations",
                          "authorization_revocations", "use_events"):
                for action in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{action}
                                  BEFORE {action} ON {table}
                                  BEGIN SELECT RAISE(ABORT, 'Immutable Validation record'); END;""")

    def serialized_use(self):
        """Cross-process boundary shared by operator replay, disclosure and revocation."""
        return legacy_v1.writer_lock(self.path.parent)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA recursive_triggers = ON")
        return db

    def freeze(self, bundle):
        identity = bundle["candidate"]["identity"]
        fingerprint = digest(bundle)
        with closing(self.connect()) as db, db:
            db.execute("INSERT INTO frozen VALUES (?, ?, ?) ON CONFLICT(candidate_digest) DO NOTHING",
                       (identity, fingerprint, canonical_json(bundle)))
        # Equal economic inputs do not imply the same Discovery evidence.
        bound = self.bundle(identity)
        if digest(bound) != fingerprint:
            raise ValueError(
                f"Candidate {identity} already frozen from run {bound['research_run']!r} "
                f"(variant {bound['variant']!r}, comparison {bound['comparison_digest']}); "
                "cannot replace the original binding"
            )
        return frozen_summary(bound)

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

    def authorize(self, identity, authorization_id, *, confirm):
        """Record an explicit operator decision for one exact native candidate/use."""
        text(authorization_id, "authorization_id")
        if confirm is not True:
            raise ValueError("Explicit operator authorization required: --confirm")
        if "native_split" not in self.bundle(identity):
            raise ValueError("Use the original operator authorization procedure for this candidate")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM uses WHERE authorization_id = ? AND candidate_digest <> ?",
                          (authorization_id, identity)).fetchone():
                raise ValueError("Authorization already used for another frozen candidate")
            db.execute("INSERT OR IGNORE INTO operator_authorizations VALUES (?, ?)", (authorization_id, identity))
            self._require_authorization(db, identity, authorization_id)
        return {"status": "authorized", "candidate_digest": identity, "authorization_id": authorization_id}

    def revoke_authorization(self, authorization_id, *, confirm):
        text(authorization_id, "authorization_id")
        if confirm is not True:
            raise ValueError("Explicit operator revocation required: --confirm")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM operator_authorizations WHERE authorization_id = ?",
                              (authorization_id,)).fetchone():
                raise ValueError("Unknown ETF Validation authorization")
            db.execute("INSERT OR IGNORE INTO authorization_revocations VALUES (?)", (authorization_id,))
        return {"status": "revoked", "authorization_id": authorization_id}

    @staticmethod
    def _require_authorization(db, identity, authorization_id):
        row = db.execute("""
            SELECT candidate_digest FROM operator_authorizations LEFT JOIN authorization_revocations USING(authorization_id)
            WHERE authorization_id = ? AND authorization_revocations.authorization_id IS NULL
        """, (authorization_id,)).fetchone()
        if row != (identity,):
            raise ValueError("An active operator authorization for this exact ETF candidate is required")

    def require_authorization(self, identity, authorization_id):
        with closing(self.connect()) as db:
            self._require_authorization(db, identity, authorization_id)

    def record_attempt(self, identity, authorization_id, outcome):
        if outcome not in ("started", "failed"):
            raise ValueError("Unknown ETF Validation attempt outcome")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._require_authorization(db, identity, authorization_id)
            db.execute("INSERT INTO use_events VALUES (?, ?, ?)",
                       (authorization_id, outcome, datetime.now(UTC).isoformat()))

    def _uses(self, db, summary):
        """Only the selected strategy's operator records; no market or report payloads."""
        rows = db.execute("""
            SELECT u.authorization_id, u.candidate_digest, u.started_at,
                   r.receipt_id, json_extract(r.payload, '$.status')
            FROM uses u JOIN frozen f USING(candidate_digest)
            LEFT JOIN reports r USING(authorization_id)
            WHERE (? OR json_extract(f.bundle, '$.strategy_id') = ?)
              AND json_extract(f.bundle, '$.candidate.runtime_identity.data_kind') = ?
            ORDER BY u.rowid
        """, ("history_lineage" in summary["runtime_identity"], summary["strategy_id"], summary["data_kind"]))
        candidates = {}
        for number, (authorization, identity, started_at, receipt, status) in enumerate(rows, 1):
            if identity not in candidates:
                bound = self.bundle(identity)
                prior = frozen_summary(bound)
                candidates[identity] = {
                    "cycle_id": prior["cycle_id"], "scoring_sessions": prior["scoring_sessions"],
                    **{key: bound[key] for key in ("variant", "research_run", "comparison_digest")},
                }
            use = {
                "authorization_id": authorization, "candidate_digest": identity, "started_at": started_at,
                "use_number": number, "status": status or "reserved", **candidates[identity],
            }
            if receipt:
                use["validation_receipt_id" if status == "completed" else "report_id"] = receipt
            if "history_lineage" in summary["runtime_identity"]:
                use["attempts"] = [dict(event=event, recorded_at=entered) for event, entered in db.execute(
                    "SELECT event, recorded_at FROM use_events WHERE authorization_id = ? ORDER BY rowid",
                    (authorization,),
                )]
                if not status and use["attempts"] and use["attempts"][-1]["event"] == "failed":
                    use["status"] = "failed"
            yield use

    def history(self, identity):
        bundle = self.bundle(identity)
        summary = frozen_summary(bundle)
        with closing(self.connect()) as db:
            uses = list(self._uses(db, summary))
        history = _use_counts(summary, uses)
        return {
            "status": "recorded", "scope": "validation", "data_kind": summary["data_kind"],
            "strategy_id": summary["strategy_id"], "candidate_digest": identity,
            **history, "uses": uses, "warnings": _warnings(bundle, uses),
        }

    def reserve(self, bundle, authorization_id, *, acknowledge_overlap):
        """Check exposure and reserve atomically. A retry keeps its original position and warnings."""
        summary = frozen_summary(bundle)
        identity = summary["candidate_digest"]
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if "native_split" in bundle:
                self._require_authorization(db, identity, authorization_id)
            elif db.execute("SELECT 1 FROM operator_authorizations WHERE authorization_id = ?",
                            (authorization_id,)).fetchone():
                raise ValueError("Authorization already belongs to a different operator candidate")
            selected = db.execute("SELECT candidate_digest FROM uses WHERE authorization_id = ?",
                                  (authorization_id,)).fetchone()
            if selected and selected[0] != identity:
                raise ValueError("Authorization already bound to another frozen candidate")
            previous = []
            for use in self._uses(db, summary):
                if use["authorization_id"] == authorization_id:
                    return use.get("validation_receipt_id") or use.get("report_id"), {
                        "use_number": use["use_number"], "warnings": _warnings(bundle, previous),
                    }
                previous.append(use)
            warnings = _warnings(bundle, previous)
            history = _use_counts(summary, previous)
            if (warnings or history["use_count"] is None) and not acknowledge_overlap:
                return None, {
                    "status": "warning", "scope": "validation", "data_kind": summary["data_kind"],
                    "candidate_digest": identity, **history, "warnings": warnings,
                    "next_action": "Review overlap before continuing this authorization with --acknowledge-overlap.",
                }
            db.execute("INSERT INTO uses VALUES (?, ?, ?)",
                       (authorization_id, identity, datetime.now(UTC).isoformat()))
            return None, {"use_number": len(previous) + 1, "warnings": warnings}

    def publish(self, report, *, require_authorization=False, before_write=None):
        receipt = digest(report)
        authorization_id = report["authorization_id"]
        payload = canonical_json(report)
        with closing(self.connect()) as db, db:
            if require_authorization:
                db.execute("BEGIN IMMEDIATE")
                self._require_authorization(db, report["candidate_digest"], authorization_id)
            if before_write is not None:
                before_write()
            db.execute("INSERT OR IGNORE INTO reports VALUES (?, ?, ?)",
                       (authorization_id, receipt, payload))
            if before_write is not None:
                before_write()
        return self.report(receipt)

    def cached_use_receipt(self, identity, authorization_id):
        """Return an existing receipt without preflighting, charging or reopening market data."""
        with closing(self.connect()) as db:
            self._require_authorization(db, identity, authorization_id)
            row = db.execute("""
                SELECT receipt_id FROM reports JOIN uses USING(authorization_id)
                WHERE authorization_id = ? AND candidate_digest = ?
            """, (authorization_id, identity)).fetchone()
        return row[0] if row else None

    def report_reference(self, receipt):
        """Read only the bindings; verify current source access before loading report bytes."""
        sha256_text(receipt, "Validation receipt")
        with closing(self.connect()) as db:
            row = db.execute("""SELECT candidate_digest, authorization_id FROM reports
                                JOIN uses USING(authorization_id) WHERE receipt_id = ?""", (receipt,)).fetchone()
        if row is None:
            raise ValueError("Unknown Validation receipt")
        return row

    def report(self, receipt):
        sha256_text(receipt, "Validation receipt")
        with closing(self.connect()) as db:
            row = db.execute("""SELECT authorization_id, candidate_digest, payload FROM reports
                                JOIN uses USING(authorization_id) WHERE receipt_id = ?""", (receipt,)).fetchone()
        if row is None:
            raise ValueError("Unknown Validation receipt")
        report = json.loads(row[2])
        if "history_lineage" in report.get("runtime_identity", {}):
            self.require_authorization(row[1], row[0])
        if (digest(report) != receipt or row[:2] != (report["authorization_id"], report["candidate_digest"])):
            raise ValueError("Invalid Validation receipt")
        key = "validation_receipt_id" if report["status"] == "completed" else "report_id"
        return {**report, key: receipt}

    def _release(self, identity, receipt, admission_id, approved_by, approved_at):
        """Reconstruct from immutable evidence, never from the currently installed strategy."""
        report = self.report(receipt)
        summary = frozen_summary(self.bundle(identity))
        if report["status"] != "completed" or any(
            report[key] != value for key, value in summary.items() if key != "status"
        ):
            raise ValueError("Human admission requires a completed Validation receipt for this candidate")
        for name in ("candidate", "benchmark"):
            side = report[name]
            if (side["metrics"]["complete_interval"] is not True
                    or [point["date"] for point in side["equity_curve"]] != summary["scoring_sessions"]
                    or any(point["nav"] is None for point in side["equity_curve"])):
                raise ValueError("Human admission requires complete strategy and benchmark results")
        fields = {
            "candidate_digest": identity, "validation_receipt_id": receipt,
            "admission_record": {
                "admission_id": text(admission_id, "admission_id"), "approved_by": text(approved_by, "approved_by"),
                "approved_at": approved_at,
            },
            "scope": summary["data_kind"], "data_kind": summary["data_kind"],
        }
        return StrategyRelease(release_id=digest(fields), **fields)

    def admit(self, identity, receipt, *, admission_id, approved_by, confirm: bool,
              before_write=None) -> StrategyRelease:
        if confirm is not True:
            raise ValueError("Explicit human approval required: --confirm")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT release_id, candidate_digest, receipt_id, admission_id, approved_by FROM releases
                WHERE candidate_digest = ? OR admission_id = ?
            """, (identity, admission_id)).fetchone()
            if row:
                if row[1:] != (identity, receipt, admission_id, approved_by):
                    raise ValueError("Candidate or admission ID is already bound to another approval")
                return self.release(row[0])
            now = datetime.now(UTC).isoformat()
            release = self._release(identity, receipt, admission_id, approved_by, now)
            if before_write is not None:
                before_write()
            db.execute("INSERT INTO releases VALUES (?, ?, ?, ?, ?, ?)",
                       (release.release_id, identity, receipt, admission_id, approved_by, now))
            if before_write is not None:
                before_write()
            return release

    def _release_row(self, release_id):
        sha256_text(release_id, "release_id")
        with closing(self.connect()) as db:
            row = db.execute("""
                SELECT candidate_digest, receipt_id, admission_id, approved_by, approved_at
                FROM releases WHERE release_id = ?
            """, (release_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown approved release")
        return row

    def release_reference(self, release_id):
        return self._release_row(release_id)[1]

    def release(self, release_id) -> StrategyRelease:
        release = self._release(*self._release_row(release_id))
        if release.release_id != release_id:
            raise ValueError("Invalid release identity")
        return release
