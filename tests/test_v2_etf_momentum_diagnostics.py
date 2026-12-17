"""Product checks for time-series association on invented ETF history only."""

import pytest
from cli_helpers import data_report
from test_v2_etf_momentum import authorize, request
from test_v2_etf_research_bridge import operator  # noqa: F401 - installed CLI fixture
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import SESSIONS, synthetic_release
from test_v2_native_etf_factor import native_cycle

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_installed_diagnostic_fit_uses_mature_pairs_and_average_ties(tmp_path, capsys, operator):  # noqa: F811
    record_workspace(tmp_path)
    prices = {("513300", SESSIONS[i]): "9.9" if i % 2 else "9" for i in range(2, 10)}
    release, _ = synthetic_release(tmp_path, capsys, closes=prices)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)

    def factor(*args, **kwargs):
        return operator(*args, program="prajna-factor", **kwargs)

    req = request(factor, cycle)
    old = authorize(factor, req, research)
    fit = authorize(factor, (*req, "--diagnostics", "--rolling-sessions", "3", "--rolling-min-pairs", "3"), research)
    assert fit["grant_id"] != old["grant_id"]
    prior = factor("study-etf", *req, "--grant", old["grant_id"])
    result = factor("study-etf", *req, "--grant", fit["grant_id"])
    a = result["horizons"][0]["diagnostics"]
    # A daily up return is followed by a down return and vice versa, with ties in both ranks.
    assert a["effective_pairs"] == 6
    assert a["full"]["pearson"]["value"] == pytest.approx(-1)
    assert a["full"]["spearman"]["value"] == pytest.approx(-1)
    assert a["uncertainty"]["reason"] == "insufficient_block_support"
    assert a["rolling"]["pearson_positive_fraction"] == 0
    assert a["rolling"]["spearman_positive_fraction"] == 0
    assert [row["through_session"] for row in a["rolling"]["windows"] if row["pearson"]["reason"] is None] == SESSIONS[6:10]
    assert a["nonoverlap"]["pairs"] == 6

    five, twenty = result["horizons"][1:]
    assert five["diagnostics"]["full"]["pearson"] == {"value": None, "reason": "insufficient_pairs"}
    assert twenty["diagnostics"]["effective_pairs"] == 0 and twenty["clipped"] == 7
    assert result["executable_open"]["value"] is None
    assert result["horizons"][0]["hold_mean"] == prior["horizons"][0]["hold_mean"]
    assert all("diagnostics" not in row for row in prior["horizons"])
    assert factor("study-etf", *req, "--grant", old["grant_id"], "--verify", prior["receipt_id"]) == prior


@pytest.mark.parametrize("vary", [False, True])
def test_diagnostic_distinguishes_positive_and_undefined_constant(tmp_path, capsys, factor, vary):
    record_workspace(tmp_path)
    prices = {("513300", day): value for day, value in zip(
        SESSIONS[2:10], ("9", "9", "9.01", "9.03", "9.06", "9.1", "9.15", "9.21"), strict=True,
    )} if vary else {}
    release, _ = synthetic_release(tmp_path, capsys, closes=prices)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = request(factor, cycle)
    fit = authorize(factor, (*req, "--diagnostics"), research)
    report = factor("study-etf", *req, "--grant", fit["grant_id"])
    one = report["horizons"][0]["diagnostics"]
    if vary:
        # Strictly rising adjacent returns preserve rank order.
        assert one["full"]["spearman"]["value"] == 1
        assert one["full"]["pearson"]["value"] > .9999
    else:
        for method in ("pearson", "spearman"):
            assert one["full"][method] == {"value": None, "reason": "constant_signal"}
            assert one["rolling"][f"{method}_positive_fraction"] is None
        assert one["uncertainty"]["reason"] == "association_undefined"
    assert one["effective_pairs"] == 6


def test_short_fit_rolling_does_not_use_next_exit_and_phase_does_not_follow_missing(
    tmp_path, capsys, factor,
):
    record_workspace(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys,
                                   closes={("518880", SESSIONS[3]): "9.9", ("518880", SESSIONS[9]): "9.4"})
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = request(factor, cycle)
    settings = (*req, "--diagnostics", "--rolling-sessions", "3", "--rolling-min-pairs", "3")

    def run(end):
        fit = authorize(factor, settings, research, symbol="518880", end=end)
        return factor("study-etf", *req, "--grant", fit["grant_id"])

    early, later = run(SESSIONS[7]), run(SESSIONS[9])
    short, full = early["horizons"][0]["diagnostics"], later["horizons"][0]["diagnostics"]
    assert short["rolling"]["windows"] == full["rolling"]["windows"][:3]
    assert all(w["through_session"] <= SESSIONS[7] for w in short["rolling"]["windows"])
    assert early["horizons"][0]["pending"] == 1 and later["horizons"][0]["pending"] == 0
    five = later["horizons"][1]["diagnostics"]
    assert five["effective_pairs"] == 2 and five["nonoverlap"]["pairs"] == 1
    assert five["nonoverlap"]["anchor_session"] == SESSIONS[3]
    assert five["nonoverlap"]["stride_sessions"] == 5


