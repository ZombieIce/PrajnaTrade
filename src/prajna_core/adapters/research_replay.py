"""Shared A-share execution for stage-local research comparisons."""

from bisect import bisect_left
from collections.abc import Sequence
from typing import Any

from prajna_core.contracts import MonthlyEqualWeightBenchmark, TargetAllocationIntent
from prajna_core.contracts.schema import text
from prajna_core.market.etf_valuation import market_status_at_close
from prajna_core.registry import StrategyPackage

from . import legacy_v1
from .a_share import PrajnaTradeAShareAdapter
from .decision_runtime import DailyHistory, RuntimeDecision
from .etf_dividends import issuer_payment_terms, suppress_incomplete_dividend_metrics
from .ml4t_research import ML4TResearchAdapter
from .monthly_benchmark import run_monthly_benchmark

_HISTORY_FIELDS = {
    "bars": ("symbol", "open", "high", "low", "close", "volume"),
    "status": ("symbol", "trading_status", "is_st", "limit_up", "limit_down"),
    "corporate_actions": (
        "symbol", "type", "sequence", "cash_per_share", "record_date", "pay_date",
        "ratio", "settlement_basis",
    ),
}


def research_lot_sizes(pool: Any, data_kind: str, market: str) -> dict[str, int]:
    if pool is None:
        if market != "cn_etf":
            raise ValueError("A-share stock Validation requires a frozen stock pool")
        return dict.fromkeys(legacy_v1.ETF_SYMBOLS, 100)
    # Synthetic ETF templates can use invented identifiers; real pools use the native codec.
    securities = pool.get("securities") if isinstance(pool, dict) else None
    if data_kind == "synthetic" and isinstance(securities, list) and securities and all(
        isinstance(row, dict) and type(row.get("symbol")) is str
        and row["symbol"].isascii() and row["symbol"].isidentifier() and row["symbol"].isupper()
        for row in securities
    ):
        if (
            market != "cn_etf" or pool.keys() != {"asset_class", "version", "execution_policy", "securities"}
            or pool["asset_class"] != market or pool["execution_policy"] != legacy_v1.ACTUAL_OPEN_LOT_RULES
            or any(
                row.keys() != {"symbol", "exchange", "lot_size"}
                or row["exchange"] not in ("SZSE", "SSE")
                or type(row["lot_size"]) is not int or row["lot_size"] <= 0 for row in securities
            )
        ):
            raise ValueError("Invalid synthetic ETF pool")
        text(pool["version"], "stock pool version")
        lots = {row["symbol"]: row["lot_size"] for row in securities}
        if len(lots) != len(securities):
            raise ValueError("Duplicate synthetic ETF symbol")
        return lots
    lots = legacy_v1.stock_pool_lots(pool)
    if legacy_v1.asset_class(pool) != market:
        raise ValueError("Validation market differs from the frozen stock pool")
    return lots


def history_counts(package: StrategyPackage) -> dict[str, int]:
    counts = dict(package.manifest.history_requirements)
    if count := package.manifest.warmup_sessions:
        counts["bars"] = max(count, counts.get("bars", 0))
    return counts


def decision_policy(package: StrategyPackage) -> dict[str, Any]:
    schedule = {
        **(package.manifest.to_json()["schedule_policy"] or {}),
        "version": legacy_v1.AFTER_CLOSE_COMMON_POLICY,
    }
    if type(schedule.get("settle_last_open", False)) is not bool:
        raise ValueError("settle_last_open must be a boolean")
    if "signal_note_key" in schedule and not (isinstance(schedule["signal_note_key"], str)
                                              and schedule["signal_note_key"].strip()):
        raise ValueError("signal_note_key must name a strategy state field")
    return {
        **legacy_v1.normalize_decision_policy(schedule),
        **({"signal_note_key": schedule["signal_note_key"]} if "signal_note_key" in schedule else {}),
        **({"settle_last_open": True} if schedule.get("settle_last_open") else {}),
        "monthly_decision_session": legacy_v1.scheduled_monthly_session(schedule),
    }


