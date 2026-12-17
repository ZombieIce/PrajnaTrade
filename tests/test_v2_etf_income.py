"""Reviewed exchange dividend terms against invented positions and prices, never market data."""
import subprocess
import sys
from pathlib import Path

import pytest
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_observed_discovery import MACOS

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

SYMBOL = "511260"
DAYS = ["2025-09-19", "2025-09-22", "2025-09-23", "2025-09-24", "2025-09-25", "2025-09-26"]


def test_installed_etf_operator_can_request_a_reviewed_basis():
    entry = Path(sys.executable).with_name("prajna-discovery")
    output = subprocess.run([entry, "etf", "preview", "--help"], capture_output=True, text=True, check=True)
    assert "--dividends" in output.stdout


def test_evidence_and_nonspendable_entitlement():
    from prajna_core.data.etf_income import DividendLedger, reviewed_income

    evidence = reviewed_income([SYMBOL, "UNKNOWN"], DAYS)
    assert not evidence["complete"]
    assert len(evidence["notices"]) == 1
    ledger = DividendLedger(evidence, DAYS[0])
    for day in DAYS[:2]:
        ledger.close(day, {SYMBOL: 1000})
    for day in DAYS[2:]:
        assert sum(ledger.opening_claims(day).values()) == pytest.approx(1360)
        # No ex-day position, but the record-date holder remains the owner.
        payment, state = ledger.close(day, {SYMBOL: 0})
        assert state["receivable"] == (0 if day == DAYS[-1] else 1360)
        assert payment == (1360 if day == DAYS[-1] else 0)
        assert state["entitled"] == 1360
    fresh = DividendLedger(evidence, DAYS[0])
    for day in DAYS:
        _, state = fresh.close(day, {SYMBOL: 1000 if day >= DAYS[2] else 0})
    assert state["entitled"] == 0


def test_adjusted_signal_never_changes_raw_fills_or_older_decisions():
    from test_v2_etf_portfolio import projection

    from prajna_core.data.etf_income import reviewed_income
    from prajna_core.data.etf_valuation import portfolio_panel

    data = projection((SYMBOL,), DAYS)
    data["dividend_evidence"] = reviewed_income([SYMBOL], DAYS)
    for cell in data["observations"]:
        if cell["session"] >= DAYS[2] and cell["field"] != "suspended":
            cell["value"] = "8.64"
    panel = portfolio_panel(data, symbols=(SYMBOL,), prehistory=[])
    assert panel.valuation_price(DAYS[0], SYMBOL, DAYS[1]) == 10
    assert panel.valuation_price(DAYS[1], SYMBOL, DAYS[2]) == pytest.approx(8.64)
    assert panel.valuation_price(DAYS[2], SYMBOL, DAYS[2]) == pytest.approx(8.64)
    assert panel.openings(DAYS[2])[0][SYMBOL] == pytest.approx(8.64)
    data["dividend_evidence"]["complete"] = False
    with pytest.raises(ValueError, match="Unverified"):
        portfolio_panel(data, symbols=(SYMBOL,), prehistory=[])


def test_full_ledger_does_not_spend_receivable_even_on_payment_open():
    from test_v2_etf_portfolio import ZERO_COST, projection

    from prajna_core.adapters.observed_replay import run_observed
    from prajna_core.contracts import TargetAllocationIntent
    from prajna_core.data.etf_income import reviewed_income
    from prajna_core.data.etf_valuation import portfolio_panel

    days = [*DAYS, "2025-09-29"]
    data = projection((SYMBOL,), days)
    data["dividend_evidence"] = reviewed_income([SYMBOL], days)
    for cell in data["observations"]:
        if cell["session"] >= DAYS[2] and cell["field"] != "suspended":
            cell["value"] = "8.64"
    panel = portfolio_panel(data, symbols=(SYMBOL,), prehistory=[]).for_ledger()

    def own_fund(context, state, *, history):
        return TargetAllocationIntent(weights={SYMBOL: 1}, purpose="rebalance"), state

    result = run_observed(panel, decision=own_fund, benchmark=None, history_counts={}, schedule={},
                          trading_cost_policy=None, **{**ZERO_COST, "initial_cash": 10_000})
    curve = result["equity_curve"]
    assert [p["nav"] for p in curve] == pytest.approx([10_000] * len(days))
    assert [p["dividends"]["receivable"] for p in curve] == [0, 0, 1360, 1360, 1360, 0, 0]
    assert [p["cash"] for p in curve] == pytest.approx([10000, 0, 0, 0, 0, 1360, 496])
    assert [(r["date"], r["quantity"]) for r in result["fills"]] == [(DAYS[1], 1000), (days[-1], 100)]


