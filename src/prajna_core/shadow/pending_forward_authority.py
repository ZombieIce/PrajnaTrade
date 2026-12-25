"""Real pending account approval from the actual typed lease, without storage imports."""
import fcntl
import os
import re
import sqlite3
import stat
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import get_ident

from prajna_core.contracts.schema import canonical_json, digest, number, sha256_text, text
from prajna_core.workspace.setup import owner_workspace_reference
from prajna_core.workspace.storage import open_existing_directory

from .forward_release import (
    open_real_forward_account_release,
    open_real_forward_data_authorization_release,
)
from .ledger_path import shadow_ledger_path

PENDING_FORWARD_SCOPE = "named_real_pending_forward_account_v1"
PENDING_FORWARD_PURPOSE = "personal_real_forward_account_only"
FORWARD_DATA_PURPOSE = "personal_real_forward_data_only"
WARMUP_DATA_PURPOSE = "personal_real_forward_historical_warmup_only"
_DATA_SCOPES = {FORWARD_DATA_PURPOSE: "named_real_forward_data_grant_v1",
                WARMUP_DATA_PURPOSE: "named_real_forward_warmup_grant_v1"}
_OPENING_CONTEXT = ContextVar("pending_forward_opening_context", default=None)
_LIVE_OPENINGS = {}


def pending_account_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", value):
        raise ValueError("Invalid pending forward account ID")
    return value


def pending_account_identity(roots, release, bundle, report, account_id, *, tracking_mode=None):
    candidate = bundle["candidate"]
    rules = candidate["execution_rules"]
    warmup = rules["warmup_sessions"]
    if (type(warmup) is not int or warmup < 0 or warmup != len(bundle["discovery_window"]["warmup"])
            or number(candidate["cost_rules"]["initial_cash"], "initial cash") <= 0):
        raise ValueError("Pending forward account requires the exact admitted warmup and positive cash")
    policy = release.admission_record["personal_tracking_policy"]
    admitted_at = datetime.fromisoformat(release.admission_record["approved_at"])
    release_expiry = datetime.fromisoformat(policy["expires_at"])
    if (admitted_at.utcoffset() is None or release_expiry.utcoffset() is None
            or admitted_at > datetime.now(UTC) or admitted_at >= release_expiry):
        raise ValueError("Invalid real release admission time")
    if tracking_mode not in (None, "daily_delayed"):
        raise ValueError("Unknown pending account tracking mode")
    return {
        **({"tracking_mode": tracking_mode} if tracking_mode else {}),
        "scope": PENDING_FORWARD_SCOPE, "data_kind": "real", "mode": "forward", "account_id": pending_account_id(account_id),
        "owner": owner_workspace_reference(roots), "operator_uid": os.geteuid(),
        "strategy_id": bundle["strategy_id"], "release_id": release.release_id,
        "candidate_digest": release.candidate_digest, "validation_receipt_id": release.validation_receipt_id,
        "validation_report_digest": digest(report), "release_admission_digest": digest(release.admission_record),
        "admitted_at": admitted_at.isoformat(), "release_expires_at": policy["expires_at"],
        "runtime_identity": candidate["runtime_identity"],
        "strategy_identity": candidate["strategy_code_identity"], "account_roles": rules["account_roles"],
        "cost_rules": candidate["cost_rules"], "clock": rules["clock"], "warmup_sessions": warmup,
        "source_reference_digest": digest(bundle["named_reference"]),
        "validation_scoring_sessions": report["scoring_sessions"], "validation_mode": "personal_validation",
        "assessment_kind": report["assessment_kind"],
    }


def check_pending_account_owner(roots, identity):
    if identity["owner"] != owner_workspace_reference(roots) or identity["operator_uid"] != os.geteuid():
        raise ValueError("Pending forward account owner or local operator changed")


