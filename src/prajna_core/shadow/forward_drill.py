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
    attempts = ledger.forward_timing_attempts(approval)
    missed = any(row["result"]["decision_status"] == "missed" for row in attempts)
    return {
        **ledger.identity, "account_approval": approval,
        "status": ("paused" if ledger.is_paused() else "synthetic_timing_missed" if missed
                   else "awaiting_forward_drill_data_authorization"),
        "data_authorization": None, "sessions": 0, "accounts": accounts, "relative_to": relative,
        "timing_attempts": len(attempts), "last_timing_rehearsal": attempts[-1]["result"] if attempts else None,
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
            approval = {**request, "approved_at": datetime.now(UTC).isoformat()}
        ledger.record_account_approval(approval, checkpoint=lambda: _check_approval(approval, checkpoint))
        return _summary(ledger, approval)


def _verify_approval(approval):
    expiry = datetime.fromisoformat(account_expiry(approval["expires_at"]))
    approved = datetime.fromisoformat(approval["approved_at"])
    if (approval["purpose"] != _PURPOSE or approved.utcoffset() is None
            or approved > datetime.now(UTC) or approved >= expiry):
        raise ValueError("Invalid independent synthetic forward drill account approval")
    text(approval["id"], "forward drill account approval ID")
    text(approval["approved_by"], "forward drill account approver")


def _check_approval(approval, release_checkpoint):
    _verify_approval(approval)
    release_checkpoint()
    # The lease check may block or take time. Check the actual operator expiry
    # again immediately before the account transaction commits.
    _verify_approval(approval)


def _load(roots, release_id, candidate_id, account_id):
    identity = _identity(roots, release_id, candidate_id, account_id)
    ledger = ShadowLedger.for_forward_drill(roots.data, identity)
    approval = ledger.account_approval()
    _verify_approval(approval)
    return ledger, approval


def record_forward_drill_timing(
    roots, release_id, candidate_id, *, account_id, advance_id, calendar, session, source_version,
    required, observations, scheduled_phase, job_at,
):
    """Internal fixture-only timing rehearsal, never Data or economic authorization.

    Caller metadata is explicitly invented; the existing approved synthetic
    account is rechecked. No public command accepts caller-supplied timestamps
    or market values, and no account day or actual decision is produced.
    """
    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, checkpoint):
        ledger, approval = _load(roots, release_id, candidate_id, account_id)
        ledger.record_synthetic_forward_timing(
            approval, advance_id=advance_id, calendar=calendar, session=session, source_version=source_version,
            required=required, observations=observations, scheduled_phase=scheduled_phase, job_at=job_at,
            checkpoint=lambda: _check_approval(approval, checkpoint),
        )
        return _summary(ledger, approval)


def read_forward_drill(roots, release_id, candidate_id, *, account_id, action="report"):
    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, checkpoint):
        ledger, approval = _load(roots, release_id, candidate_id, account_id)

        def final_check():
            _check_approval(approval, checkpoint)

        if action in ("pause", "resume"):
            ledger.set_forward_drill_paused(action == "pause", approval=approval, checkpoint=final_check)
        elif action == "step":
            raise ValueError("Independent synthetic forward drill Data authority and timing path not enabled; no market read")
        elif action != "report":
            raise ValueError("Unknown synthetic forward drill account action")
        result = _summary(ledger, approval)
        if action == "report":
            final_check()
        return result
