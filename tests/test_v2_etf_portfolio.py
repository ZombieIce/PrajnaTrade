"""Synthetic-only stable ETF Discovery; no data store or network."""

import pytest
from test_v2_observed_discovery import MACOS

from prajna_core.registry.portfolio import (
    create_portfolio_package,
    portfolio_options,
    preview_portfolio_package,
)

FUNDS = ("511260", "513300", "518880")


def test_private_editable_permanent_preview_and_overrides(tmp_path):
    from prajna_core.registry import load_package

    preview = preview_portfolio_package("anchor", FUNDS)
    assert not list(tmp_path.iterdir())
    assert preview.normalized_parameters()["weights"] == dict.fromkeys((*FUNDS, "CASH"), 0.25)
    assert portfolio_options(tmp_path, preview) == {
        "initial_cash": 1_000_000, "transaction_cost_bps": 1, "slippage_bps": 2,
    }
    created = create_portfolio_package(tmp_path, "anchor", FUNDS)
    assert created.identity() == preview.identity()
    with pytest.raises(ValueError, match="exists"):
        create_portfolio_package(tmp_path, "anchor", FUNDS)
    defaults = tmp_path / ".prajna"
    defaults.mkdir()
    (defaults / "defaults.json").write_text('{"slippage_bps":4,"initial_cash":50000}')
    (tmp_path / "anchor/config/defaults.json").write_text('{"slippage_bps":3}')
    decision = tmp_path / "anchor/strategy/decision.py"
    decision.write_text(decision.read_text() + "\n# revised asset allocation\n")
    edited = load_package(tmp_path / "anchor")
    assert edited.identity() != preview.identity()
    assert portfolio_options(tmp_path, edited, {"transaction_cost_bps": 0}) == {
        "initial_cash": 50_000, "transaction_cost_bps": 0, "slippage_bps": 3,
    }
    with pytest.raises(ValueError):
        portfolio_options(tmp_path, edited, {"lot_size": 1})


@pytest.mark.parametrize("method", ["inverse_volatility", "erc"])
def test_orthogonal_risk_gold_and_failures(method):
    from prajna_core.registry.portfolio_example import risk_allocation

    # Independent return shocks: 1:2:4 standalone risk, equal portfolio RC at 4:2:1.
    weights, contribution = risk_allocation([
        [0.01, 0.02, 0.04], [-0.01, 0.02, -0.04],
        [0.01, -0.02, -0.04], [-0.01, -0.02, 0.04],
    ], method)
    assert weights == pytest.approx([4 / 7, 2 / 7, 1 / 7])
    assert contribution == pytest.approx([1 / 3] * 3)
    with pytest.raises(ValueError, match="zero_volatility"):
        risk_allocation([[0., 0.01], [0., -0.01]], method)
    with pytest.raises(ValueError, match="nonfinite"):
        risk_allocation([[0., float("nan")], [0., -0.01]], method)
    with pytest.raises(ValueError, match="infeasible"):
        risk_allocation([[0.01, -0.02], [-0.01, 0.02]], method)


def test_correlated_erc_is_not_an_inverse_volatility_alias():
    from prajna_core.registry.portfolio_example import risk_allocation

    # corr(A,B)=+0.6; C independent. a=b=x, equal vol; c=sqrt(1.6)*x.
    samples = [[1, 1.4, 1], [-1, 0.2, -1], [1, -0.2, -1], [-1, -1.4, 1]]
    weights, contribution = risk_allocation(samples, "erc")
    x = 1 / (2 + 1.6 ** 0.5)
    assert weights == pytest.approx([x, x, 1 - 2*x])
    assert contribution == pytest.approx([1 / 3] * 3)
    assert risk_allocation(samples, "inverse_volatility")[0] == pytest.approx([1 / 3] * 3)


def context(*, day="2026-03-02", weights=None, bars=None):
    from prajna_core.contracts import DecisionContext

    return DecisionContext(
        signal_date=day, shares=dict.fromkeys(FUNDS, 0), cash=1000, equity=4000,
        month_session=1, week_start=True, rebalance_anchor_date="2026-01-05" if weights else None,
        previous_order_attempted=None, last_filled_target=weights, last_monthly_filled_target=None,
        prior_close_weights=weights, calendar_cursors={"observed_inputs": {"same_session_bars": bars or {}}},
    )


def test_trigger_is_outside_not_touching_and_rebalances_whole_basket():
    from prajna_core.registry.portfolio_example import decide

    params = preview_portfolio_package("anchor", FUNDS).normalized_parameters()
    touching = dict(zip((*FUNDS, "CASH"), [0.35, 0.15, 0.25, 0.25]))
    assert decide(context(weights=touching), None, params)[0].weights is None
    outside = dict(zip((*FUNDS, "CASH"), [0.35, 0.15, 0.1499, 0.3501]))
    assert decide(context(weights=outside), None, params)[0].weights == dict.fromkeys((*FUNDS, "CASH"), 0.25)


