"""Compare cash/position observations and ordered lifecycle events."""

from itertools import zip_longest

from .compare import compare


def _per_day(rows, key, day):
    return [row for row in rows if row.get(key) == day]


def _field_subset(row, fields):
    return {key: row[key] for key in fields if key in row}


def _v1_orders(attempts):
    return [
        {
            "submitted": attempt["signal_date"], "settlement": attempt["date"],
            "symbol": order["symbol"], "side": order["side"],
            "status": order["status"], "requested_quantity": order["target_executable_quantity"],
            "filled_quantity": order["actual_filled_quantity"],
            "filled": attempt["date"] if order["actual_filled_quantity"] else None,
        }
        for attempt in attempts
        for order in attempt.get("lot_orders", [])
        if order["status"] != "no_trade_required"
    ]


def _submission_outcome(day, fill_dates, *, zero_trade=False):
    return {
        "date": day,
        "fill_dates": list(dict.fromkeys(fill_dates)),
        "outcome": "filled" if fill_dates else "zero_trade" if zero_trade else "submitted_unfilled",
    }


def _cycle_outcome(scheduled, submissions):
    states = {row["outcome"] for row in submissions}
    return {
        "scheduled_date": scheduled,
        "submission_dates": [row["date"] for row in submissions],
        "fill_dates": list(dict.fromkeys(day for row in submissions for day in row["fill_dates"])),
        "outcome": next(
            (state for state in ("filled", "zero_trade", "submitted_unfilled") if state in states),
            "unsubmitted",
        ),
        "submissions": submissions,
    }


def _in_cycle(day, scheduled):
    return day >= scheduled and day[:7] == scheduled[:7]


def _entitlements(case, native):
    points = case.baseline["equity_curve"]
    record_closes = {}
    expected = {}
    for point in points:
        dividends = point.get("dividends", {})
        for row in dividends.get("record_entitlements", []):
            record_closes[row["symbol"], row["event_id"], row["record_date"]] = row["quantity"]
        for row in dividends.get("booked", []):
            key = row["symbol"], row["event_id"]
            date = expected.get(key, {}).get("entitlement_date", point["date"])
            expected[key] = {
                "entitlement_date": date, "pay_date": row["pay_date"], "paid": row["status"] == "paid",
                "quantity": record_closes.get((*key, row["record_date"]), row["quantity"]),
                "amount": row["amount"],
            }

    # Legacy ETF receipts identify claims by symbol and ex/pay dates, not event ID.
    ids = {
        (row["symbol"], row["ex_date"], row["pay_date"]): row["event_id"]
        for row in case.native_actions if row["kind"] == "cash_dividend"
    }
    for point in points:
        for row in point.get("receivables", []):
            terms = row["symbol"], row["ex_date"], row["pay_date"]
            if terms in ids:
                key = row["symbol"], ids[terms]
                expected.setdefault(key, {
                    "entitlement_date": row["ex_date"], "pay_date": row["pay_date"],
                    "quantity": row["quantity"], "amount": row["amount"],
                })

    def day(value):
        return str(value)[:10] if value is not None else None

    observed = {
        (row["asset"], row["event_id"]): {
            "entitlement_date": day(row["entitlement_at"]), "pay_date": day(row["payment_at"]),
            "quantity": row["eligible_quantity"], "amount": row["cash_amount"], "paid": row["paid"],
        }
        for row in native.get("entitlements") or []
    }
    return expected, observed


def _entitlement_rows(events):
    return [{"symbol": symbol, "event_id": event_id, **row}
            for (symbol, event_id), row in events.items()]


