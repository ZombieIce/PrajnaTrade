"""Read the named ETF admission through its owner; never issue a release or open an account."""

from prajna_core.contracts import StrategyRelease
from prajna_core.contracts.schema import digest, sha256_text


def _resolve(roots, release_id):
    try:
        # #417 is the sole authority. There is deliberately no fallback to the
        # observed two-book path, Discovery eligibility flags or caller JSON.
        from prajna_core.governance.named_validation import verified_named_release
    except ImportError as error:
        raise ValueError("Named ETF admission verification is not installed; no Shadow account authorized") from error
    return verified_named_release(roots, release_id)


def inspect_release(roots, release_id, expected_candidate, mode):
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
    return {
        "status": "release_verified_not_started",
        "release_id": release_id, "candidate_digest": expected_candidate,
        "validation_receipt_id": release.validation_receipt_id,
        "data_kind": release.data_kind, "mode": mode,
        "account_roles": {role: {"variant": spec["variant"], "members": spec["members"]} for role, spec in roles.items()},
        "account_authorized": False,
        "next_action": "Account opening requires a separate operator authorization and supported Shadow input path.",
    }
