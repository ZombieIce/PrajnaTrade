"""Read-only exact named account approval and prefix, without Data reader/execution imports."""

import re
from datetime import UTC, datetime

from prajna_core.contracts.schema import digest, number, text

from .ledger import ShadowLedger
from .named_release import resolve_named_release


def account_expiry(value):
    expiry = datetime.fromisoformat(value)
    if expiry.utcoffset() is None:
        raise ValueError("Account approval expiry requires an aware timestamp")
    if expiry <= datetime.now(UTC):
        raise ValueError("Account approval expired")
    return expiry.astimezone(UTC).isoformat()


def account_identity(roots, release_id, candidate_id, mode, account_id):
    if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", account_id):
        raise ValueError("Invalid named account ID")
    if mode != "replay":
        raise ValueError("Only synthetic named replay accounts are supported")
    release, bundle, report = resolve_named_release(roots, release_id, candidate_id, mode)
    if release.data_kind != "synthetic":
        raise ValueError("Only synthetic named replay accounts are supported")
    candidate = bundle["candidate"]
    warmup = candidate["execution_rules"]["warmup_sessions"]
    if type(warmup) is not int or warmup < 0 or warmup != len(bundle["discovery_window"]["warmup"]):
        raise ValueError("Named account requires the exact sealed trial warmup count")
    if number(candidate["cost_rules"]["initial_cash"], "initial cash") <= 0:
        raise ValueError("Initial account cash must be positive")
    return {
        "scope": "named_synthetic_shadow_account_v1",
        "data_kind": "synthetic", "mode": mode, "account_id": account_id,
        "strategy_id": bundle["strategy_id"], "release_id": release.release_id,
        "candidate_digest": release.candidate_digest, "validation_receipt_id": release.validation_receipt_id,
        "strategy_identity": candidate["strategy_code_identity"],
        "account_roles": candidate["execution_rules"]["account_roles"],
        "cost_rules": candidate["cost_rules"], "clock": candidate["execution_rules"]["clock"],
        "warmup_sessions": warmup,
        "source_reference_digest": digest(bundle["named_reference"]),
        "validation_scoring_sessions": report["scoring_sessions"],
        **({"validation_mode": "personal_validation", "assessment_kind": report["assessment_kind"]}
           if candidate["execution_rules"].get("validation_mode") == "personal_validation" else {}),
    }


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
