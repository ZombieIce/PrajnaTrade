"""Mode-bound B account identity and physical owner readback, with no delayed Data source import."""

import fcntl
import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.workspace.setup import owner_workspace_reference
from prajna_core.workspace.storage import open_existing_directory

from .delayed_forward_records import _create_delayed_record_schema
from .forward_drill_identity import forward_drill_identity
from .forward_drill_state import verify_forward_drill_approval
from .ledger import ShadowLedger
from .named_release import open_shadow_release_lease
from .pending_forward_authority import (
    check_pending_account_approval,
    register_pending_opening_stage,
)


class _DelayedLedger(ShadowLedger):
    """Use original private physical storage/rollback-journal owner with separate B schema."""

    def __init__(self, data, identity, *, create=False):
        if identity.get("tracking_mode") != "daily_delayed":
            raise ValueError("Expected immutable B tracking mode")
        synthetic = identity.get("data_kind") == "synthetic"
        namespace = "shadow_named_forward_drills" if synthetic else "shadow_named_forward_accounts"
        self._open_namespace(data, {**identity, "mode": "daily-delayed"},
                             namespace, "authority", owner=identity["account_id"], create=create)
        self._forward_drill = False
        self._delayed = True
        self.identity = identity
        if not create and not self.path.is_file():
            raise ValueError("Unknown delayed daily account")

    def _initialize_schema(self, db):
        db.execute("BEGIN EXCLUSIVE")
        try:
            for table in ("pending_forward_identity", "pending_forward_approval", "pending_forward_revocation"):
                db.execute(f"CREATE TABLE {table} (singleton INTEGER PRIMARY KEY CHECK(singleton=1), fingerprint TEXT NOT NULL,payload TEXT NOT NULL)")
                for action in ("UPDATE", "DELETE"):
                    db.execute(f"CREATE TRIGGER no_{table}_{action.lower()} BEFORE {action} ON {table} "
                               "BEGIN SELECT RAISE(ABORT,'Immutable delayed account approval'); END")
            _create_delayed_record_schema(db)
            db.commit()
        except BaseException:
            db.rollback()
            raise

    def _pending_authority(self, db, *, allow_empty=False):
        identity = db.execute("SELECT fingerprint,payload FROM pending_forward_identity").fetchone()
        approval_row = db.execute("SELECT fingerprint,payload FROM pending_forward_approval").fetchone()
        revoked = db.execute("SELECT fingerprint,payload FROM pending_forward_revocation").fetchone()
        if allow_empty and identity is None and approval_row is None and revoked is None:
            if (db.execute("SELECT 1 FROM delayed_forward_binding").fetchone()
                    or db.execute("SELECT 1 FROM delayed_forward_days").fetchone()):
                raise ValueError("Incomplete delayed account")
            return None, None
        if identity != (digest(self.identity), canonical_json(self.identity)) or approval_row is None:
            raise ValueError("Delayed account identity or approval differs")
        approval = json.loads(approval_row[1])
        if approval_row != (digest([self.identity, approval]), canonical_json(approval)):
            raise ValueError("Invalid delayed account approval")
        if revoked:
            row = json.loads(revoked[1])
            if revoked != (digest([self.identity, approval, row]), canonical_json(row)):
                raise ValueError("Invalid delayed account revocation")
            return approval, row
        return approval, None

    def stage_open(self, request, stack, *, synthetic=False):
        db, current, directory, handle = stack.enter_context(self._exclusive_account_storage(
            create=True, label="delayed forward", staged=True))
        approval, revoked = self._pending_authority(db, allow_empty=True)
        if revoked is not None or db.execute("SELECT 1 FROM delayed_forward_days").fetchone():
            raise ValueError("Delayed account already tracking or revoked; use report")
        if approval is None:
            approval = {**request, "approved_at": datetime.now(UTC).isoformat()}
            db.execute("INSERT INTO pending_forward_identity VALUES (1,?,?)", (digest(self.identity), canonical_json(self.identity)))
            db.execute("INSERT INTO pending_forward_approval VALUES (1,?,?)",
                       (digest([self.identity, approval]), canonical_json(approval)))
        elif {key: approval.get(key) for key in request} != request:
            raise ValueError("Delayed account approval is immutable")
        current()
        if synthetic:
            verify_forward_drill_approval(approval)
            return approval, db, current
        register_pending_opening_stage(self.identity, self.path, request, approval, db=db, directory=directory, handle=handle)
        return approval


def _authenticated(roots, identity, ledger, db):
    approval, revoked = ledger._pending_authority(db)
    if revoked is not None:
        raise ValueError("Delayed account approval revoked")
    if identity["data_kind"] == "synthetic":
        if identity["owner"] != owner_workspace_reference(roots) or identity["operator_uid"] != os.geteuid():
            raise ValueError("Delayed synthetic account owner changed")
        verify_forward_drill_approval(approval)
    else:
        check_pending_account_approval(roots, identity, approval)
    return approval


def _synthetic_identity(roots, release, bundle, report, account_id):
    identity = forward_drill_identity(roots, release.release_id, release.candidate_digest, account_id)
    return {**identity, "tracking_mode": "daily_delayed", "owner": owner_workspace_reference(roots),
            "operator_uid": os.geteuid(), "runtime_identity": bundle["candidate"]["runtime_identity"],
            "validation_report_digest": digest(report), "release_admission_digest": digest(release.admission_record),
            "admitted_at": release.admission_record["approved_at"]}


@contextmanager
def _drill_mode_lock(ledger, *, synthetic_delayed):
    directory = open_existing_directory(ledger.path.parent.parent)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        other = ledger.path.parent.parent / ("forward_drill" if synthetic_delayed else "daily-delayed") / "shadow.sqlite"
        if other.exists() or other.is_symlink():
            raise ValueError("Synthetic account ID belongs to an immutable different drill mode")
        yield
    finally:
        os.close(directory)


@contextmanager
def open_verified_delayed_drill_account(roots, release_id, candidate_id, *, account_id, receipt_id=None):
    """Read only current independent synthetic B account approval for Data operator."""
    with open_shadow_release_lease(roots, release_id, candidate_id) as (release, bundle, report, release_check):
        if receipt_id is not None and release.validation_receipt_id != receipt_id:
            raise ValueError("Synthetic delayed release receipt differs")
        identity = _synthetic_identity(roots, release, bundle, report, account_id)
        ledger = _DelayedLedger(roots.data, identity)

        def current_approval():
            with ledger._exclusive_account_storage(create=False, label="delayed drill", read_only=True) as (db, current):
                result = _authenticated(roots, identity, ledger, db)
                current()
                return result

        approval = current_approval()

        def checkpoint():
            release_check()
            if current_approval() != approval:
                raise ValueError("Synthetic delayed account approval changed")

        checkpoint()
        yield identity, approval, checkpoint
        checkpoint()
