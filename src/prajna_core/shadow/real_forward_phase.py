"""Read-only actual B1 phase state boundary. No caller phase-state authority."""

from copy import deepcopy

from prajna_core.contracts.schema import digest
from prajna_core.data.etf_forward_phase_state import ForwardArchiveUnavailable
from prajna_core.data.etf_personal_dataset import require_active_personal_validation_reference
from prajna_core.governance import named_validation

from .forward_release import check_forward_release
from .ledger import ShadowLedger
from .pending_forward_authority import FORWARD_DATA_PURPOSE, pending_account_identity
from .real_forward_phase_records import real_phase_state


def _checked_account(roots, scope, source, grant):
    release_id, candidate_id = scope["release_id"], scope["candidate_digest"]
    release, bundle, report = named_validation.verified_named_forward_release(roots, release_id)
    require_active_personal_validation_reference(roots, bundle["named_reference"])
    check_forward_release(roots, release_id, candidate_id, release, bundle, report)
    identity = pending_account_identity(roots, release, bundle, report, scope["account_id"])
    ledger = ShadowLedger.for_pending_forward_account(roots.data, identity)
    _, state, grants = ledger.real_forward_phase_authority(
        roots, checkpoint=lambda: require_active_personal_validation_reference(roots, bundle["named_reference"]))
    checked = real_phase_state(state)
    if (release.validation_receipt_id != scope["validation_receipt_id"]
            or grants.get(grant["purpose"]) != {"scope": scope, "source": source, "grant": grant}):
        raise ValueError("Real phase read does not match the current actual scoped account grant")
    return state, checked


def verified_real_phase_state_in_custody(roots, scope, source, grant, phase):
    """B2 calls only under current A custody; derive immutable state from the actual account."""
    if phase not in ("opening", "closing"):
        raise ValueError("Invalid real phase read")
    return _checked_account(roots, scope, source, grant)[1]


def verified_real_committed_facts_in_custody(roots, scope, source, grant, day, facts_digest):
    """Read only already committed exact forward facts, never earlier market bodies."""
    if grant["purpose"] != FORWARD_DATA_PURPOSE:
        raise ForwardArchiveUnavailable("Committed archive requires the original forward grant")
    state, _ = _checked_account(roots, scope, source, grant)
    record = state["closings"].get(day)
    if day not in state["complete_heads"] or record is None or digest(record["archive"]) != facts_digest:
        raise ForwardArchiveUnavailable("No exact committed real observation archive")
    return deepcopy(record["archive"])
