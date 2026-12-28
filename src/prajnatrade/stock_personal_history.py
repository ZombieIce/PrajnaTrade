"""A non-published personal historical view of one verified stock Data build."""

from datetime import datetime, time

from prajnatrade.asset_class import ETF, asset_class
from prajnatrade.data_replay import cash_events_from_facts, derive_stock_series
from prajnatrade.market_replay import (
    personal_daily_close_assumption,
    personal_date_only_price_sources,
    personal_reference_release_at,
    personal_risk_warning_marks,
    personal_suspension_bridge,
)
from prajnatrade.trading_status import CN_TZ

PERSONAL_HISTORY = "personal_stock_daily_history_v1"


def personal_history_rows(manifest: dict, rows: dict, market_evidence: dict) -> tuple[dict, int]:
    """Project date-only historical observations without changing their archive.

    Only price clocks are assumed after the actual session close. All original
    event observations, share actions, quality flags and received timestamps
    are retained. The derived chain is replayed with its existing economics,
    not blanket-backdated; a known late action or price remains late.
    """
    if asset_class(manifest["stock_pool"]) == ETF:
        raise ValueError("ETF personal history already uses its own published research path.")
    sources = {entry["id"]: entry for entry in manifest["evidence"]}
    date_only_ids = personal_date_only_price_sources(sources, market_evidence)
    status_rows = {(identifier, record["date"]): record for identifier, payload in market_evidence.items()
                   if sources[identifier]["kind"] == "trading_status"
                   for record in payload.get("records", ())}
    restricted = personal_risk_warning_marks(manifest, rows["raw_bars"], sources, market_evidence, date_only_ids)
    selection_gaps = {(gap["symbol"], gap["date"]): gap["reason"] for gap in manifest["quality"]["gaps"]
                      if "execution" in gap["impacts"]}
    bars, derived_inputs, assumed = [], [], 0
    for row in rows["raw_bars"]:
        close = personal_daily_close_assumption(row, sources, date_only_ids)
        if close is None:
            bridge = personal_suspension_bridge(row, sources, status_rows)
            if bridge is None:
                mark = restricted.get((row["symbol"], row["date"]))
                reason = selection_gaps.get((row["symbol"], row["date"]))
                bars.append({**row, "personal_history_assumption": PERSONAL_HISTORY,
                             **({"personal_selection_reason": reason} if reason else {}), **(mark or {})}
                            if mark or reason else row)
                derived_inputs.append(row)
            else:
                bars.append({**row, "personal_history_assumption": PERSONAL_HISTORY,
                             "personal_suspension_bridge_at": bridge})
                derived_inputs.append({**row, "available_at": bridge})
            continue
        bars.append({**row, "personal_history_assumption": PERSONAL_HISTORY,
                     "personal_close_available_at": close})
        # Only the unchanged derivation algorithm sees this temporary clock.
        # The original archival fields remain intact in the returned view.
        derived_inputs.append({**row, "available_at": close, "close_available_at": close})
        assumed += 1
    for index, row in enumerate(bars):
        release = personal_reference_release_at(row, sources, status_rows)
        if release is not None:
            opening = datetime.combine(datetime.fromisoformat(row["date"]).date(), time(9, 30), tzinfo=CN_TZ)
            bars[index] = {**row, "personal_history_assumption": PERSONAL_HISTORY,
                           "personal_reference_release_at": release,
                           "personal_open_reference_late": datetime.fromisoformat(release) > opening}
    _, ex_terms = cash_events_from_facts(rows["dividend_facts"])
    shares = [row for row in rows["corporate_actions"] if row["type"] == "share_adjustment"]
    replayed = derive_stock_series(derived_inputs, ex_terms, shares)
    derived = []
    # Recomputing timestamps must never change the verified economic series.
    for actual, research in zip(rows["derived"], replayed, strict=True):
        if (actual["date"], actual["symbol"], actual["value"]) != (
            research["date"], research["symbol"], research["value"]
        ):
            raise ValueError("Personal history projection changed the verified derived values.")
        if research["available_at"] != actual["available_at"]:
            derived.append({**actual, "personal_history_assumption": PERSONAL_HISTORY,
                            "personal_available_at": research["available_at"]})
        else:
            derived.append(actual)
    return {**rows, "raw_bars": bars, "derived": derived}, assumed


