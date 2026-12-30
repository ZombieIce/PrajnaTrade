"""Append-only, atomic daily records for admitted releases or separate synthetic engineering fixtures."""

import fcntl
import json
import os
import re
import sqlite3
import stat
from contextlib import ExitStack, closing, contextmanager, nullcontext
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from datetime import time as wall_time
from pathlib import Path
from threading import get_ident
from zoneinfo import ZoneInfo

from prajna_core.adapters.observed_replay import IncompleteClosingValuation
from prajna_core.contracts.schema import canonical_json, digest, session, sha256_text, text
from prajna_core.data.etf_forward_day_availability import ForwardPhaseAvailability, checked_facts
from prajna_core.data.etf_forward_phase_state import checked_phase_state
from prajna_core.data.etf_portfolio import run_shadow_forward_closing, run_shadow_forward_opening
from prajna_core.data.etf_real_forward_source import open_verified_real_forward_source_lease
from prajna_core.data.etf_synthetic_phase_data import open_synthetic_phase_data_lease
from prajna_core.data.etf_synthetic_phase_source import (
    SyntheticClosingUnavailable,
    SyntheticPhaseInputUnavailable,
    open_synthetic_phase_source_lease,
    require_live_synthetic_phase_source_checkpoint,
)
from prajna_core.governance import named_validation
from prajna_core.market.pit import observed_signal_cutoff, session_cutoff
from prajna_core.workspace.storage import open_existing_directory