def test_group_budget_weights_and_quarterly_rebalance():
    from prajna_core.registry.portfolio_example import decide

    groups = [{"budget": 0.4, "members": FUNDS[:2]}, {"budget": 0.5, "members": FUNDS[2:]}]
    params = preview_portfolio_package("weather", FUNDS, template="all_weather", parameters={
        "frequency": "quarterly", "groups": groups, "cash_weight": 0.1,
    }).normalized_parameters()
    weights = dict(zip((*FUNDS, "CASH"), [0.2, 0.2, 0.5, 0.1]))
    assert decide(context(), None, params)[0].weights == weights
    assert decide(context(weights=weights), None, params)[0].weights is None
    assert decide(context(day="2026-04-01", weights=weights), None, params)[0].weights == weights
    groups[1]["members"] = FUNDS
    with pytest.raises(ValueError, match="groups"):
        preview_portfolio_package("weather", FUNDS, template="all_weather", parameters={
            "groups": groups, "cash_weight": 0.1,
        })


DAYS = ["2026-01-28", "2026-01-29", "2026-01-30", "2026-02-02", "2026-02-03", "2026-02-04"]


def projection(symbols=FUNDS, days=DAYS, *, warmup=0):
    from prajna_core.market.pit import observed_signal_clock

    fields = ["etf_close", "etf_open", "suspended"]
    rows = []
    for day in days:
        for s in symbols:
            for field in fields:
                t = "15:00" if field == "etf_close" else "09:30"
                stamp = f"{day}T{t}:00+08:00"
                rows.append({
                    "session": day, "symbol": s, "field": field, "grade": "L1",
                    "record_id": f"{day}:{s}:{field}", "effective_at": stamp,
                    "release": {"upper": stamp}, "value": False if field == "suspended" else "10",
                })
    return {
        "scope": "native_etf_discovery_projection_v1", "purpose": "historical_discovery",
        "status": "completed", "data_kind": "synthetic", "clock": observed_signal_clock(),
        "cycle_id": "synthetic-1", "version_id": "synthetic-v1", "frozen_id": "synthetic-frozen",
        "selection": {"fields": fields, "symbols": sorted(symbols)}, "warmup": days[:warmup],
        "dev_calendar": days[warmup:], "observations": rows, "gaps": [],
        "formal_validation_eligible": False, "shadow_eligible": False,
    }


ZERO_COST = {"initial_cash": 40_000, "transaction_cost_bps": 0, "slippage_bps": 0}


def execute(proj, package, **kwargs):
    from prajna_core.data.etf_portfolio import run_portfolio

    return run_portfolio(proj, package, kwargs.pop("parameters", None),
                         options=kwargs.pop("options", ZERO_COST), checkpoint=lambda: None, **kwargs)


def test_mismatched_universe_and_short_warmup_rejected_before_worker():
    with pytest.raises(ValueError, match="universe"):
        execute(projection(), preview_portfolio_package("two", FUNDS[:2]))
    with pytest.raises(ValueError, match="warmup"):
        execute(projection(), preview_portfolio_package("risk", FUNDS, template="erc"))


@pytest.mark.isolation
@MACOS
def test_five_etf_fixed_zero_extension_and_common_benchmark():
    funds = (*FUNDS, "510500", "511010")
    package = preview_portfolio_package("compare", funds, parameters={
        "weights": {**dict.fromkeys((*FUNDS, "CASH"), 0.25), "510500": 0, "511010": 0},
    })
    data = projection(funds, warmup=1)
    report = execute(data, package, score_start=DAYS[2])
    assert report["status"] == "completed"
    assert not report["benchmark_includes_cash"]
    for variant in ("candidate", "benchmark", "buy_hold"):
        ledger = report[variant]
        assert [p["date"] for p in ledger["equity_curve"]] == DAYS[2:]
        assert ledger["signals"][0]["date"] == DAYS[2]
        assert ledger["fills"][0]["date"] == DAYS[3]
        assert ledger["metrics"]["raw_price_return"] == 0
        assert len(ledger["fills"]) == (3 if variant == "candidate" else 5)
    assert report["candidate"]["equity_curve"][-1]["cash"] == 10000
    assert report["benchmark"]["equity_curve"][-1]["cash"] == 0


def cell(data, symbol, day, field):
    return next(r for r in data["observations"]
                if (r["symbol"], r["session"], r["field"]) == (symbol, day, field))


@pytest.mark.isolation
@MACOS
def test_band_on_construction_close_rebalances_next_open_sell_first_and_reprices_lots():
    package = preview_portfolio_package("compare", FUNDS)
    data = projection()
    cell(data, FUNDS[0], DAYS[1], "etf_close")["value"] = "20"
    cell(data, FUNDS[0], DAYS[2], "etf_open")["value"] = "30"
    report = execute(data, package, include_cash=True)
    assert report["benchmark_includes_cash"]
    ledger = report["candidate"]
    assert ledger["signals"][1]["date"] == DAYS[1]
    second = ledger["order_attempts"][1]
    # Opening equity 60k; target 15k per leg. Sell 500 A then buy 500 B and 500 C.
    assert second["date"] == DAYS[2]
    assert [f["side"] for f in second["fills"]] == ["sell", "buy", "buy"]
    assert second["shares"] == dict(zip(FUNDS, [500, 1500, 1500]))
    assert second["cash"] == 15_000


