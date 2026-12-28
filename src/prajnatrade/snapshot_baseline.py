"""Point-in-time Discovery accounting shared by the candidate and benchmark.

``next-open-v1`` (the default) and ``retry-initial-v1`` keep the legacy
all-or-nothing basket attempt at the next session's open.  ``actual-open-v1``
matches every required symbol separately at the sealed actual unadjusted daily
open under a retrospective rule: no open's publication time gates an order that
was effective before the open.  A symbol without an executable open is recorded
unfilled with its sealed-row reason.  Sells match before buys in frozen symbol
order and buys are funded from initial cash plus realized sell net.  A held
symbol without a trustworthy open makes that day's total equity basis
unknowable, so equity-dependent orders are unfilled with
``equity_basis_unknown`` (ADR 0002). Explicit exits still sell in full, and a
single 100% target can buy with the cash available after those exits. An entry
basket with no holdings still fills its priced symbols per symbol. The rule
never retries automatically.
"""

from __future__ import annotations

import json
import math
from bisect import bisect_left
from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, time
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from prajnatrade.asset_class import ETF, asset_class
from prajnatrade.backtest import (
    Strategy,
    _rebalance_at_open,
    _validate_weights,
    equal_weight_buy_and_hold,
)
from prajnatrade.data import ETF_SYMBOLS
from prajnatrade.decision_window import (
    advance_rebalance_anchor,
    build_strategy_state,
    close_expired_deferral,
    close_month_end_deferral,
    compute_prior_close_weights,
    consume_monthly_deferral,
    maybe_trigger_monthly_deferral,
    parse_strategy_output,
    scheduled_monthly_session,
    select_common_observations,
    select_daily_stock_observations,
    strategy_intent_fields,
)
from prajnatrade.dividend_facts import for_decision as dividend_facts_for_decision
from prajnatrade.lot_execution import (
    StockLots,
    classify_unfilled_reason,
    match_open_lot_day,
)
from prajnatrade.snapshot import read_discovery
from prajnatrade.stock_dividends import dividend_cutoff, settle_stock_dividends
from prajnatrade.stock_income import (
    EXTERNAL_CASH_FLOWS,
    CashFlowShortfall,
    cash_flow_day,
    investment_day,
    reserve_sale_tax,
    settle_dividend_tax,
    tax_enabled,
)
from prajnatrade.trading_status import (
    ACTUAL_OPEN_LOT_RULES as ACTUAL_OPEN_LOT_RULES,
)
from prajnatrade.trading_status import (
    ACTUAL_OPEN_RULES as ACTUAL_OPEN_RULES,
)
from prajnatrade.trading_status import (
    CARRY_FORWARD_SUSPENDED_VALUATION as CARRY_FORWARD_SUSPENDED_VALUATION,
)
from prajnatrade.trading_status import (
    CN_TZ as CN_TZ,
)
from prajnatrade.trading_status import (
    EXECUTION_PRICE_BASIS as EXECUTION_PRICE_BASIS,
)
from prajnatrade.trading_status import (
    EXECUTION_RULE_VERSIONS as EXECUTION_RULE_VERSIONS,
)
from prajnatrade.trading_status import (
    NEXT_OPEN_RULES as NEXT_OPEN_RULES,
)
from prajnatrade.trading_status import (
    RETRY_INITIAL_RULES as RETRY_INITIAL_RULES,
)
from prajnatrade.trading_status import (
    STRICT_CLOSE_VALUATION as STRICT_CLOSE_VALUATION,
)
from prajnatrade.trading_status import (
    VALUATION_POLICY_VERSIONS as VALUATION_POLICY_VERSIONS,
)
from prajnatrade.trading_status import (
    halt_covers_session,
)
from prajnatrade.trading_status import (
    valuation_policy_version as valuation_policy_version,
)
from prajnatrade.valuation import (
    CarryState,
    classify_no_trade_for_valuation,
    close_available,
    value_carry_forward_session,
)

_CN_TZ = CN_TZ  # backward-compatible private alias
_TARGET_WEIGHTS = {symbol: 1.0 / len(ETF_SYMBOLS) for symbol in ETF_SYMBOLS}
_EPSILON = 1e-12


class PluginProgress:
    """Isolate plugin-owned JSON state and undelivered execution feedback."""

    def __init__(self, persisted: Mapping[str, Any] | None = None) -> None:
        persisted = persisted or {}
        self.enabled = "plugin_state" in persisted
        self.state = deepcopy(persisted.get("plugin_state", {}))
        self.settlements = deepcopy(persisted.get("plugin_settlements", []))

    def context(self, state: dict[str, Any]) -> None:
        state["plugin_state"] = deepcopy(self.state)
        state["settlements"] = deepcopy(self.settlements)

    def record(self, attempt: Mapping[str, Any], fills: Sequence[Mapping[str, Any]]) -> None:
        self.settlements.append(deepcopy({"attempt": dict(attempt), "fills": list(fills)}))

    def accept(self, output: Any) -> None:
        if isinstance(output, Mapping) and "plugin_state" in output:
            value = output["plugin_state"]
            if not isinstance(value, dict):
                raise ValueError("plugin_state must be a JSON object.")

            def validate(item: Any) -> None:
                if isinstance(item, dict):
                    if not all(isinstance(key, str) for key in item):
                        raise ValueError("plugin_state keys must be strings.")
                    for child in item.values():
                        validate(child)
                elif isinstance(item, list):
                    for child in item:
                        validate(child)
                elif item is not None and type(item) not in (str, bool, int, float):
                    raise ValueError("plugin_state must contain only JSON values.")

            validate(value)
            self.state = json.loads(json.dumps(value, allow_nan=False))
            self.enabled = True
            self.settlements = []
        elif not self.enabled:
            self.settlements = []

    def persisted(self) -> dict[str, Any]:
        if not self.enabled:
            return {}
        return {
            "plugin_state": deepcopy(self.state),
            "plugin_settlements": deepcopy(self.settlements),
        }


