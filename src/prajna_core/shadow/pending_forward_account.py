"""Independent real named account setup, without market access or execution."""
from contextlib import ExitStack

from prajna_core.contracts.schema import sha256_text, text

from .forward_release import open_real_forward_release
from .ledger import ShadowLedger
from .named_daily import project_accounts
from .pending_forward_authority import PENDING_FORWARD_PURPOSE as PENDING_FORWARD_PURPOSE
from .pending_forward_authority import PENDING_FORWARD_SCOPE as PENDING_FORWARD_SCOPE
from .pending_forward_authority import (
    check_live_pending_approval,
    check_pending_account_approval,
    check_pending_account_owner,
    pending_account_id,
    pending_account_identity,
    pending_opening_authority,
)


def _summary(identity, approval):
    # No daily observations exist. The account cannot use historical report
    # curve, holdings or fills as initial state.
    accounts, relative = project_accounts(identity, [])
    return {"status": "awaiting_data_authorization", **identity, "account_approval": approval,
            "account_authorized": True, "data_authorized": False, "data_authorization": None,
            "schedule_enabled": False, "actual_forward": False, "simulated_tracking": False,
            "sessions": 0, "as_of_session": None, "accounts": accounts, "relative_to": relative,
            "next_action": "Independent Data authorization, real session evidence and activation are required."}


def open_pending_forward_account(roots, release_id, candidate_id, *, receipt_id, account_id, approval_id,
                                 approved_by, expires_at, confirm):
    """Store an independently approved pending cash account, never activate it."""
    # Acquire the actual R/Data lease first, then the account's exclusive
    # transaction. Keep it open through A's finalizing normal exit. An
    # exception anywhere before the sole finalizer causes explicit rollback.
    with ExitStack() as account_stage:
        with pending_opening_authority(
                roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
                approval_id=approval_id, approved_by=approved_by, expires_at=expires_at, confirm=confirm,
        ) as (identity, request):
            ledger = ShadowLedger.for_pending_forward_account(roots.data, identity, create=True)
            approval = account_stage.enter_context(ledger.record_pending_forward_opening(request))
            summary = _summary(identity, approval)
        return summary


def verified_pending_forward_account(roots, release_id, candidate_id, *, receipt_id, account_id):
    """Current exact active pending-account authority, NOT a Data or run grant.

    Revalidate this interface during any future source/grant operation. No
    assertion of durable authority after return or about unseen market data.
    """
    pending_account_id(account_id)
    with open_real_forward_release(roots, release_id, candidate_id, receipt_id) as (release, bundle, report, checkpoint):
        identity = pending_account_identity(roots, release, bundle, report, account_id)
        ledger = ShadowLedger.for_pending_forward_account(roots.data, identity)
        approval = ledger.pending_forward_authority(
            checkpoint=lambda approved: check_live_pending_approval(roots, identity, approved, checkpoint),
        )
        return identity, approval


def report_pending_forward_account(roots, release_id, candidate_id, *, receipt_id, account_id):
    identity, approval = verified_pending_forward_account(
        roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
    )
    return _summary(identity, approval)


def revoke_pending_forward_account(roots, release_id, candidate_id, *, receipt_id, account_id, revoked_by, confirm):
    """Only narrowing; no release reactivation or market read on expired/revoked release."""
    if confirm is not True:
        raise ValueError("Explicit pending forward account revocation required: --confirm")
    text(revoked_by, "account revoked by")
    pending_account_id(account_id)
    for value, label in ((release_id, "release ID"), (candidate_id, "candidate digest"), (receipt_id, "receipt ID")):
        sha256_text(value, label)
    ledger = ShadowLedger.for_pending_forward_retirement(roots.data, account_id)
    identity = ledger.identity
    if (identity["release_id"], identity["candidate_digest"], identity["validation_receipt_id"]) != (
            release_id, candidate_id, receipt_id):
        raise ValueError("Revocation must name the exact original pending account version and report")
    check_pending_account_owner(roots, identity)
    revoked = ledger.revoke_pending_forward(
        {"revoked_by": revoked_by}, checkpoint=lambda approved: check_pending_account_approval(roots, identity, approved, active=False),
    )
    return {"status": "revoked", "mode": "forward", "data_kind": "real", "account_id": account_id,
            "release_id": release_id, "candidate_digest": candidate_id, "validation_receipt_id": receipt_id,
            "account_authorized": False, "data_authorized": False, "schedule_enabled": False,
            "actual_forward": False, "revocation": revoked}
