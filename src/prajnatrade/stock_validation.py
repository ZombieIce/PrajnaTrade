"""Frozen contract for formal stock comparison."""

import re
from pathlib import Path
from typing import Any

from prajnatrade.snapshot import canonical_hash


def dividend_baseline(pool: dict[str, Any]) -> dict[str, Any]:
    """Identify V1 by its recipe and exact ordered pool, not by a plugin alias."""
    body = {
        "name": "Dividend Baseline V1",
        "version": "dividend-baseline-v1",
        "allocation": "equal_weight",
        "schedule": "submit_once_at_first_ready_decision_then_hold",
        "cash_dividends": "retain_cash",
        "stock_pool_hash": canonical_hash(pool),
    }
    return {**body, "baseline_id": canonical_hash(body)}


def freeze_dividend_baseline(pool, request, plugin_registry):
    """Pin the operator-selected local strategy and its normalized inputs."""
    from prajnatrade.experiment import (
        MAX_SIGNAL_WINDOW_SESSIONS,
        signal_window_sessions,
        strategy_history_requirements,
    )
    from prajnatrade.strategies import normalize_strategy_spec

    if not isinstance(request, dict) or not (
        "family" in request and request.keys() <= {"family", "parameters", "history_requirements"}
    ):
        raise ValueError("Dividend Baseline strategy must declare a family and optional parameters and history.")
    strategy = normalize_strategy_spec(request, plugin_registry=plugin_registry)
    if "plugin" not in strategy:
        raise ValueError("A confirmed Dividend Baseline must use a local plugin.")
    window = signal_window_sessions(strategy)
    if not 1 <= window <= MAX_SIGNAL_WINDOW_SESSIONS:
        raise ValueError("Dividend Baseline lookback is outside the supported range.")
    requirements = strategy_history_requirements({
        **strategy, **({"history_requirements": request["history_requirements"]}
                       if "history_requirements" in request else {}),
    })
    body = {
        "name": "Dividend Baseline V1", "version": "dividend-baseline-v1",
        "kind": "researcher_confirmed_plugin", "stock_pool_hash": canonical_hash(pool),
        "strategy": strategy, "signal_window_sessions": window,
        "history_requirements": requirements,
    }
    return {**body, "baseline_id": canonical_hash(body)}


def verify_dividend_baseline(baseline, pool, plugin_registry):
    """Check the frozen identity and re-approve its plugin before any trailing read."""
    if baseline == dividend_baseline(pool):
        return None
    from prajnatrade.plugins import verify_plugin_identity

    body = {key: value for key, value in baseline.items() if key != "baseline_id"}
    if (
        body.get("kind") != "researcher_confirmed_plugin"
        or body.get("stock_pool_hash") != canonical_hash(pool)
        or baseline.get("baseline_id") != canonical_hash(body)
    ):
        raise ValueError("The frozen Dividend Baseline cannot be reproduced.")
    return verify_plugin_identity(baseline["strategy"]["plugin"], plugin_registry)


def run_dividend_baseline(
    data, snapshot_id, partition_hash, *, baseline, stock_pool, plugin_registry=None, **options,
):
    """Run the exact V1 recipe with a fresh strategy instance for each replay."""
    from prajnatrade.snapshot_baseline import run_discovery_strategy

    entry = verify_dividend_baseline(baseline, stock_pool, plugin_registry)
    if entry is not None:
        from prajnatrade.plugins import make_plugin_strategy

        strategy = make_plugin_strategy(entry, baseline["strategy"]["parameters"])
        return run_discovery_strategy(
            data, snapshot_id, partition_hash, strategy, stock_pool=stock_pool,
            signal_window_sessions=baseline["signal_window_sessions"],
            **{**options, "history_requirements": baseline["history_requirements"]},
        )
    submitted = False

    def buy_and_hold(_history, state):
        nonlocal submitted
        if submitted:
            return None
        submitted = True
        return {symbol: 1.0 / len(state["shares"]) for symbol in state["shares"]}

    return run_discovery_strategy(
        data, snapshot_id, partition_hash, buy_and_hold,
        stock_pool=stock_pool, signal_window_sessions=1, **options,
    )


