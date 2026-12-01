"""Synthetic tests for the offline presentation components."""

from prajnatrade.report_html_components import chart, metric_comparison
from prajnatrade.operator_html import render_html, render_overview_html


def test_chart_overlays_series_without_crossing_valuation_gaps() -> None:
    rendered = chart("Discovery NAV", [
        ("Candidate", [
            {"date": "2024-01-01", "nav": 100},
            {"date": "2024-01-02", "nav": None},
            {"date": "2024-01-03", "nav": 120},
        ]),
        ("Baseline", [
            {"date": "2024-01-01", "nav": 100},
            {"date": "2024-01-02", "nav": 101},
            {"date": "2024-01-03", "nav": 102},
        ]),
    ])
    assert rendered.count('data-series="Candidate"') == 2
    assert rendered.count('data-series="Baseline"') == 1
    assert 'stroke-dasharray' in rendered
    assert "2024-01-01" in rendered and "2024-01-03" in rendered
    assert "gridline" in rendered and "legend" in rendered


def test_derived_metrics_require_complete_valuations_and_nonzero_drawdown() -> None:
    points = [{"date": f"2024-01-{i:02}", "nav": 100} for i in range(1, 4)]
    metrics = {"sessions": 3, "total_return": 0.01, "max_drawdown": -0.02}
    complete = metric_comparison(metrics, points, {}, [])
    assert "Annualized Return (derived)" in complete
    assert "+130.67%" in complete
    assert "65.34" in complete
    for changed, curve in [
        ({**metrics, "sessions": 0}, points),
        ({**metrics, "total_return": None}, points),
        ({**metrics, "max_drawdown": 0}, points),
        ({**metrics, "valuation_gaps": 1}, points),
        ({**metrics, "valued_sessions": 2}, points),
        (metrics, points[:2]),
        (metrics, [points[0], points[0], points[2]]),
        (metrics, [*points[:2], {"date": "2024-01-03", "nav": None}]),
    ]:
        rendered = metric_comparison(changed, curve, {}, [])
        row = rendered.split("Annualized Return (derived)", 1)[1].split("</tr>", 1)[0]
        assert row.startswith("</td><td>n/a</td>")


def synthetic_report(release_id: str) -> dict:
    points = [{"date": "2024-01-02", "nav": 100000.0},
              {"date": "2024-01-03", "nav": 101000.0}]
    metrics = {"sessions": 2, "total_return": 0.01, "max_drawdown": -0.02,
               "sharpe": 1.2, "turnover": 0.25}
    baseline = {"metrics": metrics, "equity_curve": points}
    run = {"metrics": metrics, "equity_curve": points,
           "baseline_comparison": {"baseline": baseline}, "snapshot_id": "a" * 64}
    return {
        "release": {"release_id": release_id, "state": "enabled",
                    "enabled_signal_date": "2024-01-02"},
        "discovery": {"discovery": run, "experiment_id": "synthetic",
                      "parameters": {"window": 2}},
        "validation": {"outcome": "passed", "metrics": {}, "checks": {}},
        "approval": {"observation": {"observation_sessions": 20}},
        "execution": {}, "shadow": {"committed_days": 0, "days": []},
        "historical_preview": None,
    }


def test_release_report_shows_summary_and_collapses_precision_and_audit() -> None:
    report = synthetic_report("release-a")
    rendered = render_html(report)
    assert "#090d16" in rendered
    assert "Annualized Return (derived)" in rendered and "Calmar Ratio (derived)" in rendered
    assert 'data-series="Candidate"' in rendered and 'data-series="Baseline"' in rendered
    assert "<details>" in rendered and "100000.000000" in rendered.split("<details>", 1)[1]
    assert ("a" * 64) in rendered.split("<details>", 1)[1]
    assert "Trusted Validation daily curves" not in rendered
    assert rendered == render_html(report)
    assert "https://" not in rendered and "http://" not in rendered


def test_overview_displays_cost_mismatched_individual_baselines_and_management() -> None:
    reports = [synthetic_report("release-a"), synthetic_report("release-b")]
    overview = {
        "releases": reports, "shadow_comparison": {"per_version": {}},
        "discovery_comparisons": [{
            "versions": ["release-a", "release-b"], "comparable": False,
            "reason": "COST_MISMATCH", "per_version": {
                "release-a": {"candidate": {}, "baseline": {}, "vs_baseline": {"total_return": .05}},
                "release-b": {"candidate": {}, "baseline": {}, "vs_baseline": {"total_return": .02}},
            },
        }],
    }
    rendered = render_overview_html(overview)
    assert "Shadow Live" in rendered and "COST_MISMATCH" in rendered
    assert "+5.00 pp" in rendered and "+2.00 pp" in rendered
    assert "filter" in rendered.lower() and "<noscript>" in rendered
    assert rendered == render_overview_html(overview)
    entries = overview["discovery_comparisons"][0]["per_version"]
    entries["release-b"] = {"candidate": {"total_return": .12, "max_drawdown": -.03},
                            "baseline": {"total_return": .10, "max_drawdown": -.01}}
    legacy = render_overview_html(overview)
    assert "+2.00 pp" in legacy and "-2.00 pp" in legacy


def test_chart_handles_empty_and_single_valued_series() -> None:
    assert "unavailable" in chart("Empty", [("Candidate", [])])
    output = chart("One", [("Candidate", [{"date": "2024-01-02", "nav": 100}])])
    assert "Single valued point" in output and "<circle" in output


def test_shadow_management_shows_target_only_position_and_partial_halt() -> None:
    report = synthetic_report("release-a")
    report["shadow"] = {
        "committed_days": 1, "pauses": [{"reason": "partial_halt"}],
        "days": [{"date": "2024-01-02", "result": {
            "nav": 1000, "cash": 1000, "market_value": 0, "positions": {},
            "signal": {"execution_date": "2024-01-03", "target_weights": {"ETF": 0.5}},
        }}],
    }
    overview = {"releases": [report], "discovery_comparisons": [],
                "shadow_comparison": {"per_version": {}}}
    rendered = render_overview_html(overview)
    assert "partial_halt" in rendered
    assert "ETF" in rendered and "0.500000" in rendered
