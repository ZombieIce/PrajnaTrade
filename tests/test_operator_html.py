"""Synthetic tests for the offline presentation components."""

from prajnatrade.operator_html import render_html, render_overview_html
from prajnatrade.report_html_components import chart, metric_comparison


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
    assert "Porcelain" in rendered and "Slate Obsidian" in rendered
    assert "Annualized Return (derived)" in rendered and "Calmar Ratio (derived)" in rendered
    assert 'data-series="Candidate"' in rendered and 'data-series="Baseline"' in rendered
    assert "<details>" in rendered and "100000.000000" in rendered.split("<details>", 1)[1]
    assert ("a" * 64) in rendered.split("<details>", 1)[1]
    assert "Trusted Validation daily curves" not in rendered
    assert rendered == render_html(report)
    assert "https://" not in rendered and "http://" not in rendered


def test_release_discloses_recorded_discovery_and_validation_sharpe() -> None:
    report = synthetic_report("release-a")
    discovery = report["discovery"]["discovery"]
    discovery["metrics"] = {**discovery["metrics"], "sharpe": 1.234567891}
    report["validation"]["metrics"] = {"candidate": {"sharpe": -0.987654321}}

    rendered = render_html(report)
    discovery_section = rendered.split("<summary>Discovery candidate and same-cost baseline</summary>", 1)[1]
    discovery_metrics = discovery_section.split("</table>", 1)[0]
    validation_section = rendered.split("<summary>Published Validation</summary>", 1)[1]
    validation_metrics = validation_section.split("</table>", 1)[0]
    assert "<td>sharpe</td><td>1.234567891</td>" in discovery_metrics
    assert "<td>sharpe</td><td>-0.987654321</td>" in validation_metrics


def test_release_summary_does_not_substitute_previous_valuation_for_missing_close() -> None:
    report = synthetic_report("release-a")
    report["shadow"] = {
        "committed_days": 2,
        "days": [
            {"date": "2024-01-02", "result": {"nav": 1234.56}},
            {"date": "2024-01-03", "result": {"nav": None}},
        ],
    }

    summary = render_html(report).split("<details>", 1)[0]
    assert "2024-01-03" in summary and "2 / 20 sessions" in summary
    assert "Closing NAV" in summary and "Unavailable" in summary
    assert "1,234.56" not in summary and "Not yet recorded" not in summary
    assert "Anomaly evidence unavailable" in summary and "Pending order evidence unavailable" in summary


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


def test_overview_labels_recorded_scope_and_data_kind_without_guessing() -> None:
    synthetic = synthetic_report("release-a")
    synthetic.update(scope="synthetic-replay", data_kind="synthetic")
    replay = synthetic_report("release-b")
    replay.update(scope="historical-replay<script>", data_kind="real<replay>")
    missing = synthetic_report("release-c")
    overview = {
        "scope": ["synthetic-replay", "historical-replay<script>", None],
        "releases": [synthetic, replay, missing], "discovery_comparisons": [],
        "shadow_comparison": {"per_version": {}},
    }

    rendered = render_overview_html(overview)
    header = rendered.split('<nav>', 1)[0]
    assert "synthetic-replay" in header and "historical-replay&lt;script&gt;" in header
    assert "unknown" in header
    details = rendered.split('<section class="release-detail"')[1:]
    assert "<dt>Evidence scope</dt><dd>synthetic-replay</dd>" in details[0]
    assert "<dt>Data kind</dt><dd>synthetic</dd>" in details[0]
    assert "<dt>Evidence scope</dt><dd>historical-replay&lt;script&gt;</dd>" in details[1]
    assert "<dt>Data kind</dt><dd>real&lt;replay&gt;</dd>" in details[1]
    assert "<dt>Evidence scope</dt><dd>unknown</dd>" in details[2]
    assert "<dt>Data kind</dt><dd>unknown</dd>" in details[2]
    del overview["scope"]
    assert "<dt>Overview evidence scope</dt><dd>unknown</dd>" in render_overview_html(overview)


