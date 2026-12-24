"""Immutable operator grant and actual Data source custody."""

from prajna_core.workspace.setup import owner_workspace_reference

from .named_grant_identity import NamedValidationAuthority as NamedValidationAuthority
from .named_grant_identity import check_record_for_routing
from .named_grant_identity import expiry as expiry
from .named_grant_identity import named_validation_profile as named_validation_profile
from .named_grant_identity import requires_current_source as requires_current_source


def check_operator_source(roots, bundle, current_owner):
    """Current personal authorization requires actual Data proof in addition to matching installed runtime."""
    from prajna_core.workspace.roots import read_workspace_state

    runtime = bundle["candidate"]["runtime_identity"]
    if runtime["workspace_ref"] != current_owner:
        raise ValueError("Named Validation candidate differs from the current workspace runtime")
    if requires_current_source(bundle, current_owner):
        from prajna_core.data.etf_personal_dataset import (
            require_active_personal_validation_reference,
        )

        if read_workspace_state(roots.root)["revision"] != runtime["revision"]:
            raise ValueError("Named Validation candidate runtime revision differs")
        require_active_personal_validation_reference(roots, bundle["named_reference"])


def check_record(db, roots, authority, bundle, *, reserved):
    """Check the grant and actual Data custody under the operator transaction."""
    record = check_record_for_routing(db, roots, authority, bundle, reserved=reserved)
    check_operator_source(roots, bundle, owner_workspace_reference(roots))
    return record
