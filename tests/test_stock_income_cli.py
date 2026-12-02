"""Reconcile stock acquisition-lot tax and external flows through both public CLIs."""

import json
from functools import partial
from pathlib import Path

import pytest
from cli_helpers import cli, cli_env, ok, write_json
from test_shadow_feed_v3_valuation_cli import build_manual_tracking_release
from test_stock_discovery_cli import stock_snapshot

from prajnatrade.plugins import load_plugin_registry
from prajnatrade.strategies import normalize_strategy_spec


def test_actual_lot_tax_and_external_flows_reconcile(tmp_path: Path) -> None:
    run = partial(cli, use_subprocess=True)
    stock, reinvestment = "600001", "000001"

    def day(index: int) -> str:
        return "2099-01-01" if index == 1 else (
            "2099-01-02" if index == 2 else f"2099-02-{index + 7:02d}"
        )

    payload = stock_snapshot()
    dates = {row["date"]: day(index) for index, row in enumerate(payload["calendar"], 1)}
    for kind in ("calendar", "raw_bars", "derived"):
        for row in payload[kind]:
            row["date"] = dates[row["date"]]
            if kind == "raw_bars":
                price = 10 if row["symbol"] == stock else 5
                row.update(open=price, high=price, low=price, close=price)
    for coverage in [*payload["sources"].values(), *payload["symbol_coverage"].values()]:
        for key in ("start", "end", "coverage_start", "coverage_end"):
            if key in coverage:
                coverage[key] = dates[coverage[key]]
    payload["stock_pool"]["dividend_tax_policy"] = "synthetic-a-share-disposal-v1"
    payload["stock_pool"]["securities"][0]["lot_size"] = 100
    payload["external_cash_flows"] = [
        {"flow_id": "deposit", "date": day(4), "direction": "inflow", "amount": 400},
        {"flow_id": "withdrawal", "date": day(7), "direction": "outflow", "amount": 100},
    ]
    implementation = {
        "symbol": stock, "event_id": "annual", "stage": "implementation",
        "date": day(3), "available_at": day(3) + "T14:00:00+08:00",
        "collected_at": day(11) + "T14:00:00+08:00",
        "availability_evidence": "original filing", "source": "issuer",
        "security_class": "A_share", "currency": "CNY", "amount_unit": "per_share",
        "amount": 2, "record_date": day(3), "ex_date": day(4), "pay_date": day(5),
    }
    payload["dividend_facts"] = [
        implementation,
        {**implementation, "event_id": "unknown", "currency": None},
        {**implementation, "stage": "correction", "date": day(8),
         "available_at": day(8) + "T14:00:00+08:00", "amount": 2.5},
    ]
    snapshots = tmp_path / "snapshots"
    store = ("--store", str(snapshots))
    sid = ok(run("snapshot", "seal", *store, "--input",
                 str(write_json(tmp_path / "stock.json", payload))))["snapshot_id"]
    project = ("--project", str(tmp_path / "project"))
    ok(run("project", "init", *project))
    plugin = tmp_path / "income.py"
    plugin.write_text(
        f"""
def make(params):
    def strategy(history, state):
        day = state["signal_date"]
        orders = {{
            {day(1)!r}: {{"{stock}": dict(purpose="swing", side="buy", amount=1000)}},
            {day(2)!r}: {{"{stock}": dict(purpose="core", side="buy", amount=1000)}},
            {day(5)!r}: {{
                "{stock}": dict(purpose="core", side="sell", amount=1000),
                "{reinvestment}": dict(purpose="core", side="buy", amount=500),
            }},
            {day(6)!r}: {{"{stock}": dict(purpose="swing", side="sell", amount=1000)}},
        }}.get(day)
        progress = state["plugin_state"]
        progress[day] = state["cash"]
        if orders and day == {day(5)!r}:
            assert state["dividends"]["payments"][0]["amount"] == 400
        if orders:
            return dict(purpose_orders=orders, plugin_state=progress)
        return dict(weights=None, plugin_state=progress)
    return strategy
""",
        encoding="utf-8",
    )
    config = write_json(tmp_path / "plugins.json", {
        "plugins": [{"family": "income", "entrypoint": "income.py:make"}],
    })
    ok(run("plugin", "register", *project, "--plugin-config", str(config)))
    campaign = ok(run(
        "campaign", "create", *project, *store, "--snapshot-id", sid, "--attempts", "1",
        "--max-seconds", "30", "--initial-cash", "3000", "--transaction-cost-bps", "0",
    ))
    request = write_json(tmp_path / "request.json", {
        "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": "income",
        "hypothesis": "Actual-lot withholding and flow-neutral reinvestment",
        "strategy": {"family": "income"}, "parameters": {},
    })
    receipt = ok(run("experiment", "submit", *project, "--input", str(request), agent=True))
    assert receipt["status"] == "succeeded", receipt.get("error")
    discovery = receipt["discovery"]
    historical = {item["date"]: item for item in discovery["equity_curve"]}
    # Stock shares, reinvested shares, cash, gross received, withholding, net, NAV, investment P&L.
    expected = [
        (0, 0, 3000, 0, 0, 0, 3000, 0),
        (100, 0, 2000, 0, 0, 0, 3000, 0),
        (200, 0, 1000, 0, 0, 0, 3000, 0),
        (200, 0, 1400, 0, 0, 0, 3800, 400),
        (200, 0, 1800, 400, 0, 400, 3800, 400),
        (100, 100, 2260, 400, 40, 360, 3760, 360),
        (0, 100, 3140, 400, 60, 340, 3640, 340),
        (0, 100, 3225, 500, 75, 425, 3725, 425),
    ]

    def reconcile(point: dict, positions: dict, index: int) -> None:
        dividends = point["dividends"]
        flows = point["external_cash_flows"]
        assert (
            *(positions.get(symbol, {}).get("quantity", 0) for symbol in (stock, reinvestment)),
            point["cash"], dividends["gross_cash_total"], dividends["withheld_tax_total"],
            dividends["net_cash_total"], point["nav"], point["investment"]["cumulative_pnl"],
        ) == expected[index - 1]
        expected_flows = (0, 0, 0) if index < 4 else (
            (400, 0, 400) if index < 7 else (400, 100, 300)
        )
        assert (
            flows["cumulative_inflow"], flows["cumulative_outflow"], flows["cumulative_net"]
        ) == expected_flows

    for index in range(1, 9):
        reconcile(historical[day(index)], historical[day(index)]["holdings"], index)
    assert historical[day(4)]["dividend_receivables"] == 400
    before_sale = historical[day(5)]["dividends"]["pending_tax"]
    assert {(item["event_id"], item["reason"], item["tax_amount"]) for item in before_sale} == {
        ("annual", "disposal_date_unknown", None), ("unknown", "cash_amount_unverified", None),
    }
    for index, purpose, acquired, holding_days, rate, tax in (
        (6, "core", day(3), 3, 0.20, 40), (7, "swing", day(2), 43, 0.10, 20),
    ):
        point = historical[day(index)]
        assessment, = point["dividends"]["tax_movements"]
        assert (assessment["position_purpose"], assessment["acquired_on"],
                assessment["holding_days"], assessment["rate"], assessment["amount"]) == (
            purpose, acquired, holding_days, rate, tax,
        )
        sale, = (fill for fill in discovery["fills"] if fill["date"] == day(index)
                 and fill["side"] == "sell")
        assert assessment["lot_id"] == sale["acquisition_lots"][0]["lot_id"]
    assert historical[day(7)]["dividends"]["pending_tax"][0]["reason"] == "cash_amount_unverified"

    release_store, ledger, feed, report = [
        tmp_path / name for name in ("releases", "ledger", "feed.json", "report.json")
    ]
    strategy = normalize_strategy_spec(
        {"family": "income", "parameters": {}},
        plugin_registry=load_plugin_registry(plugin_config=config),
    )
    release_id = build_manual_tracking_release(
        release_store, [day(i) for i in range(1, 12)], strategy=strategy,
        rules=campaign["execution_rules"], initial_cash=3000, signal_window_sessions=1,
        snapshot_id=sid,
    )["release_id"]
    ok(run("shadow", "export-feed", *store, "--snapshot-id", sid,
           "--through-date", day(11), "--output", str(feed)))
    update = (
        "shadow", "update", "--store", str(release_store), "--ledger", str(ledger),
        "--corrections-store", str(snapshots), "--plugin-config", str(config),
        "--release-id", release_id, "--data", str(feed),
    )

    def report_document() -> dict:
        result = ok(run("shadow", "report", "--ledger", str(ledger), "--version", release_id,
                        "--output", str(report)))
        assert result["integrity"]["verified"] is True
        document = json.loads(report.read_text())
        assert document["integrity"]["verified"] is True
        return document

    for index in range(1, 9):
        if index in (6, 7):
            boundary = ("shadow_after_compute_before_commit" if index == 6 else
                        "shadow_after_commit_before_report")
            fault = run(*update, "--date", day(index),
                        env=cli_env(PRAJNATRADE_TEST_FAILPOINT=boundary))
            assert fault.returncode != 0 and boundary in fault.stderr
            committed = report_document()["days"]
            assert len(committed) == (index - 1 if index == 6 else index)
            if index == 7:
                reconcile(committed[-1]["result"], committed[-1]["result"]["positions"], index)
        updated = ok(run(*update, "--date", day(index)))["versions"][0]
        assert updated["committed_date"] == day(index), updated
    replayed = ok(run(*update, "--date", day(8)))["versions"][0]
    assert replayed["result_hash"] == updated["result_hash"]
    document = report_document()
    days = document["days"]
    assert len(days) == 8
    for index, entry in enumerate(days, 1):
        point = entry["result"]
        reconcile(point, point["positions"], index)
        for key in ("dividends", "external_cash_flows", "investment"):
            assert point[key] == historical[entry["date"]][key]
    assert days[6]["result"]["strategy_state"]["plugin_state"][day(7)] == 3140
    assert discovery["metrics"]["investment_pnl"] == 425
    total_return = pytest.approx(
        (3800 / 3400) * (3760 / 3800) * (3640 / 3660) * (3725 / 3640) - 1
    )
    assert discovery["metrics"]["total_return"] == total_return
    summary = document["summary"]
    assert summary["total_return"] == total_return
    assert summary["investment_pnl"] == summary["dividends_net_cash_total"] == 425
    assert summary["external_cash_flow_net"] == 300

    feed_payload = json.loads(feed.read_text())
    for conflicting, reason in (
        ({"flow_id": "deposit", "date": day(9), "direction": "inflow", "amount": 400},
         "already applied"),
        ({"flow_id": "too-large", "date": day(9), "direction": "outflow", "amount": 3500},
         "exceeds available opening cash"),
    ):
        # A prospective feed can omit old rows, but it cannot reuse a committed transfer ID.
        write_json(feed, {**feed_payload, "external_cash_flows": [conflicting]})
        rejected = run(*update, "--date", day(9))
        assert rejected.returncode == 2, rejected
        blocked = json.loads(rejected.stdout)["versions"][0]
        assert blocked["reason_code"] == "INVALID_EXTERNAL_CASH_FLOW" and reason in blocked["reason"]
        assert report_document()["days"] == days
    write_json(feed, feed_payload)
    assert ok(run(*update, "--date", day(9)))["versions"][0]["committed_date"] == day(9)