def test_incomplete_census_and_skipped_event_session_are_not_total_returns():
    from prajna_core.data.etf_income import reviewed_income

    assert reviewed_income([SYMBOL, "512100"], DAYS)["uncovered_symbols"] == ["512100"]
    assert not reviewed_income([SYMBOL], [*DAYS, "2026-12-01"])["complete"]
    skipped = reviewed_income([SYMBOL], [d for d in DAYS if d != DAYS[1]])
    assert skipped["missing_event_sessions"] == [{"symbol": SYMBOL, "session": "2025-09-22"}]
    assert not skipped["complete"]


@pytest.mark.isolation
@MACOS
def test_installed_frozen_etf_run_and_resume_three_ledgers(tmp_path, capsys, operator):  # noqa: F811
    from datetime import date, timedelta

    from cli_helpers import data_report
    from test_v2_etf_field_evidence import FUNDS
    from test_v2_native_etf_cycle_plan import synthetic_release
    from test_v2_native_etf_cycles import cycle_args
    from test_v2_native_threshold import FIELDS, define

    from prajna_core.data.market_versions import read_daily_version_header

    def invoke(*args):
        return data_report(tmp_path, capsys, *args)

    define(tmp_path)
    dates = [date(2025, 9, 15) + timedelta(days=i) for i in range(17)]
    days = [d.isoformat() for d in dates if d.weekday() < 5]
    claims = {(s, d, f): {"lower": "09:30:00", "effective_at": d + "T09:30:00+08:00",
                          "kind": "exact", "upper": "09:30:00"}
              for s in FUNDS for d in days[:10] for f in ("etf_open", "suspended")}
    prices = {(s, d): "8.64" if s == SYMBOL and d >= DAYS[2] else "10" for s in FUNDS for d in days}
    published, sources = synthetic_release(tmp_path, capsys, dates=dates, fields=FIELDS, closes=prices, opens=prices,
                                           claim_overrides=claims)
    scope = ("--symbols", *FUNDS, "--fields", *FIELDS, "--start", days[0], "--end", days[-1],
             "--as-of", days[-1] + "T15:31:00+08:00")
    grant = invoke("authorize-etf-research", "--etf-handoff-version", published["etf_handoff_version"],
                   "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                   "--expires-at", "2099-12-31T00:00:00+08:00")["grant_id"]
    build = invoke("build-daily", "--cycle-reference", "--research-grant", grant, *scope)
    cycle = invoke(*cycle_args(build["build_id"], grant))
    allowed = {p["sha256"] for source in sources for p in read_daily_version_header(
        tmp_path / "PrajnaData", source["version_id"])["partitions"]
        if p["table"] in {"daily", "status"} and p["date"] in cycle["warmup"] + cycle["development"]}

    def etf(verb, *args, **options):
        return operator("etf", verb, "--name", cycle["name"], "--research-grant", grant, *args,
                        allowed=allowed if verb == "run" else set(), program="prajna-discovery", **options)

    spec = ("--strategy", "income", "--template", "permanent", "--warmup", "2")
    price = etf("preview", *spec)
    spec += ("--dividends", "reviewed")
    plan = etf("preview", *spec)
    assert price["preview_id"] != plan["preview_id"] and "dividend_evidence" not in price
    report = etf("run", *spec, "--preview-id", plan["preview_id"], "--run", "reviewed")
    assert report["data_kind"] == "synthetic" and report["dividend_evidence"]["complete"]
    assert not report["formal_validation_eligible"] and not report["shadow_eligible"]
    for key in ("candidate", "benchmark", "buy_hold"):
        account = report[key]
        curve = {p["date"]: p for p in account["equity_curve"]}
        held = curve[DAYS[1]]["shares"][SYMBOL]
        assert held > 0 and curve[DAYS[2]]["dividends"]["receivable"] == pytest.approx(held * 1.36)
        assert curve[DAYS[2]]["nav"] == pytest.approx(curve[DAYS[1]]["nav"])
        assert curve[DAYS[-1]]["dividends"]["receivable"] == 0
        assert curve[DAYS[-1]]["nav"] == pytest.approx(curve[DAYS[2]]["nav"])
        assert account["metrics"]["raw_price_return"] < account["metrics"]["total_return"]
        assert not [f for f in account["fills"] if f["date"] in DAYS[2:]]
    assert etf("resume", "--run", "reviewed", "--cycle", cycle["cycle_id"]) == report


def test_split_and_dividend_use_old_recorded_units_once_even_on_halt():
    from test_v2_etf_portfolio import projection

    from prajna_core.data.etf_income import reviewed_income
    from prajna_core.data.etf_valuation import portfolio_panel

    data = projection((SYMBOL,), DAYS)
    data["share_events"] = [{"symbol": SYMBOL, "known_on": "2025-09-18", "record_date": DAYS[1],
                             "effective_date": DAYS[2], "ratio": "2", "rounding": "floor", "full_day_halt": True,
                             "source": "https://www.sse.com.cn/disclosure/synthetic-test-only"}]
    data["dividend_evidence"] = reviewed_income([SYMBOL], DAYS)
    data["observations"] = [r for r in data["observations"] if r["session"] != DAYS[2] or r["field"] == "suspended"]
    for row in data["observations"]:
        if row["session"] == DAYS[2]:
            row["value"] = True
    panel = portfolio_panel(data, symbols=(SYMBOL,), prehistory=[]).for_ledger()
    assert panel.before_open(2, {SYMBOL: 1000}) == {SYMBOL: 2000}
    assert panel.unit_value(DAYS[2], SYMBOL, 0) * 2000 == 8640
    assert panel.valuation_price(DAYS[1], SYMBOL, DAYS[2]) == pytest.approx(4.32)
    assert panel.valuation_price(DAYS[2], SYMBOL, DAYS[2]) == pytest.approx(4.32)
    assert SYMBOL not in panel.openings(DAYS[2])[0]


def test_external_gap_breaks_only_windows_that_cross_it():
    from test_v2_etf_portfolio import projection

    from prajna_core.data.etf_income import reviewed_income
    from prajna_core.data.etf_valuation import portfolio_panel

    data = projection((SYMBOL,), DAYS)
    data["dividend_evidence"] = reviewed_income([SYMBOL], DAYS)
    data["observations"] = [r for r in data["observations"] if not (
        r["session"] == DAYS[2] and r["field"] == "etf_close")]
    panel = portfolio_panel(data, symbols=(SYMBOL,), prehistory=[])
    assert panel.valuation_price(DAYS[0], SYMBOL, DAYS[1]) == 10
    assert panel.valuation_price(DAYS[1], SYMBOL, DAYS[3]) is None
    assert panel.valuation_price(DAYS[3], SYMBOL, DAYS[4]) == 10


@pytest.mark.isolation
@MACOS
def test_uncovered_money_fund_keeps_price_only_and_known_claim_separate():
    from test_v2_etf_portfolio import ZERO_COST, execute, projection

    from prajna_core.data.etf_income import reviewed_income
    from prajna_core.registry.portfolio import preview_portfolio_package

    funds = (SYMBOL, "511880")
    data = projection(funds, DAYS)
    package = preview_portfolio_package("divtest", funds, template="fixed",
                                        parameters={"weights": dict.fromkeys(funds, 0.5)})
    price = execute(data, package, options=ZERO_COST)
    data["dividend_evidence"] = reviewed_income(funds, DAYS)
    verified = execute(data, package, options=ZERO_COST)
    assert price["research_identity"] != verified["research_identity"]
    for key in ("candidate", "benchmark", "buy_hold"):
        variant = verified[key]
        assert variant["metrics"]["raw_price_return"] == price[key]["metrics"]["raw_price_return"]
        assert variant["metrics"]["total_return"] is None and variant["fills"] == price[key]["fills"]
        assert [p["nav"] for p in variant["equity_curve"]] == [p["nav"] for p in price[key]["equity_curve"]]
        assert variant["equity_curve"][-1]["dividends"]["paid"] > 0
        assert variant["equity_curve"][-1]["dividends"]["accounting"] == "known_events_only_not_in_equity"


@pytest.mark.isolation
@MACOS
def test_cash_band_after_dividend_reinvestment_never_double_counts_distribution():
    from test_v2_etf_portfolio import ZERO_COST, execute, projection

    from prajna_core.data.etf_income import reviewed_income
    from prajna_core.registry.portfolio import preview_portfolio_package

    days = [*DAYS, "2025-09-29", "2025-09-30", "2025-10-08", "2025-10-09"]
    data = projection((SYMBOL,), days)
    data["dividend_evidence"] = reviewed_income([SYMBOL], days)
    for cell in data["observations"]:
        if cell["session"] >= DAYS[2] and cell["field"] != "suspended":
            cell["value"] = "8.64"
    package = preview_portfolio_package("band", (SYMBOL,), parameters={
        "weights": {SYMBOL: 1.0, "CASH": 0.0}, "frequency": "band", "band": 0.1,
    })
    report = execute(data, package, options={**ZERO_COST, "initial_cash": 10_000})
    candidate = report["candidate"]
    assert [row["cash"] for row in candidate["equity_curve"]][-5:] == pytest.approx([1360, 496, 496, 496, 496])
    # 13.60% cash genuinely crosses at payment close. After acquiring one 864-yuan
    # lot, 4.96% is in-band; adding the payout twice repeatedly emits spurious orders.
    assert [s["date"] for s in candidate["signals"]] == [days[0], DAYS[-1]]
    assert [(f["date"], f["quantity"]) for f in candidate["fills"]] == [(DAYS[1], 1000), (days[6], 100)]
    for name in ("benchmark", "buy_hold"):
        # The single-fund buy-and-hold controls book the cash, but never rebalance it.
        account = report[name]
        assert [p["cash"] for p in account["equity_curve"]][-5:] == [1360] * 5
        assert not [s for s in account["signals"] if s["date"] >= DAYS[-1]]


def test_opening_target_deducts_nonspendable_benefit_of_that_leg_before_sizing():
    from test_v2_etf_portfolio import ZERO_COST, projection

    from prajna_core.adapters.observed_replay import run_observed
    from prajna_core.contracts import TargetAllocationIntent
    from prajna_core.data.etf_income import reviewed_income
    from prajna_core.data.etf_valuation import portfolio_panel

    days = [*DAYS, "2025-09-29"]
    data = projection((SYMBOL,), days)
    data["dividend_evidence"] = reviewed_income([SYMBOL], days)
    for cell in data["observations"]:
        if cell["session"] >= DAYS[2] and cell["field"] != "suspended":
            cell["value"] = "8.64"
    panel = portfolio_panel(data, symbols=(SYMBOL,), prehistory=[]).for_ledger()

    def fifty_fifty(context, state, *, history):
        return TargetAllocationIntent(weights={SYMBOL: .5, "CASH": .5}, purpose="rebalance"), state

    result = run_observed(panel, decision=fifty_fifty, benchmark=None, history_counts={}, schedule={},
                          trading_cost_policy=None, **{**ZERO_COST, "initial_cash": 100_000})
    # There was always at least 50,000 cash available. Receiving the ex-date benefit
    # must not cause an extra lot to be bought merely to preserve the same 50% target.
    assert [(r["date"], r["quantity"]) for r in result["fills"]] == [(DAYS[1], 5000), (days[-1], 700)]
    assert [p["cash"] for p in result["equity_curve"]] == pytest.approx(
        [100000, 50000, 50000, 50000, 50000, 56800, 50752])
