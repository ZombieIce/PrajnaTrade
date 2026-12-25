"""Read-only consumption of an explicit real personal-simulation release.

This preflight is not enabled account execution, data access or scheduling.
"""

import os
from contextlib import contextmanager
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
    return check_forward_release(roots, release_id, candidate_digest, release, bundle, report)


def check_forward_release(roots, release_id, candidate_digest, release, bundle, report):
    """Validate the already-authenticated typed release and immutable report."""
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
    # Live source/runtime and revocation remain governance responsibilities.
    # Preflight itself never grants account, Data, or scheduling authority.
    return {
        "status": "real_forward_disabled", "data_kind": "real", "mode": "forward",
        "release_id": release_id, "candidate_digest": candidate_digest,
        "validation_receipt_id": release.validation_receipt_id, "validation_mode": "personal_validation",
        "assessment_kind": report["assessment_kind"], "release_verified": True,
        "account_authorized": False, "data_authorized": False, "schedule_enabled": False,
        "actual_forward": False,
        "next_action": "Explicit pending account approval, Data authority and scheduling remain separate.",
    }

@contextmanager
def open_real_forward_release(roots, release_id, candidate_digest, receipt_id):
    """Hold the exact A same-version read custody; no account write."""
    with _open_real_forward_release(roots, release_id, candidate_digest, receipt_id) as verified:
        yield verified


@contextmanager
def open_real_forward_account_release(roots, release_id, candidate_digest, receipt_id, *, finalize):
    """A's dedicated finalizing release custody; never fall back to read custody."""
    if not callable(finalize):
        raise ValueError("Expected a staged pending account finalizer")
    with _open_real_forward_release(
            roots, release_id, candidate_digest, receipt_id, finalize=finalize,
            writer="open_named_forward_account_lease",
    ) as verified:
        yield verified


@contextmanager
def open_real_forward_data_authorization_release(roots, release_id, candidate_digest, receipt_id, *, finalize):
    """Use A's existing-account Data authorization writer, never its opening/read path."""
    if not callable(finalize):
        raise ValueError("Expected a staged pending Data authorization finalizer")
    with _open_real_forward_release(
            roots, release_id, candidate_digest, receipt_id, finalize=finalize,
            writer="open_named_forward_data_authorization_lease",
    ) as verified:
        yield verified


@contextmanager
def open_real_forward_economic_release(roots, release_id, candidate_digest, receipt_id, *, finalize):
    """Dedicated A real economic write custody; never reuse approval/read paths."""
    if not callable(finalize):
        raise ValueError("Expected an actual staged real phase finalizer")
    with _open_real_forward_release(
            roots, release_id, candidate_digest, receipt_id, finalize=finalize,
            writer="open_named_forward_economic_lease",
    ) as verified:
        yield verified


@contextmanager
def _open_real_forward_release(roots, release_id, candidate_digest, receipt_id, *, finalize=None, writer=None):
    sha256_text(release_id, "release_id")
    sha256_text(candidate_digest, "candidate_digest")
    sha256_text(receipt_id, "validation receipt ID")
    from prajna_core.governance import named_validation

    if named_validation.named_release_validation_mode(roots, release_id) != "personal_real_market_simulation":
        raise ValueError("Real pending account requires an explicitly admitted real personal simulation release")
    name = "open_named_forward_release_lease" if writer is None else writer
    if (writer is None) != (finalize is None) or name not in (
            "open_named_forward_release_lease", "open_named_forward_account_lease",
            "open_named_forward_data_authorization_lease", "open_named_forward_economic_lease"):
        raise ValueError("Unknown exact real release custody purpose")
    acquire = getattr(named_validation, name, None)
    restore = getattr(named_validation, "restore_named_forward_package", None)
    if acquire is None or restore is None:
        if writer == "open_named_forward_data_authorization_lease":
            raise ValueError("Real forward Data HOLD: dedicated authorization custody is not installed")
        raise ValueError("Real forward release custody or package verification is not installed")
    options = {} if finalize is None else {"finalize": finalize}
    with acquire(roots, release_id, candidate_digest, **options) as (release, bundle, report, checkpoint):
        check_forward_release(roots, release_id, candidate_digest, release, bundle, report)
        candidate = bundle["candidate"]
        if (release.validation_receipt_id != receipt_id or report["validation_receipt_id"] != receipt_id
                or digest({k: v for k, v in report.items() if k != "validation_receipt_id"}) != receipt_id
                or any(report.get(key) != candidate[key] for key in (
                    "runtime_identity", "strategy_code_identity", "cost_rules"))
                or candidate["runtime_identity"].get("workspace_ref") != owner_workspace_reference(roots)
                or report.get("parameters") != bundle["parameters"] or report.get("strategy_id") != bundle["strategy_id"]):
            raise ValueError("Pending account requires the exact same-version sealed Validation report")
        package, checked_bundle = restore(roots, release_id, candidate_digest)
        if (checked_bundle != bundle
                or package.identity(bundle["parameters"]).to_json() != candidate["strategy_code_identity"]):
            raise ValueError("Pending account restored strategy differs from the sealed report")
        checkpoint()
        yield release, bundle, report, checkpoint
