"""Synthetic named ETF cash-account approval. No source access or execution authority."""

from datetime import UTC, datetime

from prajna_core.contracts.schema import text

from .ledger import ShadowLedger
from .named_account_state import (
    account_expiry,
    account_identity,
    require_account_approval,
)
from .named_account_state import verified_named_account as verified_named_account
from .named_account_state import verified_named_account_state as verified_named_account_state
from .named_daily import project_accounts
from .named_release import open_shadow_release_lease


def _summary(ledger, approval):
    days, _ = ledger.days()
    snapshots = [row["snapshot"] for row in days]
    accounts, relative = project_accounts(ledger.identity, snapshots)
    evidence = ledger.named_data_grant_status(approval=approval)
    state = "awaiting_data_authorization"
    if evidence:
        if evidence["revocation"]:
            state = "data_grant_revoked"
        elif datetime.fromisoformat(evidence["grant"]["expires_at"]) <= datetime.now(UTC):
            state = "data_grant_expired"
        else:
            state = "replay_committed" if days else "awaiting_first_observation"
    return {"status": "paused" if ledger.is_paused() else state,
            **ledger.identity, "account_approval": approval, "data_authorization": evidence,
            "sessions": len(days), "accounts": accounts,
            "as_of_session": days[-1]["date"] if days else None,
            "last_observation_evidence": days[-1]["authority"] if days else None, "relative_to": relative,
            "actual_forward": False, "simulated_tracking": True}


def open_account(roots, release_id, candidate_id, mode, *, account_id, approval_id, approved_by, expires_at, confirm):
    if confirm is not True:
        raise ValueError("Explicit synthetic account approval required: --confirm")
    text(approval_id, "account approval ID")
    text(approved_by, "account approved by")
    expiry = account_expiry(expires_at)
    if mode != "replay":
        raise ValueError("Only synthetic named replay accounts are supported")
    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, checkpoint):
        identity = account_identity(roots, release_id, candidate_id, mode, account_id)
        ledger = ShadowLedger.for_named_account(roots.data, identity, create=True)
        request = {"id": approval_id, "approved_by": approved_by, "expires_at": expiry,
                   "purpose": "synthetic_cash_account_replay_only"}
        if ledger.path.exists():
            approval = ledger.account_approval()
            if {k: approval[k] for k in request} != request:
                raise ValueError("Named account already bound to an immutable approval")
        else:
            approval = ledger.record_account_approval({**request, "approved_at": datetime.now(UTC).isoformat()},
                                                      checkpoint=checkpoint)
        return _summary(ledger, approval)



def read_account(roots, release_id, candidate_id, mode, *, account_id, action="report",
                 data_authorization_id=None, advance_id=None):
    ledger, approval = require_account_approval(roots, release_id, candidate_id, mode, account_id)
    if action in ("pause", "resume"):
        ledger.set_paused(action == "pause")
    elif action == "step":
        if not data_authorization_id or not advance_id:
            raise ValueError("Independent synthetic Shadow data authorization and advance ID required; no market read")
        from .named_step import advance_named_account
        advance_named_account(roots, ledger, approval, data_authorization_id=data_authorization_id, advance_id=advance_id)
    elif action != "report":
        raise ValueError("Unknown named Shadow account action")
    return _summary(ledger, approval)