from .forward_drill_identity import forward_drill_identity
from .forward_release import open_real_forward_economic_release, open_real_forward_release
from .ledger_path import shadow_ledger_path
from .ledger_schema import (
    forward_drill_phase_activated,
    initialize_shadow_ledger_schema,
    require_forward_drill_schema,
)
from .named_daily import project_accounts
from .named_release import open_shadow_release_lease, restore_shadow_package
from .pending_forward_authority import (
    FORWARD_DATA_PURPOSE,
    WARMUP_DATA_PURPOSE,
    check_pending_account_approval,
    check_pending_data_grant_context,
    check_pending_data_grant_record,
    check_pending_opening_context,
    pending_account_id,
    pending_account_identity,
    register_pending_data_grant_stage,
    register_pending_opening_stage,
)
from .real_forward_economics import real_forward_closing_economics, real_forward_opening_economics
from .real_forward_phase_records import (
    build_real_activation,
    build_real_closing_record,
    build_real_opening_record,
    check_real_activation,
    read_real_phase_records,
    real_phase_state,
    real_session_row,
)
from .synthetic_phase_read_storage import (
    read_bound_drill_phase_activated,
    read_bound_synthetic_phase_account,
    read_drill_authority,
    read_synthetic_phase_authority,
)
from .synthetic_phase_records import (
    ACTIVATION_PURPOSE,
    ACTIVATION_SCOPE,
    CLOSING_PURPOSE,
    GRANT_SCOPE,
    HISTORY_PURPOSE,
    OPENING_PURPOSE,
    PHASE_PURPOSES,
    check_phase_account_approval,
    check_phase_grant,
    check_phase_grant_group,
    check_phase_purpose,
    check_synthetic_phase_state,
)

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
    def for_price_sample(cls, data, identity):
        """Isolated starting holdings, never a release or an actual forward account."""
        if (identity.get("mode") != "sample_marks" or identity.get("strategy_id") != "dashboard_fixed"
                or identity.get("data_kind") not in ("real", "synthetic") or "release_id" in identity):
            raise ValueError("Expected a price-only sample journal")
        ledger = cls.__new__(cls)
        ledger._open_namespace(data, identity, "shadow_price_samples", identity["fixture_key"])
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
    def for_pending_forward_account(cls, data, identity, *, create=False):
        """Real named account setup only; no Data grant, execution or scheduler."""
        if (identity.get("data_kind"), identity.get("mode"), identity.get("scope")) != (
                "real", "forward", "named_real_pending_forward_account_v1"):
            raise ValueError("Only a separate real pending forward account is supported")
        ledger = cls.__new__(cls)
        ledger._open_namespace(data, identity, "shadow_named_forward_accounts", "authority", create=create,
                               owner=identity["account_id"])
        if not create and not ledger.path.is_file():
            raise ValueError("Unknown pending forward account")
        return ledger

    @classmethod
    def for_pending_forward_retirement(cls, data, account_id):
        """Check private stored identity for narrowing even after release/approval expiry."""
        if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", account_id):
            raise ValueError("Invalid pending forward account ID")
        ledger = cls.for_pending_forward_account(data, {
            "strategy_id": "retirement", "account_id": account_id, "mode": "forward",
            "data_kind": "real", "scope": "named_real_pending_forward_account_v1",
        })
        with ledger._exclusive_account_storage(create=False, label="pending real forward", read_only=True) as (db, _):
            row = db.execute("SELECT fingerprint,payload FROM pending_forward_identity").fetchone()
            if row is None:
                raise ValueError("Missing pending forward account identity")
            identity = json.loads(row[1])
            if (not isinstance(identity, dict) or row != (digest(identity), canonical_json(identity))
                    or (identity.get("account_id"), identity.get("scope"), identity.get("data_kind"), identity.get("mode"))
                    != (account_id, "named_real_pending_forward_account_v1", "real", "forward")):
                raise ValueError("Invalid pending forward account identity")
            ledger.identity = identity
            ledger._pending_authority(db)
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
            require_forward_drill_schema(db)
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
        self._pending_real = namespace == "shadow_named_forward_accounts"
        self._named_controls = namespace in ("shadow_named_accounts", "shadow_named_forward_drills")
        self._rehearsal_controls = namespace in ("shadow_rehearsals", "shadow_named_accounts", "shadow_named_forward_drills")
        self._data = data.resolve(strict=True)
        self.path = shadow_ledger_path(self._data, identity, namespace, key, create=create, owner=owner)

    @contextmanager
    def open(self, *, initialize=True):
        if self._pending_real:
            raise ValueError("Real pending account raw connection is unavailable; use the checked account opening owner")
        if getattr(self, "_delayed", False):
            raise ValueError("Delayed account raw connection is unavailable; use the checked account opening owner")
        created = False
        if self._forward_drill and initialize and not self.path.exists():
            # Only an atomically new independent file can receive the new schema.
            # A pre-existing old, empty, incomplete or replaced file is never repaired.
            try:
                handle = os.open(self.path, os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                os.close(handle)
                created = True
        connection = (sqlite3.connect(self.path, timeout=30) if initialize and not self._forward_drill
                      else sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=30))
        with closing(connection) as db:
            db.execute("PRAGMA recursive_triggers=ON")
            if initialize:
                if self._forward_drill and not created:
                    require_forward_drill_schema(db)
                else:
                    self._initialize_schema(db)
            yield db

    def _initialize_schema(self, db):
        initialize_shadow_ledger_schema(db, pending_real=self._pending_real, rehearsal_controls=self._rehearsal_controls,
                                        named_controls=self._named_controls, forward_drill=self._forward_drill)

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

    def _begin_pending_forward_write(self, db):
        if not (self._pending_real or getattr(self, "_delayed", False)) or db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise ValueError("Pending real forward publication requires DELETE journal mode")
        db.execute("BEGIN EXCLUSIVE")
        if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise ValueError("Pending real forward journal mode changed")
        db.execute("PRAGMA busy_timeout=0")

    @contextmanager
    def _exclusive_account_storage(self, *, create, label, staged=False, read_only=False):
        """Bind private storage; only the private real owner may open its connection."""
        pending_storage = self._pending_real or getattr(self, "_delayed", False)
        if not (self._forward_drill or pending_storage):
            raise ValueError("Expected an independent bound named account")
        if read_only and (not pending_storage or create or staged):
            raise ValueError("Read-only real account inspection cannot create or stage storage")
        directory = open_existing_directory(self.path.parent)
        handle = None
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            info = os.fstat(directory)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ValueError(f"Unsafe {label} account directory")

            def private_file(item):
                return stat.S_ISREG(item.st_mode) and item.st_uid == os.geteuid() and item.st_nlink == 1

            def inode(item):
                return item.st_dev, item.st_ino

            # Open only a direct owner-managed file, relative to the locked
            # directory. An absent file is reserved atomically, not recreated
            # by an unbound SQLite pathname open.
            flags = (os.O_RDONLY if read_only else os.O_RDWR) | os.O_NOFOLLOW
            created = False
            try:
                try:
                    handle = os.open(self.path.name, flags, dir_fd=directory)
                except FileNotFoundError:
                    if not create:
                        raise ValueError(f"Unknown {label} account") from None
                    handle = os.open(self.path.name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
                    created = True
            except OSError as error:
                raise ValueError(f"Unsafe {label} account file") from error
            anchor = os.fstat(handle)
            if not private_file(anchor):
                raise ValueError(f"Unsafe {label} account file")

            def current():
                actual = open_existing_directory(self.path.parent)
                try:
                    if inode(os.fstat(actual)) != inode(info):
                        raise ValueError(f"Unsafe {label} account directory changed")
                    observed = os.stat(self.path.name, dir_fd=directory, follow_symlinks=False)
                    held = os.fstat(handle)
                    if (not private_file(observed) or not private_file(held)
                            or inode(observed) != inode(anchor) or inode(held) != inode(anchor)):
                        raise ValueError(f"Unsafe {label} account file changed")
                    for name in os.listdir(directory):
                        if name.startswith(self.path.name) and not private_file(
                            os.stat(name, dir_fd=directory, follow_symlinks=False)
                        ):
                            raise ValueError(f"Unsafe {label} account file or journal")
                finally:
                    os.close(actual)

            current()
            # Real account connections never cross the public open() API.
            # This private owner context has already bound the physical file.
            mode = "ro" if read_only else "rw"
            connection = (closing(sqlite3.connect(self.path.as_uri() + f"?mode={mode}", uri=True, timeout=30))
                          if pending_storage else self.open(initialize=False))
            with connection as db, (nullcontext() if staged else db):
                if pending_storage:
                    db.execute("PRAGMA recursive_triggers=ON")
                if read_only:
                    db.execute("PRAGMA query_only=ON")
                current()
                recover_empty_pending = (pending_storage and create and not created
                                         and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                                         and db.execute("PRAGMA quick_check").fetchall() == [("ok",)])
                if created or recover_empty_pending:
                    if pending_storage and db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                        raise ValueError("Pending real forward publication requires DELETE journal mode")
                    self._initialize_schema(db)
                if self._forward_drill:
                    self._begin_forward_drill_write(db)
                elif read_only:
                    if db.execute("PRAGMA journal_mode").fetchone() != ("delete",):
                        raise ValueError("Pending real forward inspection requires DELETE journal mode")
                    db.execute("BEGIN")
                else:
                    self._begin_pending_forward_write(db)
                current()

                def schema(conn):
                    return conn.execute(
                        "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"
                    ).fetchall()

                if self._forward_drill:
                    try:
                        require_forward_drill_schema(db)
                    except ValueError as error:
                        raise ValueError(f"Invalid {label} account schema; a new independent account is required, original unchanged") from error
                    if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                        raise ValueError(f"Invalid {label} account schema")
                else:
                    with closing(sqlite3.connect(":memory:")) as expected:
                        self._initialize_schema(expected)
                        # Compare every SQLite schema object, including internal
                        # autoindex rows whose SQL can be NULL. No wildcard can
                        # hide an extra user trigger/table during recovery.
                        if (schema(db) != schema(expected)
                                or db.execute("PRAGMA quick_check").fetchall() != [("ok",)]):
                            raise ValueError(f"Invalid {label} account schema")

                if staged:
                    try:
                        yield db, current, directory, handle
                    finally:
                        # The A finalizer alone commits. On every unfinalized
                        # or interrupted exit, close the staged transaction.
                        if db.in_transaction:
                            db.rollback()
                else:
                    yield db, current
                    current()
        finally:
            if handle is not None:
                os.close(handle)
            os.close(directory)

    def record_forward_drill_opening(self, request, *, checkpoint):
        """Atomic first opening or exact idempotent re-open; recover a rolled-back empty schema."""
        if not self._forward_drill:
            raise ValueError("Expected an independent synthetic forward drill account")
        with self._exclusive_account_storage(create=True, label="synthetic forward drill") as (db, current):
            saved_identity = db.execute("SELECT fingerprint,payload FROM named_account_identity").fetchone()
            saved_approval = db.execute("SELECT fingerprint,payload FROM account_approval").fetchone()
            identity_row = (digest(self.identity), canonical_json(self.identity))
            if saved_identity is None and saved_approval is None:
                tables = ["control", "named_shadow_grant", "named_shadow_grant_revoked",
                          "forward_timing_attempts", "forward_economic_attempts", "sessions"]
                tables.extend(("synthetic_phase_data_grants", "synthetic_phase_data_revocations",
                               "synthetic_phase_activation", "synthetic_phase_openings"))
                for table in tables:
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

    def _pending_authority(self, db, *, allow_empty=False):
        identity_row = db.execute("SELECT fingerprint,payload FROM pending_forward_identity").fetchone()
        approval_row = db.execute("SELECT fingerprint,payload FROM pending_forward_approval").fetchone()
        revoked_row = db.execute("SELECT fingerprint,payload FROM pending_forward_revocation").fetchone()
        if identity_row is None and approval_row is None and revoked_row is None and allow_empty:
            if (db.execute("SELECT 1 FROM pending_forward_data_grants LIMIT 1").fetchone()
                    or db.execute("SELECT 1 FROM pending_forward_data_revoked LIMIT 1").fetchone()
                    or any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in
                           ("real_forward_activation", "real_forward_openings", "real_forward_closings", "sessions"))):
                raise ValueError("Incomplete pending forward account has Data or phase records")
            return None, None
        if identity_row != (digest(self.identity), canonical_json(self.identity)) or approval_row is None:
            raise ValueError("Missing or mismatched pending forward account identity or approval")
        approval = json.loads(approval_row[1])
        if not isinstance(approval, dict) or approval_row != (digest([self.identity, approval]), canonical_json(approval)):
            raise ValueError("Invalid pending forward account approval binding")
        revoked = json.loads(revoked_row[1]) if revoked_row else None
        if revoked_row and (not isinstance(revoked, dict) or revoked_row != (
                digest([self.identity, approval, revoked]), canonical_json(revoked))):
            raise ValueError("Invalid pending forward account revocation binding")
        read_real_phase_records(db, self.identity, approval)
        return approval, revoked

    def record_pending_forward_opening(self, request):
        """Prepare a context-managed account stage; the typed A finalizer owns commit."""
        if not self._pending_real:
            raise ValueError("Expected a separate pending real forward account")
        check_pending_opening_context(self.identity, self.path, request)
        return self._stage_pending_forward_opening(request)

    @contextmanager
    def _stage_pending_forward_opening(self, request):
        check_pending_opening_context(self.identity, self.path, request)
        with self._exclusive_account_storage(create=True, label="pending real forward", staged=True) as (
                db, current, directory, handle):
            approval, revoked = self._pending_authority(db, allow_empty=True)
            if db.execute("SELECT 1 FROM real_forward_activation").fetchone():
                raise ValueError("Real account is already activated; use account report")
            if revoked is not None:
                raise ValueError("Pending forward account approval is revoked")
            if approval is None:
                approval = {**request, "approved_at": datetime.now(UTC).isoformat()}
                db.execute("INSERT INTO pending_forward_identity VALUES (1,?,?)",
                           (digest(self.identity), canonical_json(self.identity)))
                db.execute("INSERT INTO pending_forward_approval VALUES (1,?,?)",
                           (digest([self.identity, approval]), canonical_json(approval)))
            elif {k: approval.get(k) for k in request} != request:
                raise ValueError("Pending forward account is already bound to an immutable approval")
            current()
            register_pending_opening_stage(
                self.identity, self.path, request, approval, db=db, directory=directory, handle=handle,
            )
            yield approval

    def pending_forward_authority(self, *, checkpoint):
        if not self._pending_real:
            raise ValueError("Expected a separate pending real forward account")
        with self._exclusive_account_storage(create=False, label="pending real forward", read_only=True) as (db, current):
            approval, revoked = self._pending_authority(db)
            if revoked is not None:
                raise ValueError("Pending forward account approval is revoked")
            current()
            checkpoint(approval)
        return approval

    def revoke_pending_forward(self, request, *, checkpoint):
        if not self._pending_real:
            raise ValueError("Expected a separate pending real forward account")
        with self._exclusive_account_storage(create=False, label="pending real forward") as (db, current):
            approval, revoked = self._pending_authority(db)
            if revoked is None:
                revoked = {**request, "revoked_at": datetime.now(UTC).isoformat(), "approval_id": approval["id"]}
                db.execute("INSERT INTO pending_forward_revocation VALUES (1,?,?)",
                           (digest([self.identity, approval, revoked]), canonical_json(revoked)))
            elif {k: revoked.get(k) for k in request} != request:
                raise ValueError("Pending forward account already revoked with a different request")
            current()
            checkpoint(approval)
        return revoked

    def _real_data_record(self, db, approval, purpose, authorization_id, *, allow_absent=False):
        row = db.execute("SELECT purpose,fingerprint,payload FROM pending_forward_data_grants "
                         "WHERE authorization_id=?", (authorization_id,)).fetchone()
        revoked = db.execute("SELECT fingerprint,payload FROM pending_forward_data_revoked "
                             "WHERE authorization_id=?", (authorization_id,)).fetchone()
        if row is None and revoked is None and allow_absent:
            return None, None
        if row is None or row[0] != purpose:
            raise ValueError("Missing or mismatched independent pending Data grant")
        record = json.loads(row[2])
        if (not isinstance(record, dict) or row[1:] != (digest([self.identity, approval, record]), canonical_json(record))
                or record["grant"]["data_authorization_id"] != authorization_id or record["grant"]["purpose"] != purpose):
            raise ValueError("Invalid pending Data grant identity or payload")
        revocation = json.loads(revoked[1]) if revoked else None
        if revoked and (not isinstance(revocation, dict) or revoked != (
                digest([self.identity, approval, record, revocation]), canonical_json(revocation))):
            raise ValueError("Invalid pending Data grant revocation binding")
        return record, revocation

    def record_pending_forward_data_grant(self, request):
        """Stage an immutable Data approval on the actual existing pending account only."""
        if not self._pending_real:
            raise ValueError("Expected exact pending real account for independent Data grant")
        check_pending_data_grant_context(self.identity, self.path, request)
        return self._stage_pending_forward_data_grant(request)

    @contextmanager
    def _stage_pending_forward_data_grant(self, request):
        check_pending_data_grant_context(self.identity, self.path, request)
        with self._exclusive_account_storage(create=False, label="pending real forward", staged=True) as (
                db, current, directory, handle):
            approval, account_revocation = self._pending_authority(db)
            if account_revocation is not None:
                raise ValueError("Pending forward account approval is revoked")
            grant = request["grant"]
            purpose, authorization_id = grant["purpose"], grant["data_authorization_id"]
            record, revocation = self._real_data_record(db, approval, purpose, authorization_id, allow_absent=True)
            if revocation is not None:
                raise ValueError("Independent pending Data grant is revoked")
            if record is None:
                record = {**request, "grant": {**grant, "approved_at": datetime.now(UTC).isoformat()}}
                db.execute("INSERT INTO pending_forward_data_grants VALUES (?,?,?,?)",
                           (authorization_id, purpose, digest([self.identity, approval, record]), canonical_json(record)))
            elif {**record, "grant": {k: v for k, v in record["grant"].items() if k != "approved_at"}} != request:
                raise ValueError("Pending Data authorization already binds another exact source or scope")
            current()
            register_pending_data_grant_stage(
                self.identity, self.path, request, approval, record, db=db, directory=directory, handle=handle,
            )
            yield record

    def pending_forward_data_authority(self, purpose, authorization_id, *, checkpoint):
        if not self._pending_real:
            raise ValueError("Expected exact pending real account for independent Data grant")
        with self._exclusive_account_storage(create=False, label="pending real forward", read_only=True) as (db, current):
            approval, account_revocation = self._pending_authority(db)
            if account_revocation is not None:
                raise ValueError("Pending forward account approval is revoked")
            record, revocation = self._real_data_record(db, approval, purpose, authorization_id)
            if revocation is not None:
                raise ValueError("Independent pending Data grant is revoked")
            current()
            checkpoint(approval, record)
        return approval, record

    def real_forward_phase_authority(self, roots, *, checkpoint):
        """Read actual bound real phase records and current approved sources, never market bodies."""
        if not self._pending_real:
            raise ValueError("Expected the separate real forward account")
        with self._exclusive_account_storage(create=False, label="pending real forward", read_only=True) as (db, current):
            approval, revoked = self._pending_authority(db)
            if revoked is not None:
                raise ValueError("Pending forward account approval is revoked")
            state = read_real_phase_records(db, self.identity, approval)
            check_pending_account_approval(roots, self.identity, approval)
            grants = {}
            activation = state["activation"]
            if activation is not None:
                for purpose, prefix in ((WARMUP_DATA_PURPOSE, "history"), (FORWARD_DATA_PURPOSE, "forward")):
                    record, retired = self._real_data_record(db, approval, purpose, activation[f"{prefix}_authorization_id"])
                    check_pending_data_grant_record(roots, self.identity, approval, record)
                    if (retired is not None or digest(record["grant"]) != activation[f"{prefix}_grant_digest"]
                            or digest(record["source"]) != activation[f"{prefix}_source_digest"]):
                        raise ValueError("Real activation has revoked or mismatched data grant")
                    grants[purpose] = record
                check_real_activation(self.identity, approval, grants[WARMUP_DATA_PURPOSE],
                                      grants[FORWARD_DATA_PURPOSE], activation)
            current()
            checkpoint()
            return approval, state, grants

    def revoke_pending_forward_data_grant(self, purpose, authorization_id, request, *, checkpoint):
        if not self._pending_real:
            raise ValueError("Expected exact pending real account to revoke Data grant")
        with self._exclusive_account_storage(create=False, label="pending real forward") as (db, current):
            approval, _ = self._pending_authority(db)
            record, revoked = self._real_data_record(db, approval, purpose, authorization_id)
            if revoked is None:
                revoked = {**request, "revoked_at": datetime.now(UTC).isoformat(),
                           "data_authorization_id": authorization_id, "purpose": purpose}
                db.execute("INSERT INTO pending_forward_data_revoked VALUES (?,?,?)",
                           (authorization_id, digest([self.identity, approval, record, revoked]), canonical_json(revoked)))
            elif {k: revoked.get(k) for k in request} != request:
                raise ValueError("Independent pending Data grant already revoked by another request")
            current()
            checkpoint(approval)
        return revoked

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
            if self._forward_drill:
                require_forward_drill_schema(db)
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
            if self._forward_drill:
                require_forward_drill_schema(db)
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
            if forward_drill_phase_activated(db):
                raise ValueError("Activated synthetic phase account cannot use the old timing writer")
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
        if self._pending_real:
            raise ValueError("Pending real forward account cannot receive a synthetic Data grant")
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
                if forward_drill_phase_activated(db):
                    raise ValueError("Activated synthetic phase account cannot change old whole-day Data approval")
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
            if self._forward_drill:
                require_forward_drill_schema(db)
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
            if self._forward_drill:
                require_forward_drill_schema(db)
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
            if self._forward_drill:
                require_forward_drill_schema(db)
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
        return read_drill_authority(db, self.identity, staged=staged)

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
            if self._forward_drill:
                require_forward_drill_schema(db)
            db.execute("BEGIN")
            return self._drill_authority(db)

    def _synthetic_phase_authority(self, db):
        if not self._forward_drill:
            raise ValueError("Expected isolated synthetic phase account")
        return read_synthetic_phase_authority(db, self.identity)

    def synthetic_phase_authority(self):
        """Read the one isolated ledger's immutable phase records, no market reads."""
        if not self._forward_drill or not self.path.is_file():
            raise ValueError("Expected an existing synthetic forward drill account")
        return read_bound_synthetic_phase_account(self._data, self.identity)

    def synthetic_phase_activated(self):
        """Read a complete current synthetic account without creating or repairing schema."""
        if not self._forward_drill:
            raise ValueError("Expected independent synthetic account")
        return read_bound_drill_phase_activated(self._data, self.identity)

    @contextmanager
    def _stage_synthetic_phase_record(self, kind, request):
        """Stage only the live A/independent-source transaction, never return a commit callback."""
        if not self._forward_drill:
            raise ValueError("Real and ordinary accounts cannot stage synthetic phase records")
        roots = _check_phase_write_context(self.identity, self.path, kind, request)
        with self._exclusive_account_storage(create=False, label="synthetic phase", staged=True) as (
                db, storage_check, _, _,
        ):
            current = self._synthetic_phase_authority(db)
            approval = current["approval"]
            if digest(current) != request["prior_state_digest"]:
                raise ValueError("Synthetic phase account changed before staging")
            if kind != "revoke" and (current["paused"] or current["revoked"] or current["missed"]
                                      or current["timing_count"] or (current["grant"] is not None and not current["dates"])):
                raise ValueError("Synthetic phase account is not current")
            record = request["record"]
            fingerprint = digest([self.identity, approval, record])
            payload = canonical_json(record)
            terminal = record.get("scope") == "named_synthetic_phase_terminal_record_v1"
            if terminal:
                if kind not in ("opening", "closing") or _ACTIVE_DAILY_CHECK.get() is None:
                    raise ValueError("Synthetic terminal requires actual current daily phase custody")
                attempt = record["attempt"]
                if attempt.get("status") != "missed" or attempt.get("session") is not None or attempt["date"] != record["day"]:
                    raise ValueError("Synthetic terminal cannot create an economic day")
                db.execute("INSERT INTO forward_economic_attempts VALUES (?,?,?,?)",
                           (attempt["date"], attempt["advance_id"], digest([self.identity, approval, attempt]), canonical_json(attempt)))
                table, key, previous = None, None, {}
            elif kind == "grant":
                if current["activation"] or current["phase_revocations"]:
                    raise ValueError("Synthetic phase Data authority is already fixed or revoked")
                check_phase_grant_group(roots, self.identity, approval, record)
                previous = current["phase_grants"]
                if previous and previous != record:
                    raise ValueError("Synthetic phase immutable Data confirmation conflict")
                if not previous:
                    for purpose, item in record.items():
                        db.execute("INSERT INTO synthetic_phase_data_grants VALUES (?,?,?)",
                                   (purpose, digest([self.identity, approval, item]), canonical_json(item)))
                table, key = None, None
            elif kind == "activation":
                table, key, previous = "synthetic_phase_activation", 1, {1: current["activation"]} if current["activation"] else {}
            elif kind == "opening":
                if (not current["activation"] or current["phase_revocations"]
                        or record["day"] in current["openings"] or record["prior_head"] != current["head"]):
                    raise ValueError("Synthetic phase opening is not an uncommitted active day")
                table, key, previous = "synthetic_phase_openings", record["day"], current["openings"]
            elif kind == "closing":
                key, previous = record["day"], current["closings"]
                if (current["activation"] is None or key not in current["openings"] or current["phase_revocations"]
                        or key in previous or current["head"] != record["prior_head"]):
                    raise ValueError("Synthetic closing is not the exact uncommitted opening")
                table = "synthetic_phase_closings"
                attempt = record["attempt"]
                session = attempt["session"]
                db.execute("INSERT INTO sessions VALUES (?,?,?)",
                           (key, digest([current["head"], session]), canonical_json(session)))
                db.execute("INSERT INTO forward_economic_attempts VALUES (?,?,?,?)",
                           (key, attempt["advance_id"], digest([self.identity, approval, attempt]), canonical_json(attempt)))
            elif kind == "revoke":
                table, key, previous = "synthetic_phase_data_revocations", record["purpose"], current["phase_revocations"]
                if key not in current["phase_grants"]:
                    raise ValueError("Cannot revoke an unknown synthetic phase grant")
            else:
                raise ValueError("Unknown synthetic phase record kind")
            if table is not None:
                if key in previous and previous[key] != record:
                    raise ValueError("Synthetic phase immutable record conflict")
                if key not in previous:
                    db.execute(f"INSERT INTO {table} VALUES (?,?,?)", (key, fingerprint, payload))
            expected = self._synthetic_phase_authority(db)

            def account_check():
                if self._synthetic_phase_authority(db) != expected:
                    raise ValueError("Synthetic phase account or staged record changed")
                if kind == "grant":
                    check_phase_grant_group(roots, self.identity, approval, record)
                elif kind in ("activation", "opening", "closing"):
                    check_synthetic_phase_state(roots, self.identity, approval, expected, allow_missed=terminal)
                if kind != "revoke":
                    now = datetime.now(UTC)
                    intervals = [approval, *(item["grant"] for item in expected["phase_grants"].values())]
                    if expected["activation"] is not None:
                        intervals.append(expected["activation"])
                    if any(datetime.fromisoformat(item["expires_at"]) <= now for item in intervals):
                        raise ValueError("Synthetic phase approval expired before publication")

            _check_phase_write_context(self.identity, self.path, kind, request)
            entry = _current_phase_write()
            if not db.in_transaction:
                raise ValueError("Synthetic phase stage is not a live account transaction")
            storage_check()
            account_check()
            # Sole owner: the actual physical storage context above opened
            # this connection and constructed these specific check closures.
            entry.stage = (db, storage_check, account_check)
            yield record

    def commit_forward_drill_attempt(self, prior, attempt, *, approval, checkpoint):
        """One independently authorized synthetic economic result, or terminal missed with no session."""
        if not self._forward_drill or _ACTIVE_DRILL_TRANSACTION.get() is not None:
            raise ValueError("Expected an independent synthetic forward drill account transaction")
        if (attempt.get("status") not in ("committed", "missed") or attempt.get("actual_forward") is not False
                or attempt.get("data_kind") != "synthetic" or attempt["authority"]["prior_head"] != prior):
            raise ValueError("Synthetic forward economic attempt scope or prefix differs")
        with self.open(initialize=False) as db, db:
            self._begin_forward_drill_write(db)
            if forward_drill_phase_activated(db):
                raise ValueError("Activated synthetic phase account cannot use the old whole-day writer")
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
        if self._pending_real:
            # Never treat an old/partial real pending schema as a valid
            # empty or activated ledger. The exact physical schema and the
            # immutable phase/complete-day chain are checked together.
            with self._exclusive_account_storage(create=False, label="pending real forward", read_only=True) as (db, current):
                self._pending_authority(db)
                if db.execute("SELECT 1 FROM real_forward_activation").fetchone():
                    raise ValueError("Activated real account requires the verified current account report")
                current()
                # An empty pending ledger is not proof of live account
                # authority. The public report uses the actual A/Data lease.
                return [], prior
        with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=30)) as db:
            if self._forward_drill:
                require_forward_drill_schema(db)
            for day, fingerprint, payload in db.execute("SELECT * FROM sessions ORDER BY day"):
                row = json.loads(payload)
                if day != row["date"] or digest([prior, row]) != fingerprint:
                    raise ValueError("Invalid simulated ledger sequence or release binding")
                result.append(row)
                prior = fingerprint
        return result, prior

    def append(self, prior, row):
        if self._pending_real:
            raise ValueError("Pending real forward account cannot advance")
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
        if self._pending_real:
            raise ValueError("Pending real forward account cannot advance")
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