@pytest.mark.isolation
@MACOS
def test_partial_retry_halt_missing_price_and_exhaustion_in_all_accounts():
    data = projection()
    package = preview_portfolio_package("compare", FUNDS)
    for day in DAYS[1:]:
        cell(data, FUNDS[0], day, "suspended")["value"] = True
    data["observations"].remove(cell(data, FUNDS[1], DAYS[1], "etf_open"))
    data["observations"].remove(cell(data, FUNDS[2], DAYS[2], "etf_close"))
    report = execute(data, package)
    assert report["status"] == "partial"
    for variant in ("candidate", "benchmark", "buy_hold"):
        ledger = report[variant]
        assert ledger["execution_state"]["paused"]
        assert len(ledger["order_attempts"]) == 4 and not ledger["settled"]
        assert ledger["order_attempts"][0]["expired"] == {
            FUNDS[0]: "suspended", FUNDS[1]: "opening_price_unproven",
        }
        assert {fill["symbol"] for fill in ledger["fills"]} == set(FUNDS[1:])
        assert ledger["metrics"]["raw_price_return"] is None
        assert ledger["metrics"]["max_drawdown"] is None
        assert ledger["equity_curve"][2]["nav"] is None


@pytest.mark.isolation
@MACOS
def test_fee_defaults_tail_and_halt_resumption():
    data = projection()
    cell(data, FUNDS[0], DAYS[1], "suspended")["value"] = True
    report = execute(data, preview_portfolio_package("compare", FUNDS), options=None)
    ledger = report["candidate"]
    assert ledger["settled"]
    assert len(ledger["order_attempts"]) == 2
    assert ledger["order_attempts"][1]["date"] == DAYS[2]
    first, second, third = ledger["fills"]
    assert third["symbol"] == FUNDS[0] and third["quantity"] == 24900
    assert first["fee"] == pytest.approx(250000 * 1.0002 * 0.0001)
    assert second["slippage"] == pytest.approx(50)
    assert ledger["equity_curve"][-1]["cash"] > 0


@pytest.mark.isolation
@MACOS
def test_real_sandbox_synthetic_erc_and_missing_warmup_bar(tmp_path):
    from prajna_core.registry.compute import prepare_environment

    pkg = preview_portfolio_package("risk", FUNDS, template="erc")
    pkg, _ = prepare_environment(tmp_path, pkg)
    data = projection(warmup=4)
    # Orthogonal shocks, four returns formed from the four prefix closes and first signal close.
    for s, series in zip(FUNDS, [
        ("10", "10.1", "9.999", "10.09899", "9.9980001"),
        ("10", "10.2", "10.404", "10.19592", "9.9920016"),
        ("10", "10.4", "9.984", "9.58464", "9.9680256"),
    ]):
        for day, price in zip(DAYS[:5], series):
            cell(data, s, day, "etf_close")["value"] = price
    report = execute(data, pkg, parameters={"window": 4})
    signal, = report["candidate"]["signals"]
    assert signal["date"] == DAYS[4]
    for s, w in zip(FUNDS, (4 / 7, 2 / 7, 1 / 7)):
        assert signal["weights"][s] == pytest.approx(w)
        assert signal["strategy_note"]["risk_contribution"][s] == pytest.approx(1 / 3)
    missing = cell(data, FUNDS[0], DAYS[2], "etf_close")
    data["observations"].remove(missing)
    restricted = execute(data, pkg, parameters={"window": 4})
    assert restricted["status"] == "partial"
    assert restricted["candidate"]["reason"] == "insufficient_history"
    assert not restricted["candidate"]["settled"] and not restricted["candidate"]["fills"]
    assert restricted["candidate"]["metrics"]["raw_price_return"] is None
    assert restricted["benchmark"]["settled"] and restricted["buy_hold"]["settled"]

    # Later flat quotes invalidate only the next monthly estimate. The following
    # non-decision close must not replay the previous decision's failure.
    dates = ["2026-01-20", "2026-01-21", "2026-01-22", "2026-01-23", "2026-01-26", "2026-01-27",
             "2026-01-28", "2026-01-29", "2026-01-30", "2026-02-02", "2026-02-03", "2026-02-04"]
    flat = projection(days=dates, warmup=4)
    data["observations"].append(missing)
    for i in range(5):
        for symbol in FUNDS:
            cell(flat, symbol, dates[i], "etf_close")["value"] = cell(data, symbol, DAYS[i], "etf_close")["value"]
    result = execute(flat, pkg, parameters={"window": 4})["candidate"]
    first, failed = result["risk_windows"]
    assert first["session"] == dates[4] and failed["session"] == dates[9]
    assert failed["skipped_rebalance"] == "zero_volatility"
    assert result["equity_curve"][-1]["shares"] == result["equity_curve"][5]["shares"]
    assert result["equity_curve"][-1]["nav"] == 40_000
    assert len(result["signals"]) == 1 and "allocation_error" not in result["strategy_state"]

    flat["observations"].remove(cell(flat, FUNDS[0], dates[9], "etf_close"))
    blocked = execute(flat, pkg, parameters={"window": 4})["candidate"]
    _, missed = blocked["risk_windows"]
    assert missed == {"session": dates[9], "window": 4, "skipped_rebalance": "held_valuation_unavailable"}
    curve = {row["date"]: row for row in blocked["equity_curve"]}
    assert curve[dates[9]]["nav"] is None and curve[dates[10]]["nav"] == 40_000
    assert blocked["equity_curve"][-1]["shares"] == result["equity_curve"][5]["shares"]
    assert len(blocked["signals"]) == 1 and "allocation_error" not in blocked["strategy_state"]