def check_pending_account_approval(roots, identity, approval, *, active=True):
    check_pending_account_owner(roots, identity)
    if (set(approval) != {"id", "approved_by", "purpose", "owner", "operator_uid", "approved_at", "expires_at"}
            or approval["purpose"] != PENDING_FORWARD_PURPOSE or approval["owner"] != identity["owner"]
            or approval["operator_uid"] != identity["operator_uid"]):
        raise ValueError("Invalid pending forward account approval purpose or owner")
    text(approval["id"], "independent account approval ID")
    text(approval["approved_by"], "independent account approver")
    approved = datetime.fromisoformat(approval["approved_at"])
    expiry = datetime.fromisoformat(approval["expires_at"])
    release_expiry = datetime.fromisoformat(identity["release_expires_at"])
    admitted_at = datetime.fromisoformat(identity["admitted_at"])
    if (any(stamp.utcoffset() is None for stamp in (approved, expiry, release_expiry, admitted_at))
            or approved > datetime.now(UTC) or not admitted_at <= approved < expiry <= release_expiry):
        raise ValueError("Invalid pending forward account approval interval")
    if active:
        _account_expiry(approval["expires_at"])


def check_live_pending_approval(roots, identity, approval, checkpoint):
    check_pending_account_approval(roots, identity, approval)
    checkpoint()
    check_pending_account_approval(roots, identity, approval)



def _account_expiry(value):
    expiry = datetime.fromisoformat(value)
    if expiry.utcoffset() is None:
        raise ValueError("Account approval expiry requires an aware timestamp")
    if expiry <= datetime.now(UTC):
        raise ValueError("Account approval expired")
    return expiry.astimezone(UTC).isoformat()



@dataclass
class _StagedOpening:
    db: sqlite3.Connection
    directory: int
    handle: int
    identity: dict
    approval: dict
    grant_record: dict | None = None


@dataclass
class _ActiveOpening:
    roots: object
    path: Path
    owner_thread: int
    identity_digest: str
    request_digest: str
    checkpoint: object
    stage: _StagedOpening | None = None
    committed: bool = False
    kind: str = "opening"
    approval_digest: str | None = None
    source_checkpoint: object = None


@contextmanager
def pending_opening_authority(roots, release_id, candidate_id, *, receipt_id, account_id, approval_id,
                              approved_by, expires_at, confirm, tracking_mode=None):
    """Acquire actual finalizing A custody; only its finalizer can commit a staged account."""
    if confirm is not True:
        raise ValueError("Explicit independent pending forward account approval required: --confirm")
    if _OPENING_CONTEXT.get() is not None:
        raise ValueError("Pending forward opening must not reenter an active account approval context")
    pending_account_id(account_id)
    text(approval_id, "independent account approval ID")
    text(approved_by, "independent account approver")
    expiry = _account_expiry(expires_at)
    key = object()
    token = None
    mode_directory = None

    def finalize():
        active = _require_active_opening()
        if _OPENING_CONTEXT.get() is not key or active.stage is None or active.committed:
            raise ValueError("No exact staged pending account transaction for finalization")
        stage = active.stage
        # A calls this only after all of its source/release checks, while
        # holding its locks. No more A checks or waits after this commit.
        _check_staged_opening(active, stage)
        check_pending_account_approval(active.roots, stage.identity, stage.approval)
        stage.db.commit()
        active.committed = True

    try:
        with open_real_forward_account_release(
                roots, release_id, candidate_id, receipt_id, finalize=finalize,
        ) as (release, bundle, report, checkpoint):
            identity = pending_account_identity(roots, release, bundle, report, account_id, tracking_mode=tracking_mode)
            if datetime.fromisoformat(expiry) > datetime.fromisoformat(identity["release_expires_at"]):
                raise ValueError("Account approval cannot outlast the admitted version")
            request = {"id": approval_id, "approved_by": approved_by, "purpose": PENDING_FORWARD_PURPOSE,
                       "expires_at": expiry, "owner": identity["owner"], "operator_uid": identity["operator_uid"]}
            folder = "daily-delayed" if tracking_mode == "daily_delayed" else "forward"
            path = shadow_ledger_path(roots.data, {**identity, "mode": folder}, "shadow_named_forward_accounts",
                                      "authority", owner=account_id)
            # One account ID has one immutable mode. Hold the common mode
            # directory until the actual release finalizer has committed.
            mode_directory = open_existing_directory(path.parent.parent)
            fcntl.flock(mode_directory, fcntl.LOCK_EX)
            other = path.parent.parent / ("forward" if tracking_mode else "daily-delayed") / "shadow.sqlite"
            if other.exists() or other.is_symlink():
                raise ValueError("Account ID belongs to an immutable different forward mode")
            # Private registry lives through A's finalizing normal exit, not
            # just through the caller's yield. A copied context expires here.
            _LIVE_OPENINGS[key] = _ActiveOpening(
                roots, path, get_ident(), digest(identity), digest(request), checkpoint,
            )
            token = _OPENING_CONTEXT.set(key)
            yield identity, request
        if key not in _LIVE_OPENINGS or not _LIVE_OPENINGS[key].committed:
            raise ValueError("Real pending account custody did not finalize the staged opening")
    finally:
        if token is not None:
            _LIVE_OPENINGS.pop(key)
            _OPENING_CONTEXT.reset(token)
        if mode_directory is not None:
            os.close(mode_directory)


