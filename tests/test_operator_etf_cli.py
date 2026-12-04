"""Operator projections over #144's invented custom-ETF two-version CLI ledger."""

import json
import sqlite3

import pytest
from cli_helpers import ok, write_json
from cli_helpers import subprocess_cli as run
from test_etf_pool_cli import SSE_ETF, SZSE_ETF, etf_tracking_operator


def operator_args(root):
    return (
        "--project", str(root / "project"), "--store", str(root / "trusted"),
        "--ledger", str(root / "ledger"),
    )


def read_report(root, release_id, *, compact=False):
    path = root / "operator.json"
    ok(run(
        "release", "report", *operator_args(root), "--release-id", release_id,
        "--output", str(path), *(("--format", "compact-v1") if compact else ()),
    ))
    return json.loads(path.read_bytes())


def test_custom_etf_operator_projects_committed_portfolio_and_scheduled_targets(tmp_path):
    _, sessions, _, _, releases, _, update = etf_tracking_operator(tmp_path)
    rid = releases[0]
    empty = read_report(tmp_path, rid)
    assert empty["release_id"] == rid
    assert empty["data_kind"] == "real"
    assert empty["admission_workflow"] == "manual_tracking"
    assert empty["display_label"]
    assert empty["latest_portfolio"] is None
    assert empty["pending_orders"]["status"] == "insufficient_evidence"
    assert empty["rebalance_history"] == []

    ok(run(*update, "--date", sessions[0], clock_at=sessions[0] + "T16:00:00+08:00"))
    report = read_report(tmp_path, rid)
    assert report["latest_portfolio"] == {
        "date": sessions[0], "nav": 100000.0, "cash": 100000.0,
        "cash_weight": 1.0, "market_value": 0.0, "dividend_receivables": 0.0,
        "positions": [
            {"symbol": symbol, "shares": 0.0, "market_value": 0.0, "weight": 0.0}
            for symbol in (SSE_ETF, SZSE_ETF)
        ],
    }
    pending = report["pending_orders"]
    assert pending["status"] == "scheduled"
    assert (pending["signal_date"], pending["execution_date"]) == tuple(sessions[:2])
    assert {target["symbol"] for target in pending["targets"]} == {SSE_ETF, SZSE_ETF}
    for target in pending["targets"]:
        assert target["estimate_basis"] == "prior_close"
        assert target["estimated"] is True
        assert target["estimated_shares"] == target["estimated_lots"] * 100
    assert {target["symbol"]: target["estimated_shares"] for target in pending["targets"]} == {
        SSE_ETF: 300, SZSE_ETF: 32400,
    }
    assert report["cost_policy"] == {"transaction_cost_bps": 5.0, "slippage_bps": 0.0}

    ok(run(*update, "--date", sessions[1], clock_at=sessions[1] + "T16:00:00+08:00"))
    report = read_report(tmp_path, rid)
    with sqlite3.connect(f"file:{tmp_path / 'ledger' / 'shadow.sqlite'}?mode=ro", uri=True) as db:
        day = json.loads(db.execute(
            "SELECT result_json FROM days WHERE version_id = ? AND date = ?",
            (rid, sessions[1]),
        ).fetchone()[0])
    assert report["latest_portfolio"]["nav"] == day["nav"]
    assert report["latest_portfolio"]["cash"] == day["cash"]
    assert report["latest_portfolio"]["market_value"] == day["market_value"]
    for position in report["latest_portfolio"]["positions"]:
        recorded = day["positions"][position["symbol"]]
        assert position["shares"] == recorded["quantity"]
        assert position["market_value"] == recorded["market_value"]
        assert position["weight"] == recorded["market_value"] / day["nav"]
    batch = report["rebalance_history"][0]
    assert batch["signal_date"] == sessions[0]
    assert batch["fill_date"] == sessions[1]
    assert batch["fills"] == day["fills"]
    assert all(fill["quantity"] % 100 == 0 for fill in batch["fills"])
    assert batch["total_fees"] == day["fees"]["day"]
    assert batch["unfilled"] == day["orders"]
    assert {order["reason"] for order in batch["unfilled"]} == {"lot_rounding_residual"}
    compact = read_report(tmp_path, rid, compact=True)
    for field in ("latest_portfolio", "pending_orders", "rebalance_history", "cost_policy"):
        assert compact[field] == report[field]
    # Persist a signal only after its intended execution deadline, then account
    # for the next day without retroactively manufacturing a fill.
    for session in sessions[2:4]:
        ok(run(*update, "--date", session, clock_at=sessions[3] + "T16:00:00+08:00"))
    (tmp_path / "candidate.py").write_text("raise RuntimeError('Reports must not run strategies')\n")
    missed = read_report(tmp_path, rid)["rebalance_history"][-1]
    assert missed["signal_date"] == sessions[2]
    assert missed["execution_date"] == sessions[3]
    assert missed["fill_date"] is None
    assert missed["fills"] == [] and missed["total_fees"] == 0
    assert {order["status"] for order in missed["unfilled"]} == {"missed_deadline"}
    assert all(order["reason"] for order in missed["unfilled"])