def test_custom_group_sleeve_and_bad_or_incomplete_portfolio_parameters():
    from prajna_core.registry.portfolio_example import decide

    groups = [{"budget": 0.4, "members": FUNDS[:2], "within": [0.75, 0.25]},
              {"budget": 0.6, "members": FUNDS[2:]}]
    weights = decide(context(), None, preview_portfolio_package(
        "weather", FUNDS, template="all_weather", parameters={"groups": groups},
    ).normalized_parameters())[0].weights
    assert weights == pytest.approx(dict(zip((*FUNDS, "CASH"), [0.3, 0.1, 0.6, 0.])))
    for within in ([0.6], [0.5, 0.7], [-0.5, 1.5]):
        groups[0]["within"] = within
        with pytest.raises(ValueError):
            preview_portfolio_package("weather", FUNDS, template="all_weather", parameters={"groups": groups})
    for params in ({"weights": {FUNDS[0]: 1.1, "CASH": -0.1}}, {"weights": {"510500": 1}},
                   {"weights": {FUNDS[1]: 0.75}}, {"band": 0}, {"frequency": "intraday"}):
        with pytest.raises(ValueError):
            preview_portfolio_package("anchor", FUNDS, parameters=params)


@pytest.mark.isolation
@MACOS
def test_no_trade_price_evidence_cannot_produce_a_zero_return():
    data = projection()
    data["observations"] = [r for r in data["observations"] if r["field"] != "etf_open"]
    result = execute(data, preview_portfolio_package("single", FUNDS))
    for key in ("candidate", "benchmark", "buy_hold"):
        assert result[key]["fills"] == []
        assert result[key]["metrics"]["raw_price_return"] is None
        assert result[key]["execution_state"]["paused"]


@pytest.mark.isolation
@MACOS
def test_operator_edit_changes_signal_but_not_execution_or_universe(tmp_path):
    from prajna_core.registry import PluginExecutionError, load_package

    create_portfolio_package(tmp_path, "custom", FUNDS)
    directory = tmp_path / "custom"
    path = directory / "strategy/decision.py"
    path.write_text("""from prajna_core.contracts import TargetAllocationIntent

def decide(context, strategy_state, params):
    if context.last_filled_target is not None:
        return TargetAllocationIntent(), strategy_state
    return TargetAllocationIntent(weights={"511260": 0.5, "CASH": 0.5}), None
""")
    report = execute(projection(), load_package(directory))
    first, = report["candidate"]["fills"]
    assert first["symbol"] == FUNDS[0] and first["quantity"] == 2000
    assert first["date"] == DAYS[1]
    path.write_text(path.read_text().replace("511260", "510500"))
    with pytest.raises(PluginExecutionError, match="decision_outside_universe"):
        execute(projection(), load_package(directory))


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize(("closes", "crossed"), [
    (("2.023", "0.867", "1.445"), []),
    (("2.024", "0.867", "1.444"), [FUNDS[0]]),
    (("2.023", "0.866", "1.446"), [FUNDS[1]]),
])
def test_native_portfolio_weight_edges_use_exact_marked_notionals(closes, crossed):
    # Synthetic settlement with 1,000 units in each ETF and 1,445 cash.
    # The equal NAV stays 5,780 in all three cases. The first row is exactly
    # 35%/15%/25%/25%; subsequent rows differ by one price tick in one bound.
    data = projection()
    for fund, close in zip(FUNDS, closes, strict=True):
        cell(data, fund, DAYS[1], "etf_open")["value"] = "1.445"
        cell(data, fund, DAYS[1], "etf_close")["value"] = close
    ledger = execute(data, preview_portfolio_package("bands", FUNDS), options={
        **ZERO_COST, "initial_cash": 5780,
    })["candidate"]
    mark = ledger["equity_curve"][1]
    assert mark["shares"] == dict.fromkeys(FUNDS, 1000)
    assert mark["cash"] == pytest.approx(1445)
    assert mark["nav"] == pytest.approx(5780)
    later_signals = [s for s in ledger["signals"] if s["date"] == DAYS[1]]
    if not crossed:
        assert later_signals == []
    else:
        signal, = later_signals
        assert signal["execution_date"] == DAYS[2]
        assert signal["strategy_note"]["crossed"] == crossed
        assert signal["target_weights"] == dict.fromkeys((*FUNDS, "CASH"), 0.25)


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("missing", [False, True])
def test_native_weight_band_never_replaces_close_with_later_price(missing):
    data = projection()
    cell(data, FUNDS[0], DAYS[2], "etf_close")["value"] = "40"
    if missing:
        data["observations"].remove(cell(data, FUNDS[0], DAYS[1], "etf_close"))
    ledger = execute(data, preview_portfolio_package("bands", FUNDS))["candidate"]
    previous = ledger["equity_curve"][1]
    assert previous["nav"] == (None if missing else 40_000)
    assert previous["valuation_gaps"] == ([FUNDS[0]] if missing else [])
    assert [s["date"] for s in ledger["signals"]][:2] == [DAYS[0], DAYS[2]]
    assert ledger["signals"][1]["execution_date"] == DAYS[3]


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize(("initial", "opening", "closes", "cash", "size", "costs"), [
    (4020, "1.005", ("1.407", "0.603", "1.005"), 1005, 1000, {}),
    (218, "0.545", ("0.763", "0.327", "0.545"), 54.5, 100, {}),
    (4020.9045603, "1.005", ("1.407", "0.603", "1.005"), 1005, 1000,
     {"transaction_cost_bps": 1, "slippage_bps": 2}),
])
def test_native_exact_cash_band_edges_ignore_float_settlement_noise(initial, opening, closes, cash, size, costs):
    data = projection()
    for fund, close in zip(FUNDS, closes, strict=True):
        cell(data, fund, DAYS[1], "etf_open")["value"] = opening
        cell(data, fund, DAYS[1], "etf_close")["value"] = close
    ledger = execute(data, preview_portfolio_package("bands", FUNDS), options={
        **ZERO_COST, "initial_cash": initial, **costs,
    })["candidate"]
    mark = ledger["equity_curve"][1]
    assert mark["shares"] == dict.fromkeys(FUNDS, size)
    assert mark["cash"] == pytest.approx(cash)
    assert mark["nav"] == pytest.approx(cash * 4)
    assert not [s for s in ledger["signals"] if s["date"] == DAYS[1]]


