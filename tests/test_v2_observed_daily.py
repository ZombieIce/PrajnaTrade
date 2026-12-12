"""Daily observed replay against a synthetic external workspace and native matcher."""

import pytest
from test_v2_observed_discovery import (
    DAYS,
    ETF,
    MACOS,
    SSE,
    SZSE,
    discover_observed,
    observed_fee_schedule,
    sync_observed,
)
from test_v2_observed_discovery import observed_discovery as observed_fixture

observed_discovery = observed_fixture


@pytest.mark.isolation
@MACOS
def test_daily_money_targets_are_not_repeated_purchases_and_clear_exits_both_books(observed_discovery):
    workspace, provider = observed_discovery
    provider.market.quotes.clear()
    package = workspace / "PrajnaStrategies/monthly/strategy/decision.py"
    package.write_text(
        "from prajna_core.contracts import TargetAllocationIntent as Intent\n"
        "def decide(context, state, params):\n"
        f"    a, b = {ETF!r}, {SSE!r}\n"
        "    tickets = [Intent(weights={a: .5, b: .5}), Intent(),\n"
        "               Intent(target_amounts={a: 2510}), Intent(target_amounts={a: 2510}),\n"
        "               Intent(purpose_orders={a: {'purpose': 'swing', 'side': 'buy', 'amount': 1999}}),\n"
        "               Intent(purpose_orders={b: {'purpose': 'core', 'side': 'sell', 'amount': 1590}}),\n"
        "               Intent(target_amounts={b: 0}), Intent(clear=True)]\n"
        "    i = state or 0\n"
        "    return (tickets[i] if i < len(tickets) else Intent()), i + 1\n"
    )
    snapshot = sync_observed(workspace, provider, "monthly")["dev_snapshot_id"]
    _, report = discover_observed(workspace, "monthly", snapshot, "money")
    candidate = report["candidate"]
    assert [row["shares"] for row in candidate["equity_curve"][:9]] == [
        {ETF: a, SSE: b, SZSE: 0} for a, b in (
            (0, 0), (500, 500), (500, 500), (200, 500), (200, 500),
            (300, 500), (300, 400), (300, 0), (0, 0),
        )
    ]
    assert [row["cash"] for row in candidate["equity_curve"][:9]] == [
        10_000, 0, 0, 3000, 3000, 2000, 3000, 7000, 10_000,
    ]
    assert all(row["nav"] == 10_000 for row in candidate["equity_curve"])
    assert [a["date"] for a in candidate["order_attempts"]] == [DAYS[1], *DAYS[3:9]]
    assert all(a["batch_complete"] for a in candidate["order_attempts"])
    assert candidate["order_attempts"][2]["zero_trade_satisfied"]


@pytest.mark.isolation
@MACOS
def test_confirmed_feedback_includes_traded_and_no_trade_opens_but_not_missing_legs(observed_discovery):
    workspace, provider = observed_discovery
    package = workspace / "PrajnaStrategies/monthly/strategy/decision.py"
    package.write_text(
        "from prajna_core.contracts import TargetAllocationIntent as Intent\n"
        "def decide(context, state, params):\n"
        "    last = context.previous_order_attempted\n"
        "    if not last:\n"
        f"        return Intent(weights={{{ETF!r}: .5, {SSE!r}: .5}}), []\n"
        "    if last['date'] != context.signal_date:\n"
        "        return Intent(), state\n"
        "    snapshot = [last['date'], last['batch_complete'], dict(last['opening_prices']),\n"
        "                [fill['quantity'] for fill in last['fills']], dict(last['shares']), last['cash']]\n"
        f"    return (Intent(target_amounts={{{ETF!r}: 2000, {SSE!r}: 3000}}) if not state else Intent()), state + [snapshot]\n"
    )
    snapshot = sync_observed(workspace, provider, "monthly")["dev_snapshot_id"]
    _, report = discover_observed(workspace, "monthly", snapshot, "feedback")
    assert report["candidate_state"] == [
        [DAYS[1], False, {ETF: 20}, [200], {ETF: 200, SSE: 0, SZSE: 0}, 6000],
        [DAYS[2], True, {ETF: 10, SSE: 10}, [300], {ETF: 200, SSE: 300, SZSE: 0}, 3000],
    ]
    for account in ("candidate", "benchmark"):
        first = report[account]["order_attempts"][0]
        assert first["expired"] == {SSE: "missing_observed_bar"}
        assert first["opening_prices"] == {ETF: 20}
        assert first["shares"] == report[account]["equity_curve"][1]["shares"]
        assert first["fills"] == report[account]["fills"][:1]
        assert not first["batch_complete"]