def test_etf_overview_pins_metrics_and_benchmark_to_common_committed_sessions(tmp_path):
    _, sessions, _, _, releases, feed, update = etf_tracking_operator(tmp_path)
    # A mark-to-market dip with genuine, unchanged next-open execution inputs.
    for row in feed["raw_bars"]:
        if row["date"] == sessions[2]:
            row["close"] = 130.0 if row["symbol"] == SSE_ETF else 1.2
            row["low"] = min(row["low"], row["close"])
    write_json(tmp_path / "feed.json", feed)
    for session in sessions[:3]:
        ok(run(*update, "--date", session, clock_at=session + "T16:00:00+08:00"))
    # Extra committed coverage must not change the comparison sample.
    ok(run(*update, "--release-id", releases[0], "--date", sessions[3],
           clock_at=sessions[3] + "T16:00:00+08:00"))
    path = tmp_path / "overview.json"
    args = (
        "release", "overview", *operator_args(tmp_path), "--data", str(tmp_path / "feed.json"),
        "--release-id", releases[1], "--release-id", releases[0], "--output", str(path),
    )
    invalid = run(*args, "--benchmark-release", "not-requested")
    assert invalid.returncode == 2 and "requested release" in invalid.stderr
    assert not path.exists()
    before = (tmp_path / "ledger" / "shadow.sqlite").read_bytes()
    ok(run(*args, "--benchmark-release", releases[1]))
    original = path.read_bytes()
    overview = json.loads(original)
    assert overview["benchmark_release_id"] == releases[1]
    assert overview["common_interval"] == {
        "start": sessions[0], "end": sessions[2], "sessions": 3,
    }
    comparison = overview["shadow_comparison"]
    assert overview["common_interval"] == comparison["common_interval"]
    candidate, benchmark = [comparison["per_version"][rid] for rid in releases]
    assert candidate["max_underwater_sessions"] == benchmark["max_underwater_sessions"] == 2
    # Three known committed closes: 100000 -> fee loss -> deeper valuation loss.
    assert candidate["max_drawdown"] == pytest.approx(candidate["ending_nav"] / 100000 - 1)
    assert benchmark["max_drawdown"] == pytest.approx(benchmark["ending_nav"] / 100000 - 1)
    assert candidate["excess_return_pp"] == pytest.approx(
        (candidate["ending_nav"] - benchmark["ending_nav"]) / 1000,
    )
    relative_end = candidate["ending_nav"] / benchmark["ending_nav"]
    assert candidate["relative_max_drawdown"] == pytest.approx(min(0, relative_end - 1))
    for report in overview["releases"]:
        assert report["metrics"]["max_underwater_sessions"] == 2
        assert report["metrics"]["total_return"] == comparison["per_version"][
            report["release"]["release_id"]
        ]["cumulative_return"]
        assert len(report["metrics"]["wealth_curve"]) == 3
        assert report["cost_policy"] == {"transaction_cost_bps": 5.0, "slippage_bps": 0.0}
    ok(run(*args, "--benchmark-release", releases[1]))
    assert path.read_bytes() == original
    ok(run(*args, "--benchmark-release", releases[0]))
    switched = json.loads(path.read_bytes())
    assert switched["common_interval"] == overview["common_interval"]
    for rid in releases:
        old, new = comparison["per_version"][rid], switched["shadow_comparison"]["per_version"][rid]
        for field in ("max_drawdown", "max_underwater_sessions", "cumulative_return", "wealth_curve"):
            assert new[field] == old[field]
    assert (tmp_path / "ledger" / "shadow.sqlite").read_bytes() == before