def test_diagnostic_fit_settings_and_replay_authority_fail_closed(tmp_path, capsys, factor, monkeypatch):
    from datetime import UTC, datetime

    from test_v2_etf_builds import no_payload

    from prajna_core.factor import fixed

    record_workspace(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = request(factor, cycle)
    with no_payload(monkeypatch):
        authorize(factor, (*req, "--rolling-sessions", "5"), research, code=2)
        authorize(factor, (*req, "--diagnostics", "--rolling-sessions", "10"), research, code=2)
        authorize(factor, (*req, "--diagnostics", "--rolling-min-pairs", "2"), research, code=2)
        fit = authorize(factor, (*req, "--diagnostics"), research, expiry="2090-01-01T00:00:00Z")
        other = authorize(factor, (*req, "--diagnostics", "--rolling-min-pairs", "10"), research)
    assert fit["grant_id"] != other["grant_id"]
    run = ("study-etf", *req, "--grant", fit["grant_id"])
    report = factor(*run)
    verify = (*run, "--verify", report["receipt_id"])
    assert factor(*verify) == report

    class Expired(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2090, 1, 1, tzinfo=UTC).astimezone(tz)

    with monkeypatch.context() as scoped:
        scoped.setattr(fixed, "datetime", Expired)
        with no_payload(scoped):
            assert "Expired" in factor(*verify, code=2)["error"]

    data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", research)
    with no_payload(monkeypatch):
        assert "revoked" in factor(*verify, code=2)["error"]


def test_block_uncertainty_is_reproducible_and_requires_enough_blocks_per_horizon(tmp_path, capsys, factor):
    from datetime import date, timedelta

    from test_v2_etf_field_evidence import FUNDS
    from test_v2_factor_fixed import EXPIRY
    from test_v2_native_etf_cycles import cycle_args

    record_workspace(tmp_path)
    dates = [date(2024, 4, 1) + timedelta(days=i) for i in range(196)]
    days = [d.isoformat() for d in dates if d.weekday() < 5]
    closes = {("513300", d): f"{9 + ((i * 37 + i * i * 11) % 101) / 100:.2f}" for i, d in enumerate(days)}
    release, _ = synthetic_release(tmp_path, capsys, dates=dates, evidence_sessions=len(days), closes=closes)

    def data(*cmd):
        return data_report(tmp_path, capsys, *cmd)

    scope = ("--symbols", *FUNDS, "--fields", "etf_close", "suspended", "--start", days[0], "--end", days[-1],
             "--as-of", days[-1] + "T15:31:00+08:00")
    research = data("authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
                    "--research-purpose", "historical_discovery", "--allow-l3", *scope, "--expires-at", EXPIRY)
    key = research["grant_id"]
    build = data("build-daily", "--cycle-reference", "--research-grant", key, *scope)
    cycle = data(*cycle_args(build["build_id"], key))
    req = request(factor, cycle)
    end = cycle["development"][-1]
    fit = authorize(factor, (*req, "--diagnostics"), key, end=end)
    run = ("study-etf", *req, "--grant", fit["grant_id"])
    result = factor(*run)
    assert factor(*run, "--verify", result["receipt_id"]) == result
    one, five, twenty = result["horizons"]
    for horizon, item, length in ((1, one, 5), (5, five, 10)):
        d = item["diagnostics"]
        assert d["effective_pairs"] == item["matched"]
        assert d["nonoverlap"]["pairs"] == (item["matched"] - 1) // horizon + 1
        assert d["rolling"]["windows"][-1]["through_session"] == end
        u = d["uncertainty"]
        assert u["seed"] == 741935 + horizon and u["block_sessions"] == length
        assert u["support_blocks"] >= 8 and u["reason"] is None
        for method in ("pearson", "spearman"):
            low, high = u[method]["interval"]
            assert -1 <= low < high <= 1 and u[method]["valid_replicates"] == u["replicates"] == 399
    # A long predeclared momentum window also increases block length,
    # even when the label horizon itself is short.
    longer = request(factor, cycle, days=20)
    long_fit = authorize(factor, (*longer, "--diagnostics"), key, end=end)
    long = factor("study-etf", *longer, "--grant", long_fit["grant_id"])
    long_one = long["horizons"][0]["diagnostics"]["uncertainty"]
    assert long_one["block_sessions"] == 21 and long_one["reason"] == "insufficient_block_support"
    u = twenty["diagnostics"]["uncertainty"]
    assert u["block_sessions"] == 40 and u["reason"] == "insufficient_block_support"
    assert u["pearson"]["interval"] is None and u["spearman"]["interval"] is None
