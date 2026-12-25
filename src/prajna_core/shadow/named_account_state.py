"""Read-only exact named account approval and prefix, without Data reader/execution imports."""

from datetime import UTC, datetime

from prajna_core.contracts.schema import text

from .ledger import ShadowLedger
from .named_account_identity import account_identity as account_identity


def account_expiry(value):
    expiry = datetime.fromisoformat(value)
    if expiry.utcoffset() is None:
        raise ValueError("Account approval expiry requires an aware timestamp")
    if expiry <= datetime.now(UTC):
        raise ValueError("Account approval expired")
    return expiry.astimezone(UTC).isoformat()


def require_account_approval(roots, release_id, candidate_id, mode, account_id):
    identity = account_identity(roots, release_id, candidate_id, mode, account_id)
    ledger = ShadowLedger.for_named_account(roots.data, identity)
    approval = ledger.account_approval()
    expires_at = account_expiry(approval["expires_at"])
    approved_at = datetime.fromisoformat(approval["approved_at"])
    if (approved_at.utcoffset() is None or approved_at > datetime.now(UTC)
            or approved_at >= datetime.fromisoformat(expires_at)
            or approval["purpose"] != "synthetic_cash_account_replay_only"):
        raise ValueError("Invalid named account approval time or purpose")
    text(approval["approved_by"], "account approved by")
    text(approval["id"], "account approval ID")
    return ledger, approval


def verified_named_account(roots, release_id, candidate_id, mode, *, account_id):
    """Read the authoritative current synthetic account approval; NOT a data authorization."""
    ledger, approval = require_account_approval(roots, release_id, candidate_id, mode, account_id)
    if ledger.is_paused():
        raise ValueError("Named Shadow account is paused")
    return ledger.identity, approval



def verified_named_account_state(roots, release_id, candidate_id, mode, *, account_id):
    """Verify the current approval and return account/date-prefix authority, never market values."""
    ledger, approval = require_account_approval(roots, release_id, candidate_id, mode, account_id)
    if ledger.is_paused():
        raise ValueError("Named Shadow account is paused")
    days, head = ledger.days()
    return ledger.identity, approval, tuple(day["date"] for day in days), head
