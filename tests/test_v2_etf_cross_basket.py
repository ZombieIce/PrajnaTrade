"""Synthetic restored-report contract: cross-basket Discovery is descriptive, not a replay."""

from copy import deepcopy

import pytest

from prajna_core.data.etf_cross_basket import compare_baskets, render_cross_baskets
from prajna_core.data.etf_research_reports import IncompatibleTrials

DAYS = [f"2024-01-{n:02}" for n in (2, 3, 4, 5, 8)]


def receipt(cycle, symbols, dates, levels, cash=False):
    def account(variant, marks):
        return {"variant": variant, "settled": True, "metrics": {"raw_price_return": marks[-1] / 100 - 1},
                "equity_curve": [{"date": d, "nav": v, "valuation_gaps": []}
                                 for d, v in zip(dates, marks, strict=True)]}
    return {
        "scope": "development", "status": "completed", "data_kind": "synthetic", "cycle_id": cycle,
        "version_id": cycle + "-version", "frozen_id": cycle + "-frozen", "research_identity": cycle + "-id",
        "run_name": "trial", "symbols": symbols, "dev_calendar": dates, "score_start": dates[0],
        "options": {"initial_cash": 100, "transaction_cost_bps": 5, "slippage_bps": 5},
        "execution": "next_unadjusted_open_proxy", "execution_basis": "observed_open_proxy",
        "execution_policy": {"fill": "next_session_raw_open_proxy", "return_basis": "unadjusted_price_only"},
        "valuation_policy": {"missing_quote": "no_mark"}, "limitations": ["price_return_only"],
        "benchmark_members": symbols + (["CASH"] if cash else []), "benchmark_includes_cash": cash,
        "candidate": account("permanent", levels), "benchmark": account(
            "monthly_equal_weight" if len(symbols) > 1 else "buy_and_hold", [100] * len(dates)),
        "buy_hold": account("buy_and_hold", [100] * len(dates)),
    }


def pair():
    return [receipt("early", ["A", "B"], DAYS[:4], [1000, 800, 850, 880], True),
            receipt("late", ["C"], DAYS[1:], [110, 100, 99, 120])]


def test_common_scoring_excludes_warmup_and_nonoverlap_and_preserves_distinct_controls():
    reports = pair()
    # A prefix in an older receipt's development calendar is never a scored NAV.
    reports[0]["dev_calendar"] = ["2023-12-29", *reports[0]["dev_calendar"]]
    old = deepcopy(reports)
    comp = compare_baskets(reports)
    assert comp["scope"] == "development" and comp["data_kind"] == "synthetic"
    assert comp["scored_calendar"] == DAYS[1:4]
    early, late = comp["trials"]
    assert early["candidate"]["return"] == pytest.approx(-.12)  # 880 / 1000; not 880 / 100
    assert late["candidate"]["return"] == pytest.approx(-.01)  # 99 / initial cash
    assert early["benchmark_members"] == ["A", "B", "CASH"]
    assert late["benchmark_members"] == ["C"]
    assert [r["benchmark"]["variant"] for r in comp["trials"]] == ["monthly_equal_weight", "buy_and_hold"]
    assert early["buy_hold"]["return"] == late["benchmark"]["return"] == 0
    assert early["research_identity"] != late["research_identity"]
    assert comp["formal_validation_eligible"] is comp["shadow_eligible"] is False
    assert reports == old


@pytest.mark.parametrize("case,reason", [
    ("interior", "calendar"), ("missing", "NAV"), ("gap", "NAV"), ("fee", "cost"),
    ("basis", "basis"), ("phase", "Development"), ("kind", "kind"), ("partial", "completed"),
    ("duplicate", "distinct"), ("no_overlap", "overlap"), ("missing_cost", "cost"),
    ("benchmark", "benchmark"), ("missing_fill", "execution"),
])
def test_refuses_unaligned_or_unsubstantiated_comparisons(case, reason):
    reports = pair()
    b = reports[1]
    if case == "interior":
        b["dev_calendar"].pop(1)
    elif case == "missing":
        b["candidate"]["equity_curve"].pop(0)
    elif case == "gap":
        reports[0]["candidate"]["equity_curve"][0]["valuation_gaps"] = ["A"]
    elif case == "fee":
        b["options"]["transaction_cost_bps"] = 6
    elif case == "basis":
        b["execution_policy"]["return_basis"] = "gross_cash_distribution_total_return"
    elif case == "phase":
        b["scope"] = "validation"
    elif case == "kind":
        b["data_kind"] = "real"
    elif case == "partial":
        b["status"] = "partial"
    elif case == "duplicate":
        reports[1] = deepcopy(reports[0])
    elif case == "no_overlap":
        b["score_start"] = b["dev_calendar"][-1]
    elif case == "missing_cost":
        for report in reports:
            del report["options"]["slippage_bps"]
    elif case == "benchmark":
        b["benchmark_members"] = ["A"]
    elif case == "missing_fill":
        for report in reports:
            del report["execution_policy"]["fill"]
    with pytest.raises(IncompatibleTrials, match=reason):
        compare_baskets(reports)


def test_total_return_requires_complete_basket_specific_evidence_and_safe_offline_html():
    reports = pair()
    reports[1]["run_name"] = "<img src=x>"
    for r in reports:
        stamp = r["cycle_id"] + "-evidence"
        r["execution_policy"].update(return_basis="gross_cash_distribution_total_return", dividend_evidence_id=stamp)
        r["dividend_evidence"] = {"complete": True, "evidence_id": stamp,
                                  "pay_basis": "exchange_investor_date_close", "amount_basis": "gross_per_share"}
        for role in ("candidate", "benchmark", "buy_hold"):
            r[role]["metrics"]["total_return"] = r[role]["metrics"]["raw_price_return"]
    result = compare_baskets(reports)
    assert result["return_basis"] == "gross_cash_distribution_total_return"
    html = render_cross_baskets(result)
    assert "&lt;img src=x&gt;" in html and "<img" not in html and "<script" not in html
    assert "-12.00%" in html and "A, B, CASH" in html and "5 bps" in html and "synthetic" in html
    reports[1]["dividend_evidence"]["complete"] = False
    with pytest.raises(IncompatibleTrials, match="dividend evidence"):
        compare_baskets(reports)
