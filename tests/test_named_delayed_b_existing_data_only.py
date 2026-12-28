"""Public B drill over pre-published synthetic Data, not real source or OS proof."""
import json
import socket
from datetime import UTC, datetime, timedelta

import pytest
from test_personal_named_validation import fixture  # noqa: F401
from test_real_forward_economics import invented_runner  # noqa: F401
from test_synthetic_phase_release_lease import synthetic  # noqa: F401

from prajna_core.contracts.schema import canonical_json
from prajna_core.data import (
    auto_history,
    etf_delayed_raw_daily,
    etf_delayed_raw_provider,
    etf_history,
    etf_portfolio,
    observed_history,
    requirement_sync,
)
from prajna_core.data import etf_delayed_daily_source as data
from prajna_core.data.etf_shadow_observation_store import day_object_name
from prajna_core.shadow import cli, delayed_forward_account, delayed_forward_owner, update


@pytest.mark.parametrize("fault", ("missing-next", "wrong-version", "late-settle"))
def test_public_b_existing_data_only_after_seed(
    synthetic, invented_runner, isolated_market_roots, monkeypatch, capsys, fault,  # noqa: F811
):
    # Existing synthetic release fixture stages an invented V report with
    # actual immutable governance/owner records; invented_runner uses the
    # shipped pure fixed strategy function, not an actual isolated worker.
    # Data publication, account/CLI, matcher, transaction and report are real.
    roots, store, release, _, _, _ = synthetic
    (roots.data/"trusted_store").mkdir(mode=0o700, exist_ok=True)
    account_id = "existing-b"
    named = {"account_id": account_id, "receipt_id": release.validation_receipt_id}
    args = (roots, release.release_id, release.candidate_digest)
    selector = ["--workspace", str(roots.root), "--release", release.release_id,
                "--candidate", release.candidate_digest, "--account-id", account_id]
    receipt = ["--receipt", release.validation_receipt_id]
    expires = (datetime.now(UTC)+timedelta(minutes=3)).isoformat()
    forbidden_calls = []

    def forbid(name):
        def unexpected(*_args, **_kwargs):
            forbidden_calls.append(name)
            pytest.fail("B must not collect, synchronize or access the network: "+name)
        return unexpected

    # Python entrypoint/socket tripwires while exercising B. This is not a
    # system-wide network isolation proof; do not change generic update APIs.
    for module, names in (
        (update, ("_sync", "sync_observed_history")),
        (observed_history, ("sync_observed_history", "_collect")),
        (auto_history, ("sync_history",)),
        (requirement_sync, ("sync_requirements",)),
        (etf_history, ("_sync",)),
        (etf_delayed_raw_daily, ("update_delayed_raw_daily", "_collect_raw")),
        (etf_delayed_raw_provider, ("collect_real_raw",)),
        (socket, ("create_connection", "getaddrinfo")),
        (socket.socket, ("connect", "connect_ex", "sendto")),
    ):
        for name in names:
            monkeypatch.setattr(module, name, forbid(name))

    def invoke(command, extra=(), *, status=0):
        code = cli.main([command, *selector, *extra])
        output = capsys.readouterr()
        assert code == status, output.out or output.err
        return json.loads(output.out)

    advance_args = [*receipt, "--mode", "synthetic-daily-delayed"]
    report_args = ["--mode", "daily-delayed"]
    opened = invoke("open-forward-drill", [*report_args, "--approval-id", "invented account",
                   "--approved-by", "invented operator", "--expires-at", expires, "--confirm"])
    assert opened["sessions"] == 0 and opened["daily_report"] is None
    source = data.prepare_named_delayed_daily_drill_source(*args, **named, confirm=True)
    assert source["data_kind"] == "synthetic" and source["actual_forward"] is False
    for purpose in (data.SYNTHETIC_DELAYED_HISTORY, data.SYNTHETIC_DELAYED_FORWARD):
        grant = data.authorize_named_delayed_daily_drill_source(
            *args, **named, purpose=purpose, data_authorization_id=purpose,
            approved_by="invented independent Data operator", expires_at=expires, confirm=True,
        )
        assert grant["purpose"] == purpose
    with delayed_forward_owner.open_verified_delayed_drill_account(*args, **named) as (identity, approval, _):
        ledger_path = delayed_forward_owner._DelayedLedger(roots.data, identity).path
        binding = data._drill_scope(roots, identity, approval, data._clock())

    body_reads = []
    actual_read = data._read_pinned_day

    def observed_read(fd, key, pin):
        result = actual_read(fd, key, pin)
        body_reads.append(result["session"])
        return result

    monkeypatch.setattr(data, "_read_pinned_day", observed_read)
    initial = invoke("advance-forward-daily", advance_args)
    first = source["first_decision_day"]
    assert initial["sessions"] == 0 and initial["daily_report"]["今日待单日"] == first
    assert initial["daily_report"]["待单状态"] == "locked"
    roles = ("候选策略", "月度等权基准", "买入持有基准")
    assert all(initial["daily_report"][role]["今日待单"] is not None for role in roles)
    assert all(not initial["daily_report"][role]["开盘代理成交"] for role in roles)
    assert body_reads == source["calendar"][:identity["warmup_sessions"]+1]
    sealed = ledger_path.read_bytes()
    body_reads.clear()
    assert invoke("advance-forward-daily", advance_args) == initial
    assert invoke("forward-drill-report", report_args) == initial
    assert ledger_path.read_bytes() == sealed and not body_reads

    next_step = data.advance_named_delayed_daily_drill_clock(*args, **named, advance_id="next", confirm=True)
    second = next_step["fixture_session"]
    assert source["calendar"][source["calendar"].index(second)-1] == first
    source_name, _, _ = data._keys(binding, data.SYNTHETIC_DELAYED_FORWARD)
    source_path = roots.data/"trusted_store"/data._NSP/source_name
    saved_source = source_path.read_bytes()
    document = json.loads(saved_source)
    daily_path = source_path.parent/day_object_name(document["day_refs"][first]["packet_digest"])

    # Neither a failed input nor a lawful late settlement may launch a new
    # strategy worker. The one seed above used the explicit pure substitute.
    monkeypatch.setattr(etf_portfolio, "RestrictedRunner", forbid("new strategy worker"))
    economics = []
    actual_economics = delayed_forward_account.calculate_daily_close

    def checked_economics(*args, **kwargs):
        economics.append(kwargs["packet"]["previous_day"])
        return actual_economics(*args, **kwargs)

    monkeypatch.setattr(delayed_forward_account, "calculate_daily_close", checked_economics)
    if fault == "missing-next":
        parked = daily_path.with_name("invented-missing-day-parked")
        daily_path.rename(parked)
        try:
            failed = invoke("advance-forward-daily", advance_args, status=2)
            assert "Missing independent delayed daily packet" in failed["error"]
        finally:
            parked.rename(daily_path)
    elif fault == "wrong-version":
        # Forensic mutation of the temporary invented source index only.
        document["day_refs"][first]["source_version"] = source["sources"][
            data.SYNTHETIC_DELAYED_HISTORY]["source_version"]
        source_path.write_text(canonical_json(document), encoding="ascii")
        try:
            failed = invoke("advance-forward-daily", advance_args, status=2)
            assert "index version differs" in failed["error"]
        finally:
            source_path.write_bytes(saved_source)
    else:
        # Only the invented economic clock is sampled late. Never modify
        # host time or rewrite actual receipt/approval chronology.
        actual_clock = data._drill_market_clock

        def late_clock(value):
            result = actual_clock(value)
            assert result.date().isoformat() == second
            return result.replace(hour=9, minute=11)

        monkeypatch.setattr(data, "_drill_market_clock", late_clock)
        settled = invoke("advance-forward-daily", advance_args)
        assert settled["sessions"] == 1 and settled["as_of_session"] == first
        report = settled["daily_report"]
        assert report["今日待单日"] == second and report["待单状态"] == "no_plan"
        assert report["异常"] == "missed_cutoff" and report["今日信号"] == "未评估（已错过截止）"
        for role in roles:
            assert report[role]["今日待单"] is None and report[role]["开盘代理成交"]
            assert report[role]["已结算当日手续费"] >= 0
        assert economics == body_reads == [first]
        sealed = ledger_path.read_bytes()
        body_reads.clear()
        assert invoke("forward-drill-report", report_args) == settled
        assert invoke("advance-forward-daily", advance_args) == settled
    if fault != "late-settle":
        assert not economics and not body_reads
        assert invoke("forward-drill-report", report_args) == initial

    assert ledger_path.read_bytes() == sealed and not body_reads and not forbidden_calls
    if fault == "late-settle":
        # Independent Data revocation after a complete session; the public
        # report and advance must both stop without more economics or reads.
        withdrawn = data.revoke_named_delayed_daily_drill_source(
            *args, **named, purpose=data.SYNTHETIC_DELAYED_FORWARD, confirm=True,
        )
        assert withdrawn["status"] == "withdrawn" and withdrawn["actual_forward"] is False
        for command, extra in (("advance-forward-daily", advance_args), ("forward-drill-report", report_args)):
            failed = invoke(command, extra, status=2)
            assert "revoked" in failed["error"]
        assert economics == [first] and not body_reads and not forbidden_calls
        assert ledger_path.read_bytes() == sealed
    assert len(store.history(release.candidate_digest)["uses"]) == 1
