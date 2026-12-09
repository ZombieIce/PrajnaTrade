"""Compare cash/position observations and ordered lifecycle events."""

from itertools import zip_longest

from .compare import UNAVAILABLE, compare


def _per_day(rows, key, day):
    return [row for row in rows if row.get(key) == day]


def _field_subset(row, fields):
    return {key: row[key] for key in fields if key in row}


def reconcile(case, native):
    base = case.baseline
    differences, baseline_days = [], {}

    def check(date, channel, expected, actual, fields):
        differences.extend(
            {"date": date, "channel": channel, **row}
            for row in compare(expected, actual, fields)
        )

    previous_nav = base["initial_cash"]
    anchor = None
    targets_by_date = {row["date"]: row for row in base["signals"]}
    decisions = {row["date"]: row for row in base.get("decision_records", [])}
    for point in base["equity_curve"]:
        day = point["date"]
        holdings = {k: v for k, v in point["holdings"].items() if v["quantity"] != 0}
        attempts = _per_day(base["order_attempts"], "date", day)
        day_gaps = _per_day(base["gaps"]["valuation"], "date", day)
        actual = native["account"].get(day, {})
        signal = targets_by_date.get(day)
        callback = native["callbacks"].get(day, {})
        expected = {
            "nav": point["nav"], "cash": point["cash"],
            "shares": {k: v["quantity"] for k, v in holdings.items()},
            "marks": {k: v.get("valuation_price", v.get("close")) for k, v in holdings.items()},
            "receivables": point.get("dividend_receivables", 0.0),
        }
        fields = {"nav": "currency", "cash": "currency", "shares": "exact",
                  "marks": "currency", "receivables": "currency"}
        if point["nav"]:
            expected["weights"] = {
                "CASH": point["cash"] / point["nav"],
                **{k: v["market_value"] / point["nav"] for k, v in holdings.items()},
            }
            fields["weights"] = "ratio"
        if "investment" in point:
            investment = point["investment"]
            if "daily_return" in investment:
                expected["return"] = investment["daily_return"]
                fields["return"] = "ratio"
        elif previous_nav and point["nav"] is not None:
            expected["return"] = point["nav"] / previous_nav - 1
            fields["return"] = "ratio"
        previous_nav = point["nav"]
        if case.whole_lots:
            expected["lots"] = {symbol: qty / 100 for symbol, qty in expected["shares"].items()}
            if "shares" in actual:
                actual["lots"] = {symbol: qty / 100 for symbol, qty in actual["shares"].items()}
            fields["lots"] = "exact"
        if point.get("valuation_basis") in {"missing", "carried_forward"}:
            expected["valuation_basis"] = point["valuation_basis"]
            fields["valuation_basis"] = "exact"
        for event in _per_day(base.get("rebalance_anchors", []), "execution_date", day):
            anchor = event["signal_date"]
        if "rebalance_anchors" in base:
            expected["anchor"] = anchor
            fields["anchor"] = "exact"
        if day in decisions:
            expected["signal_status"] = decisions[day]["signal_status"]
            fields["signal_status"] = "exact"
        if day_gaps:
            expected["valuation_gaps"] = day_gaps
            fields["valuation_gaps"] = "exact"
        dividends = point.get("dividends", {})
        if "acquisition_lots" in point:
            expected["acquisition_lots"] = point["acquisition_lots"]
            fields["acquisition_lots"] = "exact"
        for key in ("record_entitlements", "receivables", "payments", "pending_tax", "tax_movements"):
            if dividends.get(key):
                expected[f"dividend_{key}"] = [
                    {k: v for k, v in row.items() if k in (
                        "acquired_on", "event_id", "ex_date", "holding_days", "lot_id", "paid_on",
                        "pay_date", "position_purpose", "quantity", "reason", "record_date",
                        "status", "symbol",
                    )}
                    for row in dividends[key]
                ]
                fields[f"dividend_{key}"] = "exact"
                for column, kind in (("amount", "currency"), ("tax_amount", "currency"),
                                     ("rate", "ratio")):
                    values = {str(i): row[column] for i, row in enumerate(dividends[key])
                              if column in row}
                    if values:
                        name = f"dividend_{key}_{column}"
                        expected[name] = values
                        fields[name] = kind
        baseline_days[day] = {
            **expected, "attempts": attempts, "decision": decisions.get(day), "signal": signal,
        }
        check(day, "daily", expected, actual, fields)
        if day in decisions and "intent_requested" in callback:
            check(day, "signal", {"intent_requested": signal is not None}, callback,
                  {"intent_requested": "exact"})

        # A V1 lot order is a per-symbol result inside an atomic basket.
        # Compare it to native broker snapshots from the originating signal;
        # native orders that remain pending are not V1 expired attempts.
        for attempt in attempts:
            cols = {"status": "exact", "batch_complete": "exact", "cash_constrained": "exact",
                    "zero_trade_satisfied": "exact"}
            native_day_orders = _per_day(callback.get("orders_before_signal", []), "submitted",
                                         attempt["signal_date"])
            filled_symbols = attempt.get("filled_symbols", [])
            native_filled_symbols = [
                order["symbol"] for order in native_day_orders if order["filled"] == day
            ]
            observed_basket = {}
            if "lot_orders" not in attempt and native_day_orders:
                # Classify the observable non-lot order group. Do not infer the
                # V1 completeness or anchor contract from leg statuses.
                complete = all(order["status"] == "filled" and order["filled"] == day
                               for order in native_day_orders)
                observed_basket["status"] = (
                    "filled" if complete else "partially_filled" if native_filled_symbols else "not_filled"
                )
            check(day, "basket", attempt, observed_basket,
                  {k: kind for k, kind in cols.items() if k in attempt})
            check(day, "order-sequence", {"filled_symbols": filled_symbols},
                  {"filled_symbols": native_filled_symbols}, {"filled_symbols": "exact"})
            observed_by_symbol = {row["symbol"]: row for row in native_day_orders}
            for order in attempt.get("lot_orders", []):
                if order["side"] is None:
                    continue
                observed = observed_by_symbol.get(order["symbol"], {})
                check(day, f"order:{order['symbol']}", {
                    "submitted": attempt["signal_date"], "side": order["side"],
                    "status": order["status"], "requested_quantity": order["target_executable_quantity"],
                    "filled_quantity": order["actual_filled_quantity"],
                }, observed, {key: "exact" for key in (
                    "submitted", "side", "status", "requested_quantity", "filled_quantity",
                )})

    fill_fields = {"date": "exact", "symbol": "exact", "side": "exact", "quantity": "exact",
                   "price": "currency", "fee": "currency"}
    for index, (v1, candidate) in enumerate(zip_longest(base["fills"], native["fills"]), 1):
        day = (v1 or candidate)["date"]
        if v1 is None or candidate is None:
            differences.append({
                "date": day, "channel": f"fill #{index}", "field": "event", "class": "exact",
                "prajna": _field_subset(v1, fill_fields) if v1 is not None else UNAVAILABLE,
                "ml4t": candidate if candidate is not None else UNAVAILABLE,
            })
        else:
            check(day, f"fill #{index}", v1, candidate, fill_fields)
    if "monthly_deferrals" in base and base["monthly_deferrals"]:
        check(None, "deferral", base, {}, {"monthly_deferrals": "exact"})
    if native["action_input_rejection"]:
        check(None, "initialization", {"action_input_rejection": None}, native,
              {"action_input_rejection": "exact"})
    return {
        "branch": case.branch, "case": case.name, "baseline_source": case.source,
        "scope": "synthetic", "market": case.market,
        "input": {
            "intents": case.intents, "action_terms": case.native_actions,
            "raw_bars": case.data["raw_bars"],
            "derived": case.data["derived"],
            "dividend_facts": case.data.get("dividend_facts", []),
            "external_cash_flows": case.data.get("external_cash_flows", []),
            "initial_cash": base["initial_cash"], "fee_bps": case.fee_bps,
            "slippage_bps": case.slippage_bps, "whole_lots": case.whole_lots,
        },
        "prajna": {"account": baseline_days, "fills": base["fills"],
                   "monthly_deferrals": base.get("monthly_deferrals", []), "metrics": base["metrics"]},
        "ml4t": native, "mismatches": differences,
    }
