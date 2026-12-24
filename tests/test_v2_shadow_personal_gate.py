"""Refusal tests for personal routing; no manufactured approval is ever accepted."""

from datetime import UTC, datetime

import pytest
from test_v2_shadow_named_gate import roots as workspace_roots

from prajna_core.contracts import StrategyRelease
from prajna_core.contracts.schema import digest
from prajna_core.governance import named_validation
from prajna_core.shadow.named_release import (
    inspect_release,
    open_shadow_release_lease,
    restore_shadow_package,
)

R, C, V = "a" * 64, "b" * 64, "c" * 64


@pytest.mark.parametrize("tier", ["ordinary", "personal_validation"])
def test_authoritative_mode_refusal_never_tries_another_verifier(tmp_path, monkeypatch, tier):
    workspace = workspace_roots(tmp_path)
    seen = []
    def refuse(tag):
        def stop(*args):
            seen.append(tag)
            raise ValueError("not admitted")
        return stop
    monkeypatch.setattr(named_validation, "named_release_validation_mode", lambda *_: tier, raising=False)
    monkeypatch.setattr(named_validation, "verified_named_release", refuse("ordinary"))
    monkeypatch.setattr(named_validation, "verified_personal_named_release", refuse("personal_validation"), raising=False)
    with pytest.raises(ValueError, match="not admitted"):
        inspect_release(workspace, R, C, "replay")
    assert seen == [tier]
    assert not (workspace.data / "shadow_named_accounts").exists()


@pytest.mark.parametrize("action", ["verify", "lease", "restore"])
def test_missing_personal_verifier_never_falls_back(tmp_path, monkeypatch, action):
    workspace = workspace_roots(tmp_path)
    monkeypatch.setattr(named_validation, "named_release_validation_mode",
                        lambda *_: "personal_validation", raising=False)
    ordinary = {"verify": "verified_named_release", "lease": "open_named_release_lease", "restore": "restore_named_package"}
    personal = {"verify": "verified_personal_named_release", "lease": "open_personal_named_release_lease",
                "restore": "restore_personal_named_package"}
    monkeypatch.setattr(named_validation, ordinary[action], lambda *_: pytest.fail("must not downgrade"))
    monkeypatch.delattr(named_validation, personal[action], raising=False)
    with pytest.raises(ValueError, match="authority.*not installed"):
        if action == "verify":
            inspect_release(workspace, R, C, "replay")
        elif action == "lease":
            with open_shadow_release_lease(workspace, R, C):
                pytest.fail("missing authority cannot open lease")
        else:
            restore_shadow_package(workspace, R, C)


@pytest.mark.parametrize("fault", ["wrong_assessment", "formal", "shadow", "strict_independence", "report_rules", "real"])
def test_ineligible_personal_report_cannot_be_promoted(tmp_path, monkeypatch, fault):
    from prajna_core.shadow import named_release

    workspace = workspace_roots(tmp_path)
    roles = {
        "candidate": {"variant": "example", "members": ["a", "b"], "strategy_identity": {"example": 1}},
        "benchmark": {"variant": "monthly_equal_weight", "members": ["a", "b"]},
        "buy_hold": {"variant": "buy_and_hold", "members": ["a", "b"]},
    }
    body = {"runtime_identity": {"engine": "prajna-named-etf-validation-v1"},
            "strategy_code_identity": {"example": 1},
            "execution_rules": {"validation_mode": "personal_validation", "symbol_order": ["a", "b"],
                                "benchmark_members": ["a", "b"], "account_roles": roles}}
    expected = digest(body)
    kind = "real" if fault == "real" else "synthetic"
    release = StrategyRelease(release_id=R, candidate_digest=expected, validation_receipt_id=V,
                              admission_record={"approved_at": datetime.now(UTC).isoformat()},
                              scope=kind, data_kind=kind)
    report = {"status": "completed", "validation_receipt_id": V, "candidate_digest": expected,
              "data_kind": "synthetic", "assessment_kind": "personal_historical_validation",
              "formal_validation_eligible": False, "shadow_eligible": False,
              "independence_verified": False, "execution_rules": body["execution_rules"]}
    if fault == "wrong_assessment":
        report["assessment_kind"] = "synthetic_validation_rehearsal"
    elif fault == "formal":
        report["formal_validation_eligible"] = True
    elif fault == "shadow":
        report["shadow_eligible"] = True
    elif fault == "strict_independence":
        report["independence_verified"] = True
    elif fault == "report_rules":
        report["execution_rules"] = {**body["execution_rules"], "validation_mode": "ordinary"}
    # Deliberately ineligible invented objects test denial only; no store writes.
    monkeypatch.setattr(named_release, "_resolve", lambda *_: (release, {"candidate": {
        **body, "identity": expected}, "strategy_id": "example"}, report))
    with pytest.raises(ValueError, match="personal"):
        inspect_release(workspace, R, expected, "replay")
    assert not (workspace.data / "shadow_named_accounts").exists()


@pytest.mark.parametrize("action", ["lease", "restore"])
def test_personal_revocation_refusal_does_not_retry_ordinary(tmp_path, monkeypatch, action):
    workspace = workspace_roots(tmp_path)
    monkeypatch.setattr(named_validation, "named_release_validation_mode", lambda *_: "personal_validation", raising=False)
    strict = "open_named_release_lease" if action == "lease" else "restore_named_package"
    personal = "open_personal_named_release_lease" if action == "lease" else "restore_personal_named_package"
    def deny(*args):
        raise ValueError("personal R revoked")
    monkeypatch.setattr(named_validation, strict, lambda *_: pytest.fail("must not try ordinary"))
    monkeypatch.setattr(named_validation, personal, deny, raising=False)
    with pytest.raises(ValueError, match="personal R revoked"):
        if action == "lease":
            with open_shadow_release_lease(workspace, R, C):
                pytest.fail("revoked personal release cannot open a lease")
        else:
            restore_shadow_package(workspace, R, C)


def test_personal_typed_identity_preserves_independent_data_scope_without_reusing_ordinary_binding():
    """Only a pure plan and account-identity hash, never a data/account grant."""
    from prajna_core.data.etf_shadow_fixture import fixture_metadata
    from prajna_core.data.etf_shadow_replay_scope import replay_prefix

    metadata = fixture_metadata("shadow-replay-timely-v1")
    ordinary = {
        "scope": "named_synthetic_shadow_account_v1", "data_kind": "synthetic", "mode": "replay",
        "clock": metadata["clock"], "warmup_sessions": 6,
        "validation_scoring_sessions": ["2024-03-12", "2024-03-13"],
        "account_roles": {role: {"members": metadata["symbols"]} for role in ("candidate", "benchmark", "buy_hold")},
    }
    personal = {**ordinary, "validation_mode": "personal_validation", "assessment_kind": "personal_historical_validation"}
    assert replay_prefix(metadata, ordinary, ()) == replay_prefix(metadata, personal, ())
    assert digest(ordinary) != digest(personal)  # immutable Data source binding uses whole identity digest
    with pytest.raises(ValueError, match="matching independent synthetic"):
        replay_prefix(metadata, {**personal, "data_kind": "real"}, ())
