"""Exact synthetic named account identity without ledger writer dependencies."""

import re

from prajna_core.contracts.schema import digest, number

from .named_release import resolve_named_release


def account_identity(roots, release_id, candidate_id, mode, account_id):
    if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", account_id):
        raise ValueError("Invalid named account ID")
    if mode != "replay":
        raise ValueError("Only synthetic named replay accounts are supported")
    release, bundle, report = resolve_named_release(roots, release_id, candidate_id, mode)
    if release.data_kind != "synthetic":
        raise ValueError("Only synthetic named replay accounts are supported")
    candidate = bundle["candidate"]
    warmup = candidate["execution_rules"]["warmup_sessions"]
    if type(warmup) is not int or warmup < 0 or warmup != len(bundle["discovery_window"]["warmup"]):
        raise ValueError("Named account requires the exact sealed trial warmup count")
    if number(candidate["cost_rules"]["initial_cash"], "initial cash") <= 0:
        raise ValueError("Initial account cash must be positive")
    return {
        "scope": "named_synthetic_shadow_account_v1",
        "data_kind": "synthetic", "mode": mode, "account_id": account_id,
        "strategy_id": bundle["strategy_id"], "release_id": release.release_id,
        "candidate_digest": release.candidate_digest, "validation_receipt_id": release.validation_receipt_id,
        "strategy_identity": candidate["strategy_code_identity"],
        "account_roles": candidate["execution_rules"]["account_roles"],
        "cost_rules": candidate["cost_rules"], "clock": candidate["execution_rules"]["clock"],
        "warmup_sessions": warmup,
        "source_reference_digest": digest(bundle["named_reference"]),
        "validation_scoring_sessions": report["scoring_sessions"],
        **({"validation_mode": "personal_validation", "assessment_kind": report["assessment_kind"]}
           if candidate["execution_rules"].get("validation_mode") == "personal_validation" else {}),
    }
