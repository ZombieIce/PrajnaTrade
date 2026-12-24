"""Refusal-only tests for the consumer, not a way to sign Validation records."""
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from prajna_core.contracts import StrategyRelease
from prajna_core.contracts.schema import digest
from prajna_core.workspace import resolve_workspace

R = "a" * 64
C = "b" * 64
V = "c" * 64


def roots(tmp_path):
    (tmp_path / "PrajnaData").mkdir()
    (tmp_path / "PrajnaStrategies").mkdir()
    return resolve_workspace(str(tmp_path))


def test_named_cli_unknown_release_no_account_or_market(tmp_path, capsys):
    import json

    from prajna_core.shadow.cli import main

    workspace = roots(tmp_path)
    for value in (R, "../unverified"):
        result = main(["inspect-release", "--workspace", str(workspace.root), "--release", value,
                       "--candidate", C, "--mode", "replay"])
        assert result == 2
        report = json.loads(capsys.readouterr().out)
        assert report["stage"] == "inspect-release" and report["status"] == "error"
        assert "account" not in report
    assert not (workspace.data / "shadow_ledgers").exists()
    assert not (workspace.data / "shadow_rehearsals").exists()
    assert not (workspace.data / "market_data").exists()


@pytest.mark.parametrize("reason", ["unknown release", "not admitted", "expired", "revoked"])
def test_governance_denial_cannot_start_or_report_account(tmp_path, monkeypatch, reason):
    from prajna_core.shadow import named_release

    workspace = roots(tmp_path)
    def deny(*args):
        raise ValueError(reason)
    monkeypatch.setattr(named_release, "_resolve", deny)
    with pytest.raises(ValueError, match=reason):
        named_release.inspect_release(workspace, R, C, "replay")
    assert not (workspace.data / "shadow_ledgers").exists()


@pytest.mark.parametrize(("wrong", "error"), [
    ("release", "identity"), ("candidate", "identity"), ("receipt", "incomplete"),
    ("bundle", "candidate"), ("legacy", "named ETF"), ("forward", "real"),
])
def test_incomplete_governance_return_cannot_be_made_into_an_account(tmp_path, monkeypatch, wrong, error):
    from prajna_core.shadow import named_release

    workspace = roots(tmp_path)
    # Deliberately incomplete, in-memory response to exercise consumer denial;
    # no writes to the governance store and no test ever accepts this object.
    body = {"runtime_identity": {"engine": "prajna-named-etf-validation-v1"}}
    candidate = {**body, "identity": digest(body)}
    release = StrategyRelease(release_id=R, candidate_digest=candidate["identity"], validation_receipt_id=V,
                              admission_record={"approved_at": datetime.now(UTC).isoformat()},
                              scope="synthetic", data_kind="synthetic")
    bundle, report = {"candidate": candidate}, {}
    expected, mode = candidate["identity"], "replay"
    if wrong == "release":
        release = replace(release, release_id="d" * 64)
    elif wrong == "candidate":
        expected = C
    elif wrong == "bundle":
        candidate["identity"] = C
    elif wrong == "legacy":
        body["runtime_identity"]["engine"] = "legacy"
        candidate["identity"] = digest(body)
        expected = candidate["identity"]
        release = replace(release, candidate_digest=expected)
    elif wrong == "forward":
        mode = "forward"
    monkeypatch.setattr(named_release, "_resolve", lambda *args: (release, bundle, report))
    with pytest.raises(ValueError, match=error):
        named_release.inspect_release(workspace, R, expected, mode)
    assert not (workspace.data / "shadow_ledgers").exists()


@pytest.mark.parametrize("action", ["report", "step", "update"])
def test_existing_observed_cli_cannot_open_a_named_release(tmp_path, monkeypatch, capsys, action):
    """The old account constructor must not turn a named admission into a two-book account."""
    import json

    from prajna_core.shadow import account
    from prajna_core.shadow.cli import main

    workspace = roots(tmp_path)
    # This intentionally incomplete mock has no ability to pass named admission.
    class WrongNamespace:
        def __init__(self, data):
            pass

        def release(self, identity):
            return StrategyRelease(release_id=identity, candidate_digest=C, validation_receipt_id=V,
                                   admission_record={"approved_at": datetime.now(UTC).isoformat()},
                                   scope="synthetic", data_kind="synthetic")

        def bundle(self, identity):
            return {"strategy_id": "wrong-namespace", "candidate": {
                "runtime_identity": {"engine": "prajna-named-etf-validation-v1"}}}

    monkeypatch.setattr(account, "ObservedStore", WrongNamespace)
    args = ["--build", "mock-build"] if action != "report" else []
    assert main([action, "--workspace", str(workspace.root), "--release", R, "--mode", "replay", *args]) == 2
    assert "named ETF" in json.loads(capsys.readouterr().out)["error"]
    assert not (workspace.data / "shadow_ledgers").exists()
    assert not (workspace.data / "market_data").exists()


@pytest.mark.parametrize("fault", ["missing_role", "repeated_role", "different_members", "different_strategy"])
def test_consumer_refuses_wrong_original_control_roles(tmp_path, monkeypatch, fault):
    from prajna_core.shadow import named_release

    workspace = roots(tmp_path)
    roles = {
        "candidate": {"variant": "strategy", "members": ["a", "b"], "strategy_identity": {"example": 1}},
        "benchmark": {"variant": "monthly_equal_weight", "members": ["a", "b", "CASH"]},
        "buy_hold": {"variant": "buy_and_hold", "members": ["a", "b", "CASH"]},
    }
    if fault == "missing_role":
        del roles["buy_hold"]
    elif fault == "repeated_role":
        roles["buy_hold"]["variant"] = roles["benchmark"]["variant"]
    elif fault == "different_members":
        roles["buy_hold"]["members"] = ["b", "a", "CASH"]
    else:
        roles["candidate"]["strategy_identity"] = {"example": 2}
    body = {"runtime_identity": {"engine": "prajna-named-etf-validation-v1"},
            "strategy_code_identity": {"example": 1},
            "execution_rules": {"symbol_order": ["a", "b"], "benchmark_members": ["a", "b", "CASH"],
                                "account_roles": roles, "include_cash": True}}
    expected = digest(body)
    bad_bundle = {"strategy_id": "strategy", "candidate": {**body, "identity": expected}}
    # An intentionally false and incomplete authority response, not a fixture that passes.
    release = StrategyRelease(release_id=R, candidate_digest=expected, validation_receipt_id=V,
                              admission_record={"invented": True}, scope="synthetic", data_kind="synthetic")
    report = {"status": "completed", "validation_receipt_id": V, "candidate_digest": expected}
    monkeypatch.setattr(named_release, "_resolve", lambda *args: (release, bad_bundle, report))
    with pytest.raises(ValueError, match="three-account roles"):
        named_release.inspect_release(workspace, R, expected, "replay")
    assert not (workspace.data / "shadow_ledgers").exists()