@pytest.mark.isolation
@MACOS
def test_exact_cash_is_carried_through_partial_cash_shortfall_from_actual_fills_only():
    data = projection()
    options = {**ZERO_COST, "initial_cash": 2007, "transaction_cost_bps": 100}
    for day in DAYS[:3]:
        for s in FUNDS:
            for field in ("etf_open", "etf_close"):
                cell(data, s, day, field)["value"] = "1"
    # First order attempts 1,000 units each, but fees only allow 900 each.
    # Retry completes on the next open at 900 target lots; then close NAV is
    # 1,890 = 756 (40%, exact lower edge) + 945 (50%) + 189 cash.
    for s, close in zip(FUNDS, ("0.84", "1.05", "1"), strict=True):
        cell(data, s, DAYS[2], "etf_close")["value"] = close
    pkg = preview_portfolio_package("bands", FUNDS, template="fixed", parameters={
        "frequency": "band", "band": 0.1, "weights": {FUNDS[0]: 0.5, FUNDS[1]: 0.5},
    })
    ledger = execute(data, pkg, options=options)["candidate"]
    first, retry, *_ = ledger["order_attempts"]
    assert not first["batch_complete"]
    assert {r["reason"] for r in first["lot_orders"]} == {"cash_constrained"}
    assert [f["quantity"] for f in first["fills"]] == [900, 900]
    assert retry["date"] == DAYS[2] and retry["batch_complete"] and retry["fills"] == []
    assert ledger["equity_curve"][2]["cash"] == pytest.approx(189)
    assert ledger["equity_curve"][2]["nav"] == pytest.approx(1890)
    assert not [s for s in ledger["signals"] if s["date"] == DAYS[2]]


@pytest.mark.isolation
@MACOS
def test_exact_band_cash_carries_buys_sells_and_quiet_closes_before_tiny_crossing():
    data = projection()
    for s, close, tiny in zip(
        FUNDS, ("1.86186140924", "0.79794060396", "1.3299010066"),
        ("1.8618614092401", "0.79794060396", "1.3299010065999"), strict=True,
    ):
        cell(data, s, DAYS[1], "etf_open")["value"] = "0.9"
        cell(data, s, DAYS[1], "etf_close")["value"] = "1.8" if s == FUNDS[0] else "0.9"
        cell(data, s, DAYS[2], "etf_open")["value"] = "0.99"
        cell(data, s, DAYS[2], "etf_close")["value"] = close
        cell(data, s, DAYS[3], "etf_close")["value"] = close
        cell(data, s, DAYS[4], "etf_close")["value"] = tiny
    # 3 buys of 1,000 at 0.9 with 2bp slippage + 1bp fee leave 900;
    # 3 sales of 100 at 0.99 with those costs leave 1196.91090594.
    # At both quiet closes, close total is four times that, with weights
    # precisely 35/15/25/25. The final synthetic quote genuinely crosses.
    ledger = execute(data, preview_portfolio_package("bands", FUNDS), options={
        "initial_cash": 3600.810054, "transaction_cost_bps": 1, "slippage_bps": 2,
    })["candidate"]
    first, second, *_ = ledger["order_attempts"]
    assert [f["quantity"] for f in first["fills"]] == [1000] * 3
    assert [(f["side"], f["quantity"]) for f in second["fills"]] == [("sell", 100)] * 3
    for index in (2, 3):
        assert ledger["equity_curve"][index]["cash"] == pytest.approx(1196.91090594)
        assert ledger["equity_curve"][index]["nav"] == pytest.approx(4787.64362376)
    assert [s["date"] for s in ledger["signals"]] == [DAYS[0], DAYS[1], DAYS[4]]
    assert ledger["signals"][-1]["strategy_note"]["crossed"] == [FUNDS[0]]