# Independent synthetic phase owner. Public entry points below take IDs and
# approvals only. Actual source custody, native output and staging are private
# implementation of this account storage module; no generic stage/register API.
_ACTIVE_PHASE_WRITE = ContextVar("synthetic_phase_transaction", default=None)
_LIVE_PHASE_WRITES = {}
_ACTIVE_DAILY_CHECK = ContextVar("synthetic_one_shot_daily_check", default=None)


def _daily_clock():
    """Trusted internal system clock; only isolated tests replace this function."""
    return datetime.now(UTC).astimezone(ZoneInfo("Asia/Shanghai"))


def _daily_slot(now):
    if now.tzinfo is None:
        raise ValueError("Daily check requires an aware internal system clock")
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    clock = local.time()
    if clock < wall_time(8, 30):
        return "not_due"
    if clock < wall_time(18):
        return "recovery_only"
    if clock < wall_time(21):
        return "primary_18"
    return "recovery_21"


@dataclass
class _DailyCheckContext:
    identity_digest: str
    day: str
    thread: int
    started_at: datetime
    last_observed_at: datetime


def _check_daily_publication(entry, identity_digest):
    context = entry.daily_context
    if context is None:
        return
    if context is not _ACTIVE_DAILY_CHECK.get():
        raise ValueError("Daily synthetic publication lost its actual invocation")
    now = _daily_clock()
    if (now.utcoffset() is None or context.identity_digest != identity_digest
            or context.thread != get_ident() or now < context.last_observed_at
            or now.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() != context.day
            or _daily_slot(now) not in ("primary_18", "recovery_21")):
        raise ValueError("Daily synthetic publication clock regressed or crossed its allowed local date/slot")
    context.last_observed_at = now


@dataclass
class _SyntheticPhaseWrite:
    roots: object
    identity_digest: str
    path: Path
    thread: int
    kind: str
    checkpoint: object
    request_digest: str | None = None
    source_checks: tuple = ()
    stage: tuple | None = None
    committed: bool = False
    daily_context: _DailyCheckContext | None = None


def _current_phase_write():
    key = _ACTIVE_PHASE_WRITE.get()
    entry = _LIVE_PHASE_WRITES.get(key) if type(key) is object else None
    if entry is None or entry.thread != get_ident() or entry.committed:
        raise ValueError("No actual live synthetic phase transaction on this thread")
    return entry