def authorized_history(
    package: StrategyPackage, calendar: Sequence[str], dev: ML4TResearchAdapter,
    trailing: dict[str, list[dict]] | None, signal_sessions: Sequence[str], *, allow_cold_start: bool = False,
) -> DailyHistory:
    counts = history_counts(package)
    statuses = {(row["date"], row["symbol"]): row for row in dev.tables["trading_status"]}
    bars = [
        dict(row, **{name: status.get(name) for name in (
            "trading_status", "close_available_at", "status_available_at",
            "open_conflict", "close_conflict", "status_conflict",
        )})
        for row in dev.tables["bars"]
        if (status := statuses.get((row["date"], row["symbol"]))) is not None
    ]
    tables = {
        "bars": bars,
        "status": dev.tables["trading_status"],
        "corporate_actions": dev.tables["corporate_actions"],
    }
    if trailing is not None:
        tables["bars"] = [*bars, *trailing["raw_bars"]]
        tables["status"] = [*tables["status"], *trailing["raw_bars"]]
        tables["corporate_actions"] = [*tables["corporate_actions"], *trailing["corporate_actions"]]
    universe = {symbol for req in package.manifest.data_requirements for symbol in req.universe}
    # Look up a bounded window in reverse order. A valid common bar never includes a halt carry mark.
    indexed: dict[str, dict[str, list[dict]]] = {}
    for name in counts:
        indexed[name] = {}
        for row in tables[name]:
            if row["symbol"] in universe:
                indexed[name].setdefault(row["date"], []).append(row)
    history = {}
    policy = decision_policy(package)
    for signal_day in signal_sessions:
        cutoff = legacy_v1.decision_cutoff(signal_day, policy)
        prior_index = bisect_left(calendar, signal_day) - 1
        windows = {}
        for name, count in counts.items():
            window = []
            for index in range(prior_index, -1, -1):
                day = calendar[index]
                rows = indexed[name].get(day, [])
                visible = [
                    row for row in rows if legacy_v1.instant_by(row["available_at"], cutoff)
                    and all(
                        row.get(key) is None or legacy_v1.instant_by(row[key], cutoff)
                        for key in ("close_available_at", "status_available_at")
                    )
                ]
                if name == "bars":
                    visible = [
                        row for row in visible if row.get("trading_status") in ("trading", "partial_halt")
                        and legacy_v1.valid_price(row.get("close"))
                        and not any(row.get(key) for key in ("open_conflict", "close_conflict", "status_conflict"))
                    ]
                if name != "corporate_actions" and (
                    len(visible) != len(universe) or {row["symbol"] for row in visible} != universe
                ):
                    continue
                window.append({"session": day, "rows": [
                    {key: row[key] for key in _HISTORY_FIELDS[name] if key in row}
                    for row in sorted(visible, key=lambda row: (row["symbol"], row.get("sequence", 0)))
                ]})
                if len(window) == count:
                    break
            if len(window) < count:
                if not allow_cold_start:
                    raise ValueError("Insufficient authorized Validation warmup")
                break
            windows[name] = tuple(reversed(window))
        else:
            history[signal_day] = windows
    return history


def run_research_comparison(
    benchmark: str | MonthlyEqualWeightBenchmark,
    decision: RuntimeDecision,
    payload: dict,
    snapshot_id: str,
    content_digest: str,
    *,
    history_by_session: DailyHistory,
    options: dict,
    allow_cold_start: bool = False,
):
    """Run independent decisions over the same authoritative account and market rules."""
    def candidate_at_close(context, state, *, history):
        if allow_cold_start and history is None:
            return TargetAllocationIntent(), state
        return decision(context, state, history=history)

    monthly = isinstance(benchmark, MonthlyEqualWeightBenchmark)
    if monthly and options.get("stock_pool") is None:
        # The default legacy ETF universe has no policy artifact. Still use
        # the native ETF lot account, not the price-only legacy account, for
        # both sides of a monthly comparison.
        options = {**options, "stock_pool": {
            "version": "cn-etf-default-benchmark-v1", "asset_class": "cn_etf",
            "execution_policy": legacy_v1.ACTUAL_OPEN_LOT_RULES,
            "securities": [
                {"symbol": symbol, "exchange": "SZSE" if symbol.startswith("15") else "SSE", "lot_size": lot}
                for symbol, lot in options["lot_sizes"].items()
            ],
        }}
    if monthly:
        payload = {**payload, "raw_bars": [market_status_at_close(row) for row in payload["raw_bars"]]}
        if "dividend_facts" in payload:
            payload["dividend_facts"] = issuer_payment_terms(payload["dividend_facts"])
    strategy = PrajnaTradeAShareAdapter(candidate_at_close).run(
        payload, snapshot_id, content_digest, history_by_session=history_by_session,
        check_open_evidence=monthly, **options,
    )
    if monthly:
        suppress_incomplete_dividend_metrics(strategy.receipt)
        baseline = run_monthly_benchmark(benchmark, payload, snapshot_id, content_digest, options=options)
    else:
        def benchmark_decision(_context, submitted, *, history):
            weights = None if submitted else {benchmark: 1.0}
            return TargetAllocationIntent(weights=weights), True

        baseline = PrajnaTradeAShareAdapter(benchmark_decision).run(payload, snapshot_id, content_digest, **options)
    return strategy, baseline