@pytest.mark.isolation
@MACOS
def test_exact_band_cash_books_each_actual_retry_fill_once():
    data = projection()
    cell(data, FUNDS[2], DAYS[1], "suspended")["value"] = True
    for s, close in zip(FUNDS, ("1.407", "0.603", "1.005"), strict=True):
        cell(data, s, DAYS[1], "etf_open")["value"] = "1.005"
        cell(data, s, DAYS[1], "etf_close")["value"] = "1.005"
        cell(data, s, DAYS[2], "etf_open")["value"] = "1.005"
        cell(data, s, DAYS[2], "etf_close")["value"] = close
    ledger = execute(data, preview_portfolio_package("bands", FUNDS), options={
        **ZERO_COST, "initial_cash": 4020,
    })["candidate"]
    first, retry, *_ = ledger["order_attempts"]
    assert {f["symbol"] for f in first["fills"]} == set(FUNDS[:2])
    assert not first["batch_complete"]
    assert retry["batch_complete"] and [f["symbol"] for f in retry["fills"]] == [FUNDS[2]]
    assert ledger["equity_curve"][2]["cash"] == pytest.approx(1005)
    assert ledger["equity_curve"][2]["shares"] == dict.fromkeys(FUNDS, 1000)
    assert not [s for s in ledger["signals"] if s["date"] == DAYS[2]]


def halt(data, symbol, day):
    cell(data, symbol, day, "suspended")["value"] = True
    for field in ("etf_open", "etf_close"):
        data["observations"].remove(cell(data, symbol, day, field))


@pytest.mark.isolation
@MACOS
def test_consecutive_halts_keep_a_held_fund_at_its_last_trusted_value():
    data = projection()
    symbol = FUNDS[0]
    halt(data, symbol, DAYS[2])
    halt(data, symbol, DAYS[3])
    report = execute(data, preview_portfolio_package("held", FUNDS))
    for variant in ("candidate", "benchmark", "buy_hold"):
        ledger = report[variant]
        for day in ledger["equity_curve"][2:4]:
            assert day["nav"] == 40_000
            assert day["valuation_flags"] == {symbol: "confirmed_halt"}
        assert ledger["equity_curve"][4]["valuation_flags"] == {}
        assert [f for f in ledger["fills"] if f["date"] in DAYS[2:4]] == []
        assert ledger["settled"]


