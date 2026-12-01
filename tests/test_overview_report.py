from __future__ import annotations

from html.parser import HTMLParser

from prajnatrade.operator_html import render_overview_html
from prajnatrade.overview_report import assemble_overview, compare_discovery


def discovery_report(
    release_id: str,
    *,
    snapshot: str = "snapshot-a",
    scoring: tuple[str, str] = ("2024-01-02", "2024-01-05"),
    costs: tuple[float, float, float] = (1000.0, 5.0, 10.0),
    candidate_return: float = 0.1,
    baseline_return: float = 0.05,
) -> dict:
    initial_cash, transaction_cost_bps, slippage_bps = costs
    discovery = {
        "snapshot_id": snapshot,
        "partition_content_hash": "partition-a",
        "start_date": scoring[0],
        "end_date": scoring[1],
        "metrics": {
            "total_return": candidate_return,
            "max_drawdown": -0.02,
            "ending_equity": initial_cash * (1 + candidate_return),
        },
        "baseline_comparison": {
            "baseline": {
                "start_date": scoring[0],
                "end_date": scoring[1],
                "metrics": {
                    "total_return": baseline_return,
                    "max_drawdown": -0.01,
                    "ending_equity": initial_cash * (1 + baseline_return),
                },
            }
        },
    }
    return {
        "release": {"release_id": release_id},
        "discovery": {"discovery": discovery},
        "execution": {
            "initial_cash": initial_cash,
            "transaction_cost_bps": transaction_cost_bps,
            "slippage_bps": slippage_bps,
            "execution_rules": {"version": "next-open-v1"},
        },
    }


def test_discovery_comparison_uses_each_version_cost_matched_baseline() -> None:
    base = discovery_report("release-a", costs=(1000, 5, 10))
    same_cost = discovery_report(
        "release-b",
        costs=(1000, 5, 10),
        candidate_return=0.12,
        baseline_return=0.06,
    )
    stressed = discovery_report(
        "release-c", costs=(1000, 25, 30), candidate_return=-0.04, baseline_return=-0.02
    )

    compared = compare_discovery([base, same_cost, stressed])

    matching = next(item for item in compared if item["versions"] == ["release-a", "release-b"])
    stressed_comparison = next(
        item for item in compared if item["versions"] == ["release-a", "release-c"]
    )
    assert matching["comparable"] is True
    assert matching["costs"]["release-a"]["transaction_cost_bps"] == 5.0
    assert matching["costs"]["release-a"]["slippage_bps"] == 10.0
    assert matching["costs"]["release-b"] == matching["costs"]["release-a"]
    assert matching["per_version"]["release-a"]["candidate"]["total_return"] == 0.1
    assert matching["per_version"]["release-a"]["baseline"]["total_return"] == 0.05
    assert matching["per_version"]["release-b"]["candidate"]["total_return"] == 0.12
    assert matching["per_version"]["release-b"]["baseline"]["total_return"] == 0.06
    assert stressed_comparison["comparable"] is False
    assert stressed_comparison["reason"] == "COST_MISMATCH"
    assert stressed_comparison["per_version"]["release-c"]["baseline"]["total_return"] == -0.02


def test_overview_projects_legacy_and_compact_discovery_shapes() -> None:
    legacy = discovery_report("release-a")
    compact = discovery_report(
        "release-b", candidate_return=0.12, baseline_return=0.06
    )
    run = compact["discovery"]["discovery"]
    baseline = run["baseline_comparison"]["baseline"]
    compact["discovery"] = {"candidate": run, "baseline": baseline}
    for report in (legacy, compact):
        report["release"].update(state="enabled", enabled_signal_date="2024-01-02")
        report["approval"] = {}
        report["shadow"] = {"days": [], "committed_days": 0}

    overview = assemble_overview([legacy, compact], {"per_version": {}})
    comparison = overview["discovery_comparisons"][0]
    rendered = render_overview_html(overview)

    assert comparison["comparable"] is True
    assert comparison["per_version"]["release-a"]["baseline"]["total_return"] == 0.05
    assert comparison["per_version"]["release-b"]["candidate"]["total_return"] == 0.12
    assert comparison["per_version"]["release-b"]["baseline"]["total_return"] == 0.06
    assert "0.12" in rendered
    assert "0.06" in rendered


def test_discovery_comparison_explains_snapshot_scoring_and_cost_mismatches() -> None:
    base = discovery_report("release-a")
    different_snapshot = discovery_report("release-b", snapshot="snapshot-b")
    different_scoring = discovery_report(
        "release-c", scoring=("2024-01-03", "2024-01-05")
    )
    different_cost = discovery_report("release-d", costs=(1000, 20, 10))

    compared = compare_discovery(
        [base, different_snapshot, different_scoring, different_cost]
    )

    reasons = {
        tuple(item["versions"]): item["reason"]
        for item in compared if not item["comparable"]
    }
    assert reasons[("release-a", "release-b")] == "SNAPSHOT_MISMATCH"
    assert reasons[("release-a", "release-c")] == "SCORING_INTERVAL_MISMATCH"
    assert reasons[("release-a", "release-d")] == "COST_MISMATCH"
    assert all(item["candidate_delta"] is None for item in compared)