def test_clean_explicit_no_target_is_none_not_missing_signal_evidence(tmp_path):
    _, sessions, _, _, releases, _, update = etf_tracking_operator(tmp_path, tracking_idle=True)
    ok(run(*update, "--date", sessions[0], clock_at=sessions[0] + "T16:00:00+08:00"))
    report = read_report(tmp_path, releases[0])
    assert report["shadow"]["days"][0]["result"]["signal_status"] == "no_target"
    assert report["pending_orders"]["status"] == "none"
    assert report["pending_orders"]["reason"] == "CLEAN_SIGNAL_NO_ORDERS"
    assert report["pending_orders"]["targets"] == []


def test_custom_halt_annotations_and_paused_orders_remain_evidence_bound(tmp_path):
    _, sessions, _, _, releases, feed, update = etf_tracking_operator(tmp_path, funded=True)
    for row in feed["derived"]:
        if row["date"] == sessions[0]:
            row["available_at"] = sessions[0] + "T16:00:00+08:00"
    write_json(tmp_path / "feed.json", feed)
    ok(run(*update, "--date", sessions[0], clock_at=sessions[0] + "T16:01:00+08:00"))
    report = read_report(tmp_path, releases[0])
    assert report["pending_orders"]["status"] == "insufficient_evidence"
    assert report["pending_orders"]["reason"] == "SIGNAL_PAUSED"
    assert report["pending_orders"]["targets"] == []
    for session in sessions[1:4]:
        ok(run(*update, "--date", session, clock_at=session + "T16:01:00+08:00"))
    report = read_report(tmp_path, releases[0])
    assert f"{SSE_ETF}: suspended" in report["daily_annotations"][sessions[3]]
    assert "evidence incomplete" not in report["daily_annotations"][sessions[3]]
    path, html = tmp_path / "overview.json", tmp_path / "overview.html"
    ok(run(
        "release", "overview", *operator_args(tmp_path), "--data", str(tmp_path / "feed.json"),
        "--release-id", releases[0], "--release-id", releases[1],
        "--output", str(path), "--html", str(html),
    ))
    assert f"{SSE_ETF}: suspended" in html.read_text()
    overview = json.loads(path.read_bytes())
    for item in overview["releases"]:
        assert item["daily_annotations"][sessions[3]] == report["daily_annotations"][sessions[3]]
        assert item["pending_orders"]["status"] == "scheduled"
        suspended_target = next(
            target for target in item["pending_orders"]["targets"] if target["symbol"] == SSE_ETF
        )
        assert suspended_target["estimated_shares"] is None
    # Every requested release is verified, not only the selected benchmark.
    original = path.read_bytes()
    with sqlite3.connect(tmp_path / "ledger" / "shadow.sqlite") as db:
        db.execute(
            "UPDATE days SET result_json = '{}' WHERE version_id = ? AND date = ?",
            (releases[1], sessions[3]),
        )
    invalid = run(
        "release", "overview", *operator_args(tmp_path), "--data", str(tmp_path / "feed.json"),
        "--release-id", releases[0], "--release-id", releases[1], "--output", str(path),
    )
    assert invalid.returncode == 2
    assert path.read_bytes() == original