def conversion(symbol, days, *, ratio="0.36555", rounding="ceil"):
    return {"symbol": symbol, "record_date": days[1], "effective_date": days[2], "known_on": days[0],
            "ratio": ratio, "rounding": rounding, "full_day_halt": True,
            "source": "https://www.sse.com.cn/disclosure/fund/announcement/c/new/synthetic.pdf"}


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize(("ratio", "rounding", "new_shares", "resumed"), [
    ("0.36555", "ceil", 3656, "27.356"),
    ("0.36555", "floor", 3655, "27.356"),
    ("2.25", "floor", 22500, "4.444"),
])
def test_registered_shares_convert_once_without_an_order_or_a_false_weight_crossing(
    ratio, rounding, new_shares, resumed,
):
    symbol = FUNDS[0]
    data = projection(days=DAYS[:4])
    event = conversion(symbol, DAYS, ratio=ratio, rounding=rounding)
    data["share_events"] = [event, event.copy()]
    halt(data, symbol, DAYS[2])
    for field in ("etf_open", "etf_close"):
        cell(data, symbol, DAYS[3], field)["value"] = resumed
    pkg = preview_portfolio_package("conversion", FUNDS)
    options = {**ZERO_COST, "initial_cash": 400_000}
    report = execute(data, pkg, options=options, include_cash=True)
    assert report == execute(data, pkg, options=options, include_cash=True)
    for key in ("candidate", "benchmark", "buy_hold"):
        ledger = report[key]
        _, record, converted, resumed_day = ledger["equity_curve"]
        assert record["shares"][symbol] == 10_000
        assert converted["shares"][symbol] == new_shares
        assert converted["nav"] == record["nav"] == 400_000
        assert resumed_day["nav"] == pytest.approx(300_000 + new_shares * float(resumed))
        assert [f["date"] for f in ledger["fills"]] == [DAYS[1]] * 3
        assert len(ledger["signals"]) == 1
        assert ledger["share_changes"] == [{"session": DAYS[2], "symbol": symbol, "old_shares": 10000,
                                           "new_shares": new_shares, "ratio": ratio, "rounding": rounding}]


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize(("window", "method"), [(20, "erc"), (60, "inverse_volatility"), (120, "erc")])
def test_joint_risk_calendar_preserves_halt_zero_and_removes_only_expected_split_move(tmp_path, window, method):
    from datetime import date, timedelta

    from prajna_core.registry.compute import prepare_environment

    calendar = (date(2025, 1, 1) + timedelta(days=i) for i in range(2 * window))
    days = [str(day) for day in calendar if day.weekday() < 5][:window + 2]
    funds = FUNDS[:2]
    package = preview_portfolio_package("risk", funds, template=method)
    package, _ = prepare_environment(tmp_path, package)
    actual = projection(funds, days, warmup=window)
    control = projection(funds, days, warmup=window)
    share_day = window // 2
    actual["share_events"] = [conversion(funds[0], days[share_day-2:], ratio="2")]
    for index, day in enumerate(days):
        k = index-1 if index == share_day else index
        a = 10 + (k % 3)
        for field in ("etf_open", "etf_close"):
            cell(control, funds[0], day, field)["value"] = str(a)
            cell(actual, funds[0], day, field)["value"] = str(a if index < share_day else a / 2)
            for data in (actual, control):
                cell(data, funds[1], day, field)["value"] = str(10 + index % 4)
    halt(actual, funds[0], days[share_day])
    ledger = execute(actual, package, parameters={"window": window})["candidate"]
    expected = execute(control, package, parameters={"window": window})["candidate"]
    assert ledger["signals"][0]["weights"] == pytest.approx(expected["signals"][0]["weights"])
    evidence, = ledger["risk_windows"]
    assert evidence["window"] == window and evidence["session"] == days[window]
    assert evidence["by_symbol"][funds[0]] == {
        "observed_quotes": window, "halt_days": 1, "longest_halt": 1, "usable": True,
    }
    assert evidence["by_symbol"][funds[1]]["observed_quotes"] == window + 1


@pytest.mark.isolation
@MACOS
def test_late_notice_cannot_restore_registered_units_or_block_unused_zero_weight():
    data = projection()
    symbol = FUNDS[0]
    data["share_events"] = [{**conversion(symbol, DAYS), "known_on": DAYS[3]}]
    halt(data, symbol, DAYS[2])
    for day in DAYS[3:]:
        for field in ("etf_open", "etf_close"):
            cell(data, symbol, day, field)["value"] = "27"
    package = preview_portfolio_package("anchor", FUNDS, parameters={
        "weights": {symbol: 0, FUNDS[1]: 0.25, FUNDS[2]: 0.25, "CASH": 0.50},
    })
    report = execute(data, package)
    assert report["status"] == "partial" and report["candidate"]["settled"]
    assert report["candidate"]["metrics"]["raw_price_return"] == 0
    for account in (report["buy_hold"], report["benchmark"]):
        assert not account["share_changes"] and not account["settled"]
        for row in account["equity_curve"][2:]:
            assert row["nav"] is None and row["valuation_flags"][symbol] == "missing_event_evidence"
        assert account["metrics"]["raw_price_return"] is None
        assert not [f for f in account["fills"] if f["symbol"] == symbol and f["date"] >= DAYS[2]]