def test_chart_handles_empty_and_single_valued_series() -> None:
    assert "unavailable" in chart("Empty", [("Candidate", [])])
    output = chart("One", [("Candidate", [{"date": "2024-01-02", "nav": 100}])])
    assert "Single valued point" in output and "<circle" in output


def test_shadow_management_shows_target_only_position_and_partial_halt() -> None:
    report = synthetic_report("release-a")
    report["symbols"] = ["511260", "ETF"]
    report["shadow"] = {
        "committed_days": 1, "pauses": [{"date": "2024-01-02", "evidence": [
            {"symbol": "511260", "trading_status": "partial_halt"},
        ]}],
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


def test_release_and_overview_show_same_shadow_position_projection() -> None:
    report = synthetic_report("release-a")
    report["shadow"] = {
        "committed_days": 2,
        "days": [
            {"date": "2024-01-02", "result": {
                "nav": 1000, "positions": {
                    "HELD": {"quantity": 3, "close": None, "valuation_price": 10.0,
                             "valuation_basis": "carry", "market_value": 300.0,
                             "carry_forward": {"source_close_date": "2024-01-01"}},
                },
                "signal": {"target_weights": {"HELD": 0.4, "TARGET": 0.6}},
            }},
            {"date": "2024-01-03", "result": {
                "nav": 0, "positions": {"HELD": {"market_value": 0.0}},
            }},
        ],
    }
    overview = {"releases": [report], "discovery_comparisons": [],
                "shadow_comparison": {"per_version": {}}}

    single = render_html(report)
    multi = render_overview_html(overview)
    held = ("<td>HELD</td><td>3</td><td>n/a</td><td>10.000000</td>"
            "<td>carry</td><td>2024-01-01</td>")
    weights = "<td>300.000000</td><td>0.300000</td><td>0.400000</td>"
    target = ("<td>TARGET</td><td>n/a</td><td>n/a</td><td>n/a</td>"
              "<td>n/a</td><td>n/a</td>")
    for rendered in (single, multi):
        assert held in rendered and weights in rendered and target in rendered
        assert "<td>0.000000</td><td>n/a</td><td>n/a</td>" in rendered
        assert "<td>0.600000</td>" in rendered


def test_overview_distinguishes_stale_and_missing_current_day_evidence() -> None:
    report = synthetic_report("release-a")
    report["shadow"] = {
        "committed_days": 1, "pauses": [{"date": "2024-01-01", "reason": "OLD_HALT"}],
        "days": [{"date": "2024-01-02", "result": {"nav": 1000}}],
    }
    overview = {"releases": [report], "discovery_comparisons": [],
                "shadow_comparison": {"per_version": {}}}
    rendered = render_overview_html(overview)
    assert "OLD_HALT" not in rendered
    assert "2024-01-02: current-day halt/anomaly evidence unavailable" in rendered


def test_overview_cli_uses_verified_history_for_halt_hints(tmp_path, monkeypatch) -> None:
    import json

    from cli_helpers import cli, ok

    from prajnatrade import operator_report, snapshot
    from prajnatrade.shadow import Ledger

    release_id, date = "release-a", "2024-01-02"
    symbols = ["511260", "159612", "159985"]
    execution = {"symbol_order": symbols}
    ledger = Ledger(tmp_path / "ledger")
    frozen = {
        "version_id": release_id, "date": date, "execution": execution,
        "session": {"raw_bars": {
            "511260": {"trading_status": "partial_halt", "unrelated": "RAW_SECRET_SENTINEL"},
            "159612": {"trading_status": "trading", "unrelated": "OTHER_RAW_SECRET"},
        }},
        "unrelated": "INPUT_SECRET_SENTINEL",
    }
    frozen_hash = snapshot.canonical_hash(frozen)
    ledger.freeze_input(release_id, date, frozen, frozen_hash)
    result = {
        "version_id": release_id, "date": date, "input_hash": frozen_hash,
        "status": "committed_with_anomalies", "next_orders": [],
        "anomalies": [{"code": "cash_deficit", "unrelated": "ANOMALY_SECRET_SENTINEL"}],
    }
    ledger.commit_day(release_id, release_id, date, result, None, date, "enabled",
                      committed_at="2024-01-02T15:00:00+08:00")
    ledger.close()
    report = synthetic_report(release_id)
    report["shadow"] = {"committed_days": 1, "days": [
        {"date": date, "result": {"nav": 1000, "cash": 1000, "positions": {}}}
    ]}
    monkeypatch.setattr(operator_report, "build_report", lambda *args, **kwargs: report)
    output, output_html = tmp_path / "overview.json", tmp_path / "overview.html"
    args = ["release", "overview", "--project", str(tmp_path / "project"),
            "--store", str(tmp_path / "store"), "--ledger", str(tmp_path / "ledger"),
            "--data", str(tmp_path / "feed.json"), "--release-id", release_id,
            "--output", str(output), "--html", str(output_html)]
    before = (tmp_path / "ledger" / "shadow.sqlite").read_bytes()
    ok(cli(*args))
    html_text = output_html.read_text()
    document = json.loads(output.read_text())
    assert date in html_text and "partial_halt" in html_text and "511260" in html_text
    assert "cash_deficit" in html_text
    assert "halt status evidence incomplete" in html_text
    assert "no halts recorded in frozen bars" not in html_text
    assert "SECRET_SENTINEL" not in html_text and "OTHER_RAW_SECRET" not in html_text
    assert "partial_halt" not in json.dumps(document)
    assert (tmp_path / "ledger" / "shadow.sqlite").read_bytes() == before
    old_html, old_json = output_html.read_bytes(), output.read_bytes()
    ok(cli(*args))
    assert output_html.read_bytes() == old_html
    ok(cli(*args[:-2]))
    assert output.read_bytes() == old_json

    next_date = "2024-01-03"
    ledger = Ledger(tmp_path / "ledger")
    next_frozen = {
        "version_id": release_id, "date": next_date, "execution": execution,
        "session": {"raw_bars": {symbol: {"trading_status": "trading"} for symbol in symbols}},
    }
    next_hash = snapshot.canonical_hash(next_frozen)
    ledger.freeze_input(release_id, next_date, next_frozen, next_hash)
    next_result = {"version_id": release_id, "date": next_date, "input_hash": next_hash,
                   "status": "committed", "anomalies": [], "next_orders": []}
    ledger.commit_day(release_id, release_id, next_date, next_result, date, date, "enabled",
                      committed_at="2024-01-03T15:00:00+08:00")
    ledger.close()
    report["shadow"]["committed_days"] = 2
    report["shadow"]["days"].append(
        {"date": next_date, "result": {"nav": 1001, "cash": 1001, "positions": {}}}
    )
    ok(cli(*args))
    old_html = output_html.read_bytes()
    latest = old_html.decode().split('<table id="management">', 1)[1].split("</table>", 1)[0]
    assert "partial_halt" not in latest
    assert "2024-01-03: no halts recorded in frozen bars; no recorded anomalies" in latest
    assert "2024-01-02: 511260: partial_halt" in old_html.decode()

    import sqlite3
    with sqlite3.connect(tmp_path / "ledger" / "shadow.sqlite") as db:
        db.execute("UPDATE input_snapshots SET input_json = ?", ('{"tampered": true}',))
    assert cli(*args).returncode != 0
    assert output_html.read_bytes() == old_html


def test_overview_lists_date_bound_hints_in_strategy_detail() -> None:
    report = synthetic_report("release-a")
    report["shadow"] = {"committed_days": 2, "days": [
        {"date": "2024-01-02", "result": {"nav": 1000}},
        {"date": "2024-01-03", "result": {"nav": 1001}},
    ]}
    overview = {"releases": [report], "discovery_comparisons": [],
                "shadow_comparison": {"per_version": {}}}
    annotations = {"release-a": {
        "2024-01-02": "2024-01-02: 511260: partial_halt",
        "2024-01-03": "2024-01-03: no halts recorded in frozen bars",
    }}
    rendered = render_overview_html(overview, annotations)
    detail = rendered.split('<section class="release-detail"', 1)[1]
    assert "2024-01-02: 511260: partial_halt" in detail
    assert "2024-01-03: no halts recorded in frozen bars" in detail