def _require_active_opening():
    key = _OPENING_CONTEXT.get()
    active = _LIVE_OPENINGS.get(key) if type(key) is object else None
    if active is None:
        raise ValueError("Pending forward opening requires the active explicit account approval context")
    if active.owner_thread != get_ident():
        raise ValueError("Pending forward opening belongs to a different thread")
    return active


def check_pending_opening_context(identity, path, request):
    """Check the one active, approved, same-thread request; no arbitrary authority."""
    active = _require_active_opening()
    if (active.kind != "opening" or path != active.path or active.committed or digest(identity) != active.identity_digest
            or digest(request) != active.request_digest):
        raise ValueError("Pending forward opening differs from the active account approval context")


def _check_staged_opening(active, stage):
    db = stage.db
    if (type(db) is not sqlite3.Connection or not db.in_transaction
            or db.execute("PRAGMA journal_mode").fetchone() != ("delete",)
            or db.execute("PRAGMA busy_timeout").fetchone() != (0,)
            or db.execute("PRAGMA database_list").fetchone()[2] != str(active.path)):
        raise ValueError("Pending opening is not bound to the actual exclusive SQLite transaction")
    # Recheck the held file descriptors and the same current pathname. No
    # caller-supplied callback can substitute for physical custody.
    directory = os.fstat(stage.directory)
    handle = os.fstat(stage.handle)
    actual_dir = open_existing_directory(active.path.parent)
    try:
        def inode(info):
            return info.st_dev, info.st_ino

        def private_file(info):
            return stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1

        actual_file = os.stat(active.path.name, dir_fd=stage.directory, follow_symlinks=False)
        if (directory.st_uid != os.geteuid() or stat.S_IMODE(directory.st_mode) != 0o700
                or inode(directory) != inode(os.fstat(actual_dir)) or not private_file(handle)
                or not private_file(actual_file) or inode(handle) != inode(actual_file)):
            raise ValueError("Unsafe staged pending forward account file or directory")
        if any(name.startswith(active.path.name) and not private_file(
                os.stat(name, dir_fd=stage.directory, follow_symlinks=False)) for name in os.listdir(stage.directory)):
            raise ValueError("Unsafe staged pending forward account journal")
    finally:
        os.close(actual_dir)
    identity, approval = stage.identity, stage.approval
    if (digest(identity) != active.identity_digest
            or db.execute("SELECT fingerprint,payload FROM pending_forward_identity").fetchone()
            != (digest(identity), canonical_json(identity))
            or db.execute("SELECT fingerprint,payload FROM pending_forward_approval").fetchone()
            != (digest([identity, approval]), canonical_json(approval))
            or db.execute("SELECT 1 FROM pending_forward_revocation LIMIT 1").fetchone()
            or db.execute("SELECT 1 FROM " + ("delayed_forward_days" if identity.get("tracking_mode") == "daily_delayed"
                                                 else "sessions") + " LIMIT 1").fetchone()):
        raise ValueError("Pending opening stage differs from the exact empty approved account")


