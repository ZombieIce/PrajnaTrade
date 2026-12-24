"""Read-only consumption of an explicit real personal-simulation release.

This preflight is not enabled account execution, data access or scheduling.
"""

import os
from datetime import UTC, datetime

from prajna_core.contracts import StrategyRelease
from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.workspace.setup import owner_workspace_reference


def inspect_forward_release(roots, release_id, candidate_digest):
    """Check the dedicated governance route; real forward remains disabled."""
    sha256_text(release_id, "release_id")
    sha256_text(candidate_digest, "candidate_digest")
    from prajna_core.governance import named_validation

    route = named_validation.named_release_validation_mode(roots, release_id)
    if route != "personal_real_market_simulation":
        raise ValueError("Real forward requires an explicitly admitted real personal simulation release")
    verify = getattr(named_validation, "verified_named_forward_release", None)
    if verify is None:
        raise ValueError("Real forward release verification is not installed")
    release, bundle, report = verify(roots, release_id)
    if (not isinstance(release, StrategyRelease) or release.data_kind != "real" or release.release_id != release_id
            or release.candidate_digest != candidate_digest):
        raise ValueError("Real forward release identity or data kind differs from the requested immutable version")
    candidate = bundle["candidate"]
    if (candidate["identity"] != candidate_digest
            or digest({k: v for k, v in candidate.items() if k != "identity"}) != candidate_digest):
        raise ValueError("Real forward candidate differs from the requested immutable version")
    rules = candidate["execution_rules"]
    if (candidate["runtime_identity"]["engine"] != "prajna-named-etf-validation-v1"
            or rules["validation_mode"] != "personal_validation" or report.get("execution_rules") != rules
            or report.get("status") != "completed" or report.get("data_kind") != "real"
            or report.get("assessment_kind") != "personal_historical_validation"
            or report.get("candidate_digest") != candidate_digest
            or report.get("validation_receipt_id") != release.validation_receipt_id
            or any(report.get(flag) is not False for flag in (
                "formal_validation_eligible", "shadow_eligible", "independence_verified",
            ))):
        raise ValueError("Expected the explicitly admitted personal real-market simulation assessment")
    roles = rules["account_roles"]
    if roles != {
        "candidate": {"variant": bundle["strategy_id"], "members": rules["symbol_order"],
                      "strategy_identity": candidate["strategy_code_identity"]},
        "benchmark": {"variant": "monthly_equal_weight", "members": rules["benchmark_members"]},
        "buy_hold": {"variant": "buy_and_hold", "members": rules["benchmark_members"]},
    }:
        raise ValueError("Real forward release does not bind the original three account roles")
    policy = release.admission_record.get("personal_tracking_policy")
    if (not policy or set(policy) != {"purpose", "owner", "operator_uid", "reference_digest", "expires_at", "acknowledge_unknown"}
            or policy.get("purpose") != "personal_real_market_simulation"
            or policy.get("acknowledge_unknown") is not True
            or policy.get("owner") != owner_workspace_reference(roots)
            or policy.get("operator_uid") != os.geteuid()
            or policy.get("reference_digest") != digest(bundle["named_reference"])):
        raise ValueError("Missing or mismatched independently admitted real simulation purpose")
    expiry = datetime.fromisoformat(policy["expires_at"])
    if expiry.utcoffset() is None or expiry <= datetime.now(UTC):
        raise ValueError("Real personal simulation admission expired")
    # Immutable owner/source/runtime checks and revocation remain the
    # governance provider's responsibility. This version cannot open a real
    # account even when the dedicated read-only preflight is valid.
    return {
        "status": "real_forward_disabled", "data_kind": "real", "mode": "forward",
        "release_id": release_id, "candidate_digest": candidate_digest,
        "validation_receipt_id": release.validation_receipt_id, "validation_mode": "personal_validation",
        "assessment_kind": report["assessment_kind"], "release_verified": True,
        "account_authorized": False, "data_authorized": False, "schedule_enabled": False,
        "actual_forward": False,
        "next_action": "Real forward account, Data authority and scheduling remain separately gated.",
    }