_UNPROVEN_EXECUTION = frozenset({
    "missing_bar", "missing_required_open", "unknown_trading_status",
    "equity_basis_unknown", "opening_acquisition_date_unverified",
})


def opening_binding(pool, start, cash, account_id):
    """Freeze either an imported identity or the Campaign's synthetic cash start."""
    if account_id is not None:
        if not re.fullmatch(r"[a-f0-9]{64}", account_id):
            raise ValueError("Invalid Validation opening account ID.")
        return {"kind": "imported", "opening_account_id": account_id, "start_date": start}
    body = {
        "kind": "cash_only", "schema_version": 1, "start_date": start,
        "cash": cash, "stock_pool_hash": canonical_hash(pool),
    }
    return {**body, "opening_account_id": canonical_hash(body)}


def comparison_opening(evaluation, store: Path):
    """Resolve the binding from the trusted store, without opening trailing history."""
    from prajnatrade.opening_account import load_opening_account

    binding = evaluation["validation_opening_account"]
    pool = evaluation["execution_rules"]["stock_universe"]["stock_pool"]
    if binding["kind"] == "cash_only":
        if binding != opening_binding(pool, binding["start_date"], evaluation["initial_cash"], None):
            raise ValueError("The frozen Validation opening account cannot be reproduced.")
        return {**binding, "stock_pool": pool, "lots": [], "record_entitlements": []}
    try:
        account = load_opening_account(store, binding["opening_account_id"])
    except (OSError, ValueError) as error:
        raise ValueError(f"Unable to verify the frozen Validation opening account: {error}") from error
    if account["start_date"] != binding["start_date"] or account["stock_pool"] != pool:
        raise ValueError("The frozen opening account must match the trailing start and stock pool.")
    return account