def test_discovery_comparison_rejects_a_baseline_with_a_different_interval() -> None:
    base = discovery_report("release-a")
    invalid = discovery_report("release-b")
    invalid["discovery"]["discovery"]["baseline_comparison"]["baseline"]["start_date"] = (
        "2024-01-03"
    )

    compared = compare_discovery([base, invalid])

    assert compared[0]["comparable"] is False
    assert compared[0]["reason"] == "BASELINE_MISMATCH"
    assert compared[0]["candidate_delta"] is None
    assert compared[0]["baseline_delta"] is None
    assert compared[0]["candidate_vs_baseline"] is None


def test_overview_never_displays_a_conflicting_baseline_as_excess() -> None:
    valid = discovery_report("release-a", candidate_return=0.1, baseline_return=0.05)
    invalid = discovery_report("release-b", candidate_return=0.2, baseline_return=0.05)
    invalid["discovery"]["discovery"]["baseline_comparison"]["baseline"]["snapshot_id"] = (
        "different-snapshot"
    )
    for report in (valid, invalid):
        report["release"].update(state="enabled", enabled_signal_date="2024-01-02")
        report["approval"] = {}
        report["shadow"] = {"days": [], "committed_days": 0}

    overview = assemble_overview([valid, invalid], {"per_version": {}})
    rendered = render_overview_html(overview)

    assert overview["discovery_comparisons"][0]["reason"] == "BASELINE_MISMATCH"
    assert "+5.00 pp" in rendered
    assert "+15.00 pp" not in rendered
    assert "conflict" in rendered
    assert "snapshot_id" in rendered
    single = render_overview_html(assemble_overview([invalid], {"per_version": {}}))
    assert "+15.00 pp" not in single
    assert "conflict" in single and "snapshot_id" in single


def test_malformed_baseline_metrics_do_not_hide_another_release_in_html() -> None:
    valid = discovery_report("release-a", candidate_return=0.1, baseline_return=0.05)
    invalid = discovery_report("release-b")
    invalid["discovery"]["discovery"]["baseline_comparison"]["baseline"]["metrics"] = "malformed"
    for report in (valid, invalid):
        report["release"].update(state="enabled", enabled_signal_date="2024-01-02")
        report["approval"] = {}
        report["shadow"] = {"days": [], "committed_days": 0}

    overview = assemble_overview([valid, invalid], {"per_version": {}})
    rendered = render_overview_html(overview)

    assert overview["discovery_comparisons"][0]["reason"] == "BASELINE_MISMATCH"
    assert "+5.00 pp" in rendered
    assert "conflict" in rendered and "baseline.metrics" in rendered


def test_overview_reconciles_close_accounts_with_receivables() -> None:
    reports = [discovery_report("release-a"), discovery_report("release-b")]
    for report in reports:
        report["release"].update(state="enabled", enabled_signal_date="2024-01-02")
        report["approval"] = {}
    reports[0]["shadow"] = {
        "days": [{"date": "2024-01-02", "result": {
            "cash": 100, "market_value": 880, "dividend_receivables": 20, "nav": 1000,
            "positions": {"ETF": {"market_value": 880}},
        }}],
    }
    reports[1]["shadow"] = {
        "days": [{"date": "2024-01-03", "result": {
            "cash": 970, "market_value": 0, "nav": 1000, "positions": {},
        }}],
    }
    overview = assemble_overview(reports, {"per_version": {}})
    html = render_overview_html(overview)
    class Rows(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.rows = []
            self.row = None
            self.cell = None

        def handle_starttag(self, tag, attrs):
            if tag == "tr":
                self.row = []
            elif tag in ("td", "th") and self.row is not None:
                self.cell = ""

        def handle_data(self, data):
            if self.cell is not None:
                self.cell += data

        def handle_endtag(self, tag):
            if tag in ("td", "th") and self.cell is not None:
                self.row.append(self.cell)
                self.cell = None
            elif tag == "tr" and self.row is not None:
                self.rows.append(self.row)
                self.row = None

    parser = Rows()
    parser.feed(html)
    headers = next(row for row in parser.rows if "Dividend receivables" in row)
    records = [dict(zip(headers, row, strict=True)) for row in parser.rows
               if len(row) == len(headers) and row != headers]
    assert any(all(row.get(k) == v for k, v in {
        "Cash": "100", "Market value": "880", "Dividend receivables": "20",
        "NAV": "1000", "Symbol": "ETF",
    }.items()) for row in records)
    assert any(all(row.get(k) == v for k, v in {
        "Cash": "970", "Market value": "0", "Dividend receivables": "n/a", "NAV": "1000",
    }.items()) for row in records)
