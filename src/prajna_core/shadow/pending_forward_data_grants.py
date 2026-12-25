"""Independent purpose-bound Data approvals on the existing pending real account."""
from contextlib import ExitStack, contextmanager
from threading import get_ident

from prajna_core.contracts.schema import sha256_text, text

from .forward_release import open_real_forward_release
from .ledger import ShadowLedger
from .pending_forward_account import verified_pending_forward_account
from .pending_forward_authority import (
    check_live_pending_approval,
    check_pending_account_approval,
    check_pending_account_owner,
    check_pending_data_grant_record,
    pending_account_id,
    pending_account_identity,
    pending_data_grant_authority,
    pending_data_purpose,
)


def authorize_pending_forward_data_grant(roots, release_id, candidate_id, *, receipt_id, account_id,
                                         purpose, source_reference_digest, data_authorization_id,
                                         approved_by, expires_at, confirm):
    """Explicit account-specific approval, not a source assertion or actual forward activation."""
    if confirm is not True:
        raise ValueError("Explicit independent real forward Data authorization required: --confirm")
    pending_data_purpose(purpose)
    sha256_text(source_reference_digest, "exact independent source reference")
    identity, approval = verified_pending_forward_account(
        roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
    )
    # Keep the actual account stage open through both source and A finalizers.
    with ExitStack() as account_stage:
        with pending_data_grant_authority(
                roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
                identity=identity, approval=approval, purpose=purpose,
                source_reference_digest=source_reference_digest, data_authorization_id=data_authorization_id,
                approved_by=approved_by, expires_at=expires_at, confirm=confirm,
        ) as request:
            ledger = ShadowLedger.for_pending_forward_account(roots.data, identity)
            record = account_stage.enter_context(ledger.record_pending_forward_data_grant(request))
            result = _summary(identity, record)
        return result


def _summary(identity, record):
    return {"status": "grant_record_checked", "account_id": identity["account_id"],
            "release_id": identity["release_id"], "candidate_digest": identity["candidate_digest"],
            "validation_receipt_id": identity["validation_receipt_id"],
            **record, "data_authorized": False, "actual_forward": False, "schedule_enabled": False,
            "reason_zh": "已登记独立行情用途的批准记录；实际读源须重新核对来源授权及时点，尚未启用跟踪。"}


@contextmanager
def open_pending_forward_data_grant_lease(roots, release_id, candidate_id, *, receipt_id, account_id,
                                          data_authorization_id, purpose):
    """A read custody, then independent Data may be held, then recheck account.

    No grant or source metadata is economic authority. The returned checkpoint
    rechecks the existing A lease and same immutable account/grant; it does
    not recursively acquire R or independent source locks.
    """
    pending_account_id(account_id)
    pending_data_purpose(purpose)
    text(data_authorization_id, "independent Data authorization ID")
    with open_real_forward_release(roots, release_id, candidate_id, receipt_id) as (release, bundle, report, release_check):
        identity = pending_account_identity(roots, release, bundle, report, account_id)
        ledger = ShadowLedger.for_pending_forward_account(roots.data, identity)
        creator_thread = get_ident()
        live = True

        def check(approval, record):
            check_live_pending_approval(roots, identity, approval, release_check)
            check_pending_data_grant_record(roots, identity, approval, record)

        approval, record = ledger.pending_forward_data_authority(purpose, data_authorization_id, checkpoint=check)

        def checkpoint():
            if not live or get_ident() != creator_thread:
                raise ValueError("Pending Data grant lease is no longer live on its owning thread")
            current = ledger.pending_forward_data_authority(purpose, data_authorization_id, checkpoint=check)
            if current != (approval, record):
                raise ValueError("Pending account Data grant changed during read custody")

        try:
            yield identity, approval, record["scope"], record["source"], record["grant"], checkpoint
        finally:
            live = False


def verified_pending_forward_data_grant(roots, release_id, candidate_id, *, receipt_id, account_id,
                                        data_authorization_id, purpose):
    """Checked metadata snapshot only; B2 actual source reader holds outer A lease."""
    with open_pending_forward_data_grant_lease(
            roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
            data_authorization_id=data_authorization_id, purpose=purpose,
    ) as (identity, approval, scope, source, grant, checkpoint):
        checkpoint()
        return identity, approval, scope, source, grant


def report_pending_forward_data_grant(roots, release_id, candidate_id, *, receipt_id, account_id,
                                      data_authorization_id, purpose):
    identity, _, scope, source, grant = verified_pending_forward_data_grant(
        roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
        data_authorization_id=data_authorization_id, purpose=purpose,
    )
    return _summary(identity, {"scope": scope, "source": source, "grant": grant})


def revoke_pending_forward_data_grant(roots, release_id, candidate_id, *, receipt_id, account_id,
                                      data_authorization_id, purpose, revoked_by, confirm):
    """Narrow exact local stored grant even when account, source, or release is retired."""
    if confirm is not True:
        raise ValueError("Explicit independent real forward Data revocation required: --confirm")
    pending_account_id(account_id)
    pending_data_purpose(purpose)
    text(data_authorization_id, "independent Data authorization ID")
    text(revoked_by, "Data grant revoked by")
    for value, label in ((release_id, "release ID"), (candidate_id, "candidate digest"), (receipt_id, "receipt ID")):
        sha256_text(value, label)
    ledger = ShadowLedger.for_pending_forward_retirement(roots.data, account_id)
    identity = ledger.identity
    if (identity["release_id"], identity["candidate_digest"], identity["validation_receipt_id"]) != (
            release_id, candidate_id, receipt_id):
        raise ValueError("Data revocation must name exact original account version and report")
    check_pending_account_owner(roots, identity)
    retired = ledger.revoke_pending_forward_data_grant(
        purpose, data_authorization_id, {"revoked_by": revoked_by},
        checkpoint=lambda approved: check_pending_account_approval(roots, identity, approved, active=False),
    )
    return {"status": "revoked", "account_id": account_id, "release_id": release_id,
            "candidate_digest": candidate_id, "validation_receipt_id": receipt_id,
            "data_authorization_id": data_authorization_id, "purpose": purpose, "revocation": retired,
            "data_authorized": False, "actual_forward": False, "schedule_enabled": False}
