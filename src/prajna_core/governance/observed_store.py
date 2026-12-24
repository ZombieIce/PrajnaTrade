"""Append-only operator records. No Validation payload belongs to a research run."""

import json
import os
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from prajna_core.contracts import StrategyRelease
from prajna_core.contracts.schema import canonical_json, digest, sha256_text, text

from .observed_freeze import frozen_summary
from .release_lock import named_release_guard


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


class ObservedStore:
    def __init__(self, data: Path, *, read_only=False):
        root = data.resolve(strict=True) / "trusted_store"
        if any((parent / ".git").exists() for parent in (root, *root.parents)):
            raise ValueError("Validation records must stay outside Git")
        if not read_only:
            root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        if info.st_uid != os.geteuid() or info.st_mode != stat.S_IFDIR | 0o700:
            raise ValueError("Expected a direct private trusted_store; check prajna-setup verify")
        self.path = root / "observed-validation.sqlite3"
        if any(item.is_symlink() for item in root.glob(self.path.name + "*")):
            raise ValueError("Unsafe Validation store link")
        self.read_only = read_only
        if read_only:
            if not self.path.is_file():
                raise ValueError("Named operator store unavailable")
            return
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
                CREATE TABLE IF NOT EXISTS named_release_revocations (
                    release_id TEXT PRIMARY KEY, revoked_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS releases (
                    release_id TEXT PRIMARY KEY,
                    candidate_digest TEXT UNIQUE NOT NULL REFERENCES frozen(candidate_digest),
                    receipt_id TEXT UNIQUE NOT NULL REFERENCES reports(receipt_id),
                    admission_id TEXT UNIQUE NOT NULL, approved_by TEXT NOT NULL, approved_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS personal_tracking_admissions (
                    release_id TEXT PRIMARY KEY REFERENCES releases(release_id), policy TEXT NOT NULL
                );
            """)
            for table in ("frozen", "uses", "reports", "releases", "named_release_revocations", "personal_tracking_admissions"):
                for action in ("UPDATE", "DELETE"):
                    db.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{action}
                                  BEFORE {action} ON {table}
                                  BEGIN SELECT RAISE(ABORT, 'Immutable Validation record'); END;""")

    def connect(self):
        db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=30) if self.read_only else sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA recursive_triggers = ON")
        return db

    def stage_freeze(self, db, bundle):
        """Stage a checked candidate in the caller's transaction; never read a separate connection."""
        identity = bundle["candidate"]["identity"]
        fingerprint = digest(bundle)
        db.execute("INSERT INTO frozen VALUES (?, ?, ?) ON CONFLICT(candidate_digest) DO NOTHING",
                   (identity, fingerprint, canonical_json(bundle)))
        recorded, raw = db.execute("SELECT fingerprint,bundle FROM frozen WHERE candidate_digest=?", (identity,)).fetchone()
        bound = json.loads(raw)
        if recorded != fingerprint or digest(bound) != fingerprint:
            raise ValueError(
                f"Candidate {identity} already frozen from run {bound['research_run']!r} "
                f"(variant {bound['variant']!r}, comparison {bound['comparison_digest']}); "
                "cannot replace the original binding"
            )
        candidate = dict(bound["candidate"])
        if candidate.pop("identity") != identity or digest(candidate) != identity:
            raise ValueError("Frozen candidate failed its identity check")
        return frozen_summary(bound)

    def freeze(self, bundle):
        with closing(self.connect()) as db, db:
            return self.stage_freeze(db, bundle)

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

    def _uses(self, db, summary):
        """Only the selected strategy's operator records; no market or report payloads."""
        rows = db.execute("""
            SELECT u.authorization_id, u.candidate_digest, u.started_at,
                   r.receipt_id, json_extract(r.payload, '$.status')
            FROM uses u JOIN frozen f USING(candidate_digest)
            LEFT JOIN reports r USING(authorization_id)
            WHERE json_extract(f.bundle, '$.strategy_id') = ?
              AND json_extract(f.bundle, '$.candidate.runtime_identity.data_kind') = ?
            ORDER BY u.rowid
        """, (summary["strategy_id"], summary["data_kind"]))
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
            yield use

    def history(self, identity):
        bundle = self.bundle(identity)
        summary = frozen_summary(bundle)
        named = summary["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1"
        with closing(self.connect()) as db:
            uses = list(self._uses(db, summary))
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if named and {"named_attempt_events", "named_revocations"} <= tables:
                for use in uses:
                    auth = use["authorization_id"]
                    attempts = db.execute("SELECT attempt,state,occurred_at FROM named_attempt_events WHERE authorization_id=? ORDER BY event_id",
                                          (auth,)).fetchall()
                    use["attempt_events"] = [{"attempt": a, "state": s, "occurred_at": t} for a, s, t in attempts]
                    revoked = db.execute("SELECT revoked_at FROM named_revocations WHERE authorization_id=?", (auth,)).fetchone()
                    if revoked:
                        use["authorization_revoked_at"] = revoked[0]
                        if use["status"] == "reserved":
                            use["status"] = "revoked"
                    elif attempts and use["status"] == "reserved":
                        use["status"] = attempts[-1][1]
        personal = named and summary["execution_rules"].get("validation_mode") == "personal_validation"
        return {
            "status": "recorded", "scope": "validation", "data_kind": summary["data_kind"],
            **({"assessment_kind": "personal_historical_validation", "historical_runtime_status": "unknown",
                "independence_verified": False} if personal else {}),
            "strategy_id": summary["strategy_id"], "candidate_digest": identity,
            "use_count": None if named else len(uses), "uses": uses, "warnings": _warnings(bundle, uses),
            **({"use_history": {"status": "unknown", "known_record_count": len(uses)}} if named else {}),
        }

    def reserve(self, bundle, authorization_id, *, acknowledge_overlap):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            return self.stage_reserve(db, bundle, authorization_id, acknowledge_overlap=acknowledge_overlap)

    def stage_reserve(self, db, bundle, authorization_id, *, acknowledge_overlap, named_roots=None):
        """Stage an exact reservation in an existing operator transaction."""
        identity = sha256_text(bundle["candidate"]["identity"], "candidate_digest")
        record = db.execute("SELECT fingerprint,bundle FROM frozen WHERE candidate_digest=?", (identity,)).fetchone()
        if record is None or record[0] != digest(bundle) or json.loads(record[1]) != bundle:
            raise ValueError("Reservation does not match the immutable frozen candidate")
        # Never let the caller choose an admission policy by changing the engine.
        bundle = json.loads(record[1])
        summary = frozen_summary(bundle)
        named = summary["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1"
        if named:
            from .named_grant_check import NamedValidationAuthority, check_record

            if named_roots is None or ObservedStore(named_roots.data, read_only=True).path != self.path:
                raise ValueError("Named reservation requires its checked operator workspace")
            check_record(db, named_roots, NamedValidationAuthority(identity, authorization_id), bundle, reserved=False)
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
        if warnings and not acknowledge_overlap:
            return None, {
                "status": "warning", "scope": "validation", "data_kind": summary["data_kind"],
                "candidate_digest": identity, "use_count": None if named else len(previous), "warnings": warnings,
                **({"known_record_count": len(previous), "history_status": "unknown"} if named else {}),
                "next_action": "Review overlap before continuing this authorization with --acknowledge-overlap.",
            }
        if named:
            check_record(db, named_roots, NamedValidationAuthority(identity, authorization_id), bundle, reserved=False)
        db.execute("INSERT INTO uses VALUES (?, ?, ?)",
                   (authorization_id, identity, datetime.now(UTC).isoformat()))
        return None, {"use_number": len(previous) + 1, "warnings": warnings}

    @staticmethod
    def _publishing_bundle(db, report):
        """Classify only the actual immutable reservation, inside the write transaction."""
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT u.candidate_digest,f.fingerprint,f.bundle
                            FROM uses u JOIN frozen f USING(candidate_digest)
                            WHERE u.authorization_id=?""", (report.get("authorization_id"),)).fetchone()
        if row is None or report.get("candidate_digest") != row[0]:
            raise ValueError("Validation report does not match its actual reserved candidate")
        bundle = json.loads(row[2])
        candidate = dict(bundle["candidate"])
        if digest(bundle) != row[1] or candidate.pop("identity") != row[0] or digest(candidate) != row[0]:
            raise ValueError("Validation report reservation candidate failed its identity check")
        return bundle

    def stage_publish(self, db, report, *, named_roots=None):
        bundle = self._publishing_bundle(db, report)
        candidate = bundle["candidate"]
        if (candidate["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1"
                and candidate["execution_rules"].get("validation_mode") == "personal_validation"):
            from .named_grant_check import NamedValidationAuthority, check_record

            if (named_roots is None or ObservedStore(named_roots.data, read_only=True).path != self.path
                    or report.get("assessment_kind") != "personal_historical_validation"
                    or report.get("independence_verified") is not False or report.get("formal_validation_eligible") is not False
                    or report.get("shadow_eligible") is not False or report.get("historical_runtime_status") != "unknown"
                    or report.get("use_count") is not None or report.get("status") not in {"completed", "blocked"}
                    or any(report.get(key) != value for key, value in frozen_summary(bundle).items() if key != "status")):
                raise ValueError("Personal Validation report requires its exact reserved candidate and explicit limitations")
            check_record(db, named_roots, NamedValidationAuthority(report["candidate_digest"], report["authorization_id"]),
                         bundle, reserved=True)
        receipt = digest(report)
        authorization_id = report["authorization_id"]
        db.execute("INSERT OR IGNORE INTO reports VALUES (?, ?, ?)",
                   (authorization_id, receipt, canonical_json(report)))
        stored, payload = db.execute("SELECT receipt_id,payload FROM reports WHERE authorization_id=?",
                                     (authorization_id,)).fetchone()
        if stored != receipt or digest(json.loads(payload)) != receipt:
            raise ValueError("Authorization already bound to different report")
        key = "validation_receipt_id" if report["status"] == "completed" else "report_id"
        return {**report, key: receipt}

    def publish(self, report):
        receipt = digest(report)
        authorization_id = report["authorization_id"]
        with closing(self.connect()) as db, db:
            candidate = self._publishing_bundle(db, report)["candidate"]
            if (candidate["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1"
                    and candidate["execution_rules"].get("validation_mode") == "personal_validation"):
                raise ValueError("Personal Validation requires the dedicated reserved reporting entry")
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

    def _release(self, identity, receipt, admission_id, approved_by, approved_at, *, tracking=None):
        """Reconstruct from immutable evidence, never from the currently installed strategy."""
        report = self.report(receipt)
        bundle = self.bundle(identity)
        summary = frozen_summary(bundle)
        if report["status"] != "completed" or any(
            report[key] != value for key, value in summary.items() if key != "status"
        ):
            raise ValueError("Human admission requires a completed Validation receipt for this candidate")
        names = ("candidate", "benchmark")
        if summary["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1":
            from .named_grant_check import named_validation_profile

            mode, kind, assessment = named_validation_profile(bundle)
            if kind == "real":
                from .named_tracking_policy import check_tracking_policy

                check_tracking_policy(bundle, tracking, approved_at)
                if (report.get("history_status") != "unknown" or report.get("historical_runtime_status") != "unknown"
                        or report.get("use_count") is not None or type(report.get("known_record_count")) is not int
                        or report["known_record_count"] < 1):
                    raise ValueError("Real personal admission requires the exact report with unknown historical use")
            if ((kind != "real" and tracking is not None) or report.get("assessment_kind") != assessment
                    or (mode == "personal_validation" and (report.get("independence_verified") is not False
                        or report.get("formal_validation_eligible") is not False or report.get("shadow_eligible") is not False))
                    or report.get("benchmark_members") != summary["execution_rules"]["benchmark_members"]):
                raise ValueError("Named release requires the exact three-account Validation assessment")
            names += ("buy_hold",)
        elif tracking is not None:
            raise ValueError("Personal tracking requires a named personal Validation candidate")
        for name in names:
            side = report[name]
            if len(names) == 3 and (side["variant"] != summary["execution_rules"]["account_roles"][name]["variant"]
                                    or side.get("settled") is not True):
                raise ValueError("Human admission requires matching settled accounts")
            if (side["metrics"]["complete_interval"] is not True
                    or [point["date"] for point in side["equity_curve"]] != summary["scoring_sessions"]
                    or any(point["nav"] is None for point in side["equity_curve"])):
                raise ValueError("Human admission requires complete strategy and benchmark results")
        fields = {
            "candidate_digest": identity, "validation_receipt_id": receipt,
            "admission_record": {
                "admission_id": text(admission_id, "admission_id"), "approved_by": text(approved_by, "approved_by"),
                "approved_at": approved_at,
                **({"personal_tracking_policy": tracking} if tracking is not None else {}),
            },
            "scope": summary["data_kind"], "data_kind": summary["data_kind"],
        }
        return StrategyRelease(release_id=digest(fields), **fields)

    def stage_admit(self, db, identity, receipt, *, admission_id, approved_by, confirm, personal_validation=False):
        """Stage immutable operator consent; named users must keep their checked source lease live."""
        if confirm is not True:
            raise ValueError("Explicit human approval required: --confirm")
        bundle = self.bundle(identity)
        if bundle["candidate"]["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1":
            from .named_grant_check import named_validation_profile

            mode, kind, _ = named_validation_profile(bundle)
            if kind != "synthetic" or (mode == "personal_validation") != personal_validation:
                raise ValueError("Named admission requires matching explicit synthetic Validation mode")
        elif personal_validation:
            raise ValueError("Personal Validation admission requires a named candidate")
        return self._stage_admission(db, identity, receipt, admission_id, approved_by)

    def stage_personal_tracking_admit(self, db, roots, identity, receipt, *, admission_id, approved_by, confirm, policy):
        """Stage real-only consent inside the operator's live exact source/release lease."""
        from .named_tracking_policy import check_tracking_policy, require_tracking_admission_source

        if confirm is not True or ObservedStore(roots.data, read_only=True).path != self.path:
            raise ValueError("Real personal admission requires explicit operator confirmation in this workspace")
        bundle = self.bundle(identity)
        db.execute("BEGIN IMMEDIATE")
        require_tracking_admission_source(roots, bundle, policy)
        check_tracking_policy(bundle, policy, datetime.now(UTC).isoformat(), roots=roots)
        return self._stage_admission(db, identity, receipt, admission_id, approved_by, tracking=policy, started=True)

    def _tracking_policy(self, db, release_id):
        row = db.execute("SELECT policy FROM personal_tracking_admissions WHERE release_id=?", (release_id,)).fetchone()
        if row is None:
            raise ValueError("Real named release requires separate personal tracking admission")
        return json.loads(row[0])

    def _stage_admission(self, db, identity, receipt, admission_id, approved_by, *, tracking=None, started=False):
        if not started:
            db.execute("BEGIN IMMEDIATE")
        row = db.execute("""
            SELECT release_id, candidate_digest, receipt_id, admission_id, approved_by, approved_at FROM releases
            WHERE candidate_digest = ? OR admission_id = ?
        """, (identity, admission_id)).fetchone()
        if row:
            if row[1:5] != (identity, receipt, admission_id, approved_by):
                raise ValueError("Candidate or admission ID is already bound to another approval")
            if db.execute("SELECT 1 FROM named_release_revocations WHERE release_id=?", (row[0],)).fetchone():
                raise ValueError("Revoked release cannot be re-admitted under the old identity")
            if tracking is not None and self._tracking_policy(db, row[0]) != tracking:
                raise ValueError("Personal tracking admission already bound to another policy")
            release = self._release(*row[1:], tracking=tracking)
            if release.release_id != row[0]:
                raise ValueError("Invalid release identity")
            return release
        release = self._release(identity, receipt, admission_id, approved_by, datetime.now(UTC).isoformat(), tracking=tracking)
        db.execute("INSERT INTO releases VALUES (?, ?, ?, ?, ?, ?)",
                   (release.release_id, identity, receipt, admission_id, approved_by, release.admission_record["approved_at"]))
        if tracking is not None:
            db.execute("INSERT INTO personal_tracking_admissions VALUES (?,?)", (release.release_id, canonical_json(tracking)))
        return release

    def admit(self, identity, receipt, *, admission_id, approved_by, confirm: bool) -> StrategyRelease:
        if self.bundle(identity)["candidate"]["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1":
            raise ValueError("Named Validation requires the dedicated checked admission entry")
        with closing(self.connect()) as db, db:
            return self.stage_admit(db, identity, receipt, admission_id=admission_id, approved_by=approved_by, confirm=confirm)

    def release_record(self, release_id) -> StrategyRelease:
        """Restore historical admission identity, not permission to start a named account."""
        sha256_text(release_id, "release_id")
        with closing(self.connect()) as db:
            row = db.execute("""
                SELECT candidate_digest, receipt_id, admission_id, approved_by, approved_at
                FROM releases WHERE release_id = ?
            """, (release_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown approved release")
        bundle = self.bundle(row[0])
        runtime = bundle["candidate"]["runtime_identity"]
        tracking = None
        if runtime["engine"] == "prajna-named-etf-validation-v1" and runtime["data_kind"] == "real":
            with closing(self.connect()) as db:
                tracking = self._tracking_policy(db, release_id)
        release = self._release(*row, tracking=tracking)
        if release.release_id != release_id:
            raise ValueError("Invalid release identity")
        return release


    def release(self, release_id) -> StrategyRelease:
        release = self.release_record(release_id)
        if self.bundle(release.candidate_digest)["candidate"]["runtime_identity"]["engine"] == "prajna-named-etf-validation-v1":
            raise ValueError("Named release requires dedicated current verification")
        return release

    def revoke_named_release(self, release_id):
        # Keep normal revocation serialized with the public read lease.
        with named_release_guard(self.path.parent, exclusive=True):
            release = self.release_record(release_id)
            bundle = self.bundle(release.candidate_digest)
            if bundle["candidate"]["runtime_identity"]["engine"] != "prajna-named-etf-validation-v1":
                raise ValueError("Expected a named Validation release")
            with closing(self.connect()) as db, db:
                db.execute("INSERT OR IGNORE INTO named_release_revocations VALUES (?,?)",
                           (release_id, datetime.now(UTC).isoformat()))
        return {"status": "revoked", "release_id": release_id}