def register_pending_opening_stage(identity, path, request, approval, *, db, directory, handle):
    """Register the sole actual staged DB transaction from the bound account storage.

    No caller-supplied finalizer, callback, or signed tuple establishes authority.
    The real A finalizer uses the independently captured DB and file handles.
    """
    check_pending_opening_context(identity, path, request)
    active = _require_active_opening()
    if active.stage is not None or {field: approval.get(field) for field in request} != request:
        raise ValueError("Staged account approval differs from the active request")
    stage = _StagedOpening(db, directory, handle, deepcopy(identity), deepcopy(approval))
    _check_staged_opening(active, stage)
    check_live_pending_approval(active.roots, identity, approval, active.checkpoint)
    active.stage = stage


def pending_data_purpose(value):
    if value not in _DATA_SCOPES:
        raise ValueError("Expected separate real forward or historical warmup Data purpose")
    return value


def check_pending_data_grant_record(roots, identity, approval, record):
    """Check exact detached stored metadata; this is not source/read authority."""
    try:
        from prajna_core.data.etf_real_forward_source import (
            check_real_forward_data_grant,
            check_real_forward_warmup_grant,
            real_forward_data_scope,
        )
    except ImportError as error:
        raise ValueError("Real forward Data HOLD: trusted source contract is not installed") from error
    if not isinstance(record, dict) or set(record) != {"scope", "source", "grant"}:
        raise ValueError("Expected exact pending account Data grant record")
    scope, source, grant = record["scope"], record["source"], record["grant"]
    expected_scope = real_forward_data_scope(
        roots, identity, approval, identity["release_id"], identity["candidate_digest"],
        identity["validation_receipt_id"], identity["account_id"],
    )
    if scope != expected_scope:
        raise ValueError("Stored Data grant scope differs from the exact current account scope")
    purpose = pending_data_purpose(grant["purpose"])
    if (scope["account_identity_digest"] != digest(identity) or scope["account_approval_digest"] != digest(approval)
            or (scope["release_id"], scope["candidate_digest"], scope["validation_receipt_id"], scope["account_id"])
            != (identity["release_id"], identity["candidate_digest"], identity["validation_receipt_id"], identity["account_id"])
            or grant["scope"] != _DATA_SCOPES[purpose]):
        raise ValueError("Pending Data grant differs from the exact account, version or purpose")
    verify = check_real_forward_data_grant if purpose == FORWARD_DATA_PURPOSE else check_real_forward_warmup_grant
    verify(scope, approval, source, grant, grant["data_authorization_id"])


