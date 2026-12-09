"""Synthetic cases; frozen V1 fixtures execute their original assertions."""

import json
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

import test_actual_open_cli as actual
import test_open_lot_settlement_cli as lots
import test_stateful_rebalance_cli as stateful
import test_stock_dividend_account_cli as dividends
import test_stock_income_cli as income
import test_suspended_corporate_actions_cli as actions
import test_suspended_valuation_cli as valuation

from prajnatrade.dividend_facts import normalized_amount
from prajnatrade.snapshot_baseline import run_partition_strategy

A, B, C, *_ = actual.SYMBOLS
STOCK, OTHER = "600001", "000001"
CASH = stateful.CASH


@dataclass(frozen=True)
class Case:
    branch: str
    name: str
    source: str
    data: dict
    baseline: dict
    intents: dict
    fee_bps: float = 0
    slippage_bps: float = 0
    whole_lots: bool = False
    native_actions: list = field(default_factory=list)
    market: str = "cn_etf"

    def __post_init__(self):
        if self.whole_lots and self.market not in {"cn_etf", "cn_stock"}:
            raise ValueError("This audit only applies 100-share lots to A-share markets")


def _weights(**targets):
    return {"weights": targets}


def _amounts(*orders):
    return {"amounts": orders}


def _capture_partition(test):
    captured = []

    def observe(data, *args, **kwargs):
        baseline = run_partition_strategy(data, *args, **kwargs)
        captured.append((data, baseline))
        return baseline

    with patch.object(stateful, "run_partition_strategy", observe):
        test()
    (result,) = captured
    return result


def _capture_cli(root, test, *args):
    """Observe input snapshots and public Discovery receipts, not internal accounting."""
    snapshots, campaigns, results = {}, {}, {}

    def wrap(original):
        def observe(*command, **kwargs):
            result = original(*command, **kwargs)
            if result.returncode != 0:
                return result
            match command[:2]:
                case ("snapshot", "seal"):
                    response = json.loads(result.stdout)
                    source = Path(command[command.index("--input") + 1])
                    snapshots[response["snapshot_id"]] = (source.name, json.loads(source.read_text()))
                case ("campaign", "create"):
                    response = json.loads(result.stdout)
                    campaigns[response["campaign_id"]] = command[command.index("--snapshot-id") + 1]
                case ("experiment", "submit"):
                    response = json.loads(result.stdout)
                    if "discovery" in response:
                        name, payload = snapshots[campaigns[response["campaign_id"]]]
                        results.setdefault(name, []).append((payload, response["discovery"]))
            return result
        return observe

    root.mkdir(parents=True)
    with ExitStack() as stack:
        for module in (actual, valuation, actions, dividends, income):
            stack.enter_context(patch.object(module, "cli", wrap(module.cli)))
        test(root, *args)
    return results


def _action_rows(payload):
    return [
        {
            "symbol": row["symbol"],
            "event_id": f"fixture-{index}",
            "kind": "split" if row["type"] == "share_adjustment" else "cash_dividend",
            "ex_date": row["date"],
            "available_at": row["available_at"],
            "record_date": row.get("record_date"),
            "cash_per_share": row.get("cash_per_share"),
            "pay_date": row.get("pay_date"),
            "ratio": row.get("ratio"),
            "sequence": row.get("sequence"),
            "terms_evidence": row.get("terms_evidence"),
        }
        for index, row in enumerate(payload["corporate_actions"])
    ]


def _stock_action(row, *, revision_id="original"):
    return {
        "symbol": row["symbol"], "event_id": row["event_id"], "kind": "cash_dividend",
        "revision_id": revision_id,
        "ex_date": row["ex_date"], "available_at": row["available_at"],
        "record_date": row["record_date"], "pay_date": row["pay_date"],
        "cash_per_share": normalized_amount(row),
    }


def _momentum_intent(data):
    # Isolate the fixture's opening trade; later repeated momentum targets
    # produce no fills in the reference corporate-action and suspension cases.
    return {data["calendar"][2]["date"]: _weights(**{A: 1.0})}


