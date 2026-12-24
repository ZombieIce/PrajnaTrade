"""Read-only named account data grant checks; no independent source reader or issuer imports."""

import os
from datetime import UTC, datetime

from prajna_core.workspace.setup import owner_workspace_reference

from .ledger import ShadowLedger
from .named_account_state import verified_named_account


def data_grant_expiry(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Data grant expiry requires a timezone")
    if stamp <= datetime.now(UTC):
        raise ValueError("Named Shadow data grant expired")
    return stamp.astimezone(UTC)


def data_grant_binding(roots, identity, approval):
    return {
        "purpose": "historical_shadow_replay", "data_kind": "synthetic", "mode": "replay",
        "account_approval_id": approval["id"], "workspace_ref": owner_workspace_reference(roots),
        "owner_uid": os.geteuid(),
        **{key: identity[key] for key in ("account_id", "release_id", "candidate_digest", "validation_receipt_id",
                                          "warmup_sessions")},
    }


def verify_grant_calendar(identity, calendar):
    if (not isinstance(calendar, list) or calendar != sorted(set(calendar))
            or len(calendar) <= identity["warmup_sessions"] or calendar[0] <= identity["validation_scoring_sessions"][-1]):
        raise ValueError("Expected an independent observed Shadow calendar entirely after prior Validation")


def require_named_shadow_data_grant(roots, release_id, candidate_id, mode, *, account_id, data_authorization_id):
    """Resolve a current actual grant from the operator's account ledger, not caller metadata."""
    identity, approval = verified_named_account(roots, release_id, candidate_id, mode, account_id=account_id)
    ledger = ShadowLedger.for_named_account(roots.data, identity)
    grant = ledger.named_data_grant(approval=approval)
    if any(grant.get(k) != v for k, v in {
        **data_grant_binding(roots, identity, approval), "scope": "named_shadow_replay_data_grant_v1",
        "data_authorization_id": data_authorization_id,
    }.items()):
        raise ValueError("Unknown or mismatched independent Shadow data grant")
    expires = data_grant_expiry(grant["expires_at"])
    approved = datetime.fromisoformat(grant["approved_at"])
    if (approved.utcoffset() is None or approved > datetime.now(UTC) or approved >= expires
            or expires > datetime.fromisoformat(approval["expires_at"])):
        raise ValueError("Invalid Shadow data grant approval time or expiry")
    verify_grant_calendar(identity, grant["calendar"])
    return grant


FORWARD_DRILL_DATA_PURPOSE = "synthetic_forward_drill_economic_rehearsal"
FORWARD_DRILL_GRANT_SCOPE = "named_shadow_forward_drill_data_grant_v1"


def forward_drill_grant_binding(roots, identity, approval):
    if (identity["scope"] != "named_synthetic_forward_drill_account_v1"
            or identity["mode"] != "forward_drill" or identity["data_kind"] != "synthetic"):
        raise ValueError("Independent synthetic forward drill account required")
    return {
        **data_grant_binding(roots, identity, approval),
        "purpose": FORWARD_DRILL_DATA_PURPOSE, "mode": "forward_drill",
    }


def require_named_forward_drill_data_grant(roots, release_id, candidate_id, *, account_id, data_authorization_id):
    """Current independent synthetic forward drill grant, never a replay or Validation grant."""
    from .forward_drill_state import verified_forward_drill_state

    identity, approval, _, _ = verified_forward_drill_state(roots, release_id, candidate_id, account_id=account_id)
    ledger = ShadowLedger.for_forward_drill(roots.data, identity)
    account = ledger.forward_drill_authority()
    if account["approval"] != approval or account["paused"] or account["missed"] or account["revoked"]:
        raise ValueError("Independent synthetic forward drill Data grant revoked or account unavailable")
    return check_forward_drill_grant(roots, identity, approval, account["grant"], data_authorization_id)


def check_forward_drill_grant(roots, identity, approval, grant, data_authorization_id):
    """Check the exact grant from the live ledger; not itself a source read or authorization."""
    if grant is None:
        raise ValueError("Independent synthetic forward drill Data authorization not recorded")
    if any(grant.get(k) != v for k, v in {
        **forward_drill_grant_binding(roots, identity, approval), "scope": FORWARD_DRILL_GRANT_SCOPE,
        "data_authorization_id": data_authorization_id,
    }.items()):
        raise ValueError("Unknown or mismatched independent forward drill Data grant")
    expires = data_grant_expiry(grant["expires_at"])
    approved = datetime.fromisoformat(grant["approved_at"])
    if (approved.utcoffset() is None or approved > datetime.now(UTC) or approved >= expires
            or expires > datetime.fromisoformat(approval["expires_at"])):
        raise ValueError("Invalid forward drill Data approval time or expiry")
    verify_grant_calendar(identity, grant["calendar"])
    return grant
