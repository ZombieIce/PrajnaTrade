"""Read the named ETF admission through its owner; never issue a release or open an account."""

from contextlib import contextmanager

from prajna_core.contracts import StrategyRelease
from prajna_core.contracts.schema import digest, sha256_text


def _dispatch(roots, release_id, ordinary_name, personal_name):
    """Governance-owned immutable routing. Never try another tier after denial."""
    try:
        from prajna_core.governance import named_validation
    except ImportError as error:
        raise ValueError("Named ETF admission verification is not installed; no Shadow account authorized") from error
    router = getattr(named_validation, "named_release_validation_mode", None)
    # The previously shipped verifier knows only ordinary named releases;
    # older installations cannot interpret or admit a personal release.
    mode = router(roots, release_id) if router is not None else "ordinary"
    if mode not in ("ordinary", "personal_validation"):
        raise ValueError("Unsupported named release validation mode")
    target = personal_name if mode == "personal_validation" else ordinary_name
    method = getattr(named_validation, target, None)
    if not callable(method):
        raise ValueError("The authority for this exact named release mode is not installed")
    return mode, method


def _check_assessment(bundle, report):
    rules = bundle["candidate"]["execution_rules"]
    tier = rules.get("validation_mode", "ordinary")
    if tier == "ordinary":
        if report.get("assessment_kind") == "personal_historical_validation":
            raise ValueError("Personal Validation receipt cannot be used as an ordinary named release")
    elif tier == "personal_validation":
        if (report.get("assessment_kind") != "personal_historical_validation"
                or report.get("data_kind") != "synthetic"
                or report.get("execution_rules") != rules
                or report.get("independence_verified") is not False
                or report.get("formal_validation_eligible") is not False
                or report.get("shadow_eligible") is not False):
            raise ValueError("Expected explicitly personal synthetic Validation assessment; no strict or automatic promotion")
    else:
        raise ValueError("Unsupported named release validation mode")
    return tier


def _resolve(roots, release_id):
    tier, verify = _dispatch(roots, release_id, "verified_named_release", "verified_personal_named_release")
    release, bundle, report = verify(roots, release_id)
    if (_check_assessment(bundle, report) != tier
            or (tier == "personal_validation" and release.data_kind != "synthetic")):
        raise ValueError("Governance release mode differs from the immutable candidate and receipt")
    return release, bundle, report


@contextmanager
def open_shadow_release_lease(roots, release_id, candidate_digest):
    """Use only the exact governance tier's short release/source lease."""
    tier, acquire = _dispatch(roots, release_id, "open_named_release_lease", "open_personal_named_release_lease")
    with acquire(roots, release_id, candidate_digest) as (release, bundle, report, checkpoint):
        if (_check_assessment(bundle, report) != tier or release.candidate_digest != candidate_digest
                or (tier == "personal_validation" and release.data_kind != "synthetic")):
            raise ValueError("Active release lease differs from the exact named assessment")
        yield release, bundle, report, checkpoint


def restore_shadow_package(roots, release_id, candidate_digest):
    """Restore only the explicitly verified tier's immutable package."""
    tier, restore = _dispatch(roots, release_id, "restore_named_package", "restore_personal_named_package")
    package, bundle = restore(roots, release_id, candidate_digest)
    candidate = bundle["candidate"]
    if candidate["identity"] != candidate_digest or candidate["execution_rules"].get("validation_mode", "ordinary") != tier:
        raise ValueError("Restored strategy version differs from the exact named release mode")
    return package, bundle


def resolve_named_release(roots, release_id, expected_candidate, mode):
    """Read-only assessment of a precise requested version, not an account authorization."""
    sha256_text(release_id, "release_id")
    sha256_text(expected_candidate, "candidate_digest")
    if mode not in ("replay", "forward"):
        raise ValueError("Unknown Shadow mode")
    release, bundle, report = _resolve(roots, release_id)
    if (not isinstance(release, StrategyRelease) or release.release_id != release_id
            or release.candidate_digest != expected_candidate):
        raise ValueError("Shadow release identity differs from the requested immutable candidate")
    if mode == "forward" and release.data_kind != "real":
        raise ValueError("Forward tracking requires a real governed release and the trusted clock")
    candidate = bundle["candidate"]
    if (candidate.get("identity") != expected_candidate
            or digest({key: value for key, value in candidate.items() if key != "identity"}) != expected_candidate):
        raise ValueError("Shadow candidate does not match the requested immutable candidate")
    if candidate["runtime_identity"]["engine"] != "prajna-named-etf-validation-v1":
        raise ValueError("Expected a governed named ETF candidate, not a legacy release")
    if (report.get("status") != "completed" or report.get("validation_receipt_id") != release.validation_receipt_id
            or report.get("candidate_digest") != expected_candidate):
        raise ValueError("Missing or incomplete Validation receipt for the requested candidate")
    rules = candidate["execution_rules"]
    roles = rules["account_roles"]
    if roles != {
        "candidate": {"variant": bundle["strategy_id"], "members": rules["symbol_order"],
                      "strategy_identity": candidate["strategy_code_identity"]},
        "benchmark": {"variant": "monthly_equal_weight", "members": rules["benchmark_members"]},
        "buy_hold": {"variant": "buy_and_hold", "members": rules["benchmark_members"]},
    }:
        raise ValueError("Invalid named ETF three-account roles or original control bindings")
    if _check_assessment(bundle, report) == "personal_validation" and release.data_kind != "synthetic":
        raise ValueError("Only synthetic personal named Shadow admission is supported")
    return release, bundle, report


def inspect_release(roots, release_id, expected_candidate, mode):
    release, bundle, report = resolve_named_release(roots, release_id, expected_candidate, mode)
    roles = bundle["candidate"]["execution_rules"]["account_roles"]
    return {
        "status": "release_verified_not_started",
        "release_id": release_id, "candidate_digest": expected_candidate,
        "validation_receipt_id": release.validation_receipt_id,
        "data_kind": release.data_kind, "mode": mode,
        "account_roles": {role: {"variant": spec["variant"], "members": spec["members"]} for role, spec in roles.items()},
        **({"validation_mode": "personal_validation", "assessment_kind": report["assessment_kind"]}
           if _check_assessment(bundle, report) == "personal_validation" else {}),
        "account_authorized": False,
        "next_action": "Account opening requires a separate operator authorization and supported Shadow input path.",
    }
