"""Explicitly disabled real path and separate synthetic forward-drill account boundaries."""
from datetime import UTC, datetime, timedelta

import pytest
from test_v2_shadow_named_gate import roots as workspace_roots

R, C = "a" * 64, "b" * 64


def expires():
    return (datetime.now(UTC) + timedelta(days=1)).isoformat()


def test_forward_drill_cannot_open_without_explicit_independent_approval(tmp_path):
    from prajna_core.shadow.forward_drill import open_forward_drill

    workspace = workspace_roots(tmp_path)
    with pytest.raises(ValueError, match="Explicit synthetic forward drill account"):
        open_forward_drill(workspace, R, C, account_id="new", approval_id="separate", approved_by="fixture",
                           expires_at=expires(), confirm=False)
    assert not (workspace.data / "shadow_named_forward_drills").exists()


def test_real_preflight_does_not_consume_synthetic_release_route(tmp_path, monkeypatch):
    from prajna_core.governance import named_validation
    from prajna_core.shadow.forward_release import inspect_forward_release

    workspace = workspace_roots(tmp_path)
    monkeypatch.setattr(named_validation, "named_release_validation_mode", lambda *_: "personal_validation")
    monkeypatch.setattr(named_validation, "verified_personal_named_release", lambda *_: pytest.fail("synthetic cannot go real"))
    with pytest.raises(ValueError, match="explicitly admitted real"):
        inspect_forward_release(workspace, R, C)
    assert not (workspace.data / "shadow_named_forward_drills").exists()


def test_forward_drill_journal_is_not_old_replay_or_real_account(tmp_path):
    from prajna_core.shadow.ledger import ShadowLedger

    identity = {"strategy_id": "invented", "account_id": "same-id", "scope": "named_synthetic_forward_drill_account_v1",
                "data_kind": "synthetic", "mode": "forward_drill", "release_id": R, "candidate_digest": C}
    drill = ShadowLedger.for_forward_drill(tmp_path, identity, create=True)
    approval = {"id": "separate"}
    drill.record_account_approval(approval)
    assert ShadowLedger.for_forward_drill(tmp_path, identity).account_approval() == approval
    assert not (tmp_path / "shadow_named_accounts").exists()
    assert not (tmp_path / "shadow_ledgers").exists()
    with pytest.raises(ValueError, match="synthetic"):
        ShadowLedger.for_forward_drill(tmp_path, {**identity, "data_kind": "real"}, create=True)
    with pytest.raises(ValueError, match="replay"):
        ShadowLedger.for_named_account(tmp_path, identity, create=True)
    assert drill.days()[0] == []


def test_real_route_missing_provider_never_downgrades(tmp_path, monkeypatch):
    from prajna_core.governance import named_validation
    from prajna_core.shadow.forward_release import inspect_forward_release

    workspace = workspace_roots(tmp_path)
    monkeypatch.setattr(named_validation, "named_release_validation_mode", lambda *_: "personal_real_market_simulation")
    monkeypatch.delattr(named_validation, "verified_named_forward_release", raising=False)
    monkeypatch.setattr(named_validation, "verified_personal_named_release", lambda *_: pytest.fail("no fallback"))
    with pytest.raises(ValueError, match="verification is not installed"):
        inspect_forward_release(workspace, R, C)
    assert not (workspace.data / "shadow_named_forward_drills").exists()


def test_forward_drill_cli_unknown_release_has_no_account(tmp_path, capsys):
    import json

    from prajna_core.governance.observed_store import ObservedStore
    from prajna_core.shadow.cli import main

    workspace = workspace_roots(tmp_path)
    ObservedStore(workspace.data)
    args = ["--workspace", str(workspace.root), "--release", R, "--candidate", C, "--account-id", "example"]
    request = [*args, "--approval-id", "independent", "--approved-by", "fixture", "--expires-at", expires()]
    assert main(["open-forward-drill", *request]) == 2
    assert "Explicit synthetic forward drill account" in json.loads(capsys.readouterr().out)["error"]
    assert main(["open-forward-drill", *request, "--confirm"]) == 2
    assert "Unknown approved release" in json.loads(capsys.readouterr().out)["error"]
    assert main(["forward-drill-report", *args]) == 2
    assert "Unknown approved release" in json.loads(capsys.readouterr().out)["error"]
    assert not (workspace.data / "shadow_named_forward_drills").exists()