@contextmanager
def _synthetic_phase_write_authority(roots, identity, *, kind):
    """No direct SQL access or commit authority; acquire actual same-release A custody."""
    if _ACTIVE_PHASE_WRITE.get() is not None or kind not in ("grant", "activation", "opening", "closing", "revoke"):
        raise ValueError("Invalid or nested synthetic phase transaction")
    if (identity.get("data_kind"), identity.get("mode"), identity.get("scope")) != (
            "synthetic", "forward_drill", "named_synthetic_forward_drill_account_v1"):
        raise ValueError("Synthetic phase transaction cannot use a real or ordinary account")
    key = object()
    token = None
    account_id = identity["account_id"]
    path = roots.data.resolve(strict=True) / "shadow_named_forward_drills" / account_id / "authority" / "forward_drill" / "shadow.sqlite"

    def finalize():
        entry = _current_phase_write()
        if _ACTIVE_PHASE_WRITE.get() is not key or entry.stage is None or entry.request_digest is None:
            raise ValueError("No exact staged synthetic phase transaction")
        db, storage_check, account_check = entry.stage
        # A already performed its last release/source check. Independent
        # source and account checks run now under all held locks.
        for reference, check, claims in entry.source_checks:
            require_live_synthetic_phase_source_checkpoint(entry.roots, reference, check, **claims)
        storage_check()
        account_check()
        _check_daily_publication(entry, digest(identity))
        db.commit()
        entry.committed = True

    try:
        with named_validation.open_personal_synthetic_forward_drill_write_lease(
                roots, identity["release_id"], identity["candidate_digest"], finalize=finalize,
        ) as (release, bundle, report, checkpoint):
            if (release.data_kind != "synthetic" or release.validation_receipt_id != identity["validation_receipt_id"]
                    or report["scoring_sessions"] != identity["validation_scoring_sessions"]):
                raise ValueError("Synthetic phase write differs from exact admitted release")
            _LIVE_PHASE_WRITES[key] = _SyntheticPhaseWrite(roots, digest(identity), path, get_ident(), kind, checkpoint,
                                                            daily_context=_ACTIVE_DAILY_CHECK.get())
            token = _ACTIVE_PHASE_WRITE.set(key)
            yield release, bundle, report, checkpoint
        if key not in _LIVE_PHASE_WRITES or not _LIVE_PHASE_WRITES[key].committed:
            raise ValueError("Synthetic phase write was not finalized")
    finally:
        if token is not None:
            _LIVE_PHASE_WRITES.pop(key, None)
            _ACTIVE_PHASE_WRITE.reset(token)


def _bind_phase_write_request(identity, path, kind, request, *, source_checks):
    """Bind the independently acquired, exact source checkpoints and request."""
    entry = _current_phase_write()
    if (entry.path != path or entry.identity_digest != digest(identity) or entry.kind != kind
            or entry.request_digest is not None):
        raise ValueError("Synthetic phase transaction request/identity differs")
    # Source checkpoint type and current custody are verified in the source
    # owner; no arbitrary callback is a valid source checkpoint.
    checks = tuple(source_checks)
    records = request["record"]
    terminal = records.get("scope") == "named_synthetic_phase_terminal_record_v1"
    if entry.daily_context is not None and (kind not in ("opening", "closing") or records.get("day") != entry.daily_context.day):
        raise ValueError("Synthetic daily stage differs from the internally derived day")
    if terminal and entry.daily_context is None:
        raise ValueError("Missed phase may only be recorded by actual daily custody")
    if kind == "grant":
        expected = [records[purpose]["grant"]["source_reference_digest"] for purpose in PHASE_PURPOSES]
    elif kind in ("activation", "opening", "closing"):
        expected = [records["historical_source_reference_digest"], records["forward_source_reference_digest"],
                    records["closing_source_reference_digest"]]
    else:
        expected = []
    if [digest(reference) for reference, _ in checks] != expected:
        raise ValueError("Synthetic phase write differs from its independent source references")
    checked = []
    for reference, check in checks:
        claims = {}
        if terminal:
            if reference["purpose"] == (OPENING_PURPOSE if kind == "opening" else CLOSING_PURPOSE):
                claims["miss_evidence"] = deepcopy(records["attempt"]["authority"]["miss_evidence"])
        elif kind in ("opening", "closing"):
            if kind == "opening" and reference["purpose"] == OPENING_PURPOSE:
                claims["opening_evidence"] = deepcopy(records["opening_evidence"])
            elif kind == "closing" and reference["purpose"] == CLOSING_PURPOSE:
                claims["closing_evidence"] = deepcopy(records["closing_evidence"])
            elif reference["purpose"] == HISTORY_PURPOSE:
                claims["history_projection_digest"] = records["history_projection_digest"]
        require_live_synthetic_phase_source_checkpoint(entry.roots, reference, check, **claims)
        checked.append((deepcopy(reference), check, claims))
    entry.source_checks = tuple(checked)
    entry.request_digest = digest(request)


def _check_phase_write_context(identity, path, kind, request):
    entry = _current_phase_write()
    if (entry.path != path or entry.identity_digest != digest(identity) or entry.kind != kind
            or entry.request_digest != digest(request) or entry.stage is not None):
        raise ValueError("Synthetic phase record differs from actual active request")
    return entry.roots

def _synthetic_phase_expiry(value):
    expiry = datetime.fromisoformat(value)
    if expiry.utcoffset() is None:
        raise ValueError("Account approval expiry requires an aware timestamp")
    if expiry <= datetime.now(UTC):
        raise ValueError("Account approval expired")
    return expiry.astimezone(UTC).isoformat()


def _account(roots, release_id, candidate_id, account_id):
    identity = forward_drill_identity(roots, release_id, candidate_id, account_id)
    return ShadowLedger.for_forward_drill(roots.data, identity)


def _confirmed(confirm):
    if confirm is not True:
        raise ValueError("Explicit isolated synthetic phase approval required")


@contextmanager
def _record_authority(roots, ledger, kind):
    # Acquire R/original V Data first. Independent sources and the account
    # stage are entered later via stack and outlive A's finalizing exit.
    with ExitStack() as stack:
        with _synthetic_phase_write_authority(roots, ledger.identity, kind=kind) as (_, _, _, checkpoint):
            current = ledger.synthetic_phase_authority()
            check_phase_account_approval(current["approval"])
            _check_daily_publication(_current_phase_write(), digest(ledger.identity))
            yield stack, current, checkpoint


def _stage(stack, ledger, kind, current, record, checks):
    request = {"prior_state_digest": digest(current), "record": record}
    _bind_phase_write_request(ledger.identity, ledger.path, kind, request, source_checks=checks)
    return stack.enter_context(ledger._stage_synthetic_phase_record(kind, request))


def authorize_synthetic_phase_data_grant(roots, release_id, candidate_id, *, account_id, purpose, source_digest,
                                         data_authorization_id, approved_by, expires_at, confirm):
    """The earlier single-purpose request cannot expand to the new close scope."""
    raise ValueError("A new single three-purpose synthetic Data confirmation is required")


def authorize_synthetic_phase_data_grants(roots, release_id, candidate_id, *, account_id, sources,
                                          confirmation_id, approved_by, expires_at, confirm):
    """One human confirmation, three independently scoped records, one commit."""
    _confirmed(confirm)
    text(confirmation_id, "synthetic Data confirmation ID")
    text(approved_by, "synthetic phase Data approver")
    expiry = _synthetic_phase_expiry(expires_at)
    if not isinstance(sources, dict) or set(sources) != set(PHASE_PURPOSES):
        raise ValueError("Exact independent history/opening/closing source requests required")
    ledger = _account(roots, release_id, candidate_id, account_id)
    identity = ledger.identity
    with _record_authority(roots, ledger, "grant") as (stack, current, _):
        approval = current["approval"]
        checked, records = [], {}
        approved_at = datetime.now(UTC).isoformat()
        previous = current["phase_grants"]
        if previous:
            approved_at = previous[HISTORY_PURPOSE]["grant"]["approved_at"]
        for purpose in PHASE_PURPOSES:
            source = sources[purpose]
            if not isinstance(source, dict) or not {"source_digest", "data_authorization_id"} <= set(source) <= {
                    "source_digest", "data_authorization_id", "expires_at"}:
                raise ValueError("Expected only source, independent authorization ID and optional shorter expiry")
            source_digest = sha256_text(source["source_digest"], "independent synthetic phase source")
            authorization_id = text(source["data_authorization_id"], "independent synthetic phase Data authorization")
            purpose_expiry = _synthetic_phase_expiry(source.get("expires_at", expiry))
            if datetime.fromisoformat(purpose_expiry) > datetime.fromisoformat(expiry):
                raise ValueError("Independent purpose expiry exceeds the common confirmation")
            reference, source_check = stack.enter_context(open_synthetic_phase_source_lease(
                roots, identity, approval, purpose=purpose, source_digest=source_digest,
            ))
            grant = {"scope": GRANT_SCOPE, "purpose": purpose, "data_kind": "synthetic", "actual_forward": False,
                     "data_authorization_id": authorization_id, "account_identity_digest": digest(identity),
                     "account_approval_digest": digest(approval), "source_digest": source_digest,
                     "source_reference_digest": digest(reference), "confirmation_id": confirmation_id,
                     "approved_by": approved_by, "approved_at": approved_at, "expires_at": purpose_expiry}
            records[purpose] = {"grant": grant, "source": reference}
            checked.append((reference, source_check))
        check_phase_grant_group(roots, identity, approval, records)
        return _stage(stack, ledger, "grant", current, records, checked)


def _phase_sources(roots, ledger, stack, current, *, data=()):
    identity, approval = ledger.identity, current["approval"]
    if set(current["phase_grants"]) != set(PHASE_PURPOSES) or current["phase_revocations"]:
        raise ValueError("Three exact independent synthetic phase grants are required")
    result = {}
    for purpose in PHASE_PURPOSES:
        opener = open_synthetic_phase_data_lease if purpose in data else open_synthetic_phase_source_lease
        grant, reference = check_phase_grant(roots, identity, approval, purpose, current["phase_grants"][purpose])
        live_reference, checkpoint = stack.enter_context(opener(
            roots, identity, approval, purpose=purpose, source_digest=grant["source_digest"],
        ))
        if live_reference != reference:
            raise ValueError("Synthetic phase source differs from the independently approved reference")
        result[purpose] = (live_reference, checkpoint)
    return result


def _activate(roots, release_id, candidate_id, *, account_id, activation_id, approved_by, expires_at, confirm,
              recovery_prior_head=None):
    _confirmed(confirm)
    text(activation_id, "synthetic activation approval ID")
    text(approved_by, "synthetic activation approver")
    expiry = _synthetic_phase_expiry(expires_at)
    ledger = _account(roots, release_id, candidate_id, account_id)
    identity = ledger.identity
    with _record_authority(roots, ledger, "activation") as (stack, current, _):
        approval = current["approval"]
        prior = current["dates"]
        if (prior and recovery_prior_head != current["head"]) or (not prior and recovery_prior_head is not None):
            raise ValueError("Only the explicit synthetic recovery fixture may bind an existing exact complete prefix")
        sources = _phase_sources(roots, ledger, stack, current)
        history, forward, close = (sources[purpose][0] for purpose in PHASE_PURPOSES)
        calendar = forward["calendar"]
        count = identity["warmup_sessions"]
        index = count + len(prior)
        if history["calendar"] != calendar or index >= len(calendar) or list(prior) != calendar[count:index]:
            raise ValueError("Exact synthetic calendar or complete prefix differs")
        if prior and (current["grant"] is None or not current["attempts"] or current["missed"]):
            raise ValueError("Recovery fixture must have a genuine completed native whole-day prefix")
        prior_orders = ({role: book["signal"] for role, book in current["attempts"][-1]["session"]["snapshot"]["accounts"].items()}
                        if prior else None)
        record = {"scope": ACTIVATION_SCOPE, "purpose": ACTIVATION_PURPOSE, "data_kind": "synthetic", "mode": "forward_drill",
                  "actual_forward": False, "activation_id": activation_id, "approved_by": approved_by,
                  "approved_at": datetime.now(UTC).isoformat(), "expires_at": expiry,
                  "account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
                  **{k: identity[k] for k in ("release_id", "candidate_digest", "validation_receipt_id", "account_id")},
                  "forward_grant_digest": digest(current["phase_grants"][OPENING_PURPOSE]["grant"]),
                  "historical_grant_digest": digest(current["phase_grants"][HISTORY_PURPOSE]["grant"]),
                  "closing_grant_digest": digest(current["phase_grants"][CLOSING_PURPOSE]["grant"]),
                  "confirmation_id": current["phase_grants"][HISTORY_PURPOSE]["grant"]["confirmation_id"],
                  "closing_source_reference_digest": digest(close),
                  "forward_source_reference_digest": digest(forward), "historical_source_reference_digest": digest(history),
                  "calendar_digest": forward["calendar_digest"], "first_forward_day": calendar[index], "initial_warmup": calendar[:count],
                  "prior_head": current["head"], "prior_orders_digest": digest(prior_orders) if prior else None,
                  "prior_source_digest": current["grant"]["source_digest"] if prior else None}
        if current["activation"]:
            record["approved_at"] = current["activation"]["approved_at"]
        check_synthetic_phase_state(roots, identity, approval, {**current, "activation": record})
        return _stage(stack, ledger, "activation", current, record, sources.values())


