"""Append-only, atomic daily records for admitted releases or separate synthetic engineering fixtures."""

import fcntl
import json
import os
import re
import sqlite3
import stat
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from threading import get_ident

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.workspace.storage import open_existing_directory

_ACTIVE_DRILL_TRANSACTION = ContextVar("active_drill_transaction", default=None)


class ShadowLedger:
    def __init__(self, data, identity):
        self._open_namespace(data, identity, "shadow_ledgers", identity["release_id"])

    @classmethod
    def for_rehearsal(cls, data, identity):
        # Fixture journals deliberately have no release_id and never occupy the release-account namespace.
        if identity.get("data_kind") != "synthetic" or "release_id" in identity:
            raise ValueError("Expected an independent synthetic fixture journal, not a release")
        ledger = cls.__new__(cls)
        ledger._open_namespace(data, identity, "shadow_rehearsals", identity["fixture_key"])
        return ledger

    @classmethod
    def for_named_account(cls, data, identity, *, create=False):
        if identity.get("data_kind") != "synthetic" or identity.get("mode") != "replay":
            raise ValueError("Only named synthetic replay accounts are supported")
        ledger = cls.__new__(cls)
        ledger._open_namespace(data, identity, "shadow_named_accounts", "authority", create=create,
                               owner=identity["account_id"])
        if not create and not ledger.path.is_file():
            raise ValueError("Unknown named account")
        return ledger

    @classmethod
    def for_forward_drill(cls, data, identity, *, create=False):
        """Separate governed synthetic forward drill: never the real or replay namespace."""
        if (identity.get("data_kind") != "synthetic" or identity.get("mode") != "forward_drill"
                or identity.get("scope") != "named_synthetic_forward_drill_account_v1"):
            raise ValueError("Only a separate synthetic forward drill account is supported")
        ledger = cls.__new__(cls)
        ledger._open_namespace(data, identity, "shadow_named_forward_drills", "authority", create=create,
                               owner=identity["account_id"])
        if not create and not ledger.path.is_file():
            raise ValueError("Unknown named forward drill account")
        return ledger

    @classmethod
    def for_named_retirement(cls, data, account_id):
        """Read stored synthetic identity for revocation only, even after release expiry/revocation."""
        if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", account_id):
            raise ValueError("Invalid named account ID")
        ledger = cls.for_named_account(data, {"strategy_id": "retirement", "account_id": account_id,
                                              "mode": "replay", "data_kind": "synthetic"})
        with closing(sqlite3.connect(ledger.path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            row = db.execute("SELECT fingerprint, payload FROM named_account_identity").fetchone()
        if row is None:
            raise ValueError("Missing stored named account identity")
        identity = json.loads(row[1])
        if (row[0] != digest(identity) or identity["account_id"] != account_id or identity["mode"] != "replay"
                or identity["data_kind"] != "synthetic"):
            raise ValueError("Invalid stored named synthetic account identity")
        ledger.identity = identity
        ledger.account_approval()  # independently bind identity to immutable original approval
        return ledger

    @classmethod
    def for_forward_drill_retirement(cls, data, account_id):
        """Retire a stored drill grant even if paused, expired or released no longer."""
        if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", account_id):
            raise ValueError("Invalid forward drill account ID")
        ledger = cls.for_forward_drill(data, {
            "strategy_id": "retirement", "account_id": account_id, "mode": "forward_drill",
            "data_kind": "synthetic", "scope": "named_synthetic_forward_drill_account_v1",
        })
        with closing(sqlite3.connect(ledger.path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            row = db.execute("SELECT fingerprint, payload FROM named_account_identity").fetchone()
        if row is None:
            raise ValueError("Missing stored forward drill account identity")
        identity = json.loads(row[1])
        if (row[0] != digest(identity) or identity["account_id"] != account_id
                or identity["mode"] != "forward_drill" or identity["data_kind"] != "synthetic"
                or identity["scope"] != "named_synthetic_forward_drill_account_v1"):
            raise ValueError("Invalid stored synthetic forward drill account identity")
        ledger.identity = identity
        ledger.account_approval()
        return ledger

    def _open_namespace(self, data, identity, namespace, key, *, create=True, owner=None):
        self.identity = identity
        self._forward_drill = namespace == "shadow_named_forward_drills"
        self._named_controls = namespace in ("shadow_named_accounts", "shadow_named_forward_drills")
        self._rehearsal_controls = namespace in ("shadow_rehearsals", "shadow_named_accounts", "shadow_named_forward_drills")
        directory = data.resolve(strict=True)
        for name in (namespace, owner or identity["strategy_id"], key, identity["mode"]):
            if not name or "/" in name or name in (".", ".."):
                raise ValueError("Invalid Shadow ledger identity")
            directory /= name
            if create:
                directory.mkdir(mode=0o700, exist_ok=True)
            elif not directory.exists():
                raise ValueError("Unknown named account")
            info = directory.lstat()
            if info.st_uid != os.geteuid() or info.st_mode != stat.S_IFDIR | 0o700:
                raise ValueError("Expected private Shadow directory; check prajna-setup verify")
        self.path = directory / "shadow.sqlite"
        if any(not item.is_file() or item.is_symlink() or item.stat().st_nlink != 1
               for item in directory.glob("shadow.sqlite*")):
            raise ValueError("Unsafe Shadow ledger file")

    @contextmanager
    def open(self, *, initialize=True):
        connection = (sqlite3.connect(self.path, timeout=30) if initialize
                      else sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=30))
        with closing(connection) as db:
            db.execute("PRAGMA recursive_triggers=ON")
            if initialize:
                self._initialize_schema(db)
            yield db

    def _initialize_schema(self, db):
        db.executescript("""
                CREATE TABLE IF NOT EXISTS sessions (
                    day TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS no_rewrite BEFORE UPDATE ON sessions
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow day'); END;
                CREATE TRIGGER IF NOT EXISTS no_erase BEFORE DELETE ON sessions
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow day'); END;
            """)
        if self._rehearsal_controls:
            db.execute("""CREATE TABLE IF NOT EXISTS control (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), paused INTEGER NOT NULL CHECK (paused IN (0,1))
                )""")
        if self._named_controls:
            db.executescript("""CREATE TABLE IF NOT EXISTS account_approval (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS named_account_identity (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS no_identity_rewrite BEFORE UPDATE ON named_account_identity
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow account identity'); END;
                CREATE TRIGGER IF NOT EXISTS no_identity_erase BEFORE DELETE ON named_account_identity
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow account identity'); END;
                CREATE TABLE IF NOT EXISTS named_shadow_grant (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS named_shadow_grant_revoked (
                    singleton INTEGER PRIMARY KEY CHECK (singleton=1), payload TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS no_grant_rewrite BEFORE UPDATE ON named_shadow_grant
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow data grant'); END;
                CREATE TRIGGER IF NOT EXISTS no_grant_erase BEFORE DELETE ON named_shadow_grant
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow data grant'); END;
                CREATE TRIGGER IF NOT EXISTS no_grant_revocation_rewrite BEFORE UPDATE ON named_shadow_grant_revoked
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow data grant revocation'); END;
                CREATE TRIGGER IF NOT EXISTS no_grant_revocation_erase BEFORE DELETE ON named_shadow_grant_revoked
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow data grant revocation'); END;
                CREATE TRIGGER IF NOT EXISTS no_approval_rewrite BEFORE UPDATE ON account_approval
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow account approval'); END;
                CREATE TRIGGER IF NOT EXISTS no_approval_erase BEFORE DELETE ON account_approval
                BEGIN SELECT RAISE(ABORT, 'Immutable Shadow account approval'); END;
                """)
        if self._forward_drill:
            db.executescript("""CREATE TABLE IF NOT EXISTS forward_timing_attempts (
                    sequence INTEGER PRIMARY KEY, advance_id TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS no_forward_timing_rewrite BEFORE UPDATE ON forward_timing_attempts
                BEGIN SELECT RAISE(ABORT, 'Immutable synthetic forward timing attempt'); END;
                CREATE TRIGGER IF NOT EXISTS no_forward_timing_erase BEFORE DELETE ON forward_timing_attempts
                BEGIN SELECT RAISE(ABORT, 'Immutable synthetic forward timing attempt'); END;
                """)
            db.executescript("""CREATE TABLE IF NOT EXISTS forward_economic_attempts (
                day TEXT PRIMARY KEY, advance_id TEXT UNIQUE NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS no_forward_economic_rewrite BEFORE UPDATE ON forward_economic_attempts
            BEGIN SELECT RAISE(ABORT, 'Immutable synthetic forward economic attempt'); END;
            CREATE TRIGGER IF NOT EXISTS no_forward_economic_erase BEFORE DELETE ON forward_economic_attempts
            BEGIN SELECT RAISE(ABORT, 'Immutable synthetic forward economic attempt'); END;
            """)

    def _begin_forward_drill_write(self, db):
        # A rollback-journal RESERVED writer can stage rows and then wait on
        # another process's reader at COMMIT. Acquire EXCLUSIVE before the
        # final live authority checks; refuse modes whose lock semantics differ.
        if not self._forward_drill or db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise ValueError("Synthetic forward drill publication requires DELETE journal mode")
        db.execute("BEGIN EXCLUSIVE")
        if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise ValueError("Synthetic forward drill journal mode changed")
        # The exclusive rollback-journal lock prevents readers from delaying
        # publication. Do not silently wait on any unexpected SQLite lock
        # after final release/source/account expiry verification.
        db.execute("PRAGMA busy_timeout=0")

    def record_forward_drill_opening(self, request, *, checkpoint):
        """Atomic first opening or exact idempotent re-open; recover a rolled-back empty schema."""
        if not self._forward_drill:
            raise ValueError("Expected an independent synthetic forward drill account")
        directory = open_existing_directory(self.path.parent)
        handle = None
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            info = os.fstat(directory)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError("Unsafe synthetic forward drill account directory")

            def private_file(item):
                return stat.S_ISREG(item.st_mode) and item.st_uid == os.geteuid() and item.st_nlink == 1

            def inode(item):
                return item.st_dev, item.st_ino

            # Open only a direct owner-managed file, relative to the locked
            # directory. An absent file is reserved atomically, not recreated
            # by an unbound SQLite pathname open.
            flags = os.O_RDWR | os.O_NOFOLLOW
            created = False
            try:
                try:
                    handle = os.open(self.path.name, flags, dir_fd=directory)
                except FileNotFoundError:
                    handle = os.open(self.path.name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
                    created = True
            except OSError as error:
                raise ValueError("Unsafe synthetic forward drill account file") from error
            anchor = os.fstat(handle)
            if not private_file(anchor):
                raise ValueError("Unsafe synthetic forward drill account file")

            def current():
                actual = open_existing_directory(self.path.parent)
                try:
                    if inode(os.fstat(actual)) != inode(info):
                        raise ValueError("Unsafe synthetic forward drill account directory changed")
                    observed = os.stat(self.path.name, dir_fd=directory, follow_symlinks=False)
                    held = os.fstat(handle)
                    if (not private_file(observed) or not private_file(held)
                            or inode(observed) != inode(anchor) or inode(held) != inode(anchor)):
                        raise ValueError("Unsafe synthetic forward drill account file changed")
                    for name in os.listdir(directory):
                        if name.startswith(self.path.name) and not private_file(
                            os.stat(name, dir_fd=directory, follow_symlinks=False)
                        ):
                            raise ValueError("Unsafe synthetic forward drill account file or journal")
                finally:
                    os.close(actual)

            current()
            # Use SQLite mode=rw on the already reserved, checked physical
            # path. Existing schema is not repaired by opening it.
            with self.open(initialize=False) as db, db:
                current()
                if created:
                    self._initialize_schema(db)
                self._begin_forward_drill_write(db)
                current()

                def schema(conn):
                    return conn.execute(
                        "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"
                    ).fetchall()

                with closing(sqlite3.connect(":memory:")) as expected:
                    self._initialize_schema(expected)
                    # Compare every SQLite schema object, including internal
                    # autoindex rows whose SQL can be NULL. No wildcard can
                    # hide an extra user trigger/table during recovery.
                    if (schema(db) != schema(expected)
                            or db.execute("PRAGMA quick_check").fetchall() != [("ok",)]):
                        raise ValueError("Invalid synthetic forward drill account schema")

                saved_identity = db.execute("SELECT fingerprint,payload FROM named_account_identity").fetchone()
                saved_approval = db.execute("SELECT fingerprint,payload FROM account_approval").fetchone()
                identity_row = (digest(self.identity), canonical_json(self.identity))
                if saved_identity is None and saved_approval is None:
                    for table in ("control", "named_shadow_grant", "named_shadow_grant_revoked",
                                  "forward_timing_attempts", "forward_economic_attempts", "sessions"):
                        if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                            raise ValueError("Incomplete synthetic forward drill account is not empty")
                    approval = {**request, "approved_at": datetime.now(UTC).isoformat()}
                    db.execute("INSERT INTO named_account_identity VALUES (1,?,?)", identity_row)
                    db.execute("INSERT INTO account_approval VALUES (1,?,?)",
                               (digest([self.identity, approval]), canonical_json(approval)))
                else:
                    if saved_identity != identity_row or saved_approval is None:
                        raise ValueError("Synthetic forward drill identity or approval is incomplete")
                    approval = json.loads(saved_approval[1])
                    if (saved_approval != (digest([self.identity, approval]), canonical_json(approval))
                            or {k: approval.get(k) for k in request} != request):
                        raise ValueError("Synthetic forward drill already bound to an immutable account approval")
                current()
                checkpoint(approval)
                current()
            return approval
        finally:
            if handle is not None:
                os.close(handle)
            os.close(directory)

    def record_account_approval(self, approval, *, checkpoint=None):
        if not self._named_controls:
            raise ValueError("Account approval is only available for named synthetic accounts")
        fingerprint = digest([self.identity, approval])
        with self.open() as db, db:
            if self._forward_drill:
                self._begin_forward_drill_write(db)
            else:
                db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT fingerprint, payload FROM account_approval").fetchone()
            identity_row = (digest(self.identity), canonical_json(self.identity))
            if prior:
                if (prior != (fingerprint, canonical_json(approval)) or
                        db.execute("SELECT fingerprint, payload FROM named_account_identity").fetchone() != identity_row):
                    raise ValueError("Named account already bound to an immutable approval")
            else:
                db.execute("INSERT INTO named_account_identity VALUES (1, ?, ?)", identity_row)
                db.execute("INSERT INTO account_approval VALUES (1, ?, ?)", (fingerprint, canonical_json(approval)))
            if checkpoint:
                checkpoint()
        return approval

    def account_approval(self):
        if not self._named_controls or not self.path.is_file():
            raise ValueError("Unknown named account")
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            row = db.execute("SELECT fingerprint, payload FROM account_approval").fetchone()
        if row is None:
            raise ValueError("Missing account approval")
        approval = json.loads(row[1])
        if row[0] != digest([self.identity, approval]):
            raise ValueError("Named account identity or approval differs from recorded approval")
        return approval

    def _forward_timing_rows(self, db, approval):
        if db.execute("SELECT fingerprint, payload FROM account_approval").fetchone() != (
            digest([self.identity, approval]), canonical_json(approval)
        ):
            raise ValueError("Forward timing attempt differs from the original account approval")
        head, attempts = digest([self.identity, approval]), []
        for sequence, advance_id, fingerprint, payload in db.execute(
            "SELECT sequence, advance_id, fingerprint, payload FROM forward_timing_attempts ORDER BY sequence"
        ):
            row = json.loads(payload)
            if sequence != len(attempts) + 1 or row["advance_id"] != advance_id or digest([head, row]) != fingerprint:
                raise ValueError("Invalid immutable synthetic forward timing sequence")
            attempts.append(row)
            head = fingerprint
        return attempts, head

    def forward_timing_attempts(self, approval):
        if not self._forward_drill or not self.path.is_file():
            raise ValueError("Expected an independent synthetic forward drill account")
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            return self._forward_timing_rows(db, approval)[0]

    def record_synthetic_forward_timing(
        self, approval, *, advance_id, calendar, session, source_version, required, observations,
        scheduled_phase, job_at, checkpoint,
    ):
        """Record a pure invented timing rehearsal only, never a business/economic day."""
        if not self._forward_drill:
            raise ValueError("Timing rehearsal cannot write to another Shadow namespace")
        from prajna_core.contracts.schema import text
        from prajna_core.data.etf_shadow_forward_timing import classify_synthetic_forward_timing

        text(advance_id, "synthetic timing advance ID")
        binding = {"calendar": list(calendar), "session": session, "source_version": source_version,
                   "required": sorted(required)}
        requested = {**binding, "observations": observations, "scheduled_phase": scheduled_phase,
                     "job_at": job_at.isoformat()}
        request_id = digest(requested)
        with self.open() as db, db:
            self._begin_forward_drill_write(db)
            if db.execute("SELECT 1 FROM control WHERE paused=1").fetchone():
                raise ValueError("Synthetic forward drill account is paused")
            if db.execute("SELECT 1 FROM named_shadow_grant").fetchone():
                raise ValueError("Independent economic drill account cannot accept pure caller timing metadata")
            attempts, head = self._forward_timing_rows(db, approval)
            prior = None
            for row in attempts:
                if row["advance_id"] == advance_id:
                    if row["request_digest"] != request_id:
                        raise ValueError("Advance ID is already bound to another synthetic timing request")
                    checkpoint()
                    return row["result"]
                if row["binding"] != binding:
                    raise ValueError("Synthetic timing-only rehearsal cannot change its independent session or source")
                if row["result"]["decision_status"] == "missed":
                    prior = "missed"
            result = classify_synthetic_forward_timing(
                calendar=calendar, session=session, source_version=source_version, required=required,
                observations=observations, scheduled_phase=scheduled_phase, job_at=job_at, prior_status=prior,
            )
            # Only an exact historical advance ID may be replayed after a
            # later job. In particular, a recovery-only job cannot be followed
            # by a newly backdated decision from the previous trading day.
            if any(datetime.fromisoformat(result["job_at"]) < datetime.fromisoformat(row["result"]["job_at"])
                   for row in attempts):
                raise ValueError("Synthetic forward timing job clock regressed")
            if (result["scope"] != "synthetic_forward_timing_rehearsal_v1" or result["data_kind"] != "synthetic"
                    or any(result[key] is not False for key in ("actual_forward", "authority_granted",
                                                               "opening_eligibility_verified"))):
                raise ValueError("Synthetic forward timing classification cannot certify economic authority")
            record = {"advance_id": advance_id, "request_digest": request_id, "binding": binding, "result": result}
            db.execute("INSERT INTO forward_timing_attempts VALUES (?,?,?,?)",
                       (len(attempts) + 1, advance_id, digest([head, record]), canonical_json(record)))
            checkpoint()
        return result

    def record_named_data_grant(self, grant, *, approval, checkpoint=None):
        if self._forward_drill:
            raise ValueError("Separate forward drill Data grant path is not enabled")
        return self._record_account_data_grant(grant, approval=approval, checkpoint=checkpoint)

    def record_forward_drill_data_grant(self, grant, *, approval, expected_head, checkpoint):
        """Only independently issued synthetic forward drill data grants; never replay."""
        if (not self._forward_drill or grant.get("scope") != "named_shadow_forward_drill_data_grant_v1"
                or grant.get("purpose") != "synthetic_forward_drill_economic_rehearsal"
                or grant.get("mode") != "forward_drill" or grant.get("data_kind") != "synthetic"):
            raise ValueError("Expected independently authorized synthetic forward drill Data grant")
        return self._record_account_data_grant(grant, approval=approval, checkpoint=checkpoint, expected_head=expected_head)

    def _record_account_data_grant(self, grant, *, approval, checkpoint, expected_head=None):
        if not self._named_controls:
            raise ValueError("Expected named synthetic account authority")
        fingerprint = digest([self.identity, approval, grant])
        with self.open(initialize=not self._forward_drill) as db, db:
            if self._forward_drill:
                self._begin_forward_drill_write(db)
                last = db.execute("SELECT fingerprint FROM sessions ORDER BY day DESC LIMIT 1").fetchone()
                if (last[0] if last else digest(self.identity)) != expected_head:
                    raise ValueError("Forward drill account head changed before Data approval")
                if db.execute("SELECT 1 FROM forward_timing_attempts LIMIT 1").fetchone():
                    raise ValueError("Pure timing rehearsal account cannot be promoted to an economic drill")
            else:
                db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM named_shadow_grant_revoked").fetchone():
                raise ValueError("Named Shadow data grant has been revoked")
            if db.execute("SELECT fingerprint, payload FROM account_approval").fetchone() != (
                digest([self.identity, approval]), canonical_json(approval)
            ):
                raise ValueError("Grant differs from immutable account approval")
            if db.execute("SELECT 1 FROM control WHERE paused=1").fetchone():
                raise ValueError("Named Shadow account is paused")
            prior = db.execute("SELECT fingerprint, payload FROM named_shadow_grant").fetchone()
            if prior:
                original = json.loads(prior[1])
                if (prior[0] != digest([self.identity, approval, original])
                        or {k: v for k, v in original.items() if k != "approved_at"}
                        != {k: v for k, v in grant.items() if k != "approved_at"}):
                    raise ValueError("Named Shadow account already has an immutable data grant")
                if self._forward_drill:
                    checkpoint()
                return original
            db.execute("INSERT INTO named_shadow_grant VALUES (1, ?, ?)", (fingerprint, canonical_json(grant)))
            if checkpoint:
                checkpoint()
        return grant

    def named_data_grant(self, *, approval):
        if not self._named_controls or not self.path.is_file():
            raise ValueError("Unknown named Shadow account")
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            if db.execute("SELECT 1 FROM named_shadow_grant_revoked").fetchone():
                raise ValueError("Named Shadow data grant has been revoked")
            row = db.execute("SELECT fingerprint, payload FROM named_shadow_grant").fetchone()
        if row is None:
            raise ValueError("Independent named Shadow data authorization not recorded")
        grant = json.loads(row[1])
        if row[0] != digest([self.identity, approval, grant]):
            raise ValueError("Named Shadow grant differs from its immutable account approval")
        return grant

    def named_data_grant_status(self, *, approval):
        """Historical grant summary; not a current authorization decision."""
        if not self._named_controls or not self.path.is_file():
            raise ValueError("Unknown named Shadow account")
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            row = db.execute("SELECT fingerprint, payload FROM named_shadow_grant").fetchone()
            revoked = db.execute("SELECT payload FROM named_shadow_grant_revoked").fetchone()
        if row is None:
            return None
        grant = json.loads(row[1])
        if row[0] != digest([self.identity, approval, grant]):
            raise ValueError("Named Shadow grant differs from its immutable account approval")
        return {"grant": grant, "revocation": json.loads(revoked[0]) if revoked else None}

    def revoke_named_data_grant(self, grant_id, revocation, *, approval):
        if not self._named_controls:
            raise ValueError("Expected named synthetic account authority")
        with self.open() as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT fingerprint, payload FROM account_approval").fetchone() != (
                digest([self.identity, approval]), canonical_json(approval)
            ):
                raise ValueError("Revocation differs from the stored immutable account approval")
            row = db.execute("SELECT fingerprint, payload FROM named_shadow_grant").fetchone()
            if (row is None or row[0] != digest([self.identity, approval, json.loads(row[1])])
                    or json.loads(row[1])["data_authorization_id"] != grant_id):
                raise ValueError("Unknown named Shadow data authorization")
            db.execute("INSERT OR IGNORE INTO named_shadow_grant_revoked VALUES (1, ?)",
                       (canonical_json(revocation),))

    def is_paused(self):
        if not self._rehearsal_controls or not self.path.exists():
            return False
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            return bool(db.execute("SELECT 1 FROM control WHERE singleton=1 AND paused=1").fetchone())

    def set_paused(self, paused):
        if not self._rehearsal_controls:
            raise ValueError("Pause controls not installed for admitted accounts")
        if not isinstance(paused, bool):
            raise ValueError("Expected a boolean Shadow pause state")
        with self.open() as db, db:
            db.execute("INSERT INTO control VALUES (1, ?) ON CONFLICT(singleton) DO UPDATE SET paused=excluded.paused",
                       (int(paused),))
        return paused

    def set_forward_drill_paused(self, paused, *, approval, checkpoint):
        """Apply a drill control only under the same live account approval and release lease."""
        if not self._forward_drill or not isinstance(paused, bool):
            raise ValueError("Expected a boolean synthetic forward drill pause state")
        with self.open() as db, db:
            self._begin_forward_drill_write(db)
            if db.execute("SELECT fingerprint, payload FROM account_approval").fetchone() != (
                digest([self.identity, approval]), canonical_json(approval)
            ):
                raise ValueError("Forward drill control differs from immutable account approval")
            db.execute("INSERT INTO control VALUES (1, ?) ON CONFLICT(singleton) DO UPDATE SET paused=excluded.paused",
                       (int(paused),))
            checkpoint()
        return paused

    def _drill_authority(self, db, *, staged=None):
        bound = db.execute("SELECT fingerprint,payload FROM named_account_identity").fetchone()
        if bound != (digest(self.identity), canonical_json(self.identity)):
            raise ValueError("Synthetic forward drill identity differs from its actual account")
        row = db.execute("SELECT fingerprint,payload FROM account_approval").fetchone()
        if row is None:
            raise ValueError("Missing account approval")
        approval = json.loads(row[1])
        if row != (digest([self.identity, approval]), canonical_json(approval)):
            raise ValueError("Synthetic forward drill approval differs from the actual account")
        grant_row = db.execute("SELECT fingerprint,payload FROM named_shadow_grant").fetchone()
        grant = json.loads(grant_row[1]) if grant_row else None
        if grant_row and grant_row != (digest([self.identity, approval, grant]), canonical_json(grant)):
            raise ValueError("Invalid immutable synthetic forward drill Data grant")
        paused = bool(db.execute("SELECT 1 FROM control WHERE paused=1").fetchone())
        revocation_row = db.execute("SELECT payload FROM named_shadow_grant_revoked").fetchone()
        revocation = json.loads(revocation_row[0]) if revocation_row else None
        revoked = revocation is not None
        dates, head = [], digest(self.identity)
        seen_staged_day = False
        for date, fingerprint, payload in db.execute("SELECT * FROM sessions ORDER BY day"):
            item = json.loads(payload)
            if item["date"] != date or digest([head, item]) != fingerprint:
                raise ValueError("Invalid synthetic forward economic ledger chain")
            if staged and date == staged["date"]:
                if staged["status"] != "committed" or item != staged["session"]:
                    raise ValueError("Unexpected staged synthetic forward session")
                seen_staged_day = True
                continue
            dates.append(date)
            head = fingerprint
        missed, attempts, seen_staged_attempt = False, [], False
        for date, advance_id, fingerprint, payload in db.execute("SELECT * FROM forward_economic_attempts ORDER BY day"):
            attempt = json.loads(payload)
            if (attempt["date"] != date or attempt["advance_id"] != advance_id
                    or fingerprint != digest([self.identity, approval, attempt])):
                raise ValueError("Invalid immutable synthetic forward economic attempt")
            if staged and date == staged["date"]:
                if attempt != staged:
                    raise ValueError("Unexpected staged synthetic forward economic attempt")
                seen_staged_attempt = True
                continue
            if missed:
                raise ValueError("Synthetic forward economic attempt after terminal missed day")
            missed = attempt["status"] == "missed"
            attempts.append(attempt)
        if staged and (not seen_staged_attempt or seen_staged_day != (staged["status"] == "committed")):
            raise ValueError("Synthetic forward economic staged records disappeared")
        if dates != [item["date"] for item in attempts if item["status"] == "committed"]:
            raise ValueError("Synthetic forward account sessions differ from immutable economic attempts")
        return {"approval": approval, "paused": paused, "revoked": revoked, "revocation": revocation, "grant": grant,
                "dates": tuple(dates), "head": head, "missed": missed, "attempts": attempts}

    def forward_drill_authority(self):
        """Actual current account state, excluding this transaction's own staged row only."""
        if not self._forward_drill or not self.path.is_file():
            raise ValueError("Unknown synthetic forward drill account")
        active = _ACTIVE_DRILL_TRANSACTION.get()
        if active is not None:
            db, path, physical, identity, thread, staged, live = active
            stat_result = self.path.lstat()
            if (not live or thread != get_ident() or path != self.path or physical != (stat_result.st_dev, stat_result.st_ino)
                    or not stat.S_ISREG(stat_result.st_mode) or stat_result.st_nlink != 1
                    or stat_result.st_uid != os.geteuid() or identity != digest(self.identity) or not db.in_transaction):
                raise ValueError("Active drill checkpoint identity or transaction differs")
            return self._drill_authority(db, staged=staged)
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            db.execute("BEGIN")
            return self._drill_authority(db)

    def commit_forward_drill_attempt(self, prior, attempt, *, approval, checkpoint):
        """One independently authorized synthetic economic result, or terminal missed with no session."""
        if not self._forward_drill or _ACTIVE_DRILL_TRANSACTION.get() is not None:
            raise ValueError("Expected an independent synthetic forward drill account transaction")
        if (attempt.get("status") not in ("committed", "missed") or attempt.get("actual_forward") is not False
                or attempt.get("data_kind") != "synthetic" or attempt["authority"]["prior_head"] != prior):
            raise ValueError("Synthetic forward economic attempt scope or prefix differs")
        with self.open(initialize=False) as db, db:
            self._begin_forward_drill_write(db)
            current = self._drill_authority(db)
            grant = current["grant"]
            if (current["approval"] != approval or current["paused"] or current["revoked"] or current["missed"]
                    or grant is None or current["head"] != prior
                    or db.execute("SELECT 1 FROM forward_timing_attempts LIMIT 1").fetchone()):
                raise ValueError("Synthetic forward economic authority or prefix is no longer current")
            if (grant.get("scope") != "named_shadow_forward_drill_data_grant_v1"
                    or grant["data_authorization_id"] != attempt["authority"]["data_authorization_id"]
                    or grant["source_digest"] != attempt["authority"]["source_digest"]):
                raise ValueError("Synthetic forward attempt differs from independent Data grant")
            index = grant["warmup_sessions"] + len(current["dates"])
            if (index >= len(grant["calendar"]) or attempt["date"] != grant["calendar"][index]
                    or any(row["advance_id"] == attempt["advance_id"] for row in current["attempts"])):
                raise ValueError("Synthetic forward attempt differs from exact next date or advance ID")
            if attempt["status"] == "committed":
                session = attempt["session"]
                if (session["date"] != attempt["date"] or session["snapshot"]["date"] != attempt["date"]
                        or session["advance_id"] != attempt["advance_id"] or session["authority"] != attempt["authority"]):
                    raise ValueError("Synthetic forward session differs from its economic attempt")
                db.execute("INSERT INTO sessions VALUES (?,?,?)",
                           (attempt["date"], digest([prior, session]), canonical_json(session)))
            elif attempt["session"] is not None:
                raise ValueError("Missed synthetic forward day cannot create an economic session")
            db.execute("INSERT INTO forward_economic_attempts VALUES (?,?,?,?)",
                       (attempt["date"], attempt["advance_id"], digest([self.identity, approval, attempt]),
                        canonical_json(attempt)))
            physical = self.path.stat()
            live = [True]
            token = _ACTIVE_DRILL_TRANSACTION.set(
                (db, self.path, (physical.st_dev, physical.st_ino), digest(self.identity), get_ident(), attempt, live)
            )
            try:
                checkpoint()
            finally:
                live.clear()
                _ACTIVE_DRILL_TRANSACTION.reset(token)
        return attempt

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
            if self._named_controls:
                raise ValueError("Named account advancement requires an independent Shadow data authorization")
            if self._rehearsal_controls and db.execute("SELECT 1 FROM control WHERE paused=1").fetchone():
                raise ValueError("Shadow account is paused; no day committed")
            last = db.execute("SELECT day, fingerprint FROM sessions ORDER BY day DESC LIMIT 1").fetchone()
            if (last and row["date"] <= last[0]) or (last[1] if last else digest(self.identity)) != prior:
                raise ValueError("Another Shadow update committed; retry from the current ledger")
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (row["date"], fingerprint, canonical_json(row)))
        return fingerprint

    def commit_named_session(self, prior, row, *, approval, checkpoint):
        """Commit one three-book row while the independent Data context is held.

        This is a trusted operator seam. Do not expose the checkpoint as a
        caller-provided command-line value. A final failing check rolls back.
        """
        if self._forward_drill:
            raise ValueError("Separate forward drill daily commit path is not enabled")
        if not self._named_controls:
            raise ValueError("Named session cannot be added to another ledger namespace")
        if row["authority"]["prior_head"] != prior or row["snapshot"]["date"] != row["date"]:
            raise ValueError("Named session differs from its verified daily prefix")
        fingerprint = digest([prior, row])
        with self.open() as db, db:
            db.execute("PRAGMA cache_spill=OFF")
            db.execute("BEGIN IMMEDIATE")
            bound = db.execute("SELECT fingerprint, payload FROM account_approval").fetchone()
            if bound != (digest([self.identity, approval]), canonical_json(approval)):
                raise ValueError("Named session does not match the immutable account approval")
            if db.execute("SELECT 1 FROM control WHERE paused=1").fetchone():
                raise ValueError("Named Shadow account is paused; no day committed")
            if db.execute("SELECT 1 FROM named_shadow_grant_revoked").fetchone():
                raise ValueError("Named Shadow data grant has been revoked")
            data_grant = db.execute("SELECT fingerprint, payload FROM named_shadow_grant").fetchone()
            if not data_grant or data_grant[0] != digest([self.identity, approval, json.loads(data_grant[1])]):
                raise ValueError("Independent Shadow data grant required before commit")
            grant = json.loads(data_grant[1])
            if (grant["data_authorization_id"] != row["authority"]["data_authorization_id"]
                    or grant["source_digest"] != row["authority"]["source_digest"]):
                raise ValueError("Session differs from the admitted Shadow data grant")
            last = db.execute("SELECT day, fingerprint FROM sessions ORDER BY day DESC LIMIT 1").fetchone()
            if (last and row["date"] <= last[0]) or (last[1] if last else digest(self.identity)) != prior:
                raise ValueError("Another Shadow update committed; retry from the current ledger")
            db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (row["date"], fingerprint, canonical_json(row)))
            # Data/source locks remain held. Read-only verifier sees the
            # previous committed account head until this transaction commits.
            checkpoint()
        return fingerprint