def comparison_evidence(candidate, benchmark, data, opening_account, *, decision_policy=None):
    """Classify gaps by their actual use in each run; publish no account ledger."""
    from prajnatrade.dividend_facts import for_decision
    from prajnatrade.snapshot_baseline import available_by
    from prajnatrade.stock_dividends import dividend_cutoff

    blocking, disclosures, coverage = [], [], {}
    proofs = {(row["symbol"], row["event_id"]): row for row in opening_account["record_entitlements"]}
    for side, run in (("candidate", candidate), ("benchmark", benchmark)):
        def issue(target, purpose, row, reason, *, side=side):
            entry = {
                "side": side, "purpose": purpose, "reason": reason,
                **{key: row[key] for key in ("date", "symbol", "event_id", "missing_symbols")
                   if row.get(key) is not None},
            }
            if entry not in target:
                target.append(entry)

        curve = run["equity_curve"]
        metrics = run["metrics"]
        readiness = run.get("history_readiness") or {}
        coverage[side] = {
            "scored_sessions": metrics["sessions"], "valued_sessions": metrics["valued_sessions"],
            "first_ready_date": readiness.get("first_ready_date"),
            "required_history_gaps": len(readiness.get("gaps", [])),
            "execution_attempts": len(run["order_attempts"]),
        }
        for gap in run["gaps"]["derived"]:
            issue(disclosures, "feature", gap, "derived_input_unavailable")
        for row in data["derived"]:
            if row["value"] is not None and not (row["available_at"] and row["availability_evidence"]):
                issue(disclosures, "feature", row, "derived_availability_unverified")
        for gap in run["gaps"]["valuation"]:
            issue(blocking, "evaluation", gap, gap["reason"])
        for gap in run["gaps"].get("opening", []):
            issue(blocking, "evaluation", gap, "opening_equity_unverified")
        if run.get("opening_equity") == 0:
            issue(blocking, "evaluation", {"date": run["start_date"]}, "nonpositive_opening_equity")
        for gap in run["signal_gaps"]:
            if gap.get("reason") == "required_total_return_window_unavailable":
                issue(blocking, "evaluation", gap, gap["reason"])
        for gap in readiness.get("gaps", []):
            for requirement in gap["requirements"]:
                if requirement["available_observations"] < requirement["required_observations"]:
                    issue(blocking, "evaluation", {"date": gap["decision_date"]},
                          "required_feature_history_unavailable")
                    for missing in requirement["missing_sessions"]:
                        issue(blocking, "evaluation", missing, "required_feature_input_unavailable")
        for attempt in run["order_attempts"]:
            for order in attempt.get("lot_orders", []):
                if order["reason"] in _UNPROVEN_EXECUTION:
                    issue(blocking, "execution", {**order, "date": attempt["date"]},
                          order["reason"])
        by_date = {point["date"]: point["holdings"] for point in curve}
        held_symbols = {
            symbol for positions in by_date.values() for symbol, position in positions.items()
            if position["quantity"]
        } | {lot["symbol"] for lot in opening_account["lots"]}
        def held_on_record(row, *, by_date=by_date, held_symbols=held_symbols):
            proof = proofs.get((row["symbol"], row.get("event_id")))
            if proof is not None:
                return proof["quantity"] > 0
            record_date = row.get("record_date")
            if record_date in by_date:
                return by_date[record_date][row["symbol"]]["quantity"] > 0
            return row["symbol"] in held_symbols

        for gap in run["gaps"]["dividends"]:
            target = blocking if held_on_record(gap) else disclosures
            issue(target, "cash", gap, gap["reason"])
        for gap in run["gaps"].get("cash_flows", []):
            issue(blocking, "cash", gap, gap["reason"])
        for point in curve:
            for row in point["receivables"]:
                if row["pay_date"] is None:
                    issue(blocking, "cash", {**row, "date": point["date"]}, "pay_date_unverified")
        if curve:
            dividends = curve[-1]["dividends"]
            sales = [fill for fill in run["fills"] if fill["side"] == "sell"]
            paid = {(row["symbol"], row["event_id"]): row["record_date"]
                    for row in dividends["booked"] if row["status"] == "paid"}
            for gap in dividends.get("pending_tax", []):
                if gap["reason"] in {"record_date_acquisition_lots_unavailable", "acquisition_date_unknown"}:
                    record = paid.get((gap["symbol"], gap["event_id"]))
                    affects_cash = record is not None and any(
                        fill["symbol"] == gap["symbol"] and fill["date"] > record for fill in sales
                    )
                    issue(blocking if affects_cash else disclosures, "cash", gap, gap["reason"])
        # An unverified availability timestamp is not an allowed strategy input.
        # A proposal only affects features; implementation/corrections can affect the account.
        facts = data.get("dividend_facts", [])
        verified = {(row["symbol"], row["event_id"], row["stage"]) for row in
                    for_decision(facts, dividend_cutoff(run["end_date"], decision_policy))}
        for row in facts:
            if row["date"] > run["end_date"] or (row["available_at"] and row["availability_evidence"]):
                continue
            identity = (row["symbol"], row["event_id"], row["stage"])
            if (
                row["stage"] != "proposal" and identity not in verified and held_on_record(row)
                and (row.get("ex_date") is None or row["ex_date"] <= run["end_date"])
            ):
                issue(blocking, "cash", row, "dividend_availability_unverified")
            else:
                issue(disclosures, "feature", row, "dividend_availability_unverified")
        for row in data["corporate_actions"]:
            if (
                row["type"] == "cash_dividend"
                and run["start_date"] <= row["date"] <= run["end_date"]
                and not available_by(row, dividend_cutoff(row["date"], decision_policy))
                and (row["symbol"], row.get("event_id"), "implementation") not in verified
                and held_on_record(row)
            ):
                issue(blocking, "cash", row, "cash_action_availability_unverified")
    return {"ok": not blocking, "blocking": blocking, "disclosures": disclosures, "coverage": coverage}