def activate_synthetic_phase(roots, release_id, candidate_id, *, account_id, activation_id, approved_by, expires_at, confirm):
    """First explicit activation of a fresh empty synthetic phase account."""
    return _activate(roots, release_id, candidate_id, account_id=account_id, activation_id=activation_id,
                     approved_by=approved_by, expires_at=expires_at, confirm=confirm)


def activate_synthetic_phase_recovery_fixture(roots, release_id, candidate_id, *, account_id, activation_id,
                                              approved_by, expires_at, prior_head, confirm):
    """Synthetic acceptance only: bind the same account's actual whole-day prefix, never import an order."""
    sha256_text(prior_head, "existing complete synthetic fixture head")
    return _activate(roots, release_id, candidate_id, account_id=account_id, activation_id=activation_id,
                     approved_by=approved_by, expires_at=expires_at, confirm=confirm, recovery_prior_head=prior_head)


def _history_window(activation, state, calendar):
    target = state["target_day"]
    if target is None:
        raise ValueError("No further synthetic phase day is authorized")
    if target == activation["first_forward_day"]:
        return list(activation["initial_warmup"]), list(state["dates"])
    index = calendar.index(target)
    count = len(activation["initial_warmup"])
    window = calendar[index-count:index]
    if len(window) != count or window[-1] != state["last_complete_day"]:
        raise ValueError("Invalid exact rolling synthetic history window")
    return window[:-1], window[-1:]


def _opening_projection(history, evidence, activation, state, calendar):
    day = evidence.day
    warmup, dates = _history_window(activation, state, calendar)
    if history["warmup"] != warmup or history["dev_calendar"] != dates:
        raise ValueError("Synthetic historical source does not match exact complete prefix")
    rows, events = [], list(history.get("share_events", []))
    for row in history["observations"]:
        if row["session"] >= day:
            raise ValueError("Historical source cannot furnish target opening day's close")
        if row["field"] == "suspended":
            rows.extend({**row, "field": field} for field in ("opening_suspended", "closing_suspended"))
        else:
            rows.append(row)
    for fact in evidence.facts:
        if fact.session != day:
            raise ValueError("Opening evidence has a wrong date")
        if fact.field == "share_event_coverage":
            events.extend(term.to_json() for term in fact.value)
        elif fact.field == "opening_suspended" or (fact.field == "etf_open" and fact.value is not None):
            rows.append({"session": day, "symbol": fact.symbol, "field": fact.field, "unit": fact.unit, "value": fact.value,
                         "record_id": fact.fact_digest, "grade": "L1", "effective_at": fact.effective_at,
                         "release": {"upper": fact.queryable_observed_by}})
        elif fact.field != "etf_open":
            raise ValueError("Opening source returned a non-opening field")
    return {**history, "scope": "native_etf_shadow_forward_phase_projection_v1", "purpose": "synthetic_forward_phase_economic_rehearsal",
            "data_kind": "synthetic", "actual_forward": False, "status": "completed", "dev_calendar": [*dates, day],
            "selection": {**history["selection"], "fields": ["etf_close", "etf_open", "opening_suspended", "closing_suspended"]},
            "observations": rows, "share_events": events}


def _stage_daily_miss(stack, ledger, kind, current, error, sources, advance_id):
    context = _ACTIVE_DAILY_CHECK.get()
    if context is None:
        raise error
    evidence = error.evidence.to_json()
    if evidence["day"] != context.day or evidence["phase"] != kind:
        raise ValueError("Checked missing phase differs from actual daily invocation")
    day = evidence["day"]
    authority = {"scope": "named_synthetic_phase_terminal_authority_v1", "phase": kind,
                 "prior_head": current["head"], "opening_record_digest": evidence["opening_record_digest"],
                 "miss_evidence": evidence, "miss_evidence_digest": digest(evidence),
                 "historical_source_reference_digest": digest(sources[HISTORY_PURPOSE][0]),
                 "forward_source_reference_digest": digest(sources[OPENING_PURPOSE][0]),
                 "closing_source_reference_digest": digest(sources[CLOSING_PURPOSE][0])}
    attempt = {"date": day, "advance_id": advance_id, "status": "missed", "data_kind": "synthetic",
               "actual_forward": False, "authority": authority, "session": None}
    record = {"scope": "named_synthetic_phase_terminal_record_v1", "day": day, "phase": kind,
              "historical_source_reference_digest": authority["historical_source_reference_digest"],
              "forward_source_reference_digest": authority["forward_source_reference_digest"],
              "closing_source_reference_digest": authority["closing_source_reference_digest"],
              "attempt": attempt}
    _stage(stack, ledger, kind, current, record, sources.values())
    return attempt


class _OpeningAlreadyCommitted(ValueError):
    pass


def advance_synthetic_phase_opening(roots, release_id, candidate_id, *, account_id, advance_id, expected_day, expected_prior_head):
    """Write one opening; after an ambiguous response reopen stored evidence, never rematch."""
    text(advance_id, "synthetic opening request ID")
    text(expected_day, "expected synthetic opening day")
    sha256_text(expected_prior_head, "expected immutable prior head")
    ledger = _account(roots, release_id, candidate_id, account_id)
    identity = ledger.identity
    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, checkpoint), ExitStack() as stack:
        current = ledger.synthetic_phase_authority()
        approval = current["approval"]
        activation, state, _ = check_synthetic_phase_state(roots, identity, approval, current)
        existing = state["openings"].get(expected_day)
        if existing is not None:
            if existing["prior_head"] != expected_prior_head:
                raise ValueError("Opening request differs from stored immutable prior head")
            sources = _phase_sources(roots, ledger, stack, current)
            for _, source_check in sources.values():
                source_check()
            checkpoint()
            if ledger.synthetic_phase_authority() != current:
                raise ValueError("Synthetic phase account changed during opening recovery")
            check_synthetic_phase_state(roots, identity, approval, current)
            return existing
        if (expected_day != state["target_day"] or expected_prior_head != state["head"] or state["opening"] is not None):
            raise ValueError("Opening request differs from exact next day and immutable prior head")
    try:
        with _record_authority(roots, ledger, "opening") as (stack, current, checkpoint):
            approval = current["approval"]
            activation, state, _ = check_synthetic_phase_state(roots, identity, approval, current)
            if expected_day in state["openings"]:
                raise _OpeningAlreadyCommitted("Another opening committed")
            if (expected_day != state["target_day"] or expected_prior_head != state["head"] or state["opening"] is not None):
                raise ValueError("Opening request differs from exact next day and immutable prior head")
            sources = _phase_sources(roots, ledger, stack, current, data=(HISTORY_PURPOSE, OPENING_PURPOSE))
            history_ref, history_check = sources[HISTORY_PURPOSE]
            forward_ref, forward_check = sources[OPENING_PURPOSE]
            day = state["target_day"]
            warmup, dates = _history_window(activation, state, forward_ref["calendar"])
            history, _ = history_check.history_prefix([*warmup, *dates])
            try:
                evidence = forward_check.opening(day)
            except SyntheticPhaseInputUnavailable as error:
                return _stage_daily_miss(stack, ledger, "opening", current, error, sources, advance_id)
            projection = _opening_projection(history, evidence, activation, state, forward_ref["calendar"])
            resume = state["last_closing"]["resume_state"] if state["last_closing"] is not None else None
            package, bundle = restore_shadow_package(roots, release_id, candidate_id)
            expected_prefix = [entry["session"]["snapshot"] for entry in current["attempts"]]

            def check_current():
                checkpoint()
                history_check()
                forward_check()
                if ledger.synthetic_phase_authority() != current:
                    raise ValueError("Synthetic phase state changed during economic calculation")

            result = run_shadow_forward_opening(projection, package, bundle["parameters"], options=identity["cost_rules"],
                                                checkpoint=check_current, account_roles=identity["account_roles"], expected_prefix=expected_prefix, resume_state=resume, valuation_archive=state["valuation_archive"])
            opening_evidence = evidence.to_json()
            record = {"scope": "named_synthetic_forward_opening_record_v1", "purpose": OPENING_PURPOSE, "data_kind": "synthetic",
                      "actual_forward": False, "day": day, "phase": "opening", "account_identity_digest": digest(identity),
                      "account_approval_digest": digest(approval), "activation_digest": digest(activation), "prior_head": current["head"],
                      "calendar_digest": activation["calendar_digest"], "source_digest": forward_ref["source_digest"],
                      "source_reference_digest": digest(forward_ref), "historical_source_reference_digest": digest(history_ref),
                      "forward_source_reference_digest": digest(forward_ref),
                      "closing_source_reference_digest": digest(sources[CLOSING_PURPOSE][0]),
                      "grant_digest": activation["forward_grant_digest"],
                      "facts_digest": evidence.facts_digest, "opening_evidence_digest": digest(opening_evidence),
                      "history_projection_digest": digest(history),
                      "resume_parent_digest": digest(state["last_closing"]) if resume is not None else None,
                      "opening_evidence": opening_evidence, "accounts": result["accounts"], "advance_id": advance_id,
                      "created_at": datetime.now(UTC).isoformat()}
            check_synthetic_phase_state(roots, identity, approval, {**current, "openings": {**current["openings"], day: record}})
            return _stage(stack, ledger, "opening", current, record, sources.values())
    except _OpeningAlreadyCommitted:
        # The immutable day-phase key is now occupied. Recover on a fresh read
        # lease instead of reentering the native matcher under another request.
        return advance_synthetic_phase_opening(roots, release_id, candidate_id, account_id=account_id, advance_id=advance_id,
                                               expected_day=expected_day, expected_prior_head=expected_prior_head)