def run_discovery_strategy(
    data: dict[str, list[dict]],
    snapshot_id: str,
    partition_content_hash: str,
    strategy: Strategy,
    *,
    data_kind: str = "synthetic",
    signal_window_sessions: int,
    initial_cash: float = 100_000.0,
    transaction_cost_bps: float = 5.0,
    slippage_bps: float = 0.0,
    execution_rule_version: str = NEXT_OPEN_RULES,
    valuation_policy_version: str = STRICT_CLOSE_VALUATION,
    lot_sizes: Mapping[str, int] | None = None,
    symbol_order: Sequence[str] | None = None,
    trading_cost_policy: Mapping[str, Any] | None = None,
    history_requirements: list[dict] | None = None,
    scoring_start: str | None = None,
    prior_history: tuple[list[str], list[dict]] | None = None,
    decision_policy: Mapping[str, Any] | None = None,
    schema_version: int | None = None,
    stock_pool: Mapping[str, Any] | None = None,
    opening_account: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run a strategy with point-in-time signals and formal Discovery accounting."""
    return run_partition_strategy(
        data,
        snapshot_id,
        partition_content_hash,
        strategy,
        partition_name="discovery",
        data_kind=data_kind,
        signal_window_sessions=signal_window_sessions,
        prior_history=prior_history,
        initial_cash=initial_cash,
        transaction_cost_bps=transaction_cost_bps,
        slippage_bps=slippage_bps,
        execution_rule_version=execution_rule_version,
        valuation_policy_version=valuation_policy_version,
        lot_sizes=lot_sizes,
        symbol_order=symbol_order,
        trading_cost_policy=trading_cost_policy,
        history_requirements=history_requirements,
        scoring_start=scoring_start,
        decision_policy=decision_policy,
        schema_version=schema_version,
        stock_pool=stock_pool,
        opening_account=opening_account,
    )


def first_open_history(
    decision_date: str,
    prior_history: tuple[list[str], list[dict]] | None,
    history_requirements: list[dict],
) -> dict[str, Any]:
    """Assess required inputs for an open without opening its partition."""
    sessions, derived = _authorized_history([decision_date], prior_history)
    readiness, _, _ = _history_at_open(sessions, derived, decision_date, history_requirements)
    return readiness


def first_ready_open(
    data: dict[str, list[dict]],
    *,
    history_requirements: list[dict],
    prior_history: tuple[list[str], list[dict]] | None = None,
    scoring_start: str | None = None,
    symbols: Sequence[str] = ETF_SYMBOLS,
) -> str | None:
    """Find the first open whose completed history satisfies the requirements."""
    sessions = sorted({row["date"] for row in data["calendar"]})
    history_sessions, history_derived = _authorized_history(sessions, prior_history)
    history_derived.update(_index_rows(data["derived"], "derived"))
    for day in sessions:
        if scoring_start is None or day >= scoring_start:
            readiness, _, _ = _history_at_open(
                history_sessions, history_derived, day, history_requirements, symbols=symbols,
            )
            if readiness["ready"]:
                return day
    return None


def _record_personal_economic_gaps(day, symbols, raw_bars, shares, unresolved_actions, phase):
    for symbol in symbols:
        if shares[symbol] <= _EPSILON:
            continue
        row = raw_bars.get((day, symbol)) or {}
        for reason in row.get(phase, []):
            issue = {"date": day, "reason": reason}
            if issue not in unresolved_actions[symbol]:
                unresolved_actions[symbol].append(issue)


def run_partition_strategy(
    data: dict[str, list[dict]],
    snapshot_id: str,
    partition_content_hash: str,
    strategy: Strategy,
    *,
    partition_name: str,
    data_kind: str = "synthetic",
    signal_window_sessions: int,
    prior_history: tuple[list[str], list[dict]] | None = None,
    initial_cash: float = 100_000.0,
    transaction_cost_bps: float = 5.0,
    slippage_bps: float = 0.0,
    execution_rule_version: str = NEXT_OPEN_RULES,
    valuation_policy_version: str = STRICT_CLOSE_VALUATION,
    lot_sizes: Mapping[str, int] | None = None,
    symbol_order: Sequence[str] | None = None,
    trading_cost_policy: Mapping[str, Any] | None = None,
    history_requirements: list[dict] | None = None,
    scoring_start: str | None = None,
    decision_policy: Mapping[str, Any] | None = None,
    schema_version: int | None = None,
    stock_pool: Mapping[str, Any] | None = None,
    opening_account: dict[str, Any] | None = None,
    personal_history: bool = False,
    daily_stock_selection: bool = False,
) -> dict[str, Any]:
    """Run a strategy over one sealed partition with formal accounting.

    With declared history requirements, signals can use completed observations
    from authorized earlier sessions at each scoring open. Accounting starts from
    initial cash and empty holdings on the scoring start. The strategy receives
    the union of selected observations and per-indicator dates in
    ``state["history_windows"]``. Legacy runs keep their partition-close signals
    and next-open execution.
    """
    _validate_parameters(
        1.0 if opening_account is not None and initial_cash == 0 else initial_cash,
        transaction_cost_bps, slippage_bps,
    )
    if execution_rule_version not in EXECUTION_RULE_VERSIONS:
        raise ValueError(f"Unknown execution rules version: {execution_rule_version!r}.")
    if valuation_policy_version not in VALUATION_POLICY_VERSIONS:
        raise ValueError(f"Unknown valuation policy version: {valuation_policy_version!r}.")
    if signal_window_sessions <= 0:
        raise ValueError("signal_window_sessions must be positive.")
    if not isinstance(partition_name, str) or not partition_name.strip():
        raise ValueError("partition_name must be a nonempty string.")
    symbols = ETF_SYMBOLS
    if daily_stock_selection and not personal_history:
        raise ValueError("Daily stock selection is only for personal historical stock research.")
    if personal_history:
        if (partition_name != "personal-history" or stock_pool is None or asset_class(stock_pool) == ETF
                or decision_policy is None or opening_account is not None
                or prior_history is not None or valuation_policy_version != (
                    CARRY_FORWARD_SUSPENDED_VALUATION if daily_stock_selection else STRICT_CLOSE_VALUATION
                )
                or execution_rule_version != ACTUAL_OPEN_LOT_RULES):
            raise ValueError("Personal stock history requires a separate after-close retrospective replay.")
    elif partition_name == "personal-history":
        raise ValueError("Personal stock history requires an explicit research view.")
    if stock_pool is not None:
        if (
            partition_name not in ({"personal-history"} if personal_history else {"discovery"})
            or data_kind not in {"synthetic", "real"}
            or execution_rule_version != ACTUAL_OPEN_LOT_RULES
            or stock_pool["execution_policy"] != execution_rule_version
            or (valuation_policy_version != STRICT_CLOSE_VALUATION and asset_class(stock_pool) != ETF
                    and not daily_stock_selection)
        ):
            raise ValueError("Stock pools require Discovery with actual-open lots and strict-close valuation.")
        stock_lots = {security["symbol"]: security["lot_size"] for security in stock_pool["securities"]}
        symbols = tuple(stock_lots)
        if tuple(symbol_order or ()) != symbols or lot_sizes != stock_lots:
            raise ValueError("Execution symbol order and lots must match the frozen stock pool.")
        for kind in ("raw_bars", "derived", "corporate_actions", "dividend_facts"):
            for row in data.get(kind, []):
                if row["symbol"] not in stock_lots:
                    raise ValueError(f"{kind} symbol {row['symbol']} is outside the pool.")
    resolved_schema_version = (
        schema_version
        if schema_version is not None
        else (
            data.get("schema_version")
            if isinstance(data.get("schema_version"), int)
            and not isinstance(data.get("schema_version"), bool)
            else None
        )
    )
    sessions = sorted({row["date"] for row in data["calendar"]})
    if not sessions:
        raise ValueError(f"The {partition_name} partition has no trading sessions.")

    raw_bars = _index_rows(data["raw_bars"], "raw_bars")
    raw_scope_start = min((day for day, _ in raw_bars), default=None) if daily_stock_selection else None
    derived = _index_rows(data["derived"], "derived")
    if history_requirements is None:
        if scoring_start is not None:
            raise ValueError("scoring_start requires history_requirements.")
        prior_sessions, prior_rows = prior_history if prior_history is not None else ([], [])
        history_sessions = sorted({
            *(day for day in prior_sessions if day < sessions[0]),
            *sessions,
        })
        history_derived = _index_rows(list(prior_rows), "derived")
    else:
        history_sessions, history_derived = _authorized_history(sessions, prior_history)
        if scoring_start is not None:
            if scoring_start not in sessions:
                raise ValueError("scoring_start must be a trading session in the partition.")
            sessions = sessions[sessions.index(scoring_start):]
    history_derived.update(derived)
    positions = {day: index for index, day in enumerate(history_sessions)}

    actions = _index_actions(data["corporate_actions"])
    shares = {symbol: 0.0 for symbol in symbols}
    stock_lots = StockLots(symbols) if stock_pool is not None else None
    stock_closes: dict[str, dict[str, float]] = {}
    income_enabled = tax_enabled(stock_pool)
    record_lots: dict[str, dict] = {}
    account_flows: dict = {}
    investment: dict = {}
    flows_by_day: dict[str, list] = {}
    if income_enabled:
        for flow in data.get(EXTERNAL_CASH_FLOWS, []):
            flows_by_day.setdefault(flow["date"], []).append(flow)
    stock_dividends = (
        settle_stock_dividends(sessions[0], [], [], {}, [])[1] if stock_lots is not None else {}
    )
    dividend_gaps: list[dict] = []
    cash_flow_gaps: list[dict] = []
    cash = float(initial_cash)
    receivables: list[dict[str, Any]] = []
    opening_equity: float | None = cash
    opening_options = {
        "security_classes": ("ETF",) if stock_pool is not None and asset_class(stock_pool) == ETF else ("A_share",),
    }
    opening_gaps: list[dict] = []
    if opening_account is not None:
        from prajnatrade.opening_account import opening_record_lots, opening_stock_balances

        if (
            stock_pool is None or opening_account["stock_pool"] != stock_pool
            or opening_account["start_date"] != sessions[0] or opening_account["cash"] != cash
        ):
            raise ValueError("The opening account does not match the stock replay.")
        shares, opening_lots = opening_stock_balances(opening_account)
        stock_lots = StockLots(symbols, opening_lots)
        opening_options = {
            **opening_options,
            "opening_date": sessions[0],
            "opening_entitlements": opening_account["record_entitlements"],
            "opening_assumes_no_entitlements": opening_account["kind"] == "cash_only",
        }
        # Value imported capital using the last disclosed close, not the first
        # scoring day's close or either strategy's simulated Discovery book.
        if opening_account["kind"] != "cash_only":
            prior_day = history_sessions[positions[sessions[0]] - 1]
            opening_cutoff = datetime.combine(
                datetime.fromisoformat(sessions[0]).date(), time(9, 30), tzinfo=_CN_TZ,
            )
            facts = dividend_facts_for_decision(data.get("dividend_facts", []), opening_cutoff)
            _, stock_dividends = settle_stock_dividends(prior_day, facts, [], {}, [], **opening_options)
            booked = [row for row in stock_dividends["receivables"] if row["ex_date"] <= prior_day]
            receivables = booked
            _, stock_dividends = settle_stock_dividends(prior_day, [], booked, {}, [], **opening_options)
            record_lots = opening_record_lots(opening_account, opening_lots)
            opening_point, opening_gaps = _valuation(
                prior_day, raw_bars, shares, cash, receivables, {symbol: [] for symbol in symbols},
                data_kind=data_kind, schema_version=resolved_schema_version, symbols=symbols,
            )
            opening_equity = opening_point["nav"]
    unresolved_actions: dict[str, list[dict[str, str]]] = {
        symbol: [] for symbol in symbols
    }
    carry_states: dict[str, CarryState] = {
        symbol: CarryState() for symbol in symbols
    }
    signals: list[dict[str, Any]] = []
    signal_gaps: list[dict[str, Any]] = []
    signal_pauses: list[dict[str, Any]] = []
    decision_records: list[dict[str, Any]] = []
    first_scored_open = None
    first_ready_date = None
    history_gaps: list[dict[str, Any]] = []
    ready_cash_sessions: list[str] = []
    fills: list[dict[str, Any]] = []
    order_attempts: list[dict[str, Any]] = []
    positive_attempts: list[dict[str, Any]] = []
    valuation_gaps: list[dict[str, str]] = []
    equity_curve: list[dict[str, Any]] = []
    invested_sessions = 0
    fees_paid = slippage_paid = 0.0
    fee_rate = transaction_cost_bps / 10_000.0
    slippage_rate = slippage_bps / 10_000.0
    pending: tuple[dict[str, Any], dict[str, float]] | None = None
    stateful_active = (
        decision_policy is not None or execution_rule_version == ACTUAL_OPEN_LOT_RULES
    )
    monthly_deferral_enabled = bool(
        decision_policy is not None and decision_policy.get("monthly_deferral")
    )
    scheduled_month_idx = scheduled_monthly_session(decision_policy)
    rebalance_anchor_date: str | None = None
    last_filled_target: dict[str, float] | None = None
    last_monthly_filled_target: dict[str, float] | None = None
    previous_order_attempted: dict[str, Any] | None = None
    rebalance_anchors: list[dict[str, Any]] = []
    monthly_signal_cycle: str | None = None
    active_deferral: dict[str, Any] | None = None
    monthly_deferrals: list[dict[str, Any]] = []
    plugin_progress = PluginProgress()

    for day_index, day in enumerate(sessions):
        if stock_lots is not None and plugin_progress.enabled and equity_curve:
            # The prior close decision is complete, including on paths that skipped a signal.
            equity_curve[-1]["plugin_state"] = deepcopy(plugin_progress.state)
        if monthly_deferral_enabled:
            active_deferral, monthly_deferrals = close_expired_deferral(
                active_deferral, monthly_deferrals, current_cycle=day[:7]
            )
        ready = False
        if history_requirements is not None and decision_policy is None:
            readiness, windows, observation_values = _history_at_open(
                history_sessions, history_derived, day, history_requirements, symbols=symbols,
            )
            if day_index == 0:
                first_scored_open = readiness
            ready = readiness["ready"]
            if ready:
                if first_ready_date is None:
                    first_ready_date = day
                if stateful_active:
                    prev_nav_point = equity_curve[-1] if equity_curve else None
                    receivable_total_pre = math.fsum(item["amount"] for item in receivables)
                    prior_close_w = (
                        compute_prior_close_weights(
                            prev_nav_point, shares, cash, receivable_total_pre, symbols=symbols,
                        )
                        if prev_nav_point is not None
                        else {**{symbol: 0.0 for symbol in symbols}, "CASH": 1.0}
                    )
                    state = build_strategy_state(
                        signal_date=day,
                        sessions=history_sessions,
                        cash=cash,
                        shares=shares,
                        equity=prev_nav_point["nav"] if prev_nav_point else opening_equity,
                        prior_close_weights=prior_close_w,
                        rebalance_anchor_date=rebalance_anchor_date,
                        previous_order_attempted=previous_order_attempted,
                        last_filled_target=last_filled_target,
                        last_monthly_filled_target=last_monthly_filled_target,
                        history_windows={
                            indicator: list(days) for indicator, days in windows.items()
                        },
                        symbols=symbols,
                    )
                else:
                    state = {
                        "cash": cash,
                        "shares": dict(shares),
                        "equity": equity_curve[-1]["nav"] if equity_curve else cash,
                        "history_windows": {
                            indicator: list(days) for indicator, days in windows.items()
                        },
                    }
                observation_days = sorted(observation_values)
                history_rows = [
                    {"date": observation_day, "symbol": symbol, "close": value}
                    for observation_day in observation_days
                    for symbol, value in observation_values[observation_day].items()
                ]
                history = pd.DataFrame(history_rows, columns=["date", "symbol", "close"])
                facts_cutoff = datetime.combine(
                    datetime.fromisoformat(day).date(), time(9, 30), tzinfo=_CN_TZ
                )
                state["dividend_facts"] = dividend_facts_for_decision(
                    data.get("dividend_facts", []), facts_cutoff
                )
                if stateful_active:
                    plugin_progress.context(state)
                if stock_lots is not None:
                    state.update(stock_lots.evidence())
                    state["dividends"] = deepcopy(stock_dividends)
                weights = strategy(history, state)
                if stateful_active:
                    plugin_progress.accept(weights)
                if weights is not None:
                    if stateful_active:
                        parsed_out = parse_strategy_output(weights, signal_date=day, symbols=symbols)
                        if parsed_out is not None:
                            normalized = parsed_out["weights"]
                            signal = {
                                "date": day,
                                "decision_date": day,
                                "execution_date": day,
                                **strategy_intent_fields(parsed_out),
                                "purpose": parsed_out["purpose"],
                                "cycle": parsed_out["cycle"],
                                "total_return_values": (
                                    observation_values[observation_days[-1]]
                                    if observation_days
                                    else {}
                                ),
                                "window": observation_days,
                                "history_windows": windows,
                            }
                            signals.append(signal)
                            pending = (signal, normalized)
                    else:
                        normalized = _validate_weights(weights)
                        signal = {
                            "date": day,
                            "decision_date": day,
                            "execution_date": day,
                            "target_weights": normalized,
                            "total_return_values": (
                                observation_values[observation_days[-1]] if observation_days else {}
                            ),
                            "window": observation_days,
                            "history_windows": windows,
                        }
                        signals.append(signal)
                        pending = (signal, normalized)
            else:
                history_gaps.append(readiness)
                missing = {
                    gap["date"]: gap
                    for requirement in readiness["requirements"]
                    if requirement["available_observations"] < requirement["required_observations"]
                    for gap in requirement["missing_sessions"]
                }
                signal_gaps.append({
                    "date": day,
                    "reason": "required_total_return_window_unavailable",
                    "missing_sessions": [missing[gap_day] for gap_day in sorted(missing)],
                    "requirements": readiness["requirements"],
                })

        applied_actions_today: dict[str, list[dict[str, Any]]] = {
            symbol: [] for symbol in symbols
        }
        if income_enabled:
            try:
                cash, account_flows = cash_flow_day(flows_by_day.get(day, []), account_flows, cash)
            except CashFlowShortfall:
                if opening_account is None:
                    raise
                cash_flow_gaps.append({"date": day, "reason": "external_cash_flow_not_funded"})
                cash, account_flows = cash_flow_day([], account_flows, cash)
        before_actions = shares.copy() if stock_lots is not None else {}
        _apply_actions(
            day,
            [row for row in actions.get(day, [])
             if stock_lots is None or row["type"] != "cash_dividend"],
            shares,
            cash,
            receivables,
            unresolved_actions,
            applied_actions=applied_actions_today,
            enforce_action_order=(
                valuation_policy_version == CARRY_FORWARD_SUSPENDED_VALUATION
            ),
        )
        if stock_lots is None:
            for item in receivables[:]:
                if item["pay_date"] <= day:
                    cash += item["amount"]
                    receivables.remove(item)

        if stock_lots is not None:
            stock_lots.adjust_for_share_actions(before_actions, shares)
        if daily_stock_selection:
            _record_personal_economic_gaps(day, symbols, raw_bars, shares, unresolved_actions, "personal_open_feature_gap")
        day_fee = 0.0
        day_fills = []
        positive_order = pending is not None and _opens_position(pending[0], symbols)
        if pending is not None:
            signal, weights = pending
            pending = None
            open_cutoff = datetime.combine(
                datetime.fromisoformat(day).date(), time(9, 30), tzinfo=_CN_TZ
            )
            open_prices = {
                symbol: (
                    float(row["open"])
                    if is_executable_open(
                        row, open_cutoff, data_kind=data_kind,
                        execution_rule_version=execution_rule_version,
                    ) and not (personal_history and row.get("personal_open_reference_late"))
                    and not (daily_stock_selection and (row.get("personal_open_feature_gap") or unresolved_actions[symbol]))
                    else None
                )
                for symbol in symbols
                if (row := raw_bars.get((day, symbol))) is not None
            }
            if execution_rule_version == ACTUAL_OPEN_LOT_RULES:
                opening_marks = {}
                if daily_stock_selection:
                    for symbol in symbols:
                        if shares[symbol] <= _EPSILON or open_prices.get(symbol) is not None:
                            continue
                        row = raw_bars.get((day, symbol))
                        if row and row.get("personal_open_feature_gap"):
                            continue
                        anchor = carry_states[symbol].anchor
                        # A retrospective close/status bridge is valid for the
                        # close ledger, not for sizing other orders at the open.
                        # Only a no-trade notice already available by 09:30 may
                        # carry the prior independently verified position basis.
                        confirmed, _ = classify_no_trade_for_valuation(
                            row, open_cutoff, data_kind=data_kind, schema_version=resolved_schema_version,
                        )
                        if (confirmed and anchor is not None and not unresolved_actions[symbol]
                                and not applied_actions_today[symbol]):
                            opening_marks[symbol] = float(anchor["valuation_price"])
                attempt, day_fills, cash, shares, costs = match_open_lot_day(
                    day,
                    signal,
                    weights,
                    open_prices,
                    raw_bars,
                    cash,
                    shares,
                    fee_rate,
                    slippage_rate,
                    lot_sizes=lot_sizes,
                    symbol_order=symbol_order or symbols,
                    fixed_amounts=signal.get("fixed_amounts"),
                    cost_policy=trading_cost_policy,
                    stock_lots=stock_lots,
                    purpose_orders=signal.get("purpose_orders"),
                    sale_withholding=partial(reserve_sale_tax, stock_dividends)
                    if income_enabled else None,
                    order_scope=signal.get("order_scope") if daily_stock_selection else None,
                    opening_marks=opening_marks if daily_stock_selection else None,
                    personal_history=personal_history,
                )
            elif execution_rule_version == ACTUAL_OPEN_RULES:
                # Every required symbol matches on its own: one missing open no
                # longer aborts the basket, and no sell funds a buy unless it
                # actually filled.
                attempt, day_fills, cash, shares, costs = _match_actual_open_day(
                    day, signal, weights, open_prices, raw_bars, cash, shares,
                    fee_rate, slippage_rate,
                )
            else:
                missing_opens = sorted(
                    symbol
                    for symbol in ETF_SYMBOLS
                    if (
                        weights.get(symbol, 0.0) > _EPSILON or shares[symbol] > _EPSILON
                    ) and open_prices.get(symbol) is None
                )
                attempt = {
                    "signal_date": signal["date"],
                    "date": day,
                    "attempts": 1,
                    "status": "not_filled" if missing_opens else "filled",
                }
                day_fills = []
                costs = {"notional": 0.0, "fees": 0.0, "slippage": 0.0}
                if missing_opens:
                    attempt["reason"] = "missing_or_unconfirmed_open"
                    attempt["missing_symbols"] = missing_opens
                    if execution_rule_version == RETRY_INITIAL_RULES and not invested_sessions:
                        pending = (signal, weights)
                else:
                    day_fills, cash, shares, costs = _rebalance_at_open(
                        pd.Timestamp(day),
                        open_prices,
                        _target_shares_at_open(weights, open_prices, cash, shares),
                        cash,
                        shares,
                        fee_rate,
                        slippage_rate,
                    )
            # One common tail for both rules: every fill echoes the sealed base
            # price it matched at, and an actual-open fill also echoes the
            # sealed price source that produced it.
            for fill in day_fills:
                fill["raw_open"] = open_prices[fill["symbol"]]
                fill["price_basis"] = EXECUTION_PRICE_BASIS
                if execution_rule_version in (ACTUAL_OPEN_RULES, ACTUAL_OPEN_LOT_RULES):
                    open_source = raw_bars[(day, fill["symbol"])].get("open_source")
                    if isinstance(open_source, Mapping):
                        fill["open_evidence"] = {
                            "source": open_source["source"],
                            "evidence_id": open_source["evidence_id"],
                        }
            fills.extend(day_fills)
            day_fee = costs["fees"]
            fees_paid += day_fee
            slippage_paid += costs["slippage"]
            order_attempts.append(attempt)
            if stateful_active:
                plugin_progress.record(attempt, day_fills)
            if positive_order:
                positive_attempts.append(attempt)
            if stateful_active:
                batch_ok = (
                    bool(attempt.get("batch_complete")) and not signal.get("blocked_target_symbols")
                    if execution_rule_version == ACTUAL_OPEN_LOT_RULES
                    else attempt.get("status") == "filled"
                ) and "purpose_orders" not in signal
                purpose = str(signal.get("purpose", "rebalance"))
                (
                    rebalance_anchor_date,
                    last_filled_target,
                    last_monthly_filled_target,
                    previous_order_attempted,
                ) = advance_rebalance_anchor(
                    rebalance_anchor_date=rebalance_anchor_date,
                    last_filled_target=last_filled_target,
                    last_monthly_filled_target=last_monthly_filled_target,
                    attempt=attempt,
                    batch_ok=batch_ok,
                    signal_date=signal["date"],
                    target_weights=weights,
                    purpose=purpose,
                )
                if batch_ok:
                    rebalance_anchors.append(
                        {
                            "signal_date": signal["date"],
                            "execution_date": day,
                            "purpose": purpose,
                            "cycle": signal.get("cycle", signal["date"][:7]),
                            "zero_trade_satisfied": bool(
                                attempt.get("zero_trade_satisfied", False)
                            ),
                        }
                    )

        stock_facts = []
        if stock_lots is not None:
            facts_cutoff = dividend_cutoff(day, decision_policy)
            stock_facts = dividend_facts_for_decision(data.get("dividend_facts", []), facts_cutoff)
            stock_closes[day] = shares.copy()
            previous_dividends = stock_dividends
            dividend_cash, stock_dividends = settle_stock_dividends(
                day, stock_facts, stock_dividends.get("booked", []), stock_closes,
                [row for row in actions.get(day, [])
                 if row["type"] == "cash_dividend" and available_by(row, facts_cutoff)],
                **opening_options,
            )
            if income_enabled:
                record_lots[day] = stock_lots.evidence()["acquisition_lots"]
                withheld, stock_dividends = settle_dividend_tax(
                    day, stock_dividends, previous_dividends, record_lots,
                    day_fills, record_lots[day],
                )
                dividend_cash += math.fsum(
                    fill.get("dividend_tax_withheld", 0) for fill in day_fills
                ) - withheld
            cash += dividend_cash
            receivables = stock_dividends["receivables"]
            dividend_gaps.extend(stock_dividends["evidence_gaps"])

        invested = _has_position(shares, symbols)
        invested_sessions += invested
        if ready and not invested and not positive_order:
            ready_cash_sessions.append(day)
        if daily_stock_selection:
            _record_personal_economic_gaps(day, symbols, raw_bars, shares, unresolved_actions, "personal_feature_gap")
            decision_unresolved = deepcopy(unresolved_actions)
            # The actual day-end ledger may later see other price/status/event
            # facts. Consume a separate mark of the same book at the actual
            # strategy decision cutoff, without mutating either carry chain.
            decision_nav_point, decision_valuation_gaps = value_carry_forward_session(
                day, raw_bars, shares, cash, receivables, decision_unresolved, deepcopy(carry_states),
                applied_actions_today, data_kind=data_kind, schema_version=resolved_schema_version,
                personal_history=True, valuation_cutoff=dividend_cutoff(day, decision_policy),
            )
            _record_personal_economic_gaps(day, symbols, raw_bars, shares, unresolved_actions, "personal_close_feature_gap")
        if valuation_policy_version == CARRY_FORWARD_SUSPENDED_VALUATION:
            nav_point, gaps = value_carry_forward_session(
                day,
                raw_bars,
                shares,
                cash,
                receivables,
                unresolved_actions,
                carry_states,
                applied_actions_today,
                data_kind=data_kind,
                schema_version=resolved_schema_version,
                personal_history=daily_stock_selection,
            )
        else:
            nav_point, gaps = _valuation(
                day,
                raw_bars,
                shares,
                cash,
                receivables,
                unresolved_actions,
                data_kind=data_kind,
                schema_version=resolved_schema_version,
                symbols=symbols,
                personal_history=personal_history,
            )
        if stock_lots is not None:
            nav_point.update(stock_lots.evidence())
            nav_point["fees"] = {"day": day_fee, "total": fees_paid}
            nav_point["dividends"] = stock_dividends
        if income_enabled:
            investment = investment_day(
                nav_point["nav"], equity_curve[-1]["nav"] if equity_curve else opening_equity,
                opening_equity, account_flows, investment,
            )
            nav_point.update(external_cash_flows=account_flows, investment=investment)
        if daily_stock_selection:
            nav_point["decision_valuation"] = {"cutoff": dividend_cutoff(day, decision_policy).isoformat(),
                "nav": decision_nav_point["nav"], "gaps": decision_valuation_gaps}
        else:
            decision_nav_point, decision_unresolved = nav_point, unresolved_actions
        equity_curve.append(nav_point)
        valuation_gaps.extend(gaps)

        if decision_policy is not None:
            if day_index + 1 >= len(sessions):
                continue
            next_session_day = sessions[day_index + 1]
            reqs = (
                history_requirements
                if history_requirements is not None
                else [
                    {
                        "id": "strategy_lookback",
                        "observations": signal_window_sessions,
                        "mode": "valid_observations",
                    }
                ]
            )
            max_req_obs = max((int(req["observations"]) for req in reqs), default=1)
            selector = select_daily_stock_observations if daily_stock_selection else select_common_observations
            obs_result = selector(
                history_sessions,
                raw_bars,
                history_derived,
                day,
                decision_policy,
                reqs,
                data_kind=data_kind,
                schema_version=resolved_schema_version,
                symbols=symbols,
                **({"raw_scope_start": raw_scope_start} if daily_stock_selection else {"personal_history": personal_history}),
            )
            daily_context = ({"eligible_symbols": obs_result["eligible_symbols"],
                              "excluded_symbols": obs_result["excluded_symbols"],
                              "windows_by_symbol": obs_result["windows_by_symbol"],
                              "account_blocked_symbols": {symbol: deepcopy(decision_unresolved[symbol]) for symbol in symbols
                                                          if decision_unresolved[symbol]},
                              "decision_equity": decision_nav_point["nav"]} if daily_stock_selection else {})
            if day_index == 0:
                first_scored_open = {
                    "decision_date": day,
                    "ready": obs_result["ready"],
                    "requirements": obs_result["requirements"],
                    "signal_status": obs_result["signal_status"],
                }
            if obs_result["signal_status"] == "paused":
                pause_info = obs_result["signal_pause"]
                signal_pauses.append(pause_info)
                signal_gaps.append(pause_info)
                active_deferral = maybe_trigger_monthly_deferral(
                    enabled=monthly_deferral_enabled,
                    active_deferral=active_deferral,
                    monthly_signal_cycle=monthly_signal_cycle,
                    signal_date=day,
                    sessions=history_sessions,
                    pause_info=pause_info,
                    scheduled_month_session=scheduled_month_idx,
                    warmup_ready=(
                        first_ready_date is not None or (positions[day] + 1) >= max_req_obs
                    ),
                )
                if monthly_deferral_enabled:
                    active_deferral, monthly_deferrals = close_month_end_deferral(
                        active_deferral,
                        monthly_deferrals,
                        session=day,
                        next_session=next_session_day,
                    )
                decision_records.append(
                    {
                        "date": day,
                        "signal_cutoff": obs_result["signal_cutoff"],
                        "signal_status": "paused",
                        "signal_pause": pause_info,
                        "confirmed_no_trade": list(obs_result["confirmed_no_trade"]),
                        "observation_dates": [],
                        "observation_sources": {},
                    }
                )
                continue
            if not obs_result["ready"]:
                if monthly_deferral_enabled:
                    active_deferral, monthly_deferrals = close_month_end_deferral(
                        active_deferral,
                        monthly_deferrals,
                        session=day,
                        next_session=next_session_day,
                    )
                history_gaps.append(
                    {
                        "decision_date": day,
                        "ready": False,
                        "requirements": obs_result["requirements"],
                    }
                )
                if daily_stock_selection:
                    signal_gaps.append({"date": day, "reason": "no_eligible_stock",
                                        "excluded_symbols": obs_result["excluded_symbols"]})
                decision_records.append(
                    {
                        "date": day,
                        "signal_cutoff": obs_result["signal_cutoff"],
                        "signal_status": obs_result["signal_status"],
                        "signal_pause": None,
                        **daily_context,
                        "confirmed_no_trade": list(obs_result["confirmed_no_trade"]),
                        "observation_dates": list(obs_result["observation_dates"]),
                        "observation_sources": obs_result["observation_sources"],
                    }
                )
                continue
            if first_ready_date is None:
                first_ready_date = day
            obs_values = obs_result["observation_values"]
            obs_days = obs_result["observation_dates"]
            history_rows = [
                {"date": obs_day, "symbol": symbol, "close": value}
                for obs_day in obs_days
                for symbol, value in obs_values[obs_day].items()
            ]
            receivable_total = math.fsum(item["amount"] for item in receivables)
            prior_close_weights = compute_prior_close_weights(
                decision_nav_point, shares, cash, receivable_total, symbols=symbols,
            )
            deferral_ctx = (
                active_deferral
                if (
                    monthly_deferral_enabled
                    and active_deferral is not None
                    and active_deferral["cycle"] == day[:7]
                )
                else None
            )
            state = build_strategy_state(
                signal_date=day,
                sessions=history_sessions,
                cash=cash,
                shares=shares,
                equity=decision_nav_point["nav"],
                prior_close_weights=prior_close_weights,
                rebalance_anchor_date=rebalance_anchor_date,
                previous_order_attempted=previous_order_attempted,
                last_filled_target=last_filled_target,
                last_monthly_filled_target=last_monthly_filled_target,
                history_windows={
                    indicator: list(days) for indicator, days in obs_result["windows"].items()
                },
                monthly_deferral=deferral_ctx,
                symbols=symbols,
            )
            state["dividend_facts"] = (
                deepcopy(stock_facts) if stock_lots is not None else dividend_facts_for_decision(
                    data.get("dividend_facts", []), obs_result["signal_cutoff"]
                )
            )
            plugin_progress.context(state)
            if stock_lots is not None:
                state.update(stock_lots.evidence())
                state["dividends"] = deepcopy(stock_dividends)
            if daily_stock_selection:
                state.update(deepcopy(daily_context))
            raw_output = strategy(pd.DataFrame(history_rows), state)
            plugin_progress.accept(raw_output)
            parsed_output = parse_strategy_output(raw_output, signal_date=day, symbols=symbols)
            if parsed_output is None:
                if monthly_deferral_enabled:
                    active_deferral, monthly_deferrals = close_month_end_deferral(
                        active_deferral,
                        monthly_deferrals,
                        session=day,
                        next_session=next_session_day,
                    )
                ready_cash_sessions.append(day)
                decision_records.append(
                    {
                        "date": day,
                        "signal_cutoff": obs_result["signal_cutoff"],
                        "signal_status": "no_target",
                        "signal_pause": None,
                        **daily_context,
                        "confirmed_no_trade": list(obs_result["confirmed_no_trade"]),
                        "observation_dates": list(obs_days),
                        "observation_sources": obs_result["observation_sources"],
                    }
                )
                continue
            normalized = parsed_output["weights"]
            order_scope = None
            blocked_targets = []
            weight_blocked = []
            if daily_stock_selection:
                order_scope = [symbol for symbol in obs_result["eligible_symbols"] if not decision_unresolved[symbol]]
                eligible = set(order_scope)
                blocked_targets = sorted(symbol for symbol in symbols if symbol not in eligible and (
                    normalized.get(symbol, 0.0) > _EPSILON or symbol in (parsed_output.get("fixed_amounts") or {})
                    or symbol in (parsed_output.get("purpose_orders") or {})))
                if decision_nav_point["nav"] is None:
                    independent = set(parsed_output.get("purpose_orders") or parsed_output.get("fixed_amounts") or {})
                    if not parsed_output.get("purpose_orders"):
                        weight_blocked = sorted(symbol for symbol in order_scope if symbol not in independent and (
                            normalized.get(symbol, 0.0) > _EPSILON or shares[symbol] > _EPSILON))
                    order_scope = [symbol for symbol in order_scope if symbol in independent]
                    if weight_blocked and order_scope:
                        signal_gaps.append({"date": day, "reason": "weight_basis_unknown", "symbols": weight_blocked})
                    if not order_scope:
                        signal_gaps.append({"date": day, "reason": "weight_basis_unknown",
                                            "symbols": list(obs_result["eligible_symbols"])})
                        decision_records.append({"date": day, "signal_cutoff": obs_result["signal_cutoff"],
                                                 "signal_status": "weight_basis_unknown", "signal_pause": None,
                                                 **daily_context})
                        continue
            purpose = parsed_output["purpose"]
            cycle = parsed_output["cycle"]
            if purpose == "monthly":
                monthly_signal_cycle = day[:7]
            deferral_fields, active_deferral, monthly_deferrals = consume_monthly_deferral(
                active_deferral=deferral_ctx,
                monthly_deferrals=monthly_deferrals,
                purpose=purpose,
                signal_date=day,
                execution_date=next_session_day,
            )
            if monthly_deferral_enabled:
                active_deferral, monthly_deferrals = close_month_end_deferral(
                    active_deferral,
                    monthly_deferrals,
                    session=day,
                    next_session=next_session_day,
                )
            signal = {
                "date": day,
                "execution_date": next_session_day,
                **strategy_intent_fields(parsed_output),
                "purpose": purpose,
                "cycle": cycle,
                **deferral_fields,
                "total_return_values": obs_result["latest_values"],
                "window": list(obs_days),
                "observation_dates": list(obs_days),
                "observation_sources": obs_result["observation_sources"],
                "signal_cutoff": obs_result["signal_cutoff"],
                "signal_status": "generated",
                "signal_pause": None,
                **({**daily_context, "order_scope": order_scope, "blocked_target_symbols": blocked_targets,
                    "weight_blocked_symbols": weight_blocked}
                   if daily_stock_selection else {}),
            }
            signals.append(signal)
            pending = (signal, normalized)
            decision_records.append(
                {
                    "date": day,
                    "signal_cutoff": obs_result["signal_cutoff"],
                    "signal_status": "generated",
                    "signal_pause": None,
                    **daily_context,
                    "confirmed_no_trade": list(obs_result["confirmed_no_trade"]),
                    "purpose": purpose,
                    "cycle": cycle,
                    **deferral_fields,
                    "observation_dates": list(obs_days),
                    "observation_sources": obs_result["observation_sources"],
                }
            )
            continue

        if history_requirements is not None or day_index + 1 >= len(sessions):
            continue
        cutoff = datetime.combine(
            datetime.fromisoformat(sessions[day_index + 1]).date(),
            time(9, 30),
            tzinfo=_CN_TZ,
        )
        window_start = positions[day] - signal_window_sessions + 1
        if window_start < 0:
            continue
        window_days = history_sessions[window_start : positions[day] + 1]
        missing: dict[str, set[str]] = {}
        history_rows: list[dict[str, Any]] = []
        latest_values: dict[str, float] = {}
        for history_day in window_days:
            day_values = {}
            for symbol in symbols:
                row = history_derived.get((history_day, symbol))
                if row is None or row.get("value") is None or not _available_by(row, cutoff):
                    missing.setdefault(history_day, set()).add(symbol)
                else:
                    day_values[symbol] = float(row["value"])
            if len(day_values) == len(symbols):
                history_rows.extend(
                    {"date": history_day, "symbol": symbol, "close": value}
                    for symbol, value in day_values.items()
                )
                latest_values = day_values
        if missing:
            signal_gaps.append({
                "date": day,
                "missing_sessions": [
                    {"date": gap_day, "missing_symbols": sorted(symbols)}
                    for gap_day, symbols in sorted(missing.items())
                ],
                "reason": "required_total_return_window_unavailable",
            })
            continue

        if stateful_active:
            receivable_total = math.fsum(item["amount"] for item in receivables)
            prior_close_weights = compute_prior_close_weights(
                nav_point, shares, cash, receivable_total, symbols=symbols,
            )
            state = build_strategy_state(
                signal_date=day,
                sessions=history_sessions,
                cash=cash,
                shares=shares,
                equity=nav_point["nav"],
                prior_close_weights=prior_close_weights,
                rebalance_anchor_date=rebalance_anchor_date,
                previous_order_attempted=previous_order_attempted,
                last_filled_target=last_filled_target,
                last_monthly_filled_target=last_monthly_filled_target,
                symbols=symbols,
            )
        else:
            state = {
                "cash": cash,
                "shares": dict(shares),
                "equity": nav_point["nav"],
            }
        state["dividend_facts"] = (
            deepcopy(stock_facts) if stock_lots is not None else dividend_facts_for_decision(
                data.get("dividend_facts", []), cutoff
            )
        )
        if stateful_active:
            plugin_progress.context(state)
        if stock_lots is not None:
            state.update(stock_lots.evidence())
            state["dividends"] = deepcopy(stock_dividends)
        weights = strategy(pd.DataFrame(history_rows), state)
        if stateful_active:
            plugin_progress.accept(weights)
        if weights is not None:
            if stateful_active:
                parsed_out = parse_strategy_output(weights, signal_date=day, symbols=symbols)
                if parsed_out is not None:
                    normalized = parsed_out["weights"]
                    signal = {
                        "date": day,
                        "execution_date": sessions[day_index + 1],
                        **strategy_intent_fields(parsed_out),
                        "purpose": parsed_out["purpose"],
                        "cycle": parsed_out["cycle"],
                        "total_return_values": latest_values,
                        "window": list(window_days),
                    }
                    signals.append(signal)
                    pending = (signal, normalized)
            else:
                normalized = _validate_weights(weights)
                signal = {
                    "date": day,
                    "execution_date": sessions[day_index + 1],
                    "target_weights": normalized,
                    "total_return_values": latest_values,
                    "window": list(window_days),
                }
                signals.append(signal)
                pending = (signal, normalized)

    if stock_lots is not None and plugin_progress.enabled and equity_curve:
        equity_curve[-1]["plugin_state"] = deepcopy(plugin_progress.state)
    if monthly_deferral_enabled and active_deferral is not None:
        active_deferral, monthly_deferrals = close_expired_deferral(
            active_deferral, monthly_deferrals, current_cycle=""
        )

    metrics = _metrics(
        sessions,
        equity_curve,
        initial_cash=opening_equity,
        fees_paid=fees_paid,
        slippage_paid=slippage_paid,
        fills=fills,
        order_attempts=order_attempts,
        signal_gaps=signal_gaps,
        valuation_gaps=valuation_gaps,
        execution_rule_version=execution_rule_version,
        valuation_policy_version=valuation_policy_version,
    )
    return {
        "snapshot_id": snapshot_id,
        "partition_name": partition_name,
        **({"historical_availability_verified": False, "formal_validation_eligible": False,
            "assessment_kind": "personal_stock_daily_history"} if personal_history else {}),
        "partition_content_hash": partition_content_hash,
        "start_date": sessions[0],
        "end_date": sessions[-1],
        "initial_cash": initial_cash,
        **({
            "opening_account_id": opening_account["opening_account_id"],
            "opening_equity": opening_equity,
        } if opening_account is not None else {}),
        "ending_equity": equity_curve[-1]["nav"] if equity_curve else None,
        "signals": signals,
        "signal_gaps": signal_gaps,
        "order_attempts": order_attempts,
        "fills": fills,
        "equity_curve": equity_curve,
        "position_evidence": _position_evidence(
            signals, fills, invested_sessions, ready_cash=bool(ready_cash_sessions),
            positive_attempts=positive_attempts,
            execution_rule_version=execution_rule_version,
            symbols=symbols,
        ),
        **({
            "history_readiness": {
                "first_scored_open": first_scored_open,
                "first_ready_date": first_ready_date,
                "gaps": history_gaps,
                "ready_cash_sessions": ready_cash_sessions,
            },
        } if history_requirements is not None else {}),
        **({
            "decision_records": decision_records,
            "signal_pauses": signal_pauses,
        } if decision_policy is not None else {}),
        **({
            "strategy_state": {
                "rebalance_anchor_date": rebalance_anchor_date,
                "last_filled_target": last_filled_target,
                "last_monthly_filled_target": last_monthly_filled_target,
                "previous_order_attempted": previous_order_attempted,
                **plugin_progress.persisted(),
            },
            "rebalance_anchors": rebalance_anchors,
            "monthly_deferrals": monthly_deferrals,
        } if stateful_active else {}),
        **(
            {
                "valuation_summary": _valuation_summary(
                    sessions,
                    equity_curve,
                    metrics,
                    policy_version=valuation_policy_version,
                ),
            }
            if valuation_policy_version == CARRY_FORWARD_SUSPENDED_VALUATION
            else {}
        ),
        "metrics": metrics,
        "gaps": {
            "raw_bars": _data_gaps(sessions, raw_bars, "raw_bars", data_kind=data_kind, symbols=symbols),
            "derived": _data_gaps(
                sessions, derived, "derived", raw_bars=raw_bars, data_kind=data_kind, symbols=symbols,
            ),
            "valuation": valuation_gaps,
            **({"dividends": dividend_gaps} if stock_lots is not None else {}),
            **({"opening": opening_gaps, "cash_flows": cash_flow_gaps} if opening_account is not None else {}),
        },
    }


def _authorized_history(
    sessions: list[str], prior_history: tuple[list[str], list[dict]] | None,
) -> tuple[list[str], dict[tuple[str, str], dict]]:
    if prior_history is None or not sessions:
        return sessions, {}
    prior_sessions, prior_rows = prior_history
    allowed = {day for day in prior_sessions if day < sessions[0]}
    return sorted(allowed.union(sessions)), _index_rows(
        [row for row in prior_rows if row["date"] in allowed], "derived",
    )


def _history_at_open(
    sessions: list[str],
    derived: dict[tuple[str, str], dict],
    decision_date: str,
    history_requirements: list[dict],
    *,
    symbols: Sequence[str] = ETF_SYMBOLS,
) -> tuple[dict[str, Any], dict[str, list[str]], dict[str, dict[str, float]]]:
    """Resolve aligned observations as of the open's information cutoff."""
    valid_mode = "valid_observations"
    consecutive_mode = "consecutive_sessions"
    longest = {valid_mode: 0, consecutive_mode: 0}
    for requirement in history_requirements:
        count, mode = requirement["observations"], requirement["mode"]
        if mode not in longest or type(count) is not int or count < 1:
            raise ValueError("Each history requirement needs a valid mode and positive observations.")
        longest[mode] = max(longest[mode], count)

    cutoff = datetime.combine(
        datetime.fromisoformat(decision_date).date(), time(9, 30), tzinfo=_CN_TZ,
    )
    panel: list[tuple[str, dict[str, float], list[str]]] = []
    valid_indices: list[int] = []
    for index in range(bisect_left(sessions, decision_date) - 1, -1, -1):
        if len(panel) >= longest[consecutive_mode] and len(valid_indices) >= longest[valid_mode]:
            break
        day = sessions[index]
        values = {}
        missing = []
        for symbol in symbols:
            row = derived.get((day, symbol))
            if row is None or not _valid_price(row.get("value")) or not _available_by(row, cutoff):
                missing.append(symbol)
            else:
                values[symbol] = float(row["value"])
        if not missing:
            valid_indices.append(len(panel))
        panel.append((day, values, sorted(missing)))

    results = []
    windows = {}
    selected = {}
    for requirement in history_requirements:
        required = requirement["observations"]
        mode = requirement["mode"]
        if mode == consecutive_mode:
            end = required
        elif len(valid_indices) >= required:
            end = valid_indices[required - 1] + 1
        else:
            end = len(panel)
        valid = []
        missing_sessions = []
        for day, values, missing in reversed(panel[:end]):
            if missing:
                missing_sessions.append({"date": day, "missing_symbols": missing})
            else:
                valid.append(day)
                selected[day] = values
        windows[requirement["id"]] = valid
        results.append({
            "id": requirement["id"],
            "mode": mode,
            "required_observations": required,
            "available_observations": len(valid),
            "missing_sessions": missing_sessions,
        })
    ready = all(
        item["available_observations"] == item["required_observations"] for item in results
    )
    return {"decision_date": decision_date, "ready": ready, "requirements": results}, windows, selected


def _has_position(
    weights_or_shares: Mapping[str, float], symbols: Sequence[str] = ETF_SYMBOLS,
) -> bool:
    return any(weights_or_shares[symbol] > _EPSILON for symbol in symbols)


def _opens_position(signal: Mapping[str, Any], symbols: Sequence[str]) -> bool:
    if "purpose_orders" in signal:
        return any(order["side"] == "buy" for order in signal["purpose_orders"].values())
    return _has_position(signal["target_weights"], symbols)


def _position_evidence(
    signals: list[dict[str, Any]],
    fills: list[dict[str, Any]],
    invested_sessions: int,
    *,
    ready_cash: bool = False,
    positive_attempts: list[dict[str, Any]] | None = None,
    execution_rule_version: str = NEXT_OPEN_RULES,
    symbols: Sequence[str] = ETF_SYMBOLS,
) -> dict[str, Any]:
    positive = [signal for signal in signals if _opens_position(signal, symbols)]
    cash_targets = sum(
        "target_weights" in signal and not _opens_position(signal, symbols) for signal in signals
    )
    if invested_sessions:
        state = "initial_position_established"
    elif positive:
        state = "initial_position_not_established"
    elif cash_targets or ready_cash:
        state = "intentional_cash"
    else:
        state = "no_position_signal"
    evidence = {
        "state": state,
        "positive_target_signals": len(positive),
        "cash_target_signals": cash_targets,
        "invested_sessions": invested_sessions,
        "first_position_signal_date": positive[0]["date"] if positive else None,
        "first_fill_date": fills[0]["date"] if fills else None,
    }
    if execution_rule_version in (ACTUAL_OPEN_RULES, ACTUAL_OPEN_LOT_RULES):
        latest = positive_attempts[-1] if positive_attempts else None
        # ``partial`` means the last positive target started building: at least
        # one fill and at least one unfilled required symbol.  A target that
        # produced no fill at all is ``unfilled``; a complete one is
        # ``completed``; no positive target is ``none``.
        if latest is None:
            state = "none"
        elif latest["basket_complete"]:
            state = "completed"
        elif latest["filled_symbols"]:
            state = "partial"
        else:
            state = "unfilled"
        evidence["basket_build_state"] = state
        evidence["unfilled_basket_signals"] = sum(
            1 for attempt in positive_attempts or [] if attempt["unfilled"]
        )
    return evidence


def _metrics(
    sessions: list[str],
    equity_curve: list[dict[str, Any]],
    *,
    initial_cash: float | None,
    fees_paid: float,
    slippage_paid: float,
    fills: list[dict[str, Any]],
    order_attempts: list[dict[str, Any]],
    signal_gaps: list[dict[str, Any]],
    valuation_gaps: list[dict[str, Any]],
    execution_rule_version: str = NEXT_OPEN_RULES,
    valuation_policy_version: str = STRICT_CLOSE_VALUATION,
) -> dict[str, Any]:
    """Partition metrics; unavailable values are ``None`` rather than fabricated."""
    ending_equity = equity_curve[-1]["nav"] if equity_curve else None
    investment = equity_curve[-1].get("investment") if equity_curve else None
    max_drawdown = None
    sharpe = None
    if investment is not None:
        wealth = investment["wealth_index"]
        total_return = None if wealth is None else wealth - 1
        opening = 1.0
        curve = [point["investment"]["wealth_index"] for point in equity_curve]
        adjacent_returns = [
            point["investment"]["daily_return"] for point in equity_curve
            if point["investment"]["daily_return"] is not None
        ]
    else:
        total_return = ending_equity / initial_cash - 1.0 if ending_equity is not None and initial_cash else None
        opening = initial_cash
        curve = [point["nav"] for point in equity_curve]
        nav_by_date = {point["date"]: point["nav"] for point in equity_curve}
        adjacent_returns = [
            float(nav_by_date[right]) / float(nav_by_date[left]) - 1.0
            for left, right in zip(sessions, sessions[1:], strict=False)
            if nav_by_date.get(left) and nav_by_date.get(right) is not None
        ]
    if len(adjacent_returns) >= 2:
        returns = np.asarray(adjacent_returns, dtype=float)
        std = float(np.std(returns, ddof=1))
        if std > 0:
            sharpe = float(np.mean(returns) / std * math.sqrt(252.0))
    complete_curve = len(curve) == len(sessions) and all(point is not None for point in curve)
    if complete_curve and opening:
        valued = [opening, *(float(point) for point in curve)]
        drawdowns = np.asarray(valued) / np.maximum.accumulate(np.asarray(valued)) - 1.0
        max_drawdown = float(np.min(drawdowns))
    metrics = {
        "sessions": len(sessions),
        "valued_sessions": sum(point["nav"] is not None for point in equity_curve),
        "total_return": total_return,
        "max_drawdown": max_drawdown,
        "sharpe": sharpe,
        "fees_paid": fees_paid,
        "slippage_paid": slippage_paid,
        "ending_equity": ending_equity,
        "fills": len(fills),
        "orders_filled": sum(
            1 for attempt in order_attempts if attempt.get("status") == "filled"
        ),
        "orders_unfilled": sum(
            1 for attempt in order_attempts if attempt.get("status") != "filled"
        ),
        "signal_gaps": len(signal_gaps),
        "valuation_gaps": len(valuation_gaps),
    }
    if investment is not None:
        last = equity_curve[-1]
        metrics.update(
            investment_pnl=investment["cumulative_pnl"],
            external_cash_flow_net=last["external_cash_flows"]["cumulative_net"],
            net_dividends=last["dividends"]["net_cash_total"],
            dividends_withheld_tax=last["dividends"]["withheld_tax_total"],
            dividends_pending_tax=last["dividends"]["pending_tax_total"],
        )
    if execution_rule_version in (ACTUAL_OPEN_RULES, ACTUAL_OPEN_LOT_RULES):
        # A partial attempt still counts as unfilled above; this additive count
        # records the baskets that matched some symbols but not all of them.
        metrics["orders_partially_filled"] = sum(
            1 for attempt in order_attempts if attempt.get("status") == "partially_filled"
        )
    if execution_rule_version == ACTUAL_OPEN_LOT_RULES:
        lot_orders = [
            order
            for attempt in order_attempts
            for order in attempt.get("lot_orders", [])
        ]
        metrics.update(
            {
                "lot_order_count": len(lot_orders),
                "lot_orders_filled": sum(
                    order.get("status") == "filled" for order in lot_orders
                ),
                "lot_orders_unfilled": sum(
                    order.get("status") == "unfilled" for order in lot_orders
                ),
                "target_executable_lots": math.fsum(
                    float(order["target_executable_lots"])
                    for order in lot_orders
                    if order.get("target_executable_lots") is not None
                ),
                "actual_filled_lots": math.fsum(
                    float(order["actual_filled_lots"]) for order in lot_orders
                ),
                "shortfall_lots": math.fsum(
                    float(order["shortfall_lots"])
                    for order in lot_orders
                    if order.get("shortfall_lots") is not None
                ),
            }
        )
    if valuation_policy_version == CARRY_FORWARD_SUSPENDED_VALUATION:
        metrics["actual_close_sessions"] = sum(
            point["nav"] is not None and point.get("valuation_basis") == "actual_close"
            for point in equity_curve
        )
        metrics["carried_forward_sessions"] = sum(
            point["nav"] is not None and point.get("valuation_basis") == "carried_forward"
            for point in equity_curve
        )
        metrics["missing_valuation_sessions"] = sum(
            point["nav"] is None for point in equity_curve
        )
    return metrics


def _valuation_summary(
    sessions: list[str],
    equity_curve: list[dict[str, Any]],
    metrics: Mapping[str, Any],
    *,
    policy_version: str,
) -> dict[str, Any]:
    """Summarize actual-close vs carried-forward valuation across scoring sessions."""
    ending_carried: dict[str, Any] = {}
    if equity_curve:
        last_holdings = equity_curve[-1].get("holdings", {})
        for symbol in last_holdings:
            holding = last_holdings.get(symbol, {})
            if holding.get("valuation_basis") == "carried_forward_prior_close":
                ending_carried[symbol] = dict(holding["carry_forward"])
    return {
        "policy_version": policy_version,
        "sessions": len(sessions),
        "valued_sessions": metrics["valued_sessions"],
        "actual_close_sessions": metrics["actual_close_sessions"],
        "carried_forward_sessions": metrics["carried_forward_sessions"],
        "missing_valuation_sessions": metrics["missing_valuation_sessions"],
        "ending_carried_forward": ending_carried,
    }


def run_discovery_equal_weight(
    data: dict[str, list[dict]],
    snapshot_id: str,
    partition_content_hash: str,
    *,
    data_kind: str = "synthetic",
    initial_cash: float,
    transaction_cost_bps: float,
    slippage_bps: float,
    execution_rule_version: str = NEXT_OPEN_RULES,
    valuation_policy_version: str = STRICT_CLOSE_VALUATION,
    lot_sizes: Mapping[str, int] | None = None,
    symbol_order: Sequence[str] | None = None,
    trading_cost_policy: Mapping[str, Any] | None = None,
    history_requirements: list[dict] | None = None,
    scoring_start: str | None = None,
    prior_history: tuple[list[str], list[dict]] | None = None,
    decision_policy: Mapping[str, Any] | None = None,
    schema_version: int | None = None,
    stock_pool: Mapping[str, Any] | None = None,
    opening_account: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the fixed equal-weight buy-and-hold comparator."""
    submitted = False

    def buy_and_hold(history: pd.DataFrame, state: Mapping[str, Any]):
        nonlocal submitted
        if submitted:
            return None
        if stock_pool is None:
            weights = equal_weight_buy_and_hold(history, state)
        else:
            weights = {symbol: 1.0 / len(state["shares"]) for symbol in state["shares"]}
        submitted = weights is not None
        return weights

    return run_discovery_strategy(
        data,
        snapshot_id,
        partition_content_hash,
        buy_and_hold,
        data_kind=data_kind,
        signal_window_sessions=1,
        initial_cash=initial_cash,
        transaction_cost_bps=transaction_cost_bps,
        slippage_bps=slippage_bps,
        execution_rule_version=execution_rule_version,
        valuation_policy_version=valuation_policy_version,
        lot_sizes=lot_sizes,
        symbol_order=symbol_order,
        trading_cost_policy=trading_cost_policy,
        history_requirements=history_requirements,
        scoring_start=scoring_start,
        prior_history=prior_history,
        decision_policy=decision_policy,
        schema_version=schema_version,
        stock_pool=stock_pool,
        opening_account=opening_account,
    )


def run_discovery_baseline(
    store: Path,
    snapshot_id: str,
    *,
    initial_cash: float = 100_000.0,
    transaction_cost_bps: float = 5.0,
    slippage_bps: float = 0.0,
) -> dict[str, Any]:
    """Run the baseline using only the sealed Discovery partition."""
    _validate_parameters(initial_cash, transaction_cost_bps, slippage_bps)
    receipt = read_discovery(store, snapshot_id, "discovery")
    data = receipt["data"]
    data_kind = receipt["data_kind"]
    sessions = sorted({row["date"] for row in data["calendar"]})
    if not sessions:
        raise ValueError("The Discovery partition has no trading sessions.")

    raw_bars = _index_rows(data["raw_bars"], "raw_bars")
    derived = _index_rows(data["derived"], "derived")
    actions = _index_actions(data["corporate_actions"])
    signal, signal_gaps = _first_signal(sessions, derived)

    shares = {symbol: 0.0 for symbol in ETF_SYMBOLS}
    cash = float(initial_cash)
    receivables: list[dict[str, Any]] = []
    unresolved_actions: dict[str, list[dict[str, str]]] = {
        symbol: [] for symbol in ETF_SYMBOLS
    }
    fills: list[dict[str, Any]] = []
    order_attempts: list[dict[str, Any]] = []
    valuation_gaps: list[dict[str, str]] = []
    equity_curve: list[dict[str, Any]] = []
    fees_paid = 0.0
    slippage_paid = 0.0
    signal_attempted = False

    fee_rate = transaction_cost_bps / 10_000.0
    slippage_rate = slippage_bps / 10_000.0

    for day in sessions:
        day_actions = actions.get(day, [])
        _apply_actions(
            day, day_actions, shares, cash, receivables, unresolved_actions
        )
        for item in receivables[:]:
            if item["pay_date"] <= day:
                cash += item["amount"]
                receivables.remove(item)

        if signal is not None and not signal_attempted and day == signal["execution_date"]:
            signal_attempted = True
            open_cutoff = datetime.combine(
                datetime.fromisoformat(day).date(), time(9, 30), tzinfo=_CN_TZ
            )
            missing_opens = [
                symbol for symbol in ETF_SYMBOLS
                if not is_executable_open(
                    raw_bars.get((day, symbol)), open_cutoff, data_kind=data_kind
                )
            ]
            attempt = {
                "signal_date": signal["date"],
                "date": day,
                "attempts": 1,
                "status": "not_filled" if missing_opens else "filled",
            }
            if missing_opens:
                attempt["reason"] = "missing_or_unconfirmed_open"
                attempt["missing_symbols"] = missing_opens
            else:
                day_fills, cash, shares, fees, slippage = _buy_target(
                    day, raw_bars, cash, fee_rate, slippage_rate
                )
                fills.extend(day_fills)
                fees_paid += fees
                slippage_paid += slippage
            order_attempts.append(attempt)

        nav_point, gaps = _valuation(
            day, raw_bars, shares, cash, receivables, unresolved_actions,
            data_kind=data_kind,
        )
        equity_curve.append(nav_point)
        valuation_gaps.extend(gaps)

    final_nav = equity_curve[-1]["nav"]
    metrics = {
        "total_return": (
            final_nav / initial_cash - 1.0 if final_nav is not None else None
        ),
        "fees_paid": fees_paid,
        "slippage_paid": slippage_paid,
    }
    return {
        "schema_version": 1,
        "data_kind": data_kind,
        "snapshot_id": receipt["snapshot_id"],
        "partition": "discovery",
        "partition_content_hash": receipt["content_hash"],
        "price_roles": {
            "signal": {
                "source": "derived.value",
                "basis": "total_return",
                "dividend_reinvestment": "unadjusted_ex_dividend_close",
            },
            "execution": {
                "source": "raw_bars.open",
                "basis": "unadjusted",
                "costs_frozen_at_run": {
                    "transaction_cost_bps": transaction_cost_bps,
                    "slippage_bps": slippage_bps,
                },
            },
            "valuation": {
                "source": "raw_bars.close",
                "basis": "unadjusted",
                "includes": ["cash", "dividend_receivables"],
            },
        },
        "initial_cash": initial_cash,
        "signals": [signal] if signal is not None else [],
        "signal_gaps": signal_gaps,
        "order_attempts": order_attempts,
        "fills": fills,
        "equity_curve": equity_curve,
        "ending_equity": final_nav,
        "metrics": metrics,
        "gaps": {
            "raw_bars": _data_gaps(
                sessions, raw_bars, "raw_bars", data_kind=data_kind
            ),
            "derived": _data_gaps(
                sessions, derived, "derived",
                raw_bars=raw_bars, data_kind=data_kind,
            ),
            "valuation": valuation_gaps,
        },
    }


def _validate_parameters(
    initial_cash: float, transaction_cost_bps: float, slippage_bps: float
) -> None:
    for name, value in (
        ("initial_cash", initial_cash),
        ("transaction_cost_bps", transaction_cost_bps),
        ("slippage_bps", slippage_bps),
    ):
        if isinstance(value, bool) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{name} must be finite and nonnegative.")
    if initial_cash <= 0:
        raise ValueError("initial_cash must be greater than zero.")
    if transaction_cost_bps >= 10_000 or slippage_bps >= 10_000:
        raise ValueError("transaction_cost_bps and slippage_bps must be less than 10,000.")


def _index_rows(rows: list[dict], kind: str) -> dict[tuple[str, str], dict]:
    indexed = {}
    for row in rows:
        key = (row["date"], row["symbol"])
        if key in indexed:
            raise ValueError(f"Duplicate {kind} row for {key[0]} {key[1]}.")
        indexed[key] = row
    return indexed


def _index_actions(rows: list[dict]) -> dict[str, list[dict]]:
    indexed: dict[str, list[dict]] = {}
    for row in rows:
        indexed.setdefault(row["date"], []).append(row)
    return indexed


def _first_signal(
    sessions: list[str], derived: dict[tuple[str, str], dict]
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    gaps = []
    for index, day in enumerate(sessions[:-1]):
        values = {}
        missing = []
        for symbol in ETF_SYMBOLS:
            row = derived.get((day, symbol))
            if row is None or row.get("value") is None:
                missing.append(symbol)
            else:
                values[symbol] = row["value"]
        if missing:
            gaps.append({"date": day, "missing_symbols": sorted(missing)})
            continue

        available_by = datetime.combine(
            datetime.fromisoformat(sessions[index + 1]).date(),
            time(9, 30),
            tzinfo=_CN_TZ,
        )
        late = [
            symbol for symbol in ETF_SYMBOLS
            if not _available_by(derived[(day, symbol)], available_by)
        ]
        if late:
            gaps.append({
                "date": day,
                "missing_symbols": sorted(late),
                "reason": "total_return_value_not_available_before_next_open",
            })
            continue

        return {
            "date": day,
            "execution_date": sessions[index + 1],
            "target_weights": dict(_TARGET_WEIGHTS),
            "total_return_values": values,
            "window": [day],
        }, gaps
    return None, gaps


def available_by(row: dict, cutoff: datetime) -> bool:
    """Public point-in-time availability check with evidence (trusted seam)."""
    return _available_by(row, cutoff)


def _available_by(row: dict, cutoff: datetime) -> bool:
    value = row.get("available_at")
    evidence = row.get("availability_evidence")
    if not isinstance(value, str) or not isinstance(evidence, str) or not evidence.strip():
        return False
    try:
        available_at = datetime.fromisoformat(value)
    except ValueError:
        return False
    return available_at.tzinfo is not None and available_at <= cutoff


def _instant_by(value: object, cutoff: datetime) -> bool:
    if not isinstance(value, str):
        return False
    try:
        available_at = datetime.fromisoformat(value)
    except ValueError:
        return False
    return available_at.tzinfo is not None and available_at <= cutoff


def is_executable_open(
    row: dict | None,
    cutoff: datetime,
    *,
    data_kind: str = "synthetic",
    execution_rule_version: str = NEXT_OPEN_RULES,
) -> bool:
    """Whether one raw bar confirms an open the execution rule may fill at.

    Legacy rules execute only a normal trading session whose open is known by
    the 09:30 cutoff.  ``actual-open-v1`` instead matches an order that was
    already effective before the open retrospectively, so no publication time
    gates the fill: a ``trading`` row needs a valid open and positive volume,
    and a ``partial_halt`` row also needs the sealed price source and a halt
    window that leaves part of the session open for trading. The daily open is
    a matching base price only. Signal inputs keep their own point-in-time cutoffs
    (ADR 0002).
    """
    if row is None or not _valid_price(row.get("open")):
        return False
    status = row.get("trading_status")
    if execution_rule_version in (ACTUAL_OPEN_RULES, ACTUAL_OPEN_LOT_RULES):
        if not _valid_price(row.get("volume")):
            return False
        if status == "partial_halt":
            return (
                isinstance(row.get("open_source"), Mapping)
                and not halt_covers_session(row.get("halt"), row.get("date"))
            )
        return status == "trading"
    if status != "trading" or not _valid_price(row.get("volume")):
        return False
    if data_kind == "real":
        return _instant_by(row.get("open_available_at"), cutoff)
    return _available_by(row, cutoff)


def _target_shares_at_open(
    weights: Mapping[str, float],
    open_prices: Mapping[str, float | None],
    cash: float,
    shares: Mapping[str, float],
) -> dict[str, float]:
    """Size targets when every held symbol has an executable open."""
    open_equity = cash + math.fsum(
        shares[symbol] * price
        for symbol in ETF_SYMBOLS
        if (price := open_prices.get(symbol)) is not None
    )
    return {
        symbol: (
            open_equity * weights.get(symbol, 0.0) / price
            if (price := open_prices.get(symbol)) is not None
            else 0.0
        )
        for symbol in ETF_SYMBOLS
    }


def _match_actual_open_day(
    day: str,
    signal: dict[str, Any],
    weights: Mapping[str, float],
    open_prices: Mapping[str, float | None],
    raw_bars: Mapping[tuple[str, str], dict],
    cash: float,
    shares: dict[str, float],
    fee_rate: float,
    slippage_rate: float,
) -> tuple[dict[str, Any], list[dict[str, Any]], float, dict[str, float], dict[str, float]]:
    """Match every required symbol at its own executable open, sells first.

    A required symbol without an executable open is recorded unfilled and keeps
    its cash or shares. A held symbol without one makes the day's total equity
    unknowable, leaving equity-dependent orders unfilled with
    ``equity_basis_unknown``. Explicit exits still sell in full at their usable
    opens, and the cash cap can size the only buy for a single 100% target.
    The unpriced symbols keep their sealed-row reasons, and ``basket_complete``
    stays false while any required symbol is unfilled.
    """
    required = [
        symbol
        for symbol in ETF_SYMBOLS
        if weights.get(symbol, 0.0) > _EPSILON or shares[symbol] > _EPSILON
    ]
    unfilled_reasons = {
        symbol: unfilled_reason(raw_bars.get((day, symbol)))
        for symbol in required
        if open_prices.get(symbol) is None
    }
    cash_capped_buy = None
    if any(shares[symbol] > _EPSILON for symbol in unfilled_reasons):
        exits = {
            symbol
            for symbol in required
            if weights.get(symbol, 0.0) <= _EPSILON
            and shares[symbol] > _EPSILON
            and open_prices.get(symbol) is not None
        }
        target_shares = {
            symbol: 0.0 if symbol in exits else shares[symbol]
            for symbol in ETF_SYMBOLS
        }
        positive_targets = [
            symbol for symbol in required if weights.get(symbol, 0.0) > _EPSILON
        ]
        for symbol in positive_targets:
            unfilled_reasons.setdefault(symbol, "equity_basis_unknown")
        if len(positive_targets) == 1 and weights[positive_targets[0]] == 1.0:
            # At 100%, the target's own market value cancels from its buy size.
            # Cash and other holdings' open value bound demand from below. The
            # realized sell net and buy costs only reduce what cash can buy.
            cash_capped_buy = positive_targets[0]
    else:
        target_shares = _target_shares_at_open(weights, open_prices, cash, shares)

    day_fills, cash, shares, costs = _rebalance_at_open(
        pd.Timestamp(day),
        open_prices,
        target_shares,
        cash,
        shares,
        fee_rate,
        slippage_rate,
        cash_capped_buy=cash_capped_buy,
    )
    traded = {fill["symbol"] for fill in day_fills}
    unfilled = [
        {"symbol": symbol, "reason": unfilled_reasons[symbol]}
        for symbol in required
        if symbol in unfilled_reasons and symbol not in traded
    ]
    attempt = {
        "signal_date": signal["date"],
        "date": day,
        "attempts": 1,
        "status": (
            "filled" if not unfilled
            else "partially_filled" if day_fills
            else "not_filled"
        ),
        "filled_symbols": [
            symbol for symbol in ETF_SYMBOLS if symbol in traded
        ],
        "unfilled": unfilled,
        "basket_complete": not unfilled,
    }
    return attempt, day_fills, cash, shares, costs


def unfilled_reason(row: dict | None) -> str:
    """Classify a required symbol the sealed row shows cannot match today."""
    return classify_unfilled_reason(row)


def _close_available(row: dict, cutoff: datetime, data_kind: str) -> bool:
    if data_kind == "real":
        return _instant_by(row.get("close_available_at"), cutoff)
    return _available_by(row, cutoff)


def _valid_price(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and value > 0
    )


def _buy_target(
    day: str,
    raw_bars: dict[tuple[str, str], dict],
    cash: float,
    fee_rate: float,
    slippage_rate: float,
) -> tuple[list[dict[str, Any]], float, dict[str, float], float, float]:
    denominator = (1.0 + slippage_rate) * (1.0 + fee_rate)
    invested_notional = cash / denominator
    quantities: dict[str, float] = {}
    for symbol in ETF_SYMBOLS:
        open_price = float(raw_bars[(day, symbol)]["open"])
        quantities[symbol] = (
            invested_notional * _TARGET_WEIGHTS[symbol] / open_price
        )

    day_fills = []
    fees_paid = slippage_paid = total_debit = 0.0
    for symbol in ETF_SYMBOLS:
        raw_open = float(raw_bars[(day, symbol)]["open"])
        quantity = quantities[symbol]
        execution_price = raw_open * (1.0 + slippage_rate)
        notional = quantity * execution_price
        fee = notional * fee_rate
        slippage = quantity * (execution_price - raw_open)
        total_debit += notional + fee
        fees_paid += fee
        slippage_paid += slippage
        day_fills.append({
            "date": day,
            "symbol": symbol,
            "quantity": quantity,
            "raw_open": raw_open,
            "price": execution_price,
            "price_basis": "unadjusted_open",
            "notional": notional,
            "fee": fee,
            "slippage": slippage,
        })
    cash -= total_debit
    if abs(cash) <= _EPSILON * max(1.0, invested_notional):
        cash = 0.0
    return day_fills, cash, quantities, fees_paid, slippage_paid


def _valid_action_sequence(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 1


def _validate_action(day: str, action: dict, cutoff: datetime) -> str | None:
    if (
        not _available_by(action, cutoff)
        or not isinstance(action.get("terms_evidence"), str)
        or not action["terms_evidence"].strip()
    ):
        return "corporate_action_terms_or_availability_unknown"
    action_type = action.get("type")
    if action_type == "cash_dividend":
        amount = action.get("cash_per_share")
        pay_date = action.get("pay_date")
        if (
            not _valid_price(amount)
            or not isinstance(pay_date, str)
            or not pay_date
        ):
            return "cash_dividend_terms_unknown"
        try:
            datetime.fromisoformat(pay_date).date()
        except ValueError:
            return "cash_dividend_terms_unknown"
        if pay_date < day:
            return "cash_dividend_pay_date_precedes_ex_date"
        return None
    if action_type == "share_adjustment":
        if not _valid_price(action.get("ratio")):
            return "share_adjustment_ratio_unknown"
        return None
    return "corporate_action_type_unknown"


def _apply_single_action(
    day: str,
    symbol: str,
    action: dict,
    shares: dict[str, float],
    receivables: list[dict[str, Any]],
    applied_actions: dict[str, list[dict[str, Any]]] | None,
) -> None:
    action_type = action["type"]
    if action_type == "cash_dividend":
        quantity = shares[symbol]
        amount = action["cash_per_share"]
        receivables.append({
            "symbol": symbol,
            "ex_date": day,
            "pay_date": action["pay_date"],
            "quantity": quantity,
            "cash_per_share": amount,
            "amount": quantity * amount,
        })
        if applied_actions is not None:
            applied_actions[symbol].append(dict(action))
    elif action_type == "share_adjustment":
        shares[symbol] *= action["ratio"]
        if applied_actions is not None:
            applied_actions[symbol].append(dict(action))


def _apply_actions(
    day: str,
    actions: list[dict],
    shares: dict[str, float],
    cash: float,
    receivables: list[dict[str, Any]],
    unresolved: dict[str, list[dict[str, str]]],
    *,
    applied_actions: dict[str, list[dict[str, Any]]] | None = None,
    enforce_action_order: bool = False,
) -> float:
    cutoff = datetime.combine(
        datetime.fromisoformat(day).date(), time(9, 30), tzinfo=_CN_TZ
    )
    if not enforce_action_order:
        for action in actions:
            symbol = action["symbol"]
            if shares[symbol] <= _EPSILON:
                continue
            error = _validate_action(day, action, cutoff)
            if error is not None:
                unresolved[symbol].append({"date": day, "reason": error})
                continue
            _apply_single_action(day, symbol, action, shares, receivables, applied_actions)
        return cash

    by_symbol: dict[str, list[dict]] = {}
    for action in actions:
        by_symbol.setdefault(action["symbol"], []).append(action)
    for symbol, sym_actions in by_symbol.items():
        if shares[symbol] <= _EPSILON:
            continue
        if len(sym_actions) > 1:
            sequences = [action.get("sequence") for action in sym_actions]
            if not all(
                "sequence" in action and _valid_action_sequence(seq)
                for action, seq in zip(sym_actions, sequences, strict=True)
            ) or len(set(sequences)) != len(sequences):
                unresolved[symbol].append({
                    "date": day,
                    "reason": "corporate_action_order_ambiguous",
                })
                continue
            sym_actions = sorted(sym_actions, key=lambda item: item["sequence"])
        elif "sequence" in sym_actions[0] and not _valid_action_sequence(
            sym_actions[0]["sequence"]
        ):
            unresolved[symbol].append({
                "date": day,
                "reason": "corporate_action_order_ambiguous",
            })
            continue

        errors = [
            error
            for action in sym_actions
            if (error := _validate_action(day, action, cutoff)) is not None
        ]
        if errors:
            for error in errors:
                unresolved[symbol].append({"date": day, "reason": error})
            continue

        for action in sym_actions:
            _apply_single_action(day, symbol, action, shares, receivables, applied_actions)
    return cash


def _valuation(
    day: str,
    raw_bars: dict[tuple[str, str], dict],
    shares: dict[str, float],
    cash: float,
    receivables: list[dict[str, Any]],
    unresolved: dict[str, list[dict[str, str]]],
    *,
    data_kind: str = "synthetic",
    schema_version: int | None = None,
    symbols: Sequence[str] = ETF_SYMBOLS,
    personal_history: bool = False,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    holdings = {}
    gaps = []
    market_value = 0.0
    valid = True
    allow_partial_halt = data_kind == "real" or (
        schema_version is not None and schema_version >= 3
    )
    close_cutoff = datetime.combine(
        datetime.fromisoformat(day).date(), time(23, 59, 59), tzinfo=_CN_TZ
    )
    for symbol in symbols:
        quantity = shares[symbol]
        row = raw_bars.get((day, symbol))
        status = row.get("trading_status") if row is not None else None
        markable = status == "trading" or (
            allow_partial_halt and status == "partial_halt"
        )
        close = row.get("close") if row is not None else None
        if quantity > _EPSILON and (
            row is None
            or not markable
            or not _valid_price(close)
            or not (close_available(row, close_cutoff, data_kind, personal_history=True)
                    if personal_history else _close_available(row, close_cutoff, data_kind))
        ):
            valid = False
            gap = {
                "date": day,
                "symbol": symbol,
                "reason": "missing_or_unconfirmed_unadjusted_close",
            }
            if data_kind == "real" and status in ("partial_halt", "suspended", "unknown"):
                gap["trading_status"] = status
                gap["status_reason"] = {
                    "partial_halt": "partial_halt_no_confirmed_close",
                    "suspended": "suspended_no_confirmed_close",
                    "unknown": "unknown_trading_status",
                }[status]
                if row is not None and isinstance(row.get("halt"), dict):
                    gap["halt"] = row["halt"]
            gaps.append(gap)
            close = None
        if unresolved[symbol]:
            valid = False
            for action_gap in unresolved[symbol]:
                gaps.append({"symbol": symbol, **action_gap})
        value = quantity * float(close) if quantity > _EPSILON and _valid_price(close) else 0.0
        market_value += value
        holdings[symbol] = {
            "quantity": quantity,
            "close": close,
            "market_value": value if close is not None or quantity <= _EPSILON else None,
        }

    receivable_total = math.fsum(item["amount"] for item in receivables)
    nav = cash + market_value + receivable_total if valid else None
    return {
        "date": day,
        "nav": nav,
        "cash": cash,
        "market_value": market_value if valid else None,
        "dividend_receivables": receivable_total if valid else None,
        "receivables": [dict(item) for item in receivables],
        "holdings": holdings,
    }, gaps


def _data_gaps(
    sessions: list[str],
    rows: dict[tuple[str, str], dict],
    kind: str,
    *,
    raw_bars: dict[tuple[str, str], dict] | None = None,
    data_kind: str = "synthetic",
    symbols: Sequence[str] = ETF_SYMBOLS,
) -> list[dict[str, Any]]:
    required = ("open", "close") if kind == "raw_bars" else ("value",)
    gaps = []
    for day in sessions:
        for symbol in sorted(symbols):
            row = rows.get((day, symbol))
            missing = [
                field for field in required
                if row is None or row.get(field) is None
            ]
            if kind == "raw_bars" and row is not None and row.get("trading_status") == "unknown":
                missing.append("trading_status")
            if not missing:
                continue
            gap = {"date": day, "symbol": symbol, "missing_fields": missing}
            if data_kind == "real":
                _describe_real_gap(gap, row, kind, raw_bars)
            gaps.append(gap)
    return gaps


def _describe_real_gap(
    gap: dict[str, Any],
    row: dict | None,
    kind: str,
    raw_bars: dict[tuple[str, str], dict] | None,
) -> None:
    status_row = row if kind == "raw_bars" else (raw_bars or {}).get(
        (gap["date"], gap["symbol"])
    )
    if status_row is None:
        return
    status = status_row.get("trading_status")
    if status not in ("partial_halt", "suspended", "unknown"):
        return
    gap["trading_status"] = status
    gap["reason"] = (
        {
            "partial_halt": "partial_halt_no_executable_open",
            "suspended": "suspended_session",
            "unknown": "unknown_trading_status",
        }[status]
        if kind == "raw_bars"
        else {
            "partial_halt": "partial_halt_no_confirmed_close",
            "suspended": "suspended_no_confirmed_close",
            "unknown": "unknown_trading_status",
        }[status]
    )
    if isinstance(status_row.get("halt"), dict):
        gap["halt"] = status_row["halt"]
