"""PrajnaTrade's authoritative A-share execution adapter."""

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from prajna_core.contracts import DecisionContext, DecisionTransitionEvent, DecisionTransitionState
from prajna_core.contracts.schema import JsonValue, freeze_json, json_value
from prajna_core.market.decision_state import initial_transition_state, reduce_decision_state
from prajna_core.market.etf_valuation import value_unknown_sessions, verify_provisional_marks
from prajna_core.market.pit import available_by, session_cutoff

from . import legacy_v1
from .decision_runtime import DailyHistory, Decision, DecisionRuntime, RuntimeReplay


class PrajnaTradeAShareAdapter(DecisionRuntime):
    """Bridge contract decisions to frozen V1 A-share replay."""

    def run(
        self, data: dict[str, Any], snapshot_id: str, partition_content_hash: str, *,
        partition_name: str, strategy_state: JsonValue = None,
        history_by_session: DailyHistory | None = None,
        data_kind: str = "synthetic", initial_cash: float = 100_000.0,
        transaction_cost_bps: float = 5.0, slippage_bps: float = 0.0,
        execution_rule_version: str = legacy_v1.ACTUAL_OPEN_RULES,
        valuation_policy_version: str = legacy_v1.STRICT_CLOSE_VALUATION,
        decision_policy: Mapping[str, Any] | None = None, signal_window_sessions: int = 1,
        lot_sizes: Mapping[str, int] | None = None, symbol_order: Sequence[str] | None = None,
        trading_cost_policy: Mapping[str, Any] | None = None,
        history_requirements: list[dict] | None = None,
        prior_history: tuple[list[str], list[dict]] | None = None,
        scoring_start: str | None = None, schema_version: int | None = None,
        stock_pool: Mapping[str, Any] | None = None, opening_account: dict[str, Any] | None = None,
    ) -> RuntimeReplay:
        """Use authorized V1 partition inputs; return native accounting evidence unchanged."""
        if execution_rule_version not in (legacy_v1.ACTUAL_OPEN_RULES, legacy_v1.ACTUAL_OPEN_LOT_RULES):
            raise ValueError("A-share decision replay requires an actual-open execution rule")
        automatic_etf = stock_pool is not None and stock_pool.get("version") == "cn-etf-authority-v1"
        band_policy = automatic_etf or any(row.get("execution_price_band_required") for row in data["raw_bars"])
        if band_policy and (stock_pool is None or execution_rule_version != legacy_v1.ACTUAL_OPEN_LOT_RULES):
            raise ValueError("Automatic ETF history requires evidence-aware actual-open lots.")
        marks = verify_provisional_marks(data) if partition_name == "discovery" else {}
        valuation_only = frozenset(
            (row["date"], row["symbol"]) for row in data["raw_bars"]
            if partition_name == "discovery" and row.get("trading_status") == "unknown"
            and row.get("valuation_basis") == "observed_close_status_unverified" and row.get("open") is None
            and not (row.get("status_conflict") or row.get("close_conflict"))
            and legacy_v1.valid_price(row.get("close")) and legacy_v1.valid_price(row.get("volume"))
            and available_by(row.get("close_available_at"), session_cutoff(row["date"]))
        )
        late = {
            (row["symbol"], row["date"]) for row in data["raw_bars"]
            if row.get("execution_blocker") == "quote_available_after_session"
            or partition_name == "discovery" and (
                (row.get("status_available_at") and not available_by(
                    row["status_available_at"], session_cutoff(row["date"], opening=True),
                ))
                or (row.get("execution_price_band_required") and row.get("close_available_at") and not available_by(
                    row["close_available_at"], session_cutoff(row["date"]),
                ))
            )
        }
        missing_bands = {
            (row["symbol"], row["date"]) for row in data["raw_bars"]
            if (automatic_etf or row.get("execution_price_band_required")) and row.get("trading_status") in {"trading", "partial_halt"}
            and not _has_price_band(row)
        }
        # Leave the actual market panel and valuation closes intact. Only
        # the execution view has a non-executable open without band evidence.
        non_executable = missing_bands | late
        engine_data = {**data, "raw_bars": [
            {**row, "open": None} if (row["symbol"], row["date"]) in non_executable else row
            for row in data["raw_bars"]
        ]} if non_executable else data
        policy = legacy_v1.normalize_decision_policy(
            legacy_v1.AFTER_CLOSE_COMMON_POLICY if decision_policy is None else decision_policy,
        )
        policy["monthly_decision_session"] = legacy_v1.scheduled_monthly_session(decision_policy)
        decisions: dict[str, Decision] = {}
        state = json_value(freeze_json(strategy_state))

        def on_close(_observations, observed: dict[str, Any]):
            nonlocal state
            day = observed["signal_date"]
            context = DecisionContext(
                signal_date=day, cash=observed["cash"], shares=observed["shares"],
                equity=observed["equity"], month_session=observed["month_session"],
                week_start=observed["week_start"],
                rebalance_anchor_date=observed["rebalance_anchor_date"],
                last_filled_target=observed["last_filled_target"],
                last_monthly_filled_target=observed["last_monthly_filled_target"],
                previous_order_attempted=observed["previous_order_attempted"],
                prior_close_weights=observed["prior_close_weights"],
                deferred_monthly=observed["deferred_monthly"],
                monthly_deferral=observed.get("monthly_deferral"),
            )
            intent, state = self.decide(context, state, history=(history_by_session or {}).get(day))
            if (
                intent.fixed_amounts is not None or intent.purpose_orders is not None
            ) and execution_rule_version != legacy_v1.ACTUAL_OPEN_LOT_RULES:
                raise ValueError("Amount-based A-share intents require actual-open-lot-v1")
            decisions[day] = (intent, state)
            return intent.to_legacy()

        # The frozen stock-pool engine uses "discovery" as its replay mode,
        # even for a separately authorized V2 Trailing slice.
        replay_mode = "discovery" if stock_pool is not None and partition_name == "trailing" else partition_name
        receipt = legacy_v1.run_partition_strategy(
            engine_data, snapshot_id, partition_content_hash, on_close, partition_name=replay_mode,
            data_kind=data_kind, initial_cash=initial_cash, transaction_cost_bps=transaction_cost_bps,
            slippage_bps=slippage_bps, execution_rule_version=execution_rule_version,
            valuation_policy_version=valuation_policy_version, decision_policy=policy,
            signal_window_sessions=signal_window_sessions, lot_sizes=lot_sizes,
            symbol_order=symbol_order, trading_cost_policy=trading_cost_policy,
            history_requirements=history_requirements, prior_history=prior_history,
            scoring_start=scoring_start, schema_version=schema_version, stock_pool=stock_pool,
            opening_account=opening_account, valuation_only=valuation_only,
        )
        receipt["partition_name"] = partition_name
        calendar = {row["date"] for row in data["calendar"]}
        if prior_history is not None:
            first_day = min(calendar)
            calendar.update(day for day in prior_history[0] if day < first_day)
        needed = (
            signal_window_sessions if history_requirements is None
            else max((item["observations"] for item in history_requirements), default=1)
        )
        platform = _replay_transitions(
            receipt, sorted(calendar), policy, needed, next(iter(decisions), None),
            use_lots=execution_rule_version == legacy_v1.ACTUAL_OPEN_LOT_RULES,
        )
        if missing_bands:
            receipt["unverified_price_bands"] = [
                {"symbol": symbol, "date": day, "reason": "unverified_price_band"}
                for symbol, day in sorted(missing_bands, key=lambda row: (row[1], row[0]))
            ]
        if partition_name == "discovery" and (marks or band_policy):
            curve = value_unknown_sessions(receipt["equity_curve"], marks)
            status = {(row["symbol"], row["date"]): row.get("trading_status") for row in data["raw_bars"]}
            unvalued = [point["date"] for point in curve if point["nav"] is None and any(
                holding.get("quantity") and status.get((symbol, point["date"])) in (None, "unknown")
                for symbol, holding in point["holdings"].items()
            )]
            if unvalued:
                raise ValueError(f"Unsafe or missing holding valuation on {', '.join(unvalued)}")
            receipt["provisional_valuation"] = {
                "sessions": [point["date"] for point in curve if point.get("valuation_basis") == "provisional"],
                "legacy_metrics_exclude_provisional": True,
            }
            receipt["equity_curve"] = curve
            incomplete = [point["date"] for point in curve if point["nav"] is None
                          or point.get("valuation_basis") == "provisional"]
            if incomplete:
                receipt["scoring"] = {"status": "incomplete_valuation", "sessions": incomplete}
                for metric in ("total_return", "max_drawdown", "sharpe"):
                    receipt["metrics"][metric] = None
        return RuntimeReplay(decisions, state, platform, receipt)


