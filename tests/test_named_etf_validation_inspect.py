"""An actual installed operator can inspect an unstamped synthetic named trial without opening market bodies."""
import pytest
from acceptance_personal_thirteen_installed import (  # noqa: F401
    freeze_named_fixture,
    named_fixture_workspace,
    opening_allowlist,
    output_metadata,
)
from test_v2_observed_discovery import MACOS
from test_workspace_setup import platform as platform


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_unstamped_discovery_must_not_be_back_signed(named_fixture_workspace):  # noqa: F811
    workspace, console = named_fixture_workspace
    assert console("prajna-setup", "verify", "--require-isolation")["status"] == "ready"
    selector, frozen, warmup, scoring, reserved, allowed = freeze_named_fixture(workspace, console)
    params = (*selector, "--strategy", "allocation", "--template", "permanent")
    plan = console("prajna-discovery", "etf", "preview", *params, allowed=set())
    trial = console("prajna-discovery", "etf", "run", *params, "--preview-id", plan["preview_id"],
                    "--run", "original", allowed=allowed)
    assert trial["status"] == "completed" and trial["data_kind"] == "synthetic"

    checked_params = (*selector, "--strategy", "allocation", "--validation-evidence", "--validation-original-run", "original")
    checked_plan = console("prajna-discovery", "etf", "preview", *checked_params, allowed=set())
    assert checked_plan["requested_validation_evidence"] is True
    fresh = console("prajna-discovery", "etf", "run", *checked_params, "--preview-id", checked_plan["preview_id"],
                    "--run", "fresh", allowed=allowed)
    assert fresh["status"] == "completed" and fresh["validation_execution_proof"]["schema"] == "named_etf_execution_proof_v1"
    for key in ("candidate", "benchmark", "buy_hold"):
        assert fresh[key] == trial[key]
    # Daily partition audit is already installed. Deny the new compact payload representation too;
    # neither a Developer grant nor a Validation grant is needed to inspect a historical receipt.
    with (workspace.parent / "operator-audit" / "sitecustomize.py").open("a") as audit:
        audit.write(
            "def forbid_member(event, args):\n"
            "    if event == 'open' and isinstance(args[0], (str, bytes)):\n"
            "        if 'etf_members' in Path(os.fsdecode(args[0])).parts: os._exit(88)\n"
            "sys.addaudithook(forbid_member)\n"
        )
    before = output_metadata(workspace)
    for action in ("inspect", "freeze"):
        result = console("prajna-validation", action, *selector, "--run", "original", expect=3, allowed=set())
        assert result["status"] == "requires_discovery_rerun"
        assert result["reason"] == "missing_contemporaneous_execution_proof"
        assert result["dataset_id"] == frozen["dataset_id"] and result["research_identity"] == trial["research_identity"]
        assert result["warmup_sessions"] == len(warmup) and result["scored_sessions"] == len(scoring)
        assert result["benchmark_members"] == trial["benchmark_members"]
        assert result["source_development_end"] == scoring[-1]
        assert result["use_history"] == {"status": "unknown", "count": None}
        assert result["authorization"] == "none" and "candidate_digest" not in result
        assert not any(day in str(result) for day in reserved)
        assert output_metadata(workspace) == before
    verified = console("prajna-validation", "inspect", *selector, "--run", "fresh", allowed=set())
    assert verified["status"] == "ready_to_freeze"
    assert verified["validation_sessions"] == len(reserved)
    assert output_metadata(workspace) == before
    candidate = console("prajna-validation", "freeze", *selector, "--run", "fresh", allowed=set())
    assert candidate["status"] == "frozen" and candidate["candidate_digest"] == verified["candidate_digest"]
    assert candidate["scoring_sessions"] == list(reserved)
    assert candidate["authorization"] == "none"
    assert console("prajna-validation", "freeze", *selector, "--run", "fresh", allowed=set()) == candidate
    run = ("--candidate", candidate["candidate_digest"], "--authorization-id", "synthetic-attempt")
    blocked = console("prajna-validation", "run", *run, expect=2, allowed=set())
    assert blocked["status"] == "error"
    history = console("prajna-validation", "history", "--candidate", candidate["candidate_digest"], allowed=set())
    assert history["use_count"] is None and history["uses"] == []
    from datetime import UTC, datetime, timedelta

    expiry = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
    unconfirmed = console("prajna-validation", "authorize", *run, "--approved-by", "Synthetic fixture operator",
                          "--expires-at", expiry, "--acknowledge-unknown", expect=2, allowed=set())
    assert unconfirmed["status"] == "error"
    grant = console("prajna-validation", "authorize", *run, "--approved-by", "Synthetic fixture operator",
                    "--expires-at", expiry, "--confirm", "--acknowledge-unknown", allowed=set())
    assert grant["status"] == "authorized" and grant["data_kind"] == "synthetic"
    allowed_validation = opening_allowlist(workspace / "PrajnaData", frozen["source_version_id"],
                                           visible=(*scoring[-len(warmup):], *reserved),
                                           reserved=(*warmup, *scoring[:-len(warmup)]))
    validation = console("prajna-validation", "run", *run, allowed=allowed_validation, timeout=240)
    assert validation["status"] == "completed" and validation["data_kind"] == "synthetic"
    assert validation["independence_verified"] is False
    assert validation["history_status"] == "unknown"
    for key in ("candidate", "benchmark", "buy_hold"):
        assert validation[key]["metrics"]["complete_interval"]
        assert [row["date"] for row in validation[key]["equity_curve"]] == list(reserved)
    receipt = validation["validation_receipt_id"]
    assert console("prajna-validation", "run", *run, allowed=set()) == validation
    approval = ("--candidate", candidate["candidate_digest"], "--receipt", receipt,
                "--admission-id", "synthetic-human-admission", "--approved-by", "Synthetic fixture operator")
    rejected = console("prajna-validation", "admit", *approval, expect=2, allowed=set())
    assert rejected["status"] == "error"
    release = console("prajna-validation", "admit", *approval, "--confirm", allowed=set())
    assert release["data_kind"] == "synthetic"
    assert console("prajna-validation", "release", "--release", release["release_id"], allowed=set()) == release
    before_shadow = output_metadata(workspace)
    shadow = ("--release", release["release_id"], "--candidate", candidate["candidate_digest"])
    accepted = console("prajna-shadow", "inspect-release", *shadow, "--mode", "replay", allowed=set())
    assert accepted["status"] == "release_verified_not_started" and accepted["account_authorized"] is False
    assert accepted["candidate_digest"] == candidate["candidate_digest"] and accepted["validation_receipt_id"] == receipt
    assert console("prajna-shadow", "inspect-release", *shadow, "--mode", "forward", expect=2, allowed=set())["status"] == "error"
    assert console("prajna-shadow", "inspect-release", "--release", release["release_id"], "--candidate", "0" * 64,
                   "--mode", "replay", expect=2, allowed=set())["status"] == "error"
    assert output_metadata(workspace) == before_shadow
    assert console("prajna-validation", "revoke-release", "--release", release["release_id"], allowed=set())["status"] == "revoked"
    assert console("prajna-validation", "release", "--release", release["release_id"], expect=2, allowed=set())["status"] == "error"
    assert console("prajna-validation", "admit", *approval, "--confirm", expect=2, allowed=set())["status"] == "error"
    after_revoke = output_metadata(workspace)
    assert console("prajna-shadow", "inspect-release", *shadow, "--mode", "replay", expect=2, allowed=set())["status"] == "error"
    assert output_metadata(workspace) == after_revoke
    # A saved result is not permission to open or disclose an expired source.
    # Keep the original run grant live until after this cached-read refusal.
    pending = ("--candidate", candidate["candidate_digest"], "--authorization-id", "synthetic-unreserved")
    # This is a second, independently confirmed synthetic authorization, not
    # an extension of the consumed first grant. An opted-in Shadow acceptance
    # may take longer than that original grant's thirty-minute lifetime.
    pending_expiry = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
    pending_grant = console("prajna-validation", "authorize", *pending, "--approved-by", "Synthetic fixture operator",
                            "--expires-at", pending_expiry, "--confirm", "--acknowledge-unknown", allowed=set())
    assert pending_grant["status"] == "authorized" and pending_grant["data_kind"] == "synthetic"
    # Read only the trusted store's synthetic authorization/use metadata. The
    # two independent operator approvals must still be live when the source
    # is withdrawn and when each cached/new read is denied. Expiration or an
    # already-revoked authorization is not evidence for a source-rights gate.
    import json
    import sqlite3
    from contextlib import closing

    store = workspace / "PrajnaData/trusted_store/observed-validation.sqlite3"
    expected_grants = {item["authorization_id"]: {k: v for k, v in item.items() if k != "status"}
                       for item in (grant, pending_grant)}

    def assert_live_and_unused_pending():
        with closing(sqlite3.connect(store.as_uri() + "?mode=ro", uri=True)) as db:
            observed = {key: json.loads(payload) for key, payload in
                        db.execute("SELECT authorization_id, payload FROM named_authorizations")}
            assert observed == expected_grants
            assert all(datetime.fromisoformat(item["expires_at"]) > datetime.now(UTC) for item in observed.values())
            assert db.execute("SELECT authorization_id FROM named_revocations").fetchall() == []
            assert db.execute("SELECT authorization_id FROM uses").fetchall() == [("synthetic-attempt",)]
            assert db.execute("SELECT COUNT(*) FROM reports").fetchone() == (1,)

    # R has been revoked above, but its historical Validation authorization
    # and source are still valid; the exact original cached receipt remains
    # readable right before withdrawing only the source. No additional use.
    assert console("prajna-validation", "run", *run, allowed=set()) == validation
    presented = console("prajna-validation", "report", "--receipt", receipt, allowed=set())
    assert presented.pop("display_labels") == {
        "development": "Discovery 数据", "strategy_code": "策略代码", "trailing": "Validation 数据",
    }
    assert presented == validation
    assert_live_and_unused_pending()
    withdrawal = console("prajna-data", "etf-dataset", "--name", "thirteen-rehearsal",
                         "--source-version", frozen["source_version_id"], "--withdraw-source", allowed=set())
    assert withdrawal["status"] == "completed"
    assert_live_and_unused_pending()
    for action, args in (
        ("run", (*pending, "--acknowledge-overlap")),
        ("run", run),
        ("report", ("--receipt", receipt)),
    ):
        denied_source = console("prajna-validation", action, *args, expect=2, allowed=set())
        assert denied_source["status"] == "error" and denied_source["stage"] == action
        assert denied_source["error"] == "ETF dataset source permission is not current"
        assert_live_and_unused_pending()
    denied = console("prajna-validation", "revoke-authorization", "--authorization-id", "synthetic-attempt", allowed=set())
    assert denied["status"] == "revoked"
    assert console("prajna-validation", "run", *run, expect=2, allowed=set())["status"] == "error"
    history = console("prajna-validation", "history", "--candidate", candidate["candidate_digest"], allowed=set())
    assert history["use_count"] is None and len(history["uses"]) == 1
    assert [event["state"] for event in history["uses"][0]["attempt_events"]] == ["started", "completed"]
    assert history["uses"][0]["authorization_revoked_at"]


@pytest.mark.parametrize("action", ["inspect", "freeze"])
def test_unowned_dataset_does_not_open_a_validation_store(tmp_path, capsys, action):
    import json

    from test_v2_factor_fixed import record_workspace

    from prajna_core.governance.cli import main

    record_workspace(tmp_path)
    before = output_metadata(tmp_path)
    assert main([action, "--workspace", str(tmp_path), "--dataset", "no-owner", "--run", "original"]) == 2
    reply = json.loads(capsys.readouterr().out)
    assert reply["stage"] == action and reply["status"] == "error" and "candidate_digest" not in reply
    assert output_metadata(tmp_path) == before
