"""Independently approved, explicitly synthetic forward account rehearsal.

The actual market-forward account remains disabled, and no reader, scheduling,
or quote acquisition occurs in this version's account-opening phase.
"""

from datetime import UTC, datetime

from prajna_core.contracts.schema import text

from .ledger import ShadowLedger
from .named_account_state import account_expiry, account_identity
from .named_daily import project_accounts
from .named_release import open_shadow_release_lease

_PURPOSE = "synthetic_forward_drill_account_only"


def _identity(roots, release_id, candidate_id, account_id):
    identity = account_identity(roots, release_id, candidate_id, "replay", account_id)
    if identity.get("validation_mode") != "personal_validation" or identity["data_kind"] != "synthetic":
        raise ValueError("Forward drill requires a separately human-admitted synthetic personal release")
    return {**identity, "scope": "named_synthetic_forward_drill_account_v1", "mode": "forward_drill"}


def _summary(ledger, approval):
    days, _ = ledger.days()
    if days:
        raise ValueError("Forward drill economic Data path is not enabled in this opening-only phase")
    accounts, relative = project_accounts(ledger.identity, [])
    return {
        **ledger.identity, "account_approval": approval,
        "status": "paused" if ledger.is_paused() else "awaiting_forward_drill_data_authorization",
        "data_authorization": None, "sessions": 0, "accounts": accounts, "relative_to": relative,
        "as_of_session": None, "actual_forward": False, "schedule_enabled": False,
    }


def open_forward_drill(roots, release_id, candidate_id, *, account_id, approval_id, approved_by, expires_at, confirm):
    if confirm is not True:
        raise ValueError("Explicit synthetic forward drill account approval required: --confirm")
    text(approval_id, "forward drill account approval ID")
    text(approved_by, "forward drill account approver")
    expiry = account_expiry(expires_at)
    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, checkpoint):
        identity = _identity(roots, release_id, candidate_id, account_id)
        ledger = ShadowLedger.for_forward_drill(roots.data, identity, create=True)
        request = {"id": approval_id, "approved_by": approved_by, "expires_at": expiry, "purpose": _PURPOSE}
        if ledger.path.exists():
            approval = ledger.account_approval()
            if {k: approval[k] for k in request} != request:
                raise ValueError("Synthetic forward drill already bound to an immutable account approval")
        else:
            approval = ledger.record_account_approval({**request, "approved_at": datetime.now(UTC).isoformat()},
                                                      checkpoint=checkpoint)
        return _summary(ledger, approval)


def read_forward_drill(roots, release_id, candidate_id, *, account_id, action="report"):
    identity = _identity(roots, release_id, candidate_id, account_id)
    ledger = ShadowLedger.for_forward_drill(roots.data, identity)
    approval = ledger.account_approval()
    expiry = datetime.fromisoformat(account_expiry(approval["expires_at"]))
    approved = datetime.fromisoformat(approval["approved_at"])
    if (approval["purpose"] != _PURPOSE or approved.utcoffset() is None
            or approved > datetime.now(UTC) or approved >= expiry):
        raise ValueError("Invalid independent synthetic forward drill account approval")
    if action == "pause":
        ledger.set_paused(True)
    elif action == "resume":
        ledger.set_paused(False)
    elif action == "step":
        raise ValueError("Independent synthetic forward drill Data authority and timing path not enabled; no market read")
    elif action != "report":
        raise ValueError("Unknown synthetic forward drill account action")
    return _summary(ledger, approval)