def _closing_projection(history, opening, evidence, activation, state, calendar):
    day, facts = opening["day"], opening["opening_evidence"]["facts"]
    closing = evidence.to_json()
    if (closing["day"] != day or closing["opening_record_digest"] != digest(opening)
            or closing["opening_evidence_digest"] != opening["opening_evidence_digest"]
            or digest(history) != opening["history_projection_digest"]):
        raise ValueError("Closing evidence differs from the immutable opening/history")
    warmup, dates = _history_window(activation, state, calendar)
    if history["warmup"] != warmup or history["dev_calendar"] != dates:
        raise ValueError("Exact fixed historical prefix required for synthetic closing")
    rows, events = [], list(history.get("share_events", []))
    for row in history["observations"]:
        if row["session"] >= day:
            raise ValueError("Historical source cannot furnish target close")
        if row["field"] == "suspended":
            rows.extend({**row, "field": field} for field in ("opening_suspended", "closing_suspended"))
        else:
            rows.append(row)
    opening_events = {fact["symbol"]: fact["value"] for fact in facts if fact["field"] == "share_event_coverage"}
    closing_events = {fact["symbol"]: fact["value"] for fact in closing["facts"] if fact["field"] == "share_event_coverage"}
    if closing_events != opening_events:
        raise ValueError("Closing event evidence conflicts with the recorded opening")
    for values in opening_events.values():
        events.extend(values)
    for fact in [*facts, *closing["facts"]]:
        if fact["session"] != day:
            raise ValueError("Synthetic close facts cross the authorized day")
        field = fact["field"]
        if field in ("share_event_coverage", "previous_close"):
            continue
        if field not in ("etf_open", "opening_suspended", "etf_close", "closing_suspended"):
            raise ValueError("Unexpected synthetic closing projection field")
        if fact["value"] is None:
            continue
        rows.append({"session": day, "symbol": fact["symbol"], "field": field, "unit": fact["unit"],
                     "value": fact["value"], "record_id": fact["fact_digest"], "grade": "L1",
                     "effective_at": fact["effective_at"], "release": {"upper": fact["queryable_observed_by"]}})
    # The earlier phase panel accepts a confirmed all-day halt. A close-only
    # halt without explicit full-day attestation cannot invent a carried mark.
    for fact in closing["facts"]:
        if fact["field"] == "etf_close" and fact["value"] is None and fact["symbol"] not in closing["full_day_halts"]:
            raise IncompleteClosingValuation("收盘价格缺失且未证实全天停牌；保留开盘")
    return {**history, "scope": "native_etf_shadow_forward_phase_projection_v1", "purpose": "synthetic_forward_phase_economic_rehearsal",
            "data_kind": "synthetic", "actual_forward": False, "status": "completed", "dev_calendar": [*dates, day],
            "selection": {**history["selection"], "fields": ["etf_close", "etf_open", "opening_suspended", "closing_suspended"]},
            "observations": rows, "share_events": events}


class _ClosingAlreadyCommitted(ValueError):
    pass


def advance_synthetic_phase_closing(roots, release_id, candidate_id, *, account_id, advance_id, opening_record_digest):
    """Complete exactly the previously settled synthetic day, never rematch D."""
    text(advance_id, "synthetic closing request ID")
    sha256_text(opening_record_digest, "actual immutable synthetic opening digest")
    ledger = _account(roots, release_id, candidate_id, account_id)
    identity = ledger.identity

    def checked(current):
        approval = current["approval"]
        activation, state, _ = check_synthetic_phase_state(roots, identity, approval, current)
        matches = [item for item in state["openings"].values() if digest(item) == opening_record_digest]
        if len(matches) != 1:
            raise ValueError("Synthetic closing requires the exact committed opening")
        opening = matches[0]
        if opening["day"] not in state["closings"] and (opening != state["opening"] or opening["day"] != state["target_day"]):
            raise ValueError("Synthetic closing differs from current exact target day")
        return approval, activation, state, opening

    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, checkpoint), ExitStack() as stack:
        current = ledger.synthetic_phase_authority()
        approval, activation, state, opening = checked(current)
        existing = state["closings"].get(opening["day"])
        if existing is not None:
            sources = _phase_sources(roots, ledger, stack, current)
            for _, source_check in sources.values():
                source_check()
            checkpoint()
            if ledger.synthetic_phase_authority() != current:
                raise ValueError("Synthetic phase account changed during closing recovery")
            checked(current)
            return existing
    try:
        with _record_authority(roots, ledger, "closing") as (stack, current, checkpoint):
            approval, activation, state, opening = checked(current)
            if opening["day"] in state["closings"]:
                raise _ClosingAlreadyCommitted("Another closing committed")
            sources = _phase_sources(roots, ledger, stack, current, data=(HISTORY_PURPOSE, CLOSING_PURPOSE))
            history_ref, history_check = sources[HISTORY_PURPOSE]
            close_ref, close_check = sources[CLOSING_PURPOSE]
            day = opening["day"]
            warmup, dates = _history_window(activation, state, close_ref["calendar"])
            history, _ = history_check.history_prefix([*warmup, *dates], phase="closing")
            try:
                evidence = close_check.closing(day)
            except SyntheticPhaseInputUnavailable as error:
                return _stage_daily_miss(stack, ledger, "closing", current, error, sources, advance_id)
            projection = _closing_projection(history, opening, evidence, activation, state, close_ref["calendar"])
            resume = state["last_closing"]["resume_state"] if state["last_closing"] is not None else None
            package, bundle = restore_shadow_package(roots, release_id, candidate_id)
            prior = [entry["session"]["snapshot"] for entry in current["attempts"]]

            def check_current():
                checkpoint()
                for _, source_check in sources.values():
                    source_check()
                if ledger.synthetic_phase_authority() != current:
                    raise ValueError("Synthetic phase state changed during closing calculation")

            result = run_shadow_forward_closing(projection, package, bundle["parameters"], options=identity["cost_rules"],
                                                checkpoint=check_current, account_roles=identity["account_roles"],
                                                expected_prefix=prior, opening={"date": day, "accounts": opening["accounts"]}, resume_state=resume,
                                                valuation_archive=state["valuation_archive"])
            continuation = result.pop("resume_state")
            valuation = result.pop("valuation_archive")
            closing_evidence = evidence.to_json()
            calendar = close_ref["calendar"]
            index = calendar.index(day) + 1
            next_day = calendar[index] if index < len(calendar) else None
            if next_day is None and any(row["signal"] is not None for row in result["accounts"].values()):
                raise IncompleteClosingValuation("缺下一交易日的权威日历；保留开盘")
            next_orders = {role: ({**row["signal"], "execution_date": next_day} if row["signal"] is not None else None)
                           for role, row in result["accounts"].items()}
            authority = {"purpose": CLOSING_PURPOSE, "prior_head": current["head"], "opening_record_digest": opening_record_digest,
                         "closing_evidence_digest": digest(closing_evidence), "source_digest": close_ref["source_digest"],
                         "data_authorization_id": current["phase_grants"][CLOSING_PURPOSE]["grant"]["data_authorization_id"],
                         "projection_digest": digest(projection), "history_projection_digest": digest(history)}
            session = {"date": day, "snapshot": result, "authority": authority, "advance_id": advance_id}
            attempt = {"date": day, "advance_id": advance_id, "status": "committed", "data_kind": "synthetic",
                       "actual_forward": False, "authority": authority, "session": session}
            accounts, relative = project_accounts(identity, [*prior, result])
            record = {"scope": "named_synthetic_forward_closing_record_v1", "purpose": CLOSING_PURPOSE,
                      "data_kind": "synthetic", "actual_forward": False, "day": day, "phase": "closing",
                      "account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
                      "activation_digest": digest(activation), "prior_head": current["head"], "complete_head": digest([current["head"], session]),
                      "calendar_digest": activation["calendar_digest"], "opening_record_digest": opening_record_digest,
                      "opening_evidence_digest": opening["opening_evidence_digest"], "closing_evidence_digest": digest(closing_evidence),
                      "closing_evidence": closing_evidence, "facts_digest": closing_evidence["facts_digest"],
                      "history_projection_digest": digest(history), "historical_source_reference_digest": digest(history_ref),
                      "history_archive": history if resume is None else None,
                      "initial_history_archive_digest": digest(state["history_archive"] if resume is not None else history),
                      "resume_state": continuation, "resume_state_digest": digest(continuation),
                      "valuation_archive": valuation,
                      "valuation_archive_digest": digest(state["valuation_archive"] if resume is not None else valuation),
                      "forward_source_reference_digest": digest(sources[OPENING_PURPOSE][0]),
                      "closing_source_reference_digest": digest(close_ref), "grant_digest": activation["closing_grant_digest"],
                      "attempt": attempt, "next_orders": next_orders, "next_day": next_day, "advance_id": advance_id,
                      "report": {"status_zh": "合成收盘已记，完整日三账已提交；收盘零成交",
                                 "last_complete_day": day, "previous_complete_day": state["last_complete_day"], "accounts": accounts, "relative_to": relative,
                                 "closing_fills": 0, "next_orders": next_orders, "actual_forward": False, "schedule_enabled": False},
                      "created_at": datetime.now(UTC).isoformat()}
            return _stage(stack, ledger, "closing", current, record, sources.values())
    except _ClosingAlreadyCommitted:
        return advance_synthetic_phase_closing(roots, release_id, candidate_id, account_id=account_id,
                                               advance_id=advance_id, opening_record_digest=opening_record_digest)
    except SyntheticClosingUnavailable as error:
        # The actual source rejected incomplete/late facts before any stage.
        return {"status": "hold", "reason": error.reason, "reason_zh": "收盘输入缺失或超过15:31，保留开盘，不补订单",
                "missing_fields": error.missing_fields, "late_fields": error.late_fields,
                "last_complete_day": state["last_complete_day"], "opening_record_digest": opening_record_digest,
                "nav": None, "closing_orders": None, "actual_forward": False, "schedule_enabled": False}
    except IncompleteClosingValuation as error:
        return {"status": "hold", "reason": "incomplete_closing_valuation", "reason_zh": str(error),
                "last_complete_day": state["last_complete_day"], "opening_record_digest": opening_record_digest,
                "nav": None, "closing_orders": None, "actual_forward": False, "schedule_enabled": False}


def _daily_snapshot(roots, release_id, candidate_id, account_id):
    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, checkpoint):
        ledger = _account(roots, release_id, candidate_id, account_id)
        current = ledger.synthetic_phase_authority()
        checkpoint()
        return ledger.identity, current


def _daily_opening_order(book, *, closing_recorded=False, missed=False):
    if book is None:
        return None
    order, attempt = book["pending_order"], book["attempt"]
    if order is None:
        status = "无前一日待单"
    elif attempt is None:
        status = "原待单的开盘尝试不可核"
    elif attempt["batch_complete"]:
        status = "原待单已消费"
    else:
        status = "开盘尝试未完成；列示原订单未成交或未完成腿"
    if missed:
        status += "；该日决策已错过，禁止补单"
    elif not closing_recorded:
        status += "；尚未产生收盘决策，由原策略在获准收盘时判定是否重试"
    return {"status_zh": status, "original_order": order, "attempt": attempt,
            "retry_state_at_opening": book["retry_state"]}