def synthetic_panel(dates, quotes):
    from prajna_core.adapters.observed_replay import ObservedPanel

    bars = {}
    for symbol in (ETF, SSE, SZSE):
        for day in dates:
            changed = quotes.get((symbol, day), {})
            if changed is not None:
                bars[day, symbol] = {
                    "symbol": symbol, "open": 10, "close": 10, "high": 10.002, "low": 9.998, "volume": 100000,
                    "available_at": day + "T15:31:00+08:00", "availability_basis": "assumed_initial_settlement",
                    **changed,
                }
    return ObservedPanel(dates, (ETF, SSE, SZSE), bars,
                         {key: row["close"] for key, row in bars.items()},
                         {key: row["open"] for key, row in bars.items()})


def equal_weight(context, state, *, history):
    from prajna_core.contracts import TargetAllocationIntent

    return TargetAllocationIntent(weights=None if state else {ETF: .5, SSE: .5}), True


def replay_options(benchmark=None):
    return dict(decision=equal_weight if benchmark is None else None, benchmark=benchmark,
                history_counts={}, schedule={}, initial_cash=10_000, transaction_cost_bps=0, slippage_bps=0,
                trading_cost_policy=None)


@pytest.mark.isolation
@MACOS
def test_cli_batch_matches_independent_day_steps_with_missing_and_stale_legs(observed_discovery):
    from prajna_core.adapters.observed_replay import ObservedReplay
    from prajna_core.contracts import MonthlyEqualWeightBenchmark

    workspace, provider = observed_discovery
    snapshot = sync_observed(workspace, provider, "monthly")["dev_snapshot_id"]
    _, report = discover_observed(workspace, "monthly", snapshot, "daily")
    panel = synthetic_panel(DAYS[:14], provider.market.quotes)
    for account, benchmark in (("candidate", None), ("benchmark", MonthlyEqualWeightBenchmark(constituents=[ETF, SSE]))):
        replay = ObservedReplay(panel, **replay_options(benchmark))
        steps = [replay.step() for _ in panel.dates]
        assert [point["equity"] for point in steps] == report[account]["equity_curve"]
        assert [point["attempt"] for point in steps if point["attempt"]] == report[account]["order_attempts"]
        assert [point["signal"] for point in steps if point["signal"]] == report[account]["signals"]
        assert steps[7]["equity"]["nav"] is not None and steps[8]["equity"]["nav"] is None
        assert replay.result()["metrics"] == report[account]["metrics"]
        with pytest.raises(StopIteration):
            replay.step()


