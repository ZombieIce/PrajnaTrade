"""#218 B: one frozen #227 Development permission, no second data source."""

import json
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from cli_helpers import repo_root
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
        return subprocess.run([Path(sys.executable).with_name("prajna-define"), *args, *extra], cwd=root,
                              text=True, capture_output=True, timeout=30)

    preview = installed()
    assert preview.returncode == 0, preview.stderr
    assert json.loads(preview.stdout)["rebalance"]["thresholds_pct"] == [5, 10, 15, 20]
    assert not (root / "PrajnaStrategies/etf_daily").exists()
    result = installed("--confirm")
    assert result.returncode == 0, result.stderr


def test_preview_and_create(tmp_path):
    define(tmp_path)


def bind(root, capsys, invoke, *, overrides=None, halted=frozenset()):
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
        opens={(A, SESSIONS[6]): "8"}, closes=closes, halted=halted,
    )
    grant, cycle = native_cycle(invoke, release, fields=FIELDS)
    return ("etf-thresholds", "--strategy", "etf_daily", "--name", cycle["name"],
            "--cycle", cycle["cycle_id"], "--research-grant", grant), cycle, acquired


@pytest.mark.isolation
@MACOS
def test_installed_threshold_prices_and_protected_boundary(tmp_path, capsys, operator):  # noqa: F811
    from prajna_core.data.market_versions import read_daily_version_header

    # UTC offset representations may differ but the instant is Shanghai 09:30.
    day = SESSIONS[4]
    args, cycle, acquired = bind(tmp_path, capsys, operator, overrides={
        (A, day, "etf_open"): {"lower": "09:30:00", "effective_at": day + "T01:30:00Z"},
        (A, day, "suspended"): {"lower": "09:00:00", "effective_at": day + "T09:00:00+08:00"},
    })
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