def test_forward_drill_has_independent_immutable_approval_and_no_replay_data_right(tmp_path):
    from prajna_core.shadow.ledger import ShadowLedger

    ordinary = {"strategy_id": "example", "account_id": "same", "mode": "replay", "data_kind": "synthetic",
                "scope": "named_synthetic_shadow_account_v1"}
    replay = ShadowLedger.for_named_account(tmp_path, ordinary, create=True)
    replay.record_account_approval({"id": "ordinary"})
    forward = ShadowLedger.for_forward_drill(tmp_path, {
        **ordinary, "mode": "forward_drill", "scope": "named_synthetic_forward_drill_account_v1"}, create=True)
    approval = {"id": "independent-drill"}
    assert forward.record_account_approval(approval) == approval
    assert forward.record_account_approval(approval) == approval
    with pytest.raises(ValueError, match="immutable approval"):
        forward.record_account_approval({"id": "ordinary"})
    assert forward.path != replay.path and replay.account_approval() == {"id": "ordinary"}
    with pytest.raises(ValueError, match="forward drill Data grant"):
        forward.record_named_data_grant({"data_authorization_id": "replay-grant"}, approval=approval)
    with pytest.raises(ValueError, match="forward drill daily commit"):
        forward.commit_named_session(forward.days()[1], {}, approval=approval, checkpoint=lambda: pytest.fail("disabled"))
    assert not forward.days()[0] and not replay.days()[0]
    forward.set_paused(True)
    reopened = ShadowLedger.for_forward_drill(tmp_path, forward.identity)
    assert reopened.is_paused() and reopened.account_approval() == approval and not replay.is_paused()


def assert_installed_forward_drill_opening(console, release):
    """Opt-in native-installed acceptance helper after a genuine synthetic personal release."""
    assert release["data_kind"] == "synthetic"
    request = ("--release", release["release_id"], "--candidate", release["candidate_digest"])
    rejected = console("prajna-shadow", "inspect-forward-release", *request, expect=2, allowed=set())
    assert "explicitly admitted real" in rejected["error"]
    account = (*request, "--account-id", "independent-forward-drill")
    approval = (*account, "--approval-id", "independent-drill-opening", "--approved-by",
                "Synthetic fixture operator", "--expires-at", expires())
    assert console("prajna-shadow", "open-forward-drill", *approval, expect=2, allowed=set())["status"] == "error"
    opened = console("prajna-shadow", "open-forward-drill", *approval, "--confirm", allowed=set())
    assert opened["status"] == "awaiting_forward_drill_data_authorization"
    assert opened["mode"] == "forward_drill" and opened["data_kind"] == "synthetic"
    assert opened["actual_forward"] is False and opened["data_authorization"] is None
    assert opened["schedule_enabled"] is False and opened["sessions"] == 0
    for book in opened["accounts"].values():
        assert book["cash"] == book["nav"] == opened["cost_rules"]["initial_cash"]
        assert not book["positions"] and not book["pending_orders"] and not book["fills"]
    assert console("prajna-shadow", "open-forward-drill", *approval, "--confirm", allowed=set()) == opened
    assert console("prajna-shadow", "forward-drill-report", *account, allowed=set()) == opened
    assert console("prajna-shadow", "pause-forward-drill", *account, allowed=set())["status"] == "paused"
    assert console("prajna-shadow", "resume-forward-drill", *account, allowed=set()) == opened
    assert console("prajna-shadow", "step-forward-drill", *account, expect=2, allowed=set())["status"] == "error"
    assert console("prajna-shadow", "forward-drill-report", *account, allowed=set()) == opened
    return account


