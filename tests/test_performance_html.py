"""The offline renderer derives display values from frozen evidence."""

import pytest


def test_performance_uses_frozen_opening_cash_and_retains_missing_sessions() -> None:
    from prajnatrade.performance_html import performance_series

    series = performance_series(
        "Candidate",
        [{"date": "2099-01-02", "nav": 98}, {"date": "2099-01-06", "nav": 104}],
        initial_cash=100,
        metrics={"total_return": 0.04, "max_drawdown": None},
        sessions=("2099-01-02", "2099-01-05", "2099-01-06"),
    )
    first, gap, last = series["points"]
    assert series["anchor"] == 1
    assert first["normalized"] == pytest.approx(0.98)
    assert first["drawdown"] == pytest.approx(-0.02)
    assert gap == {"date": "2099-01-05", "normalized": None, "nav": None, "drawdown": None}
    assert last["normalized"] == pytest.approx(1.04)
    assert series["metrics"] == {"total_return": 0.04, "max_drawdown": None}


def test_cash_flows_use_ledger_wealth_index_and_keep_monetary_nav() -> None:
    from prajnatrade.performance_html import performance_series

    series = performance_series(
        "Funded account",
        [
            {"date": "2099-01-02", "nav": 204, "investment": {"wealth_index": 1.02},
             "external_cash_flows": {"inflow": 100}},
            {"date": "2099-01-05", "nav": None, "investment": {"wealth_index": 1.02}},
            {"date": "2099-01-06", "nav": 108, "investment": {"wealth_index": 1.06},
             "external_cash_flows": {"outflow": 100}},
        ],
        initial_cash=100,
    )

    assert series["method"] == "wealth_index"
    assert [point["normalized"] for point in series["points"]] == [1.02, None, 1.06]
    assert [point["nav"] for point in series["points"]] == [204, None, 108]


def test_dashboard_initial_selection_and_excess_use_only_the_active_benchmark() -> None:
    import json
    import re

    from prajnatrade.performance_html import performance_series, render_performance_html

    def curve(name, nav, *, role="candidate", comparable=True):
        series = performance_series(
            name, [{"date": "2099-01-02", "nav": nav}], initial_cash=100,
            role=role, metrics={"total_return": (nav - 100) / 100},
        )
        return {**series, "comparable": comparable}

    series = [
        curve("Dividend Baseline V1", 103, role="benchmark"),
        *(curve(f"Candidate {number}", 100 + number) for number in range(7)),
        {**curve("Conflicting", 150, comparable=False), "excluded": True},
    ]
    page = render_performance_html("Discovery", [{
        "label": "Development", "stage": "Discovery", "status": "Complete",
        "groups": [{"label": "5 bps", "series": series}],
    }])
    match = re.search(r'id="performance-data">(.*?)</script>', page)
    group = json.loads(match[1])["sections"][0]["groups"][0]

    assert group["default_selection"] == [
        "Dividend Baseline V1", "Candidate 6", "Candidate 5", "Candidate 4",
        "Candidate 3", "Candidate 2",
    ]
    assert group["series"][7]["points"][0]["excess_pp"] == pytest.approx(3)
    assert page.count("<canvas ") == 3
    assert "Dividend Baseline V1" in page
    assert "Guide lines (visual reference only)" in page
    assert "<table>" in page and "<details>" in page