def bind_across_month(root, capsys, *, late=(), price_move=False):
    from cli_helpers import data_report
    from test_v2_native_etf_cycles import cycle_args

    def invoke(*args):
        return data_report(root, capsys, *args)

    define(root)
    if price_move:
        config = root / "PrajnaStrategies/etf_daily/config/defaults.json"
        config.write_text(json.dumps({"initial_cash": 30600, "transaction_cost_bps": 10, "slippage_bps": 0}))
    dates = [d - timedelta(days=7) for d in DATES]
    days = [d.isoformat() for d in dates if d.weekday() < 5]
    assert days[5] == "2024-04-01"
    claims = {(s, d, f): {"lower": "09:30:00", "effective_at": d + "T09:30:00+08:00",
                           "kind": "exact", "upper": "09:30:00"}
              for s in FUNDS for d in days[:10] for f in ("etf_open", "suspended")}
    for symbol, index in late:
        claims[symbol, days[index], "etf_open"].update(lower="15:30:00", upper="15:30:00")
    closes = {(s, d): "10" for s in FUNDS for d in days}
    opens = {}
    if price_move:
        closes[A, days[6]] = "8"
        opens[A, days[6]] = "8"
    publication, _ = synthetic_release(root, capsys, fields=FIELDS, dates=dates, claim_overrides=claims,
                                       opens=opens, closes=closes)
    scope = ("--symbols", *FUNDS, "--fields", *FIELDS, "--start", days[0], "--end", days[-1],
             "--as-of", days[-1] + "T15:31:00+08:00")
    grant = invoke("authorize-etf-research", "--etf-handoff-version", publication["etf_handoff_version"],
                   "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                   "--expires-at", "2099-12-31T00:00:00+08:00")["grant_id"]
    build = invoke("build-daily", "--cycle-reference", "--research-grant", grant, *scope)
    cycle = invoke(*cycle_args(build["build_id"], grant))
    return ["etf-thresholds", "--workspace", str(root), "--strategy", "etf_daily",
            "--name", cycle["name"], "--cycle", cycle["cycle_id"], "--research-grant", grant], days


@pytest.mark.isolation
@MACOS
def test_first_monthly_signal_next_open_and_same_fees(tmp_path, capsys):
    from prajna_core.discovery import main

    args, days = bind_across_month(tmp_path, capsys, price_move=True)
    assert main(args) == 0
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
    assert len(report["benchmark"]["order_attempts"]) == 4
    assert report["benchmark"]["execution_state"]["paused"]
    assert report["benchmark"]["execution_state"]["retry_limit"] == 3
    first = report["candidates"][0]
    assert len(first["order_attempts"]) == 4
    assert first["strategy_state"]["phase"] == "paused" and first["strategy_state"]["reference_date"] is None


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("bounds, code", [((4, 9), 2), ((3, 8), 2), ((3, 9), 0)])
def test_declared_history_matches_frozen_development(tmp_path, capsys, operator, bounds, code):  # noqa: F811
    import yaml
    from cli_helpers import data_report

    args, _, _ = bind(tmp_path, capsys, lambda *cmd: data_report(tmp_path, capsys, *cmd))
    manifest = tmp_path / "PrajnaStrategies/etf_daily/manifest.yaml"
    body = yaml.safe_load(manifest.read_bytes())
    requirement, = body["data_requirements"]
    # Narrow only the Strategy Package, not the grant or frozen cycle.
    start, end = (SESSIONS[i] for i in bounds)
    requirement["history_range"] = {"start": start, "end": end}
    manifest.write_text(yaml.safe_dump(body), encoding="utf-8")
    report = operator(*args, program="prajna-discovery", code=code)
    if code == 0:
        assert report["dev_calendar"] == SESSIONS[3:10]


@pytest.mark.parametrize("effective", ["2024-04-29T09:30:00+09:00", "2024-04-29T00:30:00+09:00"])
def test_same_session_open_time_refuses_early_and_prior_day(tmp_path, capsys, effective):
    from cli_helpers import data_report
    from test_v2_etf_field_evidence import authorized, claim

    record = claim(A, "etf_open", lower="09:30:00", effective_at=effective)
    args, path = authorized(tmp_path, capsys, [record], funds=(A,))
    result = data_report(tmp_path, capsys, *args, "--execute", "--synthetic-sdk", path, code=2)
    assert "version_id" not in result


def test_opt_in_retry_does_not_change_legacy_monthly():
    from prajna_core.adapters.observed_replay import ObservedPanel, run_observed
    from prajna_core.contracts import MonthlyEqualWeightBenchmark

    panel = ObservedPanel(SESSIONS[:7], FUNDS, {}, {})
    options = dict(decision=None, benchmark=MonthlyEqualWeightBenchmark(constituents=FUNDS), history_counts={},
                   schedule=None, initial_cash=30000, transaction_cost_bps=0, slippage_bps=0,
                   trading_cost_policy=None)
    legacy = run_observed(panel, **options)
    capped = run_observed(panel, monthly_max_retries=3, **options)
    assert [r["date"] for r in legacy["order_attempts"]] == SESSIONS[1:2]
    assert [r["date"] for r in capped["order_attempts"]] == SESSIONS[1:5]
    assert "monthly_paused" not in legacy and capped["monthly_paused"]


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("fourth_open_proven", [True, False])
def test_partial_openings_share_one_retry_budget(tmp_path, capsys, fourth_open_proven):
    from cli_helpers import data_report

    from prajna_core.discovery import main

    # Only one missing leg. Both ledgers retain their other fills and either
    # finish at the fourth opening or stop before the now-available fifth.
    missing = SESSIONS[4:(7 if fourth_open_proven else 8)]
    overrides = {(C, day, "etf_open"): {"lower": "15:30:00"} for day in missing}
    args, _, _ = bind(tmp_path, capsys, lambda *cmd: data_report(tmp_path, capsys, *cmd), overrides=overrides)
    assert main([*args, "--workspace", str(tmp_path)]) == (0 if fourth_open_proven else 3)
    report = json.loads(capsys.readouterr().out)
    assert report["options"]["max_retries"] == 3
    for ledger in [*report["candidates"], report["benchmark"]]:
        attempts = ledger["order_attempts"]
        assert [a["date"] for a in attempts] == SESSIONS[4:8]
        assert attempts[0]["shares"] == {A: 1000, B: 1000, C: 0}
        assert ledger["execution_state"] == {"paused": not fourth_open_proven, "retry_limit": 3}
        assert attempts[-1]["batch_complete"] is fourth_open_proven
        assert attempts[-1]["shares"] == {A: 1000, B: 1000, C: 1000 if fourth_open_proven else 0}


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("partial_before_month", [False, True])
def test_first_construction_keeps_its_retry_budget_at_month_boundary(tmp_path, capsys, partial_before_month):
    from prajna_core.discovery import main

    symbols = (C,) if partial_before_month else FUNDS
    late = [(symbol, index) for symbol in symbols for index in range(4, 7 if partial_before_month else 8)]
    args, days = bind_across_month(tmp_path, capsys, late=late)
    assert main(args) == (0 if partial_before_month else 3)
    report = json.loads(capsys.readouterr().out)
    baseline = report["benchmark"]
    # Apr 1 is not a fresh signal when the March construction is incomplete.
    assert [(s["date"], s["purpose"]) for s in baseline["signals"]] == [(days[3], "initial")]
    for ledger in [*report["candidates"], baseline]:
        attempts = ledger["order_attempts"]
        assert [a["date"] for a in attempts] == days[4:8]
        assert attempts[-1]["batch_complete"] is partial_before_month
        assert ledger["execution_state"]["paused"] is not partial_before_month
        assert attempts[-1]["shares"] == dict.fromkeys(FUNDS, 1000 if partial_before_month else 0)
    if partial_before_month:
        assert baseline["order_attempts"][0]["shares"] == {A: 1000, B: 1000, C: 0}
