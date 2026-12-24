"""Immutable human consent for a real personal simulation version, not data access."""

import os
from datetime import UTC, datetime

from prajna_core.contracts.schema import digest
from prajna_core.data.validation_reference_lease import require_active_validation_reference
from prajna_core.workspace.installed_runtime import personal_validation_runtime
from prajna_core.workspace.setup import owner_workspace_reference

from .named_grant_check import expiry, named_validation_profile

PERSONAL_TRACKING = "personal_real_market_simulation"


def check_tracking_policy(bundle, policy, approved_at, *, roots=None):
    """Validate the bound policy; with roots also check its live owner and expiry."""
    mode, kind, _ = named_validation_profile(bundle)
    reference = bundle["named_reference"]
    runtime = bundle["candidate"]["runtime_identity"]
    if (mode != "personal_validation" or kind != "real" or reference["data_kind"] != "real"
            or not isinstance(policy, dict) or set(policy) != {
                "purpose", "owner", "operator_uid", "reference_digest", "expires_at", "acknowledge_unknown"}
            or policy["purpose"] != PERSONAL_TRACKING or policy["acknowledge_unknown"] is not True
            or type(policy["operator_uid"]) is not int or policy["operator_uid"] < 0
            or policy["owner"] != reference["owner"] or policy["owner"] != runtime["workspace_ref"]
            or policy["reference_digest"] != digest(reference)
            or expiry(policy["expires_at"]) <= expiry(approved_at)):
        raise ValueError("Invalid real personal tracking admission policy")
    if roots is not None and (policy["owner"] != owner_workspace_reference(roots)
                             or policy["operator_uid"] != os.geteuid()
                             or expiry(policy["expires_at"]) <= datetime.now(UTC)):
        raise ValueError("Real personal tracking admission owner or expiry is no longer valid")


def tracking_policy(roots, bundle, *, expires_at, acknowledge_unknown):
    if acknowledge_unknown is not True or not expires_at:
        raise ValueError("Real personal tracking requires separate acknowledgement of unknown history and expiry")
    policy = {"purpose": PERSONAL_TRACKING, "owner": owner_workspace_reference(roots),
              "operator_uid": os.geteuid(), "reference_digest": digest(bundle["named_reference"]),
              "expires_at": expiry(expires_at).isoformat(), "acknowledge_unknown": True}
    check_tracking_policy(bundle, policy, datetime.now(UTC).isoformat(), roots=roots)
    return policy



def require_tracking_admission_source(roots, bundle, policy):
    """Require the Data-owned exact live reference and current managed runtime."""
    check_tracking_policy(bundle, policy, datetime.now(UTC).isoformat(), roots=roots)
    runtime = bundle["candidate"]["runtime_identity"]
    if any(runtime.get(key) != value for key, value in personal_validation_runtime(roots).items()):
        raise ValueError("Current personal tracking installation differs")
    require_active_validation_reference(roots, bundle["named_reference"])
