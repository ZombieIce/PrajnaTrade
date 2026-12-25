"""Independently approved, explicitly synthetic forward account rehearsal.

The actual market-forward account and scheduling remain disabled. Any
economic day uses a separately approved invented observation source only.
"""

from datetime import UTC, datetime

from prajna_core.contracts.schema import text

from .forward_drill_state import FORWARD_DRILL_ACCOUNT_PURPOSE as _PURPOSE
from .forward_drill_state import forward_drill_identity as _identity
from .forward_drill_state import verify_forward_drill_approval as _verify_approval
from .ledger import ShadowLedger
from .named_account_state import account_expiry
from .named_daily import project_accounts
from .named_release import open_shadow_release_lease


def _summary(ledger, approval):
    current = ledger.forward_drill_authority()
    if current["approval"] != approval:
        raise ValueError("Synthetic forward drill report differs from the account approval")
    economic = current["attempts"]
    days = [row["session"]["snapshot"] for row in economic if row["status"] == "committed"]
    accounts, relative = project_accounts(ledger.identity, days)
    attempts = ledger.forward_timing_attempts(approval)
    missed = any(row["result"]["decision_status"] == "missed" for row in attempts)
    grant = current["grant"]
    status = "awaiting_forward_drill_data_authorization"
    if current["paused"]:
        status = "paused"
    elif current["revoked"]:
        status = "data_grant_revoked"
    elif grant and datetime.fromisoformat(grant["expires_at"]) <= datetime.now(UTC):
        status = "data_grant_expired"
    elif current["missed"]:
        status = "synthetic_economic_missed"
    elif missed:
        status = "synthetic_timing_missed"
    elif grant:
        status = "synthetic_drill_committed" if days else "awaiting_first_synthetic_observation"
    labels = {
        "paused": "合成演练已暂停", "data_grant_revoked": "独立合成数据授权已撤回",
        "data_grant_expired": "独立合成数据授权已到期", "synthetic_economic_missed": "合成交易日错过，不补造订单",
        "synthetic_timing_missed": "纯时点演练错过，不是账户经济日",
        "awaiting_forward_drill_data_authorization": "等待独立合成数据授权",
        "awaiting_first_synthetic_observation": "等待首个获准合成观察日",
        "synthetic_drill_committed": "合成前向演练三账已记账",
    }
    return {
        **ledger.identity, "account_approval": approval, "status": status, "status_zh": labels[status],
        "data_authorization": {"grant": grant, "revocation": current["revocation"]} if grant else None,
        "sessions": len(days), "accounts": accounts, "relative_to": relative,
        "timing_attempts": len(attempts), "last_timing_rehearsal": attempts[-1]["result"] if attempts else None,
        "economic_attempts": len(economic), "last_observation_evidence": economic[-1]["authority"] if economic else None,
        "as_of_session": days[-1]["date"] if days else None, "actual_forward": False, "schedule_enabled": False,
        "display_labels": {"candidate": "候选策略", "benchmark": "月度等权基准", "buy_hold": "买入持有基准",
                           "scope": "独立合成前向演练（非真实行情、非实盘、无调度）"},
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
        from .delayed_forward_owner import _drill_mode_lock
        with _drill_mode_lock(ledger, synthetic_delayed=False):
            approval = ledger.record_forward_drill_opening(
                request, checkpoint=lambda approved: _check_approval(approved, checkpoint),
            )
        return _summary(ledger, approval)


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


def read_forward_drill(roots, release_id, candidate_id, *, account_id, action="report",
                       data_authorization_id=None, advance_id=None):
    if action == "step":
        if not data_authorization_id or not advance_id:
            raise ValueError("Independent synthetic forward drill Data authorization and advance ID required; no market read")
        # Do not hold the short governance lease while opening independent
        # Data. The step owns Data -> R/source -> account publication order.
        ledger, approval = _load(roots, release_id, candidate_id, account_id)
        from .forward_drill_step import advance_forward_drill_account
        advance_forward_drill_account(roots, ledger, approval, data_authorization_id=data_authorization_id,
                                      advance_id=advance_id)
        return _summary(ledger, approval)
    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, checkpoint):
        ledger, approval = _load(roots, release_id, candidate_id, account_id)

        def final_check():
            _check_approval(approval, checkpoint)

        if action in ("pause", "resume"):
            ledger.set_forward_drill_paused(action == "pause", approval=approval, checkpoint=final_check)
        elif action != "report":
            raise ValueError("Unknown synthetic forward drill account action")
        result = _summary(ledger, approval)
        if action == "report":
            final_check()
        return result