def _has_price_band(row: Mapping) -> bool:
    limits = row.get("price_limits")
    if not isinstance(limits, Mapping):
        return False
    if not isinstance(limits.get("evidence"), str) or not limits["evidence"].strip():
        return False
    low, high = limits.get("lower"), limits.get("upper")
    opening = row.get("open")
    return (legacy_v1.valid_price(low) and legacy_v1.valid_price(high)
            and legacy_v1.valid_price(opening) and low < high and low <= opening <= high)


def _replay_transitions(
    receipt: dict[str, Any], calendar: list[str], policy: dict[str, Any],
    warmup: int, first_ready: str | None, *, use_lots: bool,
) -> DecisionTransitionState:
    """Project the authoritative V1 receipt into the shared platform state."""
    state = initial_transition_state()
    records = {record["date"]: record for record in receipt["decision_records"]}
    signals = {signal["date"]: signal for signal in receipt["signals"]}
    attempts = {attempt["date"]: attempt for attempt in receipt["order_attempts"]}
    days = [point["date"] for point in receipt["equity_curve"]]
    month_counts: Counter[str] = Counter()
    positions = {}
    for index, day in enumerate(calendar, start=1):
        month_counts[day[:7]] += 1
        positions[day] = (index, month_counts[day[:7]])

    def apply(event: DecisionTransitionEvent) -> None:
        nonlocal state
        state = reduce_decision_state(state, event)["state"]

    for day, next_day in zip(days, [*days[1:], None], strict=True):
        apply({"kind": "session_opened", "session": day})
        if (attempt := attempts.get(day)) is not None:
            signal = signals[attempt["signal_date"]]
            complete = bool(attempt["batch_complete"]) if use_lots else attempt["status"] == "filled"
            apply({
                "kind": "settled", "attempt": attempt, "signal_date": signal["date"],
                "purpose": signal["purpose"], "target_weights": signal.get("target_weights", {}),
                "batch_ok": complete and "purpose_orders" not in signal,
            })
        if (record := records.get(day)) is not None and record["signal_status"] == "paused":
            position, month_session = positions[day]
            pause = record["signal_pause"]
            apply({
                "kind": "monthly_paused", "session": day, "month_session": month_session,
                "scheduled_month_session": policy["monthly_decision_session"],
                "deferral_enabled": bool(policy.get("monthly_deferral")),
                "warmup_ready": (first_ready is not None and first_ready < day) or position >= warmup,
                "deferral_reason": pause.get("reasons") or pause.get("code"),
            })
        if (signal := signals.get(day)) is not None and signal["purpose"] == "monthly":
            apply({"kind": "monthly_emitted", "session": day, "execution_date": signal["execution_date"]})
        apply({"kind": "session_closed", "session": day, "next_session": next_day})
    apply({"kind": "replay_ended"})
    native = receipt["strategy_state"]
    if any(state[key] != native[key] for key in (
        "rebalance_anchor_date", "last_filled_target", "last_monthly_filled_target",
        "previous_order_attempted",
    )) or state["monthly_deferrals"] != receipt["monthly_deferrals"]:
        raise RuntimeError("Shared decision transitions differ from authoritative A-share replay")
    return state
