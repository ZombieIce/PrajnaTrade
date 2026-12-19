"""Single-ETF descriptive study through product commands, synthetic inputs only."""

import pytest
from cli_helpers import data_report
from test_v2_etf_price_exploration import PUBLICATION, daily_headers, operator_source  # noqa: F401 - synthetic operator boundary
from test_v2_etf_research_bridge import operator  # noqa: F401 - installed CLI audit fixture
from test_v2_factor_fixed import EXPIRY, record_workspace
from test_v2_native_etf_cycle_plan import SESSIONS, synthetic_release
from test_v2_native_etf_factor import native_cycle

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def request(factor, cycle, days=1, name="etf_momentum"):
    study = factor("start", "--scope", "builtin", "--factor", name, "--parameters", f'{{"days":{days}}}')
    return ("--study", study["study_id"], "--name", cycle["name"], "--cycle", cycle["cycle_id"])


def authorize(factor, req, research, *, symbol="513300", end=SESSIONS[9], expiry=EXPIRY, **kwargs):
    return factor("authorize-etf-fit", *req, "--research-grant", research, "--symbol", symbol,
                  "--fit-session", end, "--expires-at", expiry, **kwargs)


def test_standalone_pinned_momentum_matched_windows(tmp_path, capsys, factor):
    record_workspace(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"})
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = request(factor, cycle)
    fit = authorize(factor, req, research)
    assert fit["grant_id"] != research and not fit["decision_input"]
    result = factor("study-etf", *req, "--grant", fit["grant_id"])
    assert result["status"] == "computed" and result["data_kind"] == "synthetic"
    assert result["parameters"] == {"days": 1} and result["symbol"] == "513300"
    assert result["version_id"] == release["etf_handoff_version"]
    assert result["warmup_used"] == 1 and result["development_sessions"] == 7
    assert not result["formal_validation_eligible"] and not result["shadow_eligible"]
    assert result["executable_open"] == {"value": None, "reason": "opening_execution_evidence_unavailable"}
    one, five, twenty = result["horizons"]
    assert [r["sessions"] for r in result["horizons"]] == [1, 5, 20]
    assert one["matched"] == 6 and one["positive"] == 1
    assert one["positive_mean"] == pytest.approx(-1 / 11)
    assert one["nonpositive_mean"] == 0
    assert one["hold_mean"] == one["timing_mean"] == pytest.approx(-1 / 66)
    assert five["matched"] == 2 and five["hold_mean"] == pytest.approx(-1 / 22)
    assert five["overlapping"] == 1 and twenty["clipped"] == 7
    assert twenty["matched"] == 0 and twenty["hold_mean"] is None
    assert not (tmp_path / "PrajnaStrategies/demo_template").exists()


def test_replay_recomputes_authorized_window_and_requires_intact_receipt(tmp_path, capsys, factor):
    record_workspace(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = request(factor, cycle, days=3)
    fit = authorize(factor, req, research, symbol="518880")
    run = ("study-etf", *req, "--grant", fit["grant_id"])
    report = factor(*run)
    assert report["warmup_used"] == 2
    assert report["signal_losses"] == {"warmup": 1, "missing": 4}
    assert report["evidence_gaps"] == {"known_after_cutoff": 1, "release_interval_crosses_cutoff": 1}
    one = report["horizons"][0]
    assert one["losses"] == {"signal:warmup": 1, "exit:missing": 1, "signal:missing": 3}
    assert one["matched"] == 1 and one["positive"] == 0
    assert one["hold_mean"] == one["timing_mean"] == 0 and one["positive_mean"] is None
    verify = (*run, "--verify", report["receipt_id"])
    assert factor(*verify) == report
    factor(*run, "--verify", "0" * 64, code=2)
    receipt = tmp_path / "PrajnaData/factor_studies/receipts" / report["receipt_id"]
    receipt.write_text("{}")
    assert "horizons" not in factor(*verify, code=2)


def test_installed_fit_reads_one_symbol_until_fit_and_rechecks_revocation(tmp_path, capsys, operator):  # noqa: F811
    from prajna_core.data.market_versions import read_daily_version_header

    record_workspace(tmp_path)
    release, captures = synthetic_release(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"})
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)

    def factor(*cmd, **opts):
        return operator(*cmd, program="prajna-factor", **opts)

    req = request(factor, cycle)
    end = SESSIONS[5]
    fit = authorize(factor, req, research, end=end, allowed=set())
    access = ("study-etf", *req, "--grant")
    for forbidden in (research, cycle["cycle_id"], cycle["dev_snapshot_id"]):
        factor(*access, forbidden, code=2)
    run = (*access, fit["grant_id"])
    selected = read_daily_version_header(tmp_path / "PrajnaData", captures[1]["version_id"])
    allowed = {part["sha256"] for part in selected["partitions"]
               if part["date"] in SESSIONS[2:6] and part["table"] in ("daily", "status")}
    assert len(allowed) == 8
    factor(*run, code=87, blocked_group="daily_parquet")
    result = factor(*run, allowed=allowed)
    assert result["development_sessions"] == 3 and result["fit_at"] == end + "T15:31:00+08:00"
    assert cycle["validation_boundary"]["start"] not in str(result)
    one, five, twenty = result["horizons"]
    assert one["matched"] == 2 and one["pending"] == 1 and one["clipped"] == 0
    assert five["matched"] == 0 and five["pending"] == 2 and five["clipped"] == 1
    assert twenty["clipped"] == 3
    verify = (*run, "--verify", result["receipt_id"])
    factor(*verify, code=87, blocked_group="daily_parquet")
    assert factor(*verify, allowed=allowed) == result
    operator("revoke-etf-research", "--research-grant", research, allowed=set())
    factor(*verify, code=2, forbid_cycle_and_result=True)


def test_refuse_other_study_day_symbol_and_expiry_before_payload(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = request(factor, cycle)
    with no_payload(monkeypatch):
        for invalid in ({"symbol": "600000"}, {"end": SESSIONS[2]}, {"end": SESSIONS[10]},
                        {"expiry": "2001-01-01T00:00:00Z"}):
            authorize(factor, req, research, code=2, **invalid)
        authorize(factor, request(factor, cycle, name="etf_reversal"), research, code=2)
        fit = authorize(factor, req, research)
        factor("study-etf", *request(factor, cycle, days=2), "--grant", fit["grant_id"], code=2)
        factor("study-etf", *req, "--grant", fit["grant_id"], "--verify", "../forbidden", code=2)


def test_zero_warmup_long_horizon_and_no_post_cutoff_signal_revisions(tmp_path, capsys, factor):
    from datetime import date, timedelta

    from test_v2_etf_field_evidence import FUNDS
    from test_v2_native_etf_cycles import cycle_args

    record_workspace(tmp_path)
    dates = [date(2024, 4, 1) + timedelta(days=i) for i in range(45)]
    days = [day.isoformat() for day in dates if day.weekday() < 5]
    assert len(days) == 33

    def data(*cmd):
        return data_report(tmp_path, capsys, *cmd)

    scope = ("--symbols", *FUNDS, "--fields", "etf_close", "suspended", "--start", days[0], "--end", days[-1],
             "--as-of", days[-1] + "T15:31:00+08:00")
    release, _ = synthetic_release(tmp_path, capsys, dates=dates, evidence_sessions=23,
                                   closes={("513300", days[2]): "9.9", ("513300", days[22]): "10.8"})
    research = data("authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
                    "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                    "--expires-at", EXPIRY)["grant_id"]
    build = data("build-daily", "--cycle-reference", "--research-grant", research, *scope)
    cycle = data(*cycle_args(build["build_id"], research, warmup=0))
    req = request(factor, cycle)

    def fit_until(end):
        fit = authorize(factor, req, research, end=end)
        return factor("study-etf", *req, "--grant", fit["grant_id"])

    early, last = fit_until(days[21]), fit_until(days[22])
    assert last["warmup_used"] == 0 and last["signal_losses"] == {"warmup": 1}
    assert last["development_sessions"] == 22 and last["selection"]["start"] == days[1]
    pending = early["horizons"][2]
    assert pending["matched"] == 0 and pending["pending"] == 1 and pending["losses"] == {"signal:warmup": 1}
    long = last["horizons"][2]
    assert long["matched"] == long["positive"] == 1 and long["clipped"] == 20
    assert long["hold_mean"] == long["timing_mean"] == pytest.approx(10.8 / 9.9 - 1)
    assert early["receipt_id"] != last["receipt_id"]
    assert early["horizons"][0]["positive"] == last["horizons"][0]["positive"] == 1


@pytest.mark.parametrize("operator_source", [("513300",)], indirect=True)
def test_mock_personal_source_requires_opt_in_and_keeps_no_effect(
    daily_headers, tmp_path, capsys, factor, monkeypatch,  # noqa: F811
):
    """Simulated L3 boundary, not real acceptance. There are no protected payloads."""
    from test_v2_etf_builds import no_payload
    from test_v2_native_etf_cycle_plan import END, START
    from test_v2_native_etf_cycles import cycle_args

    def data(*cmd):
        return data_report(tmp_path, capsys, *cmd)

    scope = ("--symbols", "513300", "--fields", "etf_close", "suspended", "--start", START, "--end", END,
             "--as-of", END + "T15:31:00+08:00")
    research = data("authorize-etf-research", "--etf-handoff-version", PUBLICATION["etf_handoff_version"],
                    "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                    "--expires-at", EXPIRY)["grant_id"]
    build = data("build-daily", "--cycle-reference", "--research-grant", research, *scope)
    cycle = data(*cycle_args(build["build_id"], research, warmup=0))
    req = request(factor, cycle)
    with no_payload(monkeypatch):
        authorize(factor, req, research, end=SESSIONS[8], code=2)
        extension = request(factor, cycle, name="etf_trend")
        forbidden = authorize(factor, (*extension, "--personal-research"), research, end=SESSIONS[8], code=2)
        assert "synthetic engineering" in forbidden["error"]
        grant = authorize(factor, (*req, "--personal-research"), research, end=SESSIONS[8])
    report = factor("study-etf", *req, "--grant", grant["grant_id"])
    assert report["data_kind"] == "real" and report["contains_l3_evidence"] and report["exploration_only"]
    assert not report["decision_input"] and not report["decision_ready"]
    one = report["horizons"][0]
    assert one["matched"] == one["nonpositive"] == 7
    assert one["hold_mean"] == one["timing_mean"] == 0 and one["positive_mean"] is None
    assert one["kind"] == "statistical" and one["path"] == "close_close"
    assert report["executable_open"]["value"] is None
    assert "observations" not in report and "release" not in report


def test_no_mature_sample_is_not_flat_and_expired_fit_rejects_replay(tmp_path, capsys, factor, monkeypatch):
    from datetime import UTC, datetime

    from test_v2_etf_builds import no_payload

    from prajna_core.data import etf_research_grants

    record_workspace(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = request(factor, cycle, days=20)
    grant = authorize(factor, req, research, expiry="2090-01-01T00:00:00Z")
    run = ("study-etf", *req, "--grant", grant["grant_id"])
    report = factor(*run)
    assert report["status"] == "insufficient_sample" and report["signal_losses"] == {"warmup": 7}
    for item in report["horizons"]:
        assert item["hold_mean"] is None and item["timing_mean"] is None
        assert item["matched"] + item["pending"] + item["clipped"] + sum(item["losses"].values()) == 7

    class AtFitExpiry(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2090, 1, 1, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(etf_research_grants, "datetime", AtFitExpiry)
    with no_payload(monkeypatch):
        blocked = factor(*run, "--verify", report["receipt_id"], code=2)
    assert "expired" in blocked["error"].lower()