def test_synthetic_timing_journal_derives_missed_and_never_rebooks(tmp_path):
    from datetime import datetime

    from prajna_core.shadow.ledger import ShadowLedger

    ledger = ShadowLedger.for_forward_drill(tmp_path, {
        "strategy_id": "invented", "account_id": "clock", "scope": "named_synthetic_forward_drill_account_v1",
        "data_kind": "synthetic", "mode": "forward_drill"}, create=True)
    approval = ledger.record_account_approval({"id": "fixture"})
    day, next_day = "2030-02-01", "2030-02-04"
    source = "1" * 64
    key = "510300/etf_close"

    def input_at(query):
        return {key: {"source_version": source, "packet_digest": "2" * 64, "fact_digest": "3" * 64,
                      "receipt_digest": "4" * 64, "query_digest": "5" * 64,
                      "effective_at": f"{day}T15:00:00+08:00", "received_at": f"{day}T15:29:00+08:00",
                      "queryable_observed_by": f"{day}T{query}:00+08:00"}}

    def request(advance_id, phase, job, query):
        return ledger.record_synthetic_forward_timing(
            approval, advance_id=advance_id, calendar=[day, next_day], session=day,
            source_version=source, required=[key], observations=input_at(query), scheduled_phase=phase,
            job_at=datetime.fromisoformat(job), checkpoint=lambda: None,
        )
    late = request("primary", "primary_18", f"{day}T18:00:00+08:00", "15:32")
    assert late["decision_status"] == "missed" and late["authority_granted"] is False
    assert request("primary", "primary_18", f"{day}T18:00:00+08:00", "15:32") == late
    with pytest.raises(ValueError, match="Advance ID"):
        request("primary", "primary_18", f"{day}T18:00:00+08:00", "15:30")
    retry = request("retry", "recheck_21", f"{day}T21:00:00+08:00", "15:30")
    assert retry["decision_status"] == "missed" and retry["prior_status"] == "missed"
    recovered = request("recovery", "recovery_0830", f"{next_day}T08:30:00+08:00", "15:30")
    assert recovered["decision_status"] == "recovery_only" and not recovered["may_compute_decision"]
    assert len(ledger.forward_timing_attempts(approval)) == 3
    assert not ledger.days()[0]
    assert all(not row["result"]["actual_forward"] for row in ledger.forward_timing_attempts(approval))
    ledger.set_paused(True)
    with pytest.raises(ValueError, match="paused"):
        request("paused", "recheck_21", f"{day}T21:30:00+08:00", "15:30")
    assert len(ledger.forward_timing_attempts(approval)) == 3


def test_timely_fixture_assessment_is_not_economic_authority_and_rolls_back(tmp_path):
    import sqlite3
    from datetime import datetime

    from prajna_core.shadow.ledger import ShadowLedger

    ledger = ShadowLedger.for_forward_drill(tmp_path, {
        "strategy_id": "invented", "account_id": "timely", "scope": "named_synthetic_forward_drill_account_v1",
        "data_kind": "synthetic", "mode": "forward_drill"}, create=True)
    approval = ledger.record_account_approval({"id": "fixture"})
    day, source, key = "2030-02-01", "1" * 64, "510300/etf_close"
    kwargs = dict(advance_id="timely", calendar=[day, "2030-02-04"], session=day, source_version=source,
                  required=[key], observations={key: {
                      "source_version": source, "packet_digest": "2" * 64, "fact_digest": "3" * 64,
                      "receipt_digest": "4" * 64, "query_digest": "5" * 64,
                      "effective_at": f"{day}T15:00:00+08:00", "received_at": f"{day}T15:29:00+08:00",
                      "queryable_observed_by": f"{day}T15:30:00+08:00",
                  }}, scheduled_phase="primary_18", job_at=datetime.fromisoformat(f"{day}T18:00:00+08:00"))
    def deny():
        raise ValueError("fixture approval checkpoint denied")
    with pytest.raises(ValueError, match="checkpoint denied"):
        ledger.record_synthetic_forward_timing(approval, **kwargs, checkpoint=deny)
    assert ledger.forward_timing_attempts(approval) == [] and not ledger.days()[0]
    ready = ledger.record_synthetic_forward_timing(approval, **kwargs, checkpoint=lambda: None)
    assert ready["status"] == "ready" and ready["may_compute_decision"] is True
    assert ready["authority_granted"] is False and ready["opening_eligibility_verified"] is False
    assert ready["actual_forward"] is False and not ledger.days()[0]
    with pytest.raises(ValueError, match="forward drill daily commit"):
        ledger.commit_named_session(ledger.days()[1], {}, approval=approval, checkpoint=lambda: pytest.fail("no authority"))
    with ledger.open() as db:
        with pytest.raises(sqlite3.IntegrityError, match="Immutable synthetic forward timing"):
            db.execute("INSERT OR REPLACE INTO forward_timing_attempts VALUES (1,?,?,?)", ("timely", "bad", "{}"))
    assert len(ledger.forward_timing_attempts(approval)) == 1
