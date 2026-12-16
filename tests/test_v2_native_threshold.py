"""#218 B: one frozen #227 Development permission, no second data source."""

import json
import subprocess
import sys
from datetime import timedelta

import pytest
from cli_helpers import repo_root
from test_v2_auto_history_cli import DEFINE
from test_v2_etf_field_evidence import FUNDS
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import DATES, SESSIONS, synthetic_release
from test_v2_native_etf_factor import native_cycle
from test_v2_observed_discovery import MACOS

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
A, B, C = FUNDS
FIELDS = ("etf_close", "etf_open", "suspended")


def define(root):
    record_workspace(root)
    (root / "PrajnaStrategies").mkdir()
    args = ("--workspace", root, "--pool", *FUNDS, "--threshold-example", repo_root() / "examples/threshold",
            "--initial-cash", "30000", "--transaction-cost-bps", "0", "--slippage-bps", "0")
    def installed(*extra):
        return subprocess.run([sys.executable, "-I", "-m", DEFINE, *args, *extra], cwd=root,
                              text=True, capture_output=True, timeout=30)

    preview = installed()
    assert preview.returncode == 0, preview.stderr
    assert json.loads(preview.stdout)["rebalance"]["thresholds_pct"] == [5, 10, 15, 20]
    assert not (root / "PrajnaStrategies/etf_daily").exists()
    result = installed("--confirm")
    assert result.returncode == 0, result.stderr


def test_preview_and_create(tmp_path):
    define(tmp_path)


def bind(root, capsys, invoke, *, overrides=None):
    define(root)
    claims = {
        (s, d, f): {"lower": "09:30:00", "effective_at": d + "T09:30:00+08:00"}
        for s in FUNDS for d in SESSIONS[:10] for f in ("etf_open", "suspended")
    }
    claims[C, SESSIONS[6], "suspended"].update(kind="exact", upper="09:30:00")
    claims.update(overrides or {})
    closes = {(s, d): "10" for s in FUNDS for d in SESSIONS}
    for i, price in enumerate(["10.5", "9.49", "8", "9.6"], start=4):
        closes[A, SESSIONS[i]] = price
    release, acquired = synthetic_release(
        root, capsys, fields=FIELDS, invoke=invoke, claim_overrides=claims,
        opens={(A, SESSIONS[6]): "8"}, closes=closes,
    )
    grant, cycle = native_cycle(invoke, release, fields=FIELDS)
    return ("etf-thresholds", "--strategy", "etf_daily", "--name", cycle["name"],
            "--cycle", cycle["cycle_id"], "--research-grant", grant), cycle, acquired


@pytest.mark.isolation
@MACOS
def test_installed_threshold_prices_and_protected_boundary(tmp_path, capsys, operator):  # noqa: F811
    from prajna_core.data.market_versions import read_daily_version_header

    args, cycle, acquired = bind(tmp_path, capsys, operator)
    allowed = {
        p["sha256"] for source in acquired
        for p in read_daily_version_header(tmp_path / "PrajnaData", source["version_id"])["partitions"]
        if p["table"] in {"daily", "status"} and p["date"] in SESSIONS[3:10]
    }
    report = operator(*args, program="prajna-discovery", allowed=allowed)
    assert report["data_kind"] == "synthetic" and report["exploration_only"]
    assert report["same_session_system_replay"] is False
    assert all(r["received_at"] > SESSIONS[-1] for r in report["system_receipts"].values())
    assert report["frozen_id"] == cycle["frozen_id"] and report["dev_snapshot_id"] == cycle["dev_snapshot_id"]
    assert report["dev_calendar"] == SESSIONS[3:10] and SESSIONS[10] not in json.dumps(report)
    first, *others = report["candidates"]
    assert [c["threshold_pct"] for c in report["candidates"]] == [5, 10, 15, 20]
    assert [s["date"] for s in first["signals"]] == [SESSIONS[i] for i in (3, 5, 7)]
    assert first["signals"][-1]["strategy_note"]["reference"] == 8
    assert first["strategy_state"]["reference_date"] == SESSIONS[8]
    assert [row["nav"] for row in first["equity_curve"]] == [30000, 30500, 29490, 28000, 29760, 30200, 30200]
    assert first["metrics"]["raw_price_return"] == pytest.approx(200 / 30000)
    assert first["metrics"]["max_drawdown"] == pytest.approx(28000 / 30500 - 1)
    assert first["metrics"]["turnover"] == pytest.approx((30000 + 2800 + 3000) / 30000)
    for ledger in others[:2]:
        assert [s["date"] for s in ledger["signals"]] == [SESSIONS[3], SESSIONS[6]]
    for ledger in [others[-1], report["benchmark"]]:
        assert len(ledger["signals"]) == 1 and ledger["metrics"]["raw_price_return"] == 0
    operator("revoke-etf-research", "--research-grant", args[-1])
    operator(*args, program="prajna-discovery", code=2)


