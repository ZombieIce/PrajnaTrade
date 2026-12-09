from types import SimpleNamespace

import pytest
from scripts.ml4t_audit.compare import compare
from scripts.ml4t_audit.report import reconcile


def test_comparison_keeps_tolerance_classes_and_missing_distinct():
    fields = {
        "cash": "currency",
        "return": "ratio",
        "quantity": "exact",
        "receivables": "currency",
        "nav": "currency",
    }
    expected = {"cash": 10, "return": 0.1, "quantity": 100, "receivables": 0, "nav": None}
    actual = {"cash": 10.01, "return": 0.1000011, "quantity": 100.000001, "nav": 100}

    assert compare(expected, actual, fields) == [
        {"field": "return", "class": "ratio", "prajna": 0.1, "ml4t": 0.1000011},
        {"field": "quantity", "class": "exact", "prajna": 100, "ml4t": 100.000001},
        {"field": "receivables", "class": "currency", "prajna": 0, "ml4t": {"unavailable": True}},
        {"field": "nav", "class": "currency", "prajna": None, "ml4t": 100},
    ]


def _case_and_native():
    case = SimpleNamespace(
        branch="late-after-close", name="synthetic", source="fixture", market="cn_etf",
        whole_lots=True, intents={}, native_actions=[], fee_bps=0, slippage_bps=0,
        data={"raw_bars": [], "derived": []},
        baseline={
            "initial_cash": 1000, "signals": [], "equity_curve": [], "fills": [],
            "order_attempts": [], "gaps": {"valuation": []}, "metrics": {},
        },
    )
    native = {"account": {}, "callbacks": {}, "orders": [], "fills": [], "action_input_rejection": None}
    return case, native


@pytest.mark.parametrize("status", ["pending", "rejected"])
def test_native_order_without_v1_submission_is_an_order_mismatch(status):
    case, native = _case_and_native()
    native["orders"] = [{
        "id": "extra", "submitted": "2024-01-31", "symbol": "511260", "side": "buy",
        "requested_quantity": 100, "status": status, "filled_quantity": 0, "filled": None,
    }]

    mismatches = reconcile(case, native)["mismatches"]

    assert any(row["channel"].startswith("order") and row["prajna"] == {"unavailable": True}
               and row["ml4t"]["status"] == status for row in mismatches)


def test_order_sequence_detects_reordered_unfilled_legs_without_fills():
    case, native = _case_and_native()
    day, next_day = "2024-01-31", "2024-02-01"
    case.baseline["order_attempts"] = [{
        "signal_date": day, "date": next_day, "lot_orders": [
            {"symbol": symbol, "side": "buy", "status": "unfilled", "target_executable_quantity": 100,
             "actual_filled_quantity": 0}
            for symbol in ["511260", "518880"]
        ],
    }]
    native["orders"] = [
        {"submitted": day, "symbol": symbol, "side": "buy", "status": "unfilled",
         "requested_quantity": 100, "filled_quantity": 0, "filled": None}
        for symbol in ["518880", "511260"]
    ]

    mismatches = reconcile(case, native)["mismatches"]

    assert [(row["prajna"], row["ml4t"]) for row in mismatches if row["field"] == "symbol"] == [
        ("511260", "518880"), ("518880", "511260"),
    ]


def test_month_rollover_distinguishes_unsubmitted_from_submitted_unfilled():
    case, native = _case_and_native()
    day = "2024-03-01"
    case.baseline["monthly_deferrals"] = [{
        "cycle": "2024-03", "scheduled_date": day, "actual_signal_date": None, "status": "not_executed",
    }]
    native["orders"] = [{
        "submitted": day, "symbol": "511260", "status": "pending", "filled_quantity": 0, "filled": None,
    }]

    report = reconcile(case, native)

    assert report["prajna"]["scheduled_cycles"]["2024-03"]["outcome"] == "unsubmitted"
    assert report["ml4t"]["scheduled_cycles"]["2024-03"] == {
        "scheduled_date": day, "submission_dates": [day], "fill_dates": [], "outcome": "submitted_unfilled",
        "submissions": [{"date": day, "fill_dates": [], "outcome": "submitted_unfilled"}],
    }
    assert any(row["channel"] == "deferral-policy" and row["ml4t"] == {"unavailable": True}
               for row in report["mismatches"])


def test_scheduled_cycle_keeps_later_fill_separate_from_recovered_unfilled_submission():
    case, native = _case_and_native()
    cycle = "2024-02"
    scheduled, recovered, later, settled = ("2024-02-01", "2024-02-02", "2024-02-05", "2024-02-06")
    case.baseline["monthly_deferrals"] = [{
        "cycle": cycle, "scheduled_date": scheduled, "actual_signal_date": recovered, "status": "executed",
    }]
    native["orders"] = [
        {"submitted": recovered, "symbol": "511260", "status": "rejected", "filled": None,
         "filled_quantity": 0},
        {"submitted": later, "symbol": "518880", "status": "filled", "filled": settled,
         "filled_quantity": 100},
    ]

    report = reconcile(case, native)

    assert report["ml4t"]["scheduled_cycles"][cycle]["submissions"] == [
        {"date": recovered, "fill_dates": [], "outcome": "submitted_unfilled"},
        {"date": later, "fill_dates": [settled], "outcome": "filled"},
    ]


def test_native_entitlement_is_compared_to_the_applicable_stock_claim():
    case, native = _case_and_native()
    claim = {"event_id": "annual", "symbol": "600001", "quantity": 200, "amount": 400,
             "record_date": "2024-01-30", "ex_date": "2024-01-31", "pay_date": "2024-02-01"}
    case.baseline["equity_curve"] = [{
        "date": "2024-01-31", "cash": 1000, "nav": 1400, "holdings": {},
        "dividends": {"entitlements": [claim], "booked": [{**claim, "status": "receivable"}]},
    }]
    native["entitlements"] = [{
        "event_id": "annual", "asset": "600001", "eligible_quantity": 200, "cash_amount": 399.98,
        "entitlement_at": "2024-01-31T15:00:00+08:00", "payment_at": "2024-02-01T15:00:00+08:00",
        "paid": False,
    }]

    report = reconcile(case, native)

    assert [row for row in report["mismatches"] if row["channel"] == "entitlement"] == [{
        "date": "2024-01-31", "channel": "entitlement", "field": "amount", "class": "currency",
        "prajna": 400, "ml4t": 399.98,
    }]
