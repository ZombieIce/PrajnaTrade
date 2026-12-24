"""Read-only isolated synthetic phase state; never real/account/source authority."""

from prajna_core.data.etf_personal_dataset import require_active_personal_validation_reference
from prajna_core.governance.named_validation import verified_personal_named_release

from .forward_drill_identity import forward_drill_identity
from .named_release import open_shadow_release_lease
from .synthetic_phase_read_storage import read_bound_synthetic_phase_account
from .synthetic_phase_records import (
    check_phase_account_approval,
    check_phase_purpose,
    check_synthetic_phase_state,
)


def _checked_account_in_custody(roots, identity, approval):
    release, bundle, report = verified_personal_named_release(roots, identity["release_id"])
    require_active_personal_validation_reference(roots, bundle["named_reference"])
    if (release.data_kind != "synthetic" or release.candidate_digest != identity["candidate_digest"]
            or release.validation_receipt_id != identity["validation_receipt_id"]
            or report["scoring_sessions"] != identity["validation_scoring_sessions"]
            or forward_drill_identity(roots, release.release_id, release.candidate_digest, identity["account_id"]) != identity):
        raise ValueError("Synthetic phase custody differs from the exact admitted release")
    current = read_bound_synthetic_phase_account(roots.data, identity)
    check_phase_account_approval(approval)
    if (current["approval"] != approval or current["paused"] or current["revoked"] or current["missed"]
            or current["timing_count"] or (current["grant"] is not None and not current["dates"])):
        raise ValueError("Synthetic phase account authority unavailable")
    return current


def verified_synthetic_phase_account_in_custody(roots, identity, approval):
    """Actual account locator/prefix under A, even before phase activation; no Data rights."""
    current = _checked_account_in_custody(roots, identity, approval)
    return identity, approval, current["dates"], current["head"]


def verified_synthetic_phase_state_in_custody(roots, identity, approval, *, purpose):
    """B2 may read state only with actual A personal synthetic custody already held."""
    check_phase_purpose(purpose)
    current = _checked_account_in_custody(roots, identity, approval)
    activation, state, grants = check_synthetic_phase_state(roots, identity, approval, current)
    return activation, state, *grants[purpose]


def verified_synthetic_phase_state(roots, release_id, candidate_id, *, account_id):
    """No source body access or authority issuance; read current committed state."""
    with open_shadow_release_lease(roots, release_id, candidate_id) as (_, _, _, checkpoint):
        identity = forward_drill_identity(roots, release_id, candidate_id, account_id)
        current = read_bound_synthetic_phase_account(roots.data, identity)
        approval = current["approval"]
        activation, state, _ = check_synthetic_phase_state(roots, identity, approval, current)
        checkpoint()
        return identity, approval, activation, state