@pytest.mark.parametrize(
    ("policy", "changes", "message"),
    [
        ("unknown", {}, "Unsupported stock_pool dividend tax policy"),
        (None, {}, "requires the stock income policy"),
        ("synthetic-a-share-disposal-v1", {"amount": True}, "positive finite CNY"),
        ("synthetic-a-share-disposal-v1", {"amount": 1.001}, "positive finite CNY"),
        ("synthetic-a-share-disposal-v1", {"date": "2023-01-01"}, "covered trading session"),
        ("synthetic-a-share-disposal-v1", {"direction": "reinvestment"}, "inflow or outflow"),
        ("synthetic-a-share-disposal-v1", {"duplicate": True}, "Duplicate external cash flow ID"),
    ],
)
def test_snapshot_rejects_unfrozen_or_invalid_external_funding(
    tmp_path: Path, policy: str | None, changes: dict, message: str,
) -> None:
    payload = stock_snapshot()
    if policy is not None:
        payload["stock_pool"]["dividend_tax_policy"] = policy
    entry = {
        "flow_id": "cash-in", "date": payload["calendar"][1]["date"],
        "direction": "inflow", "amount": 10,
    }
    payload["external_cash_flows"] = (
        [entry, {**entry, "date": payload["calendar"][2]["date"]}]
        if "duplicate" in changes else [{**entry, **changes}]
    )
    rejected = cli(
        "snapshot", "seal", "--store", str(tmp_path / "snapshots"),
        "--input", str(write_json(tmp_path / "input.json", payload)),
    )
    assert rejected.returncode == 2 and message in rejected.stderr