def build_cases(root):
    case = "normal-daily-cn-etf"
    days = ["2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02"]
    data = stateful.make_bars_and_derived(days)
    targets = {days[0]: {A: 0.2}, days[1]: {B: 0.3}, days[2]: {A: 0.1, B: 0.3}}

    def daily(history, state):
        weights = targets.get(history["date"].iloc[-1])
        return {**weights, CASH: 1 - sum(weights.values())} if weights is not None else None

    def etf_run(data, strategy, *, cash=10000, execution="actual-open-v1", **kwargs):
        return run_partition_strategy(
            data, "fixture", "fixture", strategy, partition_name="discovery",
            initial_cash=cash, transaction_cost_bps=kwargs.pop("fee_bps", 0),
            slippage_bps=kwargs.pop("slippage_bps", 0), signal_window_sessions=1,
            execution_rule_version=execution, **kwargs,
        )

    normal_baseline = etf_run(data, daily)
    yield Case(case, case, "daily fixed-weight synthetic cn_etf", data, normal_baseline,
               {day: {"weights": weights} for day, weights in targets.items()})

    partial = _capture_cli(
        root / "partial-open", actual.test_normal_open_and_resumed_halt_fill_identically_at_the_actual_open,
    )
    for name in ("normal", "resumed", "changed-close"):
        data, baseline = partial[f"{name}-input.json"][0]
        yield Case(
            "partial-halt-open", name, "test_actual_open_cli.py:1151", data, baseline,
            {data["calendar"][0]["date"]: {"weights": dict.fromkeys(actual.SYMBOLS, 0.2)}},
            fee_bps=5,
        )

    for name, source, test in (
        ("confirmed", "test_suspended_valuation_cli.py:134",
         valuation.test_core_zero_cost_carry_forward_valuation_drawdown_and_policy_freeze),
        ("missing-close", "test_suspended_valuation_cli.py:692",
         valuation.test_gap_missing_authorized_prior_close_and_recovery),
        ("missing-row-evidence", "test_suspended_valuation_cli.py:745",
         valuation.test_gap_unexplained_late_notice_and_conflicting_evidence),
    ):
        args = ("unknown", "unknown_trading_status") if name == "missing-row-evidence" else ()
        results = _capture_cli(root / name, test, *args)
        data, baseline = next(iter(results.values()))[0]
        yield Case("suspended-holding", name, source, data, baseline, _momentum_intent(data))

    lots.test_match_open_lot_day_proportional_allocation_and_fee_cap()
    lots.test_match_open_lot_day_unknown_equity_and_unfilled_sell_no_buying_power()
    lot_data = stateful.make_bars_and_derived(days)
    fixed = {days[0]: {C: 3200.0}, days[1]: {A: 10050.0, B: 10050.0}}

    def lot_strategy(history, state):
        key = state["signal_date"]
        if key in fixed:
            return {"weights": {C: 0.0, CASH: 1.0}, "fixed_amounts": fixed[key]}
        return None

    lot_intents = {
        days[0]: _amounts((C, 3200)),
        days[1]: {**_weights(**{C: 0.0}), **_amounts((A, 10050), (B, 10050))},
    }
    yield Case(
        "a-share-whole-lot", "sell-funds-two-buys", "test_open_lot_settlement_cli.py:190",
        lot_data, etf_run(lot_data, lot_strategy, cash=12000, execution="actual-open-lot-v1",
                          fee_bps=10, slippage_bps=10),
        lot_intents, fee_bps=10, slippage_bps=10, whole_lots=True,
    )

    dividend_data = stateful.make_bars_and_derived(days)
    dividend_data["corporate_actions"] = [{
        "date": days[2], "symbol": A, "type": "cash_dividend",
        "cash_per_share": 0.2, "pay_date": days[3],
        "available_at": f"{days[1]}T15:00:00+08:00", "terms_evidence": "synthetic issuer",
        "availability_evidence": "synthetic release schedule",
    }]
    for row in dividend_data["raw_bars"]:
        if row["symbol"] == A and row["date"] >= days[2]:
            row.update(open=9.8, high=9.8, low=9.8, close=9.8)

    def buy_and_hold(history, state):
        return {A: 1.0} if history["date"].iloc[-1] == days[0] else None

    yield Case(
        "cash-dividend", "known-ex-date-and-pay-date", "synthetic declared-terms control",
        dividend_data, etf_run(dividend_data, buy_and_hold, cash=1000),
        {days[0]: _weights(**{A: 1.0})}, native_actions=_action_rows(dividend_data),
    )

    result = _capture_cli(
        root / "stock-dividend", dividends.test_record_date_dividend_funds_reinvestment_only_after_receipt,
    )
    data, baseline = result["stock.json"][0]
    # Submit all terms as supplied, including the missing payment date; do not
    # backdate the later correction to make the comparator's input valid.
    original, _, correction, *_ = data["dividend_facts"]
    stock_action = [_stock_action(original), _stock_action(correction, revision_id="correction")]
    yield Case(
        "cash-dividend", "reinvestment-after-payment", "test_stock_dividend_account_cli.py:15",
        data, baseline, {
            "2099-01-01": _amounts((STOCK, 2000)), "2099-01-02": _amounts((STOCK, -200)),
            "2099-01-07": _amounts((OTHER, 500)),
        }, whole_lots=True, native_actions=stock_action, market="cn_stock",
    )

    data, baseline = _capture_partition(
        stateful.test_anchor_not_advanced_on_cash_constrained_suspended_partial_and_no_auto_resend,
    )
    yield Case(
        "partial-basket", "cash-shortfall-suspension-no-resend", "test_stateful_rebalance_cli.py:318",
        data, baseline, {
            "2024-01-30": _weights(**{A: 0.20}),
            "2024-01-31": {**_weights(**{A: 0.20}), **_amounts((B, 20000))},
            "2024-02-01": _weights(**{A: 0.30, B: 0.30}),
        }, whole_lots=True,
    )

    suspended = stateful.make_bars_and_derived(days, suspended_days={(days[2], A): True})
    halted = {
        days[0]: {"weights": {A: 1.0}},
        days[1]: {"weights": {A: 0, CASH: 1.0}, "fixed_amounts": {B: 5000}},
    }

    def hot(history, state):
        return halted.get(state["signal_date"])
    yield Case(
        "partial-basket", "unfilled-sell-zero-funding", "test_open_lot_settlement_cli.py:488",
        suspended, etf_run(suspended, hot, cash=5000, execution="actual-open-lot-v1"),
        {days[0]: _weights(**{A: 1.0}), days[1]: {**_weights(**{A: 0}), **_amounts((B, 5000))}},
        whole_lots=True,
    )

    data, baseline = _capture_partition(
        stateful.test_discovery_stateful_rebalance_anchors_zero_trade_and_deferral,
    )
    common = {
        "2024-01-30": _weights(**{A: 0.2}), "2024-01-31": _weights(**{A: 0.2}),
        "2024-02-05": _weights(**{B: 0.2}),
    }
    # Same fixture, two probes: explicitly request the 205-share zero-trade
    # control; for the timing probe request the scheduled (not deferred) date.
    yield Case("partial-basket", "genuine-zero-trade", "test_stateful_rebalance_cli.py:217",
               data, baseline, {**common, "2024-02-02": _weights(**{A: 0.205})}, whole_lots=True)
    yield Case("late-after-close", "same-month-recovery", "test_stateful_rebalance_cli.py:217",
               data, baseline, {**common, "2024-02-01": _weights(**{A: 0.205}),
                                "2024-03-01": _weights(**{A: 0.205})}, whole_lots=True)
    data, baseline = _capture_partition(
        stateful.test_monthly_deferral_non_scheduled_day_and_month_end_not_executed,
    )
    yield Case("late-after-close", "month-rollover", "test_stateful_rebalance_cli.py:792",
               data, baseline, {"2024-03-01": _weights(**{A: 0.2})}, whole_lots=True)

    late = stateful.make_bars_and_derived(days, late_close_days={days[1]})
    live_intents = {days[0]: {A: 0.2}, days[1]: {B: 0.3}, days[2]: {A: 0.3}}

    def cutoff_strategy(history, state):
        weights = live_intents.get(state["signal_date"])
        return {**weights, CASH: 1 - sum(weights.values())} if weights is not None else None

    yield Case(
        "late-after-close", "effective-fill-survives-pause",
        "test_decision_timing_observations_cli.py:246,628 (short synthetic replay)",
        late, etf_run(
            late, cutoff_strategy, execution="actual-open-lot-v1",
            decision_policy=stateful.normalize_decision_policy(stateful.AFTER_CLOSE_COMMON_POLICY),
            valuation_policy_version=stateful.CARRY_FORWARD_SUSPENDED_VALUATION,
        ),
        {day: {"weights": weights} for day, weights in live_intents.items()}, whole_lots=True,
    )

    for name, test, args in (
        ("dividend-resumption", actions.test_ex_dividend_and_payment_during_suspension_and_resumption, ()),
        ("sequencing", actions.test_same_day_sequenced_actions_follow_evidenced_order_and_unsequenced_fails_closed, ()),
        ("missing-terms", actions.test_insufficient_synthetic_corporate_action_terms_fail_closed,
         ("missing-pay-date", {"action_type": "cash_dividend", "cash_per_share": 0.20, "pay_date": None},
          "cash_dividend_terms_unknown")),
    ):
        for fixture, matches in _capture_cli(root / name, test, *args).items():
            data, baseline = matches[0]
            yield Case(
                "corporate-action-suspension", fixture.removesuffix("-input.json").removesuffix(".json"),
                f"test_suspended_corporate_actions_cli.py:{test.__code__.co_firstlineno}",
                data, baseline, _momentum_intent(data), native_actions=_action_rows(data),
            )

    results = _capture_cli(root / "disposal", income.test_actual_lot_tax_and_external_flows_reconcile)
    data, baseline = results["stock.json"][0]
    dates = [row["date"] for row in data["calendar"]]
    original, _, correction = data["dividend_facts"]
    stock_action = [
        _stock_action(original),
        {
            **_stock_action(correction, revision_id="correction"),
            "unsupported_revision": "Post-payment corrections require an explicit forward event",
        },
    ]
    yield Case(
        "dividend-disposal-tax", "holding-period-lots", "test_stock_income_cli.py:16", data, baseline, {
            dates[0]: _amounts((STOCK, 1000)), dates[1]: _amounts((STOCK, 1000)),
            dates[4]: _amounts((STOCK, -1000), (OTHER, 500)),
            dates[5]: _amounts((STOCK, -1000)),
        }, whole_lots=True, native_actions=stock_action, market="cn_stock",
    )