def _daily_report(day, slot, account_id, *, status, reason, current=None, enabled=True, missing=(), late=(), conflicts=()):
    result = {"scope": "named_synthetic_phase_daily_check_v1", "data_kind": "synthetic", "actual_forward": False,
              "schedule_enabled": False, "one_shot": True, "execution_enabled": enabled, "account_id": account_id,
              "date": day, "time_slot": slot, "status": status, "reason_zh": reason,
              "opening_recorded": False, "closing_recorded": False, "last_complete_day": None, "previous_complete_day": None,
              "last_opening_day": None, "prior_pending_close_day": None, "prior_pending_close_opening_digest": None,
              "prior_pending_opening_accounts": None, "accounts": None, "pending_orders": None, "missed_original_orders": None,
              "pending_orders_status_zh": "未核新收盘订单", "missing_fields": list(missing),
              "late_fields": list(late), "conflict_fields": list(conflicts), "next_action_zh": "不推进经济阶段"}
    if current is None:
        return result
    opening, closing = current["openings"].get(day), current["closings"].get(day)
    last_day = current["dates"][-1] if current["dates"] else None
    last_opening_day = max(current["openings"], default=None)
    prior_pending = (last_opening_day if last_opening_day and last_opening_day < day
                     and last_opening_day not in current["closings"] and not current["missed"] else None)
    result.update(opening_recorded=opening is not None, closing_recorded=closing is not None, last_opening_day=last_opening_day,
                  prior_pending_close_day=prior_pending, last_complete_day=last_day,
                  previous_complete_day=(closing["report"]["previous_complete_day"] if closing else last_day))
    if prior_pending is not None:
        previous = current["openings"][prior_pending]
        result["prior_pending_close_opening_digest"] = digest(previous)
        result["prior_pending_opening_accounts"] = {
            role: {"recorded_opening_fills": book["fills"], "recorded_opening_fees": sum(f["fee"] for f in book["fills"]),
                   "opening_order": _daily_opening_order(book)} for role, book in previous["accounts"].items()}
    last_closing = current["closings"].get(last_day)
    if closing is not None:
        result["pending_orders"] = closing["next_orders"]
        result["pending_orders_status_zh"] = "今日收盘已封存；仅列实际下一有效日待单"
    elif last_closing is not None and opening is None and last_closing["next_day"] and last_closing["next_day"] >= day and prior_pending is None and not current["missed"]:
        result["pending_orders"] = last_closing["next_orders"]
        result["pending_orders_status_zh"] = "上一完整日已封存的待单；当天未提前成交"
    elif opening is not None or prior_pending is not None:
        result["pending_orders_status_zh"] = "原开盘尝试见记录；收盘未完成，尚无新收盘待单"
    roles = ("candidate", "benchmark", "buy_hold")
    missed_attempt = current["attempts"][-1] if current["missed"] else None
    result["accounts"] = {}
    for role in roles:
        book = opening["accounts"][role] if opening else None
        complete = closing["report"]["accounts"][role] if closing else None
        fills = book["fills"] if book else []
        result["accounts"][role] = {"recorded_opening_fills": fills, "recorded_opening_fees": sum(fill["fee"] for fill in fills),
                                    "closing_fills": 0, "nav": complete["nav"] if complete else None,
                                    "return": complete["return"] if complete else None,
                                    "opening_order": _daily_opening_order(book, closing_recorded=closing is not None,
                                                                         missed=missed_attempt is not None and missed_attempt["date"] == day)}
    if missed_attempt is not None:
        # A terminal day disables executable pending orders even if the
        # clock rolls back to an earlier, historically completed close.
        result["pending_orders"] = None
        attempt = missed_attempt
        evidence = attempt.get("authority", {}).get("miss_evidence")
        if evidence is not None:
            if (evidence["phase"] == "opening" and last_closing is not None and last_closing["next_day"] == attempt["date"]):
                result["missed_original_orders"] = last_closing["next_orders"]
            result["pending_orders_status_zh"] = "该日阶段已错过；原待单不得晚补，无新收盘订单"
            result.update(status="missed", reason_zh=evidence["reason_zh"], missed_day=attempt["date"], missed_phase=evidence["phase"],
                          missing_fields=evidence["missing_fields"], late_fields=evidence["late_fields"],
                          conflict_fields=evidence["conflict_fields"], next_action_zh="终态已封存；不补订单或跳日")
    elif status == "completed":
        result["next_action_zh"] = "下次交易日08:30只核已提交状态及待单"
    elif status == "technical_hold":
        result["next_action_zh"] = "同日尚未终态时仅可续接原截止前已核事实"
    elif status == "recovery_only":
        result["next_action_zh"] = "仅核状态；18:00前不推进"
    if prior_pending is not None:
        result["reason_zh"] += f"；{prior_pending}已记开盘但收盘尚未提交"
        result["next_action_zh"] = "上一交易日未闭账；仅核异常，不补决策或跳日"
    return result


def check_synthetic_phase_daily(roots, release_id, candidate_id, *, account_id, enabled=False):
    """One explicitly enabled local synthetic check; no external time, data or scheduling."""
    now = _daily_clock().astimezone(ZoneInfo("Asia/Shanghai"))
    day, slot = now.date().isoformat(), _daily_slot(now)
    if enabled is not True:
        return _daily_report(day, slot, account_id, status="disabled", reason="合成单次日检默认关闭", enabled=False)
    if _ACTIVE_DAILY_CHECK.get() is not None:
        raise ValueError("Synthetic daily invocation is already active")
    try:
        identity, current = _daily_snapshot(roots, release_id, candidate_id, account_id)
    except (ValueError, OSError, sqlite3.Error):
        return _daily_report(day, slot, account_id, status="authority_hold", reason="当前同版合成账户或准入不可核")
    def report(status, reason, *, latest=current, **fields):
        return _daily_report(day, slot, account_id, status=status, reason=reason, current=latest, **fields)
    if current["missed"]:
        return report("missed", "既有错过终态；不得补单或跳日")
    if current["activation"] is None or current["paused"] or current["revoked"] or current["phase_revocations"]:
        return report("authority_hold", "账户未激活、已暂停或授权已撤回")
    try:
        activation, state, grants = check_synthetic_phase_state(roots, identity, current["approval"], current)
    except (ValueError, KeyError, TypeError):
        return report("authority_hold", "当前合成账户或独立行情授权不可核")
    if day in current["closings"]:
        return report("completed", "今日合成完整日已封存；仅复读")
    calendar = grants[OPENING_PURPOSE][1]["calendar"]
    if day not in calendar:
        return report("rest_day", "权威日历非交易日，不推进经济阶段")
    if slot == "not_due":
        return report("not_due", "尚未到08:30状态核对时段")
    if slot == "recovery_only":
        return report("recovery_only", "08:30至18:00仅核已提交状态、待单和异常")
    if state["target_day"] != day:
        return report("calendar_hold", "今天不是账户紧邻待处理交易日；不补前日，不跳日")
    token = _ACTIVE_DAILY_CHECK.set(_DailyCheckContext(digest(identity), day, get_ident(), now, now))
    held = None
    try:
        opening = state["opening"]
        if opening is None:
            opening = advance_synthetic_phase_opening(roots, release_id, candidate_id, account_id=account_id,
                advance_id=f"daily:{day}:opening", expected_day=day, expected_prior_head=state["head"])
        if opening.get("status") != "missed":
            outcome = advance_synthetic_phase_closing(roots, release_id, candidate_id, account_id=account_id,
                advance_id=f"daily:{day}:closing", opening_record_digest=digest(opening))
            if outcome.get("status") == "hold":
                held = outcome
    except (ValueError, OSError, RuntimeError, sqlite3.Error):
        # No exception alone establishes missed market evidence. The only
        # terminal writer is the checked actual source-proof path above.
        held = {"reason_zh": "当前阶段技术中断或权限/时钟复核失败；不补造行情或决策"}
    finally:
        _ACTIVE_DAILY_CHECK.reset(token)
    try:
        _, latest = _daily_snapshot(roots, release_id, candidate_id, account_id)
    except (ValueError, OSError, sqlite3.Error):
        return report("authority_hold", "处理后账户状态待核；不得重新执行")
    if day in latest["closings"]:
        return report("completed", "今日合成完整日已封存；收盘不重复成交", latest=latest)
    if latest["missed"]:
        return report("missed", "明确缺失、迟到或冲突，合成阶段已错过", latest=latest)
    if held is not None:
        return report("technical_hold", held["reason_zh"], latest=latest, missing=held.get("missing_fields", ()),
                      late=held.get("late_fields", ()), conflicts=held.get("conflict_fields", ()))
    return report("technical_hold", "处理未完成，保留已记开盘及最后完整日", latest=latest)


def revoke_synthetic_phase_data_grant(roots, release_id, candidate_id, *, account_id, purpose, revoked_by, confirm):
    """Narrow the existing independent phase approval, never erase the record or book an opening."""
    _confirmed(confirm)
    check_phase_purpose(purpose)
    text(revoked_by, "synthetic phase Data revoker")
    ledger = _account(roots, release_id, candidate_id, account_id)
    with _record_authority(roots, ledger, "revoke") as (stack, current, _):
        grant = current["phase_grants"].get(purpose)
        if grant is None:
            raise ValueError("Unknown independent synthetic phase Data grant")
        record = current["phase_revocations"].get(purpose) or {
            "purpose": purpose, "grant_digest": digest(grant["grant"]), "revoked_by": revoked_by,
            "revoked_at": datetime.now(UTC).isoformat(), "actual_forward": False,
        }
        return _stage(stack, ledger, "revoke", current, record, ())


def _real_account_current(roots, ledger, db, identifiers):
    """Only the real account owner reads both independent current grants in its transaction."""
    approval, revoked = ledger._pending_authority(db)
    check_pending_account_approval(roots, ledger.identity, approval)
    if revoked is not None:
        raise ValueError("Real forward account approval is revoked")
    grants = {}
    for purpose, identifier in identifiers.items():
        record, retired = ledger._real_data_record(db, approval, purpose, identifier)
        if retired is not None:
            raise ValueError("Independent real phase Data grant is revoked")
        check_pending_data_grant_record(roots, ledger.identity, approval, record)
        grants[purpose] = record
    state = read_real_phase_records(db, ledger.identity, approval)
    activation = state["activation"]
    if activation is not None:
        if datetime.fromisoformat(activation["expires_at"]) <= datetime.now(UTC):
            raise ValueError("Real forward activation expired")
        for purpose, prefix in ((WARMUP_DATA_PURPOSE, "history"), (FORWARD_DATA_PURPOSE, "forward")):
            record = grants[purpose]
            if (record["grant"]["data_authorization_id"] != activation[f"{prefix}_authorization_id"]
                    or digest(record["grant"]) != activation[f"{prefix}_grant_digest"]
                    or digest(record["source"]) != activation[f"{prefix}_source_digest"]):
                raise ValueError("Real phase requires the exact original activation Data grants")
        check_real_activation(ledger.identity, approval, grants[WARMUP_DATA_PURPOSE], grants[FORWARD_DATA_PURPOSE], activation)
    return approval, state, grants


@contextmanager
def _real_phase_transaction(roots, release_id, candidate_id, *, receipt_id, account_id, identifiers, phase=None, day=None):
    """Actual A -> history -> forward -> account, with owner-held sole final commit.

    This is a private implementation of fixed public business requests, not a
    registration API or caller-controlled connection/finalizer.
    """
    pending_account_id(account_id)
    stage = None
    checks = []
    committed = False
    owner_thread = get_ident()
    started = datetime.now(UTC)

    def commit_account():
        nonlocal committed
        if committed or stage is None or get_ident() != owner_thread:
            raise ValueError("No actual live real phase staged account")
        ledger, db, storage_check, expected, selected = stage
        if not db.in_transaction:
            raise ValueError("Real phase lost its actual staged account transaction")
        storage_check()
        if _real_account_current(roots, ledger, db, selected) != expected:
            raise ValueError("Real phase account/authority changed before publication")
        storage_check()
        if phase is not None:
            _check_real_phase_time(day, phase, ledger.identity["clock"], started)
        db.commit()
        committed = True

    def finalize():
        if stage is None or len(checks) != 2 or get_ident() != owner_thread:
            raise ValueError("Real phase finalizer has no actual source/account custody")
        checks[0]()
        checks[1].finalize()

    with ExitStack() as held:
        with open_real_forward_economic_release(
                roots, release_id, candidate_id, receipt_id, finalize=finalize) as (release, bundle, report, a_check):
            identity = pending_account_identity(roots, release, bundle, report, account_id)
            ledger = ShadowLedger.for_pending_forward_account(roots.data, identity)
            with ledger._exclusive_account_storage(create=False, label="pending real forward", read_only=True) as (db, current):
                if identifiers is None:
                    approval, revoked = ledger._pending_authority(db)
                    saved = read_real_phase_records(db, identity, approval)["activation"]
                    if revoked is not None or saved is None:
                        raise ValueError("Real forward phase requires current explicit activation")
                    identifiers = {WARMUP_DATA_PURPOSE: saved["history_authorization_id"],
                                   FORWARD_DATA_PURPOSE: saved["forward_authorization_id"]}
                prior = _real_account_current(roots, ledger, db, identifiers)
                current()
            approval, _, grants = prior
            sources = {}
            for purpose in (WARMUP_DATA_PURPOSE, FORWARD_DATA_PURPOSE):
                record = grants[purpose]
                # Both actual source contexts remain held until A's finalizer.
                scope, source, checkpoint = held.enter_context(open_verified_real_forward_source_lease(
                    roots, identity, approval, purpose=purpose, source_reference_digest=digest(record["source"]),
                    finalize=commit_account if purpose == FORWARD_DATA_PURPOSE else None))
                if (scope, source) != (record["scope"], record["source"]):
                    raise ValueError("Real phase actual independent source differs from stored grant")
                checks.append(checkpoint)
                sources[purpose] = (scope, source, checkpoint)
            db, storage_check, _, _ = held.enter_context(ledger._exclusive_account_storage(
                create=False, label="pending real forward", staged=True))
            current = _real_account_current(roots, ledger, db, identifiers)
            if current != prior:
                raise ValueError("Real phase account changed while acquiring source/account custody")
            a_check()
            for check in checks:
                check()
            yield ledger, db, current, sources, (release, bundle, report, a_check)
            expected = _real_account_current(roots, ledger, db, identifiers)
            stage = (ledger, db, storage_check, expected, identifiers)
        if not committed:
            raise ValueError("Real phase write was not finalized")