@contextmanager
def pending_data_grant_authority(roots, release_id, candidate_id, *, receipt_id, account_id, identity, approval,
                                 purpose, source_reference_digest, data_authorization_id, approved_by,
                                 expires_at, confirm):
    """Actual A custody -> independent source -> existing account, only explicit Data approval."""
    if confirm is not True:
        raise ValueError("Explicit independent real forward Data authorization required: --confirm")
    if _OPENING_CONTEXT.get() is not None:
        raise ValueError("Pending account mutation must not reenter an active approval context")
    pending_account_id(account_id)
    pending_data_purpose(purpose)
    sha256_text(source_reference_digest, "exact independent source reference")
    text(data_authorization_id, "independent Data authorization ID")
    text(approved_by, "independent Data approver")
    expiry = _account_expiry(expires_at)
    try:
        from prajna_core.data.etf_real_forward_source import (
            open_verified_real_forward_source_lease,
            real_forward_data_scope,
        )
    except ImportError as error:
        raise ValueError("Real forward Data HOLD: trusted source custody is not installed") from error
    key = object()
    token = None

    def require_stage():
        active = _require_active_opening()
        if (_OPENING_CONTEXT.get() is not key or active.kind != "data_grant"
                or active.stage is None or active.committed):
            raise ValueError("No exact staged pending Data grant transaction for finalization")
        return active

    def source_finalizer():
        active = require_stage()
        stage = active.stage
        _check_staged_data_grant(active, stage)
        check_pending_account_approval(active.roots, stage.identity, stage.approval)
        check_pending_data_grant_record(active.roots, stage.identity, stage.approval, stage.grant_record)
        stage.db.commit()
        active.committed = True

    def a_finalizer():
        active = require_stage()
        # A final source/release checks already succeeded. The independent
        # source's own last check/commit runs while all locks remain held.
        active.source_checkpoint.finalize()

    try:
        # The outer stack holds no lock until A has acquired R and its
        # original Validation source custody. The independent source lock
        # then remains live across A's normal finalizing exit.
        with ExitStack() as source_lease:
            with open_real_forward_data_authorization_release(
                    roots, release_id, candidate_id, receipt_id, finalize=a_finalizer,
            ) as (release, bundle, report, checkpoint):
                current = pending_account_identity(roots, release, bundle, report, account_id)
                if current != identity:
                    raise ValueError("Independent Data grant differs from the actual current pending account")
                scope, source, source_checkpoint = source_lease.enter_context(open_verified_real_forward_source_lease(
                    roots, current, approval, purpose=purpose, source_reference_digest=source_reference_digest,
                    finalize=source_finalizer,
                ))
                if (scope != real_forward_data_scope(
                        roots, current, approval, release_id, candidate_id, receipt_id, account_id)
                        or digest(source) != source_reference_digest):
                    raise ValueError("Independent source differs from the actual current pending account")
                check_pending_account_approval(roots, identity, approval)
                grant = {"scope": _DATA_SCOPES[purpose], "data_kind": "real", "purpose": purpose,
                         "data_authorization_id": data_authorization_id, "account_scope_digest": digest(scope),
                         "source_reference_digest": source_reference_digest, "approved_by": approved_by,
                         "expires_at": expiry}
                request = {"scope": scope, "source": source, "grant": grant}
                path = roots.data.resolve(strict=True) / "shadow_named_forward_accounts" / account_id / "authority" / "forward" / "shadow.sqlite"
                _LIVE_OPENINGS[key] = _ActiveOpening(
                    roots, path, get_ident(), digest(identity), digest(request), checkpoint,
                    kind="data_grant", approval_digest=digest(approval), source_checkpoint=source_checkpoint,
                )
                token = _OPENING_CONTEXT.set(key)
                yield request
            if key not in _LIVE_OPENINGS or not _LIVE_OPENINGS[key].committed:
                raise ValueError("Independent source and A custody did not finalize the staged Data grant")
    finally:
        if token is not None:
            _LIVE_OPENINGS.pop(key)
            _OPENING_CONTEXT.reset(token)


def check_pending_data_grant_context(identity, path, request):
    active = _require_active_opening()
    if (active.kind != "data_grant" or active.committed or path != active.path
            or digest(identity) != active.identity_digest or digest(request) != active.request_digest):
        raise ValueError("Pending Data grant differs from the active source and account approval context")


def _check_staged_data_grant(active, stage):
    _check_staged_opening(active, stage)
    record = stage.grant_record
    grant = record["grant"]
    if (digest(stage.approval) != active.approval_digest
            or stage.db.execute("SELECT purpose,fingerprint,payload FROM pending_forward_data_grants "
                                "WHERE authorization_id=?", (grant["data_authorization_id"],)).fetchone()
            != (grant["purpose"], digest([stage.identity, stage.approval, record]), canonical_json(record))
            or stage.db.execute("SELECT 1 FROM pending_forward_data_revoked WHERE authorization_id=?",
                                (grant["data_authorization_id"],)).fetchone()):
        raise ValueError("Pending Data grant stage differs from the exact current account, source or approval")


def register_pending_data_grant_stage(identity, path, request, approval, record, *, db, directory, handle):
    """Register only the actual typed immutable grant transaction; no caller-signing callback."""
    check_pending_data_grant_context(identity, path, request)
    active = _require_active_opening()
    saved_request = {**record, "grant": {k: v for k, v in record["grant"].items() if k != "approved_at"}}
    if active.stage is not None or saved_request != request or digest(approval) != active.approval_digest:
        raise ValueError("Staged Data grant differs from the independently confirmed current request")
    stage = _StagedOpening(db, directory, handle, deepcopy(identity), deepcopy(approval), deepcopy(record))
    _check_staged_data_grant(active, stage)
    check_live_pending_approval(active.roots, identity, approval, active.checkpoint)
    active.source_checkpoint()
    check_pending_data_grant_record(active.roots, identity, approval, record)
    active.stage = stage