@pytest.mark.parametrize("timely", [True, False])
def test_authorized_prefix_only_seeds_a_fresh_account_from_last_timely_close(timely):
    from prajna_core.adapters.observed_replay import ObservedReplay, run_observed
    from prajna_core.contracts import MonthlyEqualWeightBenchmark

    late = {(symbol, DAYS[1]): {"available_at": DAYS[1] + "T15:32:00+08:00"}
            for symbol in (ETF, SSE, SZSE)}
    panel = synthetic_panel(DAYS[:6], {} if timely else late)
    for benchmark in (None, MonthlyEqualWeightBenchmark(constituents=[ETF, SSE])):
        kwargs = {**replay_options(benchmark), "score_start": DAYS[2]}
        result = run_observed(panel, **kwargs)
        assert [point["date"] for point in result["equity_curve"]] == DAYS[2:6]
        assert result["equity_curve"][0]["cash"] == (0 if timely else 10_000)
        assert [fill["date"] for fill in result["fills"]] == [DAYS[2] if timely else DAYS[3]] * 2
        assert len(result["signals"]) == 1
        assert result["signals"][0]["date"] == (DAYS[1] if timely else DAYS[2])
        serial = ObservedReplay(panel, **kwargs)
        with pytest.raises(ValueError, match="not finished"):
            serial.result()
        for day in DAYS[2:6]:
            assert serial.step()["date"] == day
        assert serial.result() == result


def test_interrupted_daily_step_is_not_a_normal_expiry_or_a_complete_result():
    from prajna_core.adapters.observed_replay import ObservedReplay, run_observed

    panel = synthetic_panel(DAYS[:4], {(SSE, DAYS[1]): None})

    def interrupted(context, state, *, history):
        if context.previous_order_attempted:
            raise RuntimeError("synthetic interruption")
        return equal_weight(context, state, history=history)

    options = replay_options()
    replay = ObservedReplay(panel, **{**options, "decision": interrupted})
    replay.step()
    with pytest.raises(RuntimeError, match="synthetic interruption"):
        replay.step()
    with pytest.raises(ValueError, match="interrupted"):
        replay.step()
    with pytest.raises(ValueError, match="not finished"):
        replay.result()
    normal = run_observed(panel, **options)
    assert normal["metrics"]["complete_interval"]
    assert normal["order_attempts"][0]["expired"] == {SSE: "missing_observed_bar"}
    assert len(normal["fills"]) == 1
    assert normal == run_observed(panel, **options)


def test_observed_lot_execution_version_and_amount_diagnostics():
    from prajna_core.adapters.observed_replay import run_observed
    from prajna_core.contracts import TargetAllocationIntent

    def sized(context, state, *, history):
        if state is None:
            return TargetAllocationIntent(target_amounts={ETF: 2500, SSE: 990}), True
        return TargetAllocationIntent(), state

    panel = synthetic_panel(DAYS[:3], {})
    options = {**replay_options(), "decision": sized, "slippage_bps": 10, "transaction_cost_bps": 20}
    result = run_observed(panel, **options)
    assert result["execution_version"] == "observed-open-lot-v2"
    first, = result["order_attempts"]
    assert first["batch_complete"] and first["opening_prices"] == {ETF: 10, SSE: 10}
    assert first["shares"] == {ETF: 200, SSE: 0, SZSE: 0}
    assert first["cash"] == pytest.approx(7993.996)
    assert first["fills"][0]["fee"] == pytest.approx(4.004)
    assert result["equity_curve"][1]["nav"] == pytest.approx(9993.996)


def test_daily_replay_rejects_unknown_benchmark_or_money_target_instead_of_holding():
    from prajna_core.adapters.observed_replay import run_observed
    from prajna_core.contracts import TargetAllocationIntent

    panel = synthetic_panel(DAYS[:3], {})
    with pytest.raises(ValueError, match="outside"):
        run_observed(panel, **replay_options("unlisted"))

    def unknown(context, state, *, history):
        return TargetAllocationIntent(target_amounts={"unlisted": 1000}), state

    with pytest.raises(ValueError, match="outside"):
        run_observed(panel, **{**replay_options(), "decision": unknown})