def activate_real_forward_account(roots, release_id, candidate_id, *, receipt_id, account_id,
                                  history_authorization_id, forward_authorization_id,
                                  activation_id, approved_by, expires_at, confirm):
    """Explicit activation of an already approved real-shaped account; no market body or economic day."""
    if confirm is not True:
        raise ValueError("Explicit independent real forward activation confirmation required")
    request = {"activation_id": text(activation_id, "activation ID"),
               "approved_by": text(approved_by, "activation approver"), "expires_at": expires_at}
    identifiers = {WARMUP_DATA_PURPOSE: text(history_authorization_id, "history authorization"),
                   FORWARD_DATA_PURPOSE: text(forward_authorization_id, "forward authorization")}
    with _real_phase_transaction(roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
                                 identifiers=identifiers) as (ledger, db, current, _, _):
        approval, state, grants = current
        existing = state["activation"]
        if existing is not None:
            if {key: existing[key] for key in request} != request:
                raise ValueError("Real forward activation already has an immutable different approval")
            return existing
        activation = build_real_activation(ledger.identity, approval, grants[WARMUP_DATA_PURPOSE],
                                           grants[FORWARD_DATA_PURPOSE], request, now=datetime.now(UTC))
        db.execute("INSERT INTO real_forward_activation VALUES (1,?,?)",
                   (digest([ledger.identity, approval, activation]), canonical_json(activation)))
        return activation


class _AlreadyRealPhaseCommitted(ValueError):
    pass


def _check_real_phase_time(day, phase, clock, started):
    cutoff = session_cutoff(day, opening=True) if phase == "opening" else observed_signal_cutoff(day, clock)
    now = datetime.now(UTC)
    if now < started or now < cutoff or now.astimezone(cutoff.tzinfo).date().isoformat() != day:
        raise ValueError("Real phase cannot run before cutoff, after its local date, or on clock regression")
    return now


def _real_phase_existing(state, phase, day, reference):
    if phase == "opening":
        record = state["openings"].get(day)
        if record is not None and record["prior_complete_digest"] != reference:
            raise ValueError("Real opening request differs from existing immutable prior head")
    else:
        record = state["closings"].get(day)
        if record is not None and record["opening_digest"] != reference:
            raise ValueError("Real closing request differs from existing immutable opening")
    return record


def _recover_real_phase(roots, release_id, candidate_id, receipt_id, account_id, phase, day, reference):
    """Read exact stored phase only, with both current source permissions; no market body."""
    with open_real_forward_release(roots, release_id, candidate_id, receipt_id) as (release, bundle, report, a_check), ExitStack() as sources:
        identity = pending_account_identity(roots, release, bundle, report, account_id)
        ledger = ShadowLedger.for_pending_forward_account(roots.data, identity)
        approval, state, grants = ledger.real_forward_phase_authority(roots, checkpoint=a_check)
        existing = _real_phase_existing(state, phase, day, reference)
        if existing is None:
            return None
        checks = []
        for purpose in (WARMUP_DATA_PURPOSE, FORWARD_DATA_PURPOSE):
            record = grants[purpose]
            scope, source, checkpoint = sources.enter_context(open_verified_real_forward_source_lease(
                roots, identity, approval, purpose=purpose, source_reference_digest=digest(record["source"])))
            if (scope, source) != (record["scope"], record["source"]):
                raise ValueError("Real phase recovery source differs")
            checks.append(checkpoint)
        for check in checks:
            check()
        if ledger.real_forward_phase_authority(roots, checkpoint=a_check) != (approval, state, grants):
            raise ValueError("Real phase changed during recovery")
        return existing


def _phase_facts(scope, source, days, raw, calendar, day, now, *, phase=None, historical=False):
    found, missing, late = checked_facts(scope, source, days, raw, calendar=calendar,
                                         checked_at=now, use_day=day, phase=phase, historical=historical)
    if missing or late:
        raise ValueError("Real phase contains missing or late original-cutoff observations")
    return tuple(fact for _, fact in sorted(found.items()))


def _real_valuation_archive(state):
    archive = {}
    for day in sorted(state["closings"]):
        values = state["closings"][day]["valuation_archive"]
        if values is not None:
            if set(archive).intersection(values):
                raise ValueError("Real market valuation archive overlaps a sealed previous day")
            archive.update(values)
    return archive or None


def _real_phase_advance(roots, release_id, candidate_id, *, receipt_id, account_id, phase, day, reference):
    existing = _recover_real_phase(roots, release_id, candidate_id, receipt_id, account_id, phase, day, reference)
    if existing is not None:
        return existing
    try:
        with _real_phase_transaction(roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
                                     identifiers=None, phase=phase, day=day) as (ledger, db, current, sources, a):
            approval, state, grants = current
            if _real_phase_existing(state, phase, day, reference) is not None:
                raise _AlreadyRealPhaseCommitted("Another real phase committed")
            activation = state["activation"]
            checked = real_phase_state(state)
            scope, source, forward_check = sources[FORWARD_DATA_PURPOSE]
            history_scope, history_source, history_check = sources[WARMUP_DATA_PURPOSE]
            forward_grant = grants[FORWARD_DATA_PURPOSE]["grant"]
            history_grant = grants[WARMUP_DATA_PURPOSE]["grant"]
            started = datetime.now(UTC)
            now = _check_real_phase_time(day, phase, scope["clock"], started)
            expected, history_tail, _ = checked_phase_state(
                checked, scope, approval, source, forward_grant, phase, now=now)
            if day != expected or (phase == "opening" and reference != state["head"]
                                   or phase == "closing" and reference != digest(state["opening"])):
                raise ValueError("Real phase differs from the next calendar day and exact recorded head/opening")
            calendar = tuple(source["calendar"])
            raw = forward_check.phase_facts(day, phase)
            now = _check_real_phase_time(day, phase, scope["clock"], started)
            facts = _phase_facts(scope, source, (day,), raw, calendar, day, now, phase=phase)
            history, history_raw = (), None
            if phase == "closing" and not state["rows"]:
                history_raw = history_check.warmup_tail_facts(history_tail) if history_tail else {}
                now = _check_real_phase_time(day, phase, scope["clock"], started)
                history = _phase_facts(history_scope, history_source, history_tail, history_raw,
                                       calendar, day, now, historical=True)
            availability = ForwardPhaseAvailability(
                day, phase, "ready", "verified_phase_inputs", "当前已核实际阶段事实",
                scope_digest=digest(scope), calendar_digest=source["calendar_digest"], calendar=calendar,
                facts=facts, warmup=history, data_authorization_id=forward_grant["data_authorization_id"],
                historical_authorization_id=history_grant["data_authorization_id"] if phase == "closing" else None,
                source_version=source["source_version"],
                historical_source_version=history_source["source_version"] if phase == "closing" else None,
                activation_digest=digest(activation), last_complete_digest=state["head"],
                opening_digest=digest(state["opening"]) if phase == "closing" else None, ready=True)
            prefix = [row["snapshot"] for row in state["rows"]]
            resume_state = state["closings"][state["rows"][-1]["date"]]["resume_state"] if prefix else None
            valuation = _real_valuation_archive(state)
            _, bundle, _, a_check = a
            package, restored = named_validation.restore_named_forward_package(roots, release_id, candidate_id)
            if restored != bundle:
                raise ValueError("Real phase package changed from admitted bundle")

            def current_check():
                a_check()
                history_check()
                forward_check()
                _check_real_phase_time(day, phase, scope["clock"], started)
                if _real_account_current(roots, ledger, db, {
                        WARMUP_DATA_PURPOSE: history_grant["data_authorization_id"],
                        FORWARD_DATA_PURPOSE: forward_grant["data_authorization_id"]}) != current:
                    raise ValueError("Real phase account changed during computation")

            options = dict(phase=availability, history=history, expected_prefix=prefix, resume_state=resume_state,
                           valuation_archive=valuation, checkpoint=current_check)
            if phase == "opening":
                economy = real_forward_opening_economics(ledger.identity, package, bundle["parameters"], **options)
                record = build_real_opening_record(activation, day, state["head"], raw, economy)
                table = "real_forward_openings"
            else:
                opening = state["opening"]
                opening_facts = _phase_facts(scope, source, (day,), opening["facts"], calendar, day, now, phase="opening")
                result = real_forward_closing_economics(ledger.identity, package, bundle["parameters"],
                                                        opening=opening, opening_facts=opening_facts, **options)
                continuation = result.pop("resume_state")
                valuation_update = result.pop("valuation_archive")
                archive = dict(opening["facts"])
                for key, fact in raw.items():
                    if key in archive and archive[key]["value"] != fact["value"]:
                        raise ValueError("Real opening/closing share-event evidence conflicts")
                    archive.setdefault(key, fact)
                project_accounts(ledger.identity, [*prefix, result])
                if any(book["equity"]["nav"] is None for book in result["accounts"].values()):
                    raise ValueError("Missing real closing valuation; keep immutable opening")
                record = build_real_closing_record(activation, opening, raw, archive, result, continuation,
                                                  history_archive=history_raw, valuation_archive=valuation_update)
                table = "real_forward_closings"
            current_check()
            db.execute(f"INSERT INTO {table} VALUES (?,?,?)",
                       (day, digest([ledger.identity, approval, record]), canonical_json(record)))
            if phase == "closing":
                row = real_session_row(activation, record)
                prior = state["head"] if state["head"] is not None else digest(ledger.identity)
                db.execute("INSERT INTO sessions VALUES (?,?,?)", (day, digest([prior, row]), canonical_json(row)))
            return record
    except _AlreadyRealPhaseCommitted:
        recovered = _recover_real_phase(roots, release_id, candidate_id, receipt_id, account_id, phase, day, reference)
        if recovered is None:
            raise ValueError("Real phase concurrent commit could not be recovered") from None
        return recovered


def advance_real_forward_opening(roots, release_id, candidate_id, *, receipt_id, account_id, expected_day, expected_prior_head):
    """Only the internally checked next real opening or exact immutable stored phase."""
    session(expected_day, "asserted real opening day")
    if expected_prior_head is not None:
        sha256_text(expected_prior_head, "asserted prior complete head")
    return _real_phase_advance(roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
                                phase="opening", day=expected_day, reference=expected_prior_head)


def advance_real_forward_closing(roots, release_id, candidate_id, *, receipt_id, account_id, expected_day, opening_record_digest):
    """Only the exact current real close or readback of the already committed same opening."""
    session(expected_day, "asserted real closing day")
    sha256_text(opening_record_digest, "asserted immutable opening digest")
    return _real_phase_advance(roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
                                phase="closing", day=expected_day, reference=opening_record_digest)
