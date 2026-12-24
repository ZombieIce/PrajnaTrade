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