def replay_personal_stock_history(
    root, build_id, strategy, *, symbols, start, end, warmup_sessions=0,
    signal_cutoff=None, signal_window_sessions=1, initial_cash=100_000.0,
    transaction_cost_bps=5.0, slippage_bps=0.0, trading_cost_policy=None, selection="daily",
):
    """Run the existing stock account loop on an explicit local research slice.

    This produces no sealed Snapshot, Discovery receipt, or Validation use.
    Legacy build integrity verification still reads the complete pinned build;
    the strategy and account loop only receive the chosen symbols and dates.
    """
    from prajnatrade.decision_window import AFTER_CLOSE_COMMON_POLICY, normalize_decision_policy
    from prajnatrade.local_data import read_verified_build
    from prajnatrade.snapshot import canonical_hash, parse_iso_date, stock_pool_lots
    from prajnatrade.snapshot_baseline import run_partition_strategy
    from prajnatrade.stock_coverage import personal_feature_gap_reasons
    from prajnatrade.trading_status import (
        ACTUAL_OPEN_LOT_RULES,
        CARRY_FORWARD_SUSPENDED_VALUATION,
        STRICT_CLOSE_VALUATION,
    )

    if selection not in ("daily", "common"):
        raise ValueError("Select daily or explicit common-member historical research.")
    market_evidence = {}
    manifest, rows = read_verified_build(root, build_id, market_evidence=market_evidence)
    if manifest["quality"].get("market_export_blockers"):
        raise ValueError("The original market build has unresolved calendar or execution blockers.")
    start, end = parse_iso_date(start), parse_iso_date(end)
    pool = manifest["stock_pool"]
    lots = stock_pool_lots(pool)
    symbols = tuple(symbols)
    if not symbols or len(set(symbols)) != len(symbols) or set(symbols) - lots.keys():
        raise ValueError("Select distinct stock symbols from the verified build.")
    calendar = sorted(row["date"] for row in rows["calendar"])
    if (start not in calendar or end not in calendar or start > end
            or end > (manifest.get("market_through") or manifest["quality"]["common_range"]["end"])
            or type(warmup_sessions) is not int
            or not 0 <= warmup_sessions <= calendar.index(start)):
        raise ValueError("Select a verified session interval and available warmup.")
    first = calendar[calendar.index(start) - warmup_sessions]
    selected_pool = {**pool, "securities": [next(s for s in pool["securities"] if s["symbol"] == symbol)
                                            for symbol in symbols]}
    # A total-return chain may depend on earlier priced observations and event
    # terms. Reuse the verified prefix for the selected symbols, never a later
    # quote in the research view. Corporate-action facts retain their clocks.
    selected = {
        kind: [row for row in table if row["date"] <= end and (kind == "calendar" or row["symbol"] in symbols)]
        for kind, table in rows.items()
    }
    research, _ = personal_history_rows(manifest, selected, market_evidence)
    data = {
        kind: [row for row in table if first <= row["date"] <= end or kind == "dividend_facts"]
        for kind, table in research.items()
    }
    policy = normalize_decision_policy(AFTER_CLOSE_COMMON_POLICY, signal_cutoff=signal_cutoff)
    if policy["signal_cutoff"] < "15:00":
        raise ValueError("Personal historical stock decisions must be at or after market close.")
    if selection == "daily":
        semantic_gaps = personal_feature_gap_reasons(manifest, research, policy)
        data["raw_bars"] = [{**row, "personal_history_assumption": PERSONAL_HISTORY,
                             **semantic_gaps[row["date"], row["symbol"]]}
                            if (row["date"], row["symbol"]) in semantic_gaps else row for row in data["raw_bars"]]
    requirements = [{"id": "strategy_lookback", "observations": signal_window_sessions,
                     "mode": "valid_observations"}]
    content_id = canonical_hash({"scope": PERSONAL_HISTORY, "build_id": manifest["build_id"],
                                 "symbols": symbols, "start": start, "end": end, "warmup": warmup_sessions,
                                 "decision_policy": policy, "selection": selection, "rows": data})
    result = run_partition_strategy(
        data, manifest["build_id"], content_id, strategy, partition_name="personal-history",
        data_kind=manifest["data_kind"], signal_window_sessions=signal_window_sessions,
        history_requirements=requirements, scoring_start=start, decision_policy=policy,
        initial_cash=initial_cash, transaction_cost_bps=transaction_cost_bps, slippage_bps=slippage_bps,
        execution_rule_version=ACTUAL_OPEN_LOT_RULES, valuation_policy_version=(
            CARRY_FORWARD_SUSPENDED_VALUATION if selection == "daily" else STRICT_CLOSE_VALUATION),
        lot_sizes={symbol: lots[symbol] for symbol in symbols}, symbol_order=symbols,
        trading_cost_policy=trading_cost_policy, schema_version=3, stock_pool=selected_pool,
        personal_history=True, daily_stock_selection=selection == "daily",
    )
    # Do not present an ordinary private research result as a sealed receipt.
    result.pop("snapshot_id")
    result.pop("partition_content_hash")
    return {**result, "scope": PERSONAL_HISTORY, "build_id": manifest["build_id"],
            "data_kind": manifest["data_kind"], "stock_pool_version": pool["version"], "selection": selection,
            "actual_receipt_replay_verified": False, "historical_correction_risk": True,
            "research_input_hash": content_id, "selected_symbols": list(symbols),
            "warmup_sessions": warmup_sessions, "read_scope": "complete_legacy_build_integrity_verification",
            "assumed_price_sessions": sum("personal_close_available_at" in row for row in data["raw_bars"]),
            "assumed_suspension_bridges": sum("personal_suspension_bridge_at" in row for row in data["raw_bars"])}