@pytest.mark.isolation
@MACOS
def test_halt_does_not_advance_sale_proceeds_or_reprice_at_reference():
    data = projection()
    symbol = FUNDS[0]
    cell(data, symbol, DAYS[1], "etf_close")["value"] = "40"
    halt(data, symbol, DAYS[2])
    for day in DAYS[3:]:
        for field in ("etf_open", "etf_close"):
            cell(data, symbol, day, field)["value"] = "40"
    ledger = execute(data, preview_portfolio_package("held", FUNDS))["candidate"]
    assert ledger["equity_curve"][1]["valuation_flags"] == {symbol: "anomalous_price_jump"}
    attempt = ledger["order_attempts"][1]
    assert symbol not in attempt["opening_prices"] and attempt["expired"] == {symbol: "suspended"}
    assert attempt["cash"] == 0
    assert [(f["symbol"], f["quantity"]) for f in attempt["fills"]] == [(FUNDS[1], 500), (FUNDS[2], 500)]
    retry = ledger["order_attempts"][2]
    assert retry["batch_complete"] and retry["date"] == DAYS[3]
    assert retry["fills"][0]["side"] == "sell" and retry["fills"][0]["symbol"] == symbol
    assert ledger["settled"]


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize(("price", "buy"), [("26.75", 0), ("26", 100)])
def test_residual_units_are_not_a_retryable_buy_or_an_extra_event(price, buy):
    data = projection()
    symbol = FUNDS[0]
    data["share_events"] = [conversion(symbol, DAYS)]
    halt(data, symbol, DAYS[2])
    for day in DAYS[3:]:
        for field in ("etf_open", "etf_close"):
            cell(data, symbol, day, field)["value"] = price
    package = preview_portfolio_package("fixed", FUNDS, parameters={"frequency": "monthly"})
    report = execute(data, package, options={**ZERO_COST, "initial_cash": 400_000}, include_cash=True)
    for ledger in (report["candidate"], report["benchmark"]):
        assert ledger["settled"] and len(ledger["share_changes"]) == 1
        _, rebalance = ledger["order_attempts"]
        assert rebalance["batch_complete"] and rebalance["shares"][symbol] == 3656 + buy
        assert sum(f["quantity"] for f in rebalance["fills"] if f["symbol"] == symbol) == buy


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize(("initial", "resumed", "expected"), [
    (4_000, "20", 50), (12_000, "90", 150), (20_000, "50", 150),
])
def test_post_merge_trade_only_whole_lots_of_the_actual_weight_gap(initial, resumed, expected):
    symbol = FUNDS[0]
    data = projection()
    data["share_events"] = [conversion(symbol, DAYS, ratio="0.5")]
    halt(data, symbol, DAYS[2])
    for day in DAYS[3:]:
        for field in ("etf_open", "etf_close"):
            cell(data, symbol, day, field)["value"] = resumed
    package = preview_portfolio_package("monthly", FUNDS, parameters={"frequency": "monthly"})
    report = execute(data, package, options={**ZERO_COST, "initial_cash": initial}, include_cash=True)
    for ledger in (report["candidate"], report["benchmark"]):
        assert ledger["equity_curve"][-1]["shares"][symbol] == expected
        trades = [f["quantity"] for f in ledger["fills"] if f["symbol"] == symbol and f["date"] > DAYS[1]]
        assert trades == ([100] if initial == 20_000 else [])


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("known_at_open", [False, True])
def test_conflicting_halt_notice_blocks_unresolved_units_only_once_conflict_is_visible(known_at_open):
    symbol = FUNDS[0]
    data = projection()
    data["share_events"] = [conversion(symbol, DAYS, ratio="0.5")]
    if not known_at_open:
        data["observations"].remove(cell(data, symbol, DAYS[2], "etf_open"))
        cell(data, symbol, DAYS[2], "suspended")["value"] = True
    report = execute(data, preview_portfolio_package("conflict", FUNDS))
    for ledger in (report["candidate"], report["benchmark"], report["buy_hold"]):
        record, event = ledger["equity_curve"][1:3]
        assert event["shares"][symbol] == record["shares"][symbol] * (1 if known_at_open else 0.5)
        assert all(day["nav"] is None for day in ledger["equity_curve"][2:])
        assert ledger["equity_curve"][-1]["valuation_flags"][symbol] == "missing_event_evidence"
        assert not any(f["symbol"] == symbol and f["date"] >= DAYS[2] for f in ledger["fills"])


def test_explicit_valuation_channel_never_overwrites_raw_signal_history():
    from prajna_core.data.etf_valuation import portfolio_panel

    symbol = FUNDS[0]
    data = projection()
    halt(data, symbol, DAYS[2])
    data["share_events"] = [conversion(symbol, DAYS, ratio="2")]
    panel = portfolio_panel(data, symbols=FUNDS, prehistory=[])
    prior, at_event = panel.decision_inputs(2, None, 1)
    assert symbol not in at_event["same_session_bars"]
    assert prior["bars"][0]["rows"][0]["close"] == 10
    assert at_event["same_session_valuations"][symbol] == {
        "price": 5, "source_date": DAYS[1], "basis": "carried_forward_prior_close"}
    history, resumed = panel.decision_inputs(3, None, 2)
    assert symbol not in {row["symbol"] for row in history["bars"][1]["rows"]}
    assert [frame["marks"][symbol]["price"] for frame in resumed["valuation_history"]] == [5, 5]


def test_inverse_volatility_can_use_positive_collinear_prices_but_erc_cannot():
    from prajna_core.registry.portfolio_example import risk_allocation

    rows = [[0.01, 0.02], [-0.01, -0.02]]
    weights, rc = risk_allocation(rows, "inverse_volatility")
    assert weights == pytest.approx([2 / 3, 1 / 3]) and rc == pytest.approx([0.5, 0.5])
    with pytest.raises(ValueError, match="infeasible_covariance"):
        risk_allocation(rows, "erc")


@pytest.mark.isolation
@MACOS
def test_missing_open_does_not_hide_a_jump_in_a_valid_close():
    data = projection()
    data["observations"].remove(cell(data, FUNDS[0], DAYS[2], "etf_open"))
    cell(data, FUNDS[0], DAYS[2], "etf_close")["value"] = "40"
    ledger = execute(data, preview_portfolio_package("jump", FUNDS))["candidate"]
    assert {row["reason"] for row in ledger["valuation_issues"] if row["session"] == DAYS[2]} == {
        "anomalous_price_jump", "missing_open",
    }
    assert ledger["equity_curve"][2]["nav"] == 70_000
