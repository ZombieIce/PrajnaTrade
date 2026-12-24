"""Exact separately admitted synthetic drill identity, no ledger dependencies."""

from .named_account_identity import account_identity


def forward_drill_identity(roots, release_id, candidate_id, account_id):
    identity = account_identity(roots, release_id, candidate_id, "replay", account_id)
    if identity.get("validation_mode") != "personal_validation" or identity["data_kind"] != "synthetic":
        raise ValueError("Forward drill requires a separately human-admitted synthetic personal release")
    return {**identity, "scope": "named_synthetic_forward_drill_account_v1", "mode": "forward_drill"}