@pytest.mark.isolation
@MACOS
def test_fixed_buy_budgets_settle_against_original_lots_not_scaled_cash(observed_discovery):
    workspace, provider = observed_discovery
    provider.market.quotes.clear()
    package = workspace / "PrajnaStrategies/monthly/strategy/decision.py"
    package.write_text(
        "from prajna_core.contracts import TargetAllocationIntent as Intent\n"
        "def decide(context, state, params):\n"
        "    if state is None:\n"
        f"        budgets = {{{ETF!r}: 5000, {SSE!r}: 5000}}\n"
        "        return Intent(weights={'CASH': 1}, fixed_amounts=budgets), {}\n"
        "    return Intent(), {'anchor': context.rebalance_anchor_date}\n"
    )
    snapshot = sync_observed(workspace, provider, "monthly")["dev_snapshot_id"]
    for cash, allocation, shares, balance, complete in (
        (1500, 750, 0, 1500, False), (2500, 1250, 100, 500, False), (10000, 5000, 500, 0, True),
    ):
        _, report = discover_observed(workspace, "monthly", snapshot, f"fixed{cash}", initial_cash=cash)
        attempt, = report["candidate"]["order_attempts"]
        assert attempt["batch_complete"] is complete
        assert not attempt["zero_trade_satisfied"]
        assert report["candidate_state"]["anchor"] == (DAYS[0] if complete else None)
        assert attempt["cash"] == balance
        assert attempt["shares"] == {ETF: shares, SSE: shares, SZSE: 0}
        assert {order["symbol"] for order in attempt["lot_orders"]} == {ETF, SSE}
        for order in attempt["lot_orders"]:
            assert order["target_amount"] == 5000
            assert order["allocated_amount"] == allocation
            assert order["target_executable_quantity"] == 500
            assert order["actual_filled_quantity"] == shares
            assert order["shortfall_lots"] == (500 - shares) / 100
            assert order["reason"] == (None if complete else "cash_constrained")


def test_fixed_budget_at_zero_cash_distinguishes_fee_inclusive_lots_from_residue():
    from prajna_core.adapters.observed_replay import run_observed
    from prajna_core.contracts import TargetAllocationIntent

    def buy(context, state, *, history):
        # At 10 plus 10 bps slippage and a minimum fee of 5, one lot costs 1006.
        budget = (1006, 1006, 1005)[state or 0]
        return TargetAllocationIntent(weights={"CASH": 1}, fixed_amounts={ETF: budget}), (state or 0) + 1

    options = {
        **replay_options(), "decision": buy, "initial_cash": 1006,
        "slippage_bps": 10, "trading_cost_policy": observed_fee_schedule(5),
    }
    result = run_observed(synthetic_panel(DAYS[:4], {}), **options)
    first, unfunded, residue = result["order_attempts"]
    assert first["batch_complete"] and first["cash"] == pytest.approx(0)
    assert first["fills"][0]["fee"] == 5
    assert not unfunded["batch_complete"] and not unfunded["zero_trade_satisfied"]
    order, = unfunded["lot_orders"]
    assert order["reason"] == "cash_constrained" and order["shortfall_lots"] == 1
    assert order["target_amount"] == 1006 and order["allocated_amount"] == pytest.approx(0)
    assert residue["batch_complete"] and residue["zero_trade_satisfied"]
    assert residue["lot_orders"][0]["target_executable_quantity"] == 0
    assert residue["lot_orders"][0]["reason"] == "lot_rounding_residual"
    assert residue["shares"][ETF] == 100
    assert result["metrics"]["complete_interval"]


def test_shadow_without_prior_close_admission_starts_flat_on_both_sides():
    from prajna_core.adapters.observed_replay import ObservedReplay
    from prajna_core.contracts import MonthlyEqualWeightBenchmark

    panel = synthetic_panel(DAYS[:3], {})
    for benchmark in (None, MonthlyEqualWeightBenchmark(constituents=[ETF, SSE])):
        account = ObservedReplay(panel, **replay_options(benchmark), score_start=DAYS[1],
                                 prior_authorized=False, open_ended=True)
        start = account.step()
        assert start["attempt"] is None and start["equity"]["cash"] == 10000
        assert start["signal"]["date"] == DAYS[1] and start["signal"]["execution_date"] is None
        assert account.step()["attempt"]["signal_date"] == DAYS[1]