def reconcile(case, native):
    base = case.baseline
    differences, baseline_days = [], {}

    def check(date, channel, expected, actual, fields):
        differences.extend(
            {"date": date, "channel": channel, **row}
            for row in compare(expected, actual, fields)
        )

    def missing_event(date, channel, v1, candidate):
        check(date, channel, {"event": v1} if v1 is not None else {},
              {"event": candidate} if candidate is not None else {}, {"event": "exact"})

    orders = _v1_orders(base["order_attempts"])
    # Fractional V1 receipts expose basket attempts, not an ordered leg tape.
    # Report that visibility gap instead of synthesizing submissions from fills.
    basket_only = dict.fromkeys(
        attempt["signal_date"] for attempt in base["order_attempts"] if "lot_orders" not in attempt
    )
    candidate_orders = []
    for order in native["orders"]:
        if order["submitted"] in basket_only:
            missing_event(order["submitted"], "order (V1 legs unobservable)", None, order)
        else:
            candidate_orders.append(order)
    order_fields = dict.fromkeys(
        ("submitted", "symbol", "side", "requested_quantity", "status", "filled_quantity", "filled"),
        "exact",
    )
    snapshots = {
        day: {row["id"]: row for row in callback.get("orders_before_signal", [])}
        for day, callback in native["callbacks"].items()
    }
    for index, (v1, candidate) in enumerate(zip_longest(orders, candidate_orders), 1):
        day = (v1 or candidate)["submitted"]
        channel = f"order #{index}"
        if v1 is None or candidate is None:
            missing_event(day, channel, v1, candidate)
        else:
            check(day, channel, v1, candidate, order_fields)
            settlement = v1["settlement"]
            snapshot = snapshots.get(settlement, {}).get(candidate.get("id"))
            if snapshot is not None and snapshot["status"] != candidate["status"]:
                check(settlement, f"{channel} at settlement", v1, snapshot, {"status": "exact"})

    v1_entitlements, native_entitlements = _entitlements(case, native)
    for key in sorted(v1_entitlements.keys() | native_entitlements.keys()):
        v1, candidate = v1_entitlements.get(key), native_entitlements.get(key)
        day = (v1 or candidate)["entitlement_date"]
        if v1 is None or candidate is None:
            missing_event(
                day, "entitlement", _entitlement_rows({key: v1})[0] if v1 is not None else None,
                _entitlement_rows({key: candidate})[0] if candidate is not None else None,
            )
        else:
            check(day, "entitlement", v1, candidate,
                  {field: "currency" if field == "amount" else "exact" for field in v1})

    for term in native.get("unsupported_action_inputs", []):
        check(None, "unsupported-action-input", {term["field"]: term}, {}, {term["field"]: "exact"})

    previous_nav = base["initial_cash"]
    anchor = None
    targets_by_date = {row["date"]: row for row in base["signals"]}
    decisions = {row["date"]: row for row in base.get("decision_records", [])}
    native_submissions = {order["submitted"] for order in native["orders"]}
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
                if key not in {"receivables", "payments"}:
                    fields[f"dividend_{key}"] = "exact"
                for column, kind in (("amount", "currency"), ("tax_amount", "currency"),
                                     ("rate", "ratio")):
                    values = {str(i): row[column] for i, row in enumerate(dividends[key])
                              if column in row}
                    if values:
                        name = f"dividend_{key}_{column}"
                        expected[name] = values
                        if key not in {"receivables", "payments"}:
                            fields[name] = kind
        baseline_days[day] = {
            **expected, "attempts": attempts, "decision": decisions.get(day), "signal": signal,
        }
        check(day, "daily", expected, actual, fields)
        if day in decisions:
            check(day, "submission", {"submitted": signal is not None},
                  {"submitted": day in native_submissions}, {"submitted": "exact"})

        # A V1 lot order is a per-symbol result inside an atomic basket.
        # Compare it to native broker snapshots from the originating signal;
        # native orders that remain pending are not V1 expired attempts.
        for attempt in attempts:
            cols = {"status": "exact", "batch_complete": "exact", "cash_constrained": "exact",
                    "zero_trade_satisfied": "exact"}
            native_day_orders = _per_day(callback.get("orders_before_signal", []), "submitted",
                                         attempt["signal_date"])
            observed_basket = {}
            if native_day_orders:
                # Classify the observable non-lot order group. Do not infer the
                # V1 completeness or anchor contract from leg statuses.
                complete = all(order["status"] == "filled" and order["filled"] == day
                               for order in native_day_orders)
                filled_today = any(order["filled"] == day for order in native_day_orders)
                observed_basket["status"] = (
                    "filled" if complete else "partially_filled" if filled_today else "not_filled"
                )
            check(day, "basket", attempt, observed_basket,
                  {k: kind for k, kind in cols.items() if k in attempt})

    fill_fields = {"date": "exact", "symbol": "exact", "side": "exact", "quantity": "exact",
                   "price": "currency", "fee": "currency"}
    for index, (v1, candidate) in enumerate(zip_longest(base["fills"], native["fills"]), 1):
        day = (v1 or candidate)["date"]
        if v1 is None or candidate is None:
            missing_event(day, f"fill #{index}", _field_subset(v1, fill_fields) if v1 else None, candidate)
        else:
            check(day, f"fill #{index}", v1, candidate, fill_fields)
    v1_cycles, native_cycles = {}, {}
    if case.branch == "late-after-close":
        scheduled_cycles = {
            row["cycle"]: row.get("scheduled_date", row["date"])
            for row in base["signals"] if row.get("purpose") == "monthly"
        }
        deferrals = {row["cycle"]: row for row in base.get("monthly_deferrals", [])}
        scheduled_cycles.update({cycle: row["scheduled_date"] for cycle, row in deferrals.items()})
        for cycle, scheduled in sorted(scheduled_cycles.items()):

            v1_dates = [
                row["date"] for row in base["signals"] if _in_cycle(row["date"], scheduled)
            ]
            v1_submissions = []
            for day in v1_dates:
                attempts = _per_day(base["order_attempts"], "signal_date", day)
                execution_dates = {row["date"] for row in attempts}
                v1_submissions.append(_submission_outcome(
                    day, [row["date"] for row in base["fills"] if row["date"] in execution_dates],
                    zero_trade=any(row.get("zero_trade_satisfied") for row in attempts),
                ))
            fill_dates = {}
            for row in native["orders"]:
                if _in_cycle(row["submitted"], scheduled):
                    dates = fill_dates.setdefault(row["submitted"], [])
                    if row["filled"] is not None:
                        dates.append(row["filled"])
            v1_cycles[cycle] = _cycle_outcome(scheduled, v1_submissions)
            native_cycles[cycle] = _cycle_outcome(scheduled, [
                _submission_outcome(day, dates) for day, dates in fill_dates.items()
            ])
            check(scheduled, "scheduled-cycle", v1_cycles[cycle], native_cycles[cycle],
                  dict.fromkeys(("submissions", "outcome"), "exact"))
            if cycle in deferrals:
                check(scheduled, "deferral-policy", {"deferral": deferrals[cycle]}, {}, {"deferral": "exact"})
    if native["action_input_rejection"]:
        check(None, "initialization", {"action_input_rejection": None}, native,
              {"action_input_rejection": "exact"})
    return {
        "branch": case.branch, "case": case.name, "baseline_source": case.source,
        "scope": "synthetic", "market": case.market,
        **({"data_kind": case.data["data_kind"]} if "data_kind" in case.data else {}),
        "input": {
            "intents": case.intents, "action_terms": case.native_actions,
            "raw_bars": case.data["raw_bars"],
            "derived": case.data["derived"],
            "dividend_facts": case.data.get("dividend_facts", []),
            "external_cash_flows": case.data.get("external_cash_flows", []),
            "initial_cash": base["initial_cash"], "fee_bps": case.fee_bps,
            "slippage_bps": case.slippage_bps, "whole_lots": case.whole_lots,
        },
        "prajna": {"account": baseline_days, "orders": orders, "fills": base["fills"],
                   "entitlements": _entitlement_rows(v1_entitlements),
                   "scheduled_cycles": v1_cycles,
                   "monthly_deferrals": base.get("monthly_deferrals", []), "metrics": base["metrics"]},
        "ml4t": {**native, "entitlement_comparison": _entitlement_rows(native_entitlements),
                 "scheduled_cycles": native_cycles}, "mismatches": differences,
    }