def test_altered_example_and_wrong_grant_block_before_market(tmp_path, capsys, operator):  # noqa: F811
    from cli_helpers import data_report

    args, cycle, _ = bind(tmp_path, capsys, lambda *cmd: data_report(tmp_path, capsys, *cmd))
    operator(*args[:-1], cycle["build_id"], program="prajna-discovery", code=2)
    strategy = tmp_path / "PrajnaStrategies/etf_daily/strategy/decision.py"
    strategy.write_bytes(strategy.read_bytes().replace(b"100 >", b"100 >="))
    operator(*args, program="prajna-discovery", code=2)


@pytest.mark.isolation
@MACOS
def test_opening_evidence_partial_retry_and_unvalued_close(tmp_path, capsys):
    from cli_helpers import data_report

    from prajna_core.discovery import main

    # Late status is valid by 15:31 but not for that day's 09:30 execution.
    # A close after 15:31 is unavailable even to the day's final NAV.
    late = {
        (B, SESSIONS[4], "suspended"): {"lower": "09:30:00.000001", "effective_at": SESSIONS[4] + "T09:30:00+08:00"},
        (A, SESSIONS[6], "etf_open"): {"lower": "15:30:01"},
        (C, SESSIONS[8], "etf_close"): {"lower": "15:31:00.000001"},
    }
    args, _, _ = bind(tmp_path, capsys, lambda *cmd: data_report(tmp_path, capsys, *cmd), overrides=late)
    assert main([*args, "--workspace", str(tmp_path)]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "partial" and not report["strict_execution_eligible"]
    for ledger in [*report["candidates"], report["benchmark"]]:
        first, second, *_ = ledger["order_attempts"]
        assert first["shares"] == {A: 1000, B: 0, C: 1000} and not first["batch_complete"]
        assert first["expired"] == {B: "opening_status_unproven"}
        assert second["batch_complete"] and second["date"] == SESSIONS[5]
        assert ledger["equity_curve"][5]["nav"] is None
        assert ledger["metrics"]["raw_price_return"] is None and ledger["metrics"]["max_drawdown"] is None
    strategy = report["candidates"][0]
    assert strategy["order_attempts"][2]["expired"] == {A: "opening_price_unproven"}
    assert strategy["signals"][2]["strategy_note"]["reference"] == 10
    assert strategy["strategy_state"]["reference_date"] == SESSIONS[7]


@pytest.mark.isolation
@MACOS
def test_expiry_during_report_never_discloses_results(tmp_path, capsys, monkeypatch):
    from datetime import UTC, datetime

    from cli_helpers import data_report

    from prajna_core.data import etf_research_grants, etf_threshold
    from prajna_core.discovery import main

    args, _, _ = bind(tmp_path, capsys, lambda *cmd: data_report(tmp_path, capsys, *cmd))
    serialize = etf_threshold.canonical_json

    class Expired:
        @staticmethod
        def now(zone):
            return datetime(2100, 1, 1, tzinfo=UTC)

    def serializing(value):
        result = serialize(value)
        monkeypatch.setattr(etf_research_grants, "datetime", Expired)
        return result

    monkeypatch.setattr(etf_threshold, "canonical_json", serializing)
    assert main([*args, "--workspace", str(tmp_path)]) == 2
    assert etf_research_grants.datetime is Expired
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "blocked" and "candidates" not in report


@pytest.mark.isolation
@MACOS
def test_first_monthly_signal_next_open_and_same_fees(tmp_path, capsys):
    from cli_helpers import data_report
    from test_v2_native_etf_cycles import cycle_args

    from prajna_core.discovery import main

    def invoke(*args):
        return data_report(tmp_path, capsys, *args)

    define(tmp_path)
    config = tmp_path / "PrajnaStrategies/etf_daily/config/defaults.json"
    config.write_text(json.dumps({"initial_cash": 30600, "transaction_cost_bps": 10, "slippage_bps": 0}))
    dates = [d - timedelta(days=7) for d in DATES]
    days = [d.isoformat() for d in dates if d.weekday() < 5]
    assert days[5] == "2024-04-01"
    claims = {(s, d, f): {"lower": "09:30:00", "effective_at": d + "T09:30:00+08:00",
                           "kind": "exact", "upper": "09:30:00"}
              for s in FUNDS for d in days[:10] for f in ("etf_open", "suspended")}
    closes = {(s, d): "10" for s in FUNDS for d in days}
    closes[A, days[6]] = "8"
    publication, _ = synthetic_release(tmp_path, capsys, fields=FIELDS, dates=dates, claim_overrides=claims,
                                       opens={(A, days[6]): "8"}, closes=closes)
    scope = ("--symbols", *FUNDS, "--fields", *FIELDS, "--start", days[0], "--end", days[-1],
             "--as-of", days[-1] + "T15:31:00+08:00")
    grant = invoke("authorize-etf-research", "--etf-handoff-version", publication["etf_handoff_version"],
                   "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                   "--expires-at", "2099-12-31T00:00:00+08:00")["grant_id"]
    build = invoke("build-daily", "--cycle-reference", "--research-grant", grant, *scope)
    cycle = invoke(*cycle_args(build["build_id"], grant))
    assert main(["etf-thresholds", "--workspace", str(tmp_path), "--strategy", "etf_daily",
                 "--name", cycle["name"], "--cycle", cycle["cycle_id"], "--research-grant", grant]) == 0
    report = json.loads(capsys.readouterr().out)
    baseline = report["benchmark"]
    assert [s["date"] for s in baseline["signals"]] == [days[3], days[5]]
    assert [a["date"] for a in baseline["order_attempts"]] == [days[4], days[6]]
    assert baseline["metrics"]["fees"] == pytest.approx(32.8)
    assert baseline["equity_curve"][-1]["nav"] == pytest.approx(30767.2)
    for ledger in report["candidates"]:
        assert ledger["order_attempts"][0]["cash"] == pytest.approx(570)


@pytest.mark.isolation
@MACOS
def test_end_of_day_status_and_l3_never_prove_an_open(tmp_path, capsys):
    from cli_helpers import data_report

    from prajna_core.discovery import main

    overrides = {(symbol, day, "suspended"): {"lower": "15:30:00"}
                 for symbol in FUNDS for day in SESSIONS[:10]}
    overrides[A, SESSIONS[4], "suspended"] = {
        "effective_at": SESSIONS[4] + "T09:00:00+08:00", "kind": "exploratory_assumption",
        "lower": "09:00:00", "upper": "09:29:59",
    }
    overrides[C, SESSIONS[6], "suspended"].update(kind="exact", upper="15:30:00")
    args, _, _ = bind(tmp_path, capsys, lambda *cmd: data_report(tmp_path, capsys, *cmd), overrides=overrides)
    assert main([*args, "--workspace", str(tmp_path)]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "partial"
    for ledger in [*report["candidates"], report["benchmark"]]:
        assert all(not a["fills"] and set(a["expired"]) == set(FUNDS) for a in ledger["order_attempts"])
        assert ledger["metrics"]["raw_price_return"] is None
    assert len(report["benchmark"]["order_attempts"]) == 6
    first = report["candidates"][0]
    assert len(first["order_attempts"]) == 4
    assert first["strategy_state"]["phase"] == "paused" and first["strategy_state"]["reference_date"] is None
