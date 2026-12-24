"""Read-only synthetic forward drill account boundary, independent of Data readers."""

from datetime import UTC, datetime

from prajna_core.contracts.schema import text

from .ledger import ShadowLedger
from .named_account_state import account_expiry, account_identity

FORWARD_DRILL_ACCOUNT_PURPOSE = "synthetic_forward_drill_account_only"


def forward_drill_identity(roots, release_id, candidate_id, account_id):
    identity = account_identity(roots, release_id, candidate_id, "replay", account_id)
    if identity.get("validation_mode") != "personal_validation" or identity["data_kind"] != "synthetic":
        raise ValueError("Forward drill requires a separately human-admitted synthetic personal release")
    return {**identity, "scope": "named_synthetic_forward_drill_account_v1", "mode": "forward_drill"}


def verify_forward_drill_approval(approval):
    expiry = datetime.fromisoformat(account_expiry(approval["expires_at"]))
    approved = datetime.fromisoformat(approval["approved_at"])
    if (approval["purpose"] != FORWARD_DRILL_ACCOUNT_PURPOSE or approved.utcoffset() is None
            or approved > datetime.now(UTC) or approved >= expiry):
        raise ValueError("Invalid independent synthetic forward drill account approval")
    text(approval["id"], "forward drill account approval ID")
    text(approval["approved_by"], "forward drill account approver")


def verified_forward_drill_state(roots, release_id, candidate_id, *, account_id):
    """Only current exact release, account approval, date prefix and ledger head, not market values."""
    identity = forward_drill_identity(roots, release_id, candidate_id, account_id)
    ledger = ShadowLedger.for_forward_drill(roots.data, identity)
    state = ledger.forward_drill_authority()
    approval = state["approval"]
    verify_forward_drill_approval(approval)
    if state["paused"]:
        raise ValueError("Synthetic forward drill account is paused")
    if state["missed"]:
        raise ValueError("Synthetic forward drill has a terminal missed day; no retroactive decision")
    return identity, approval, state["dates"], state["head"]
