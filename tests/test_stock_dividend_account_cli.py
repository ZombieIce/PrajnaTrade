"""Reconcile stock dividend accounting through the offline public CLIs (#119)."""

import json
from functools import partial
from pathlib import Path

from cli_helpers import cli, ok, write_json
from test_shadow_feed_v3_valuation_cli import build_manual_tracking_release
from test_stock_discovery_cli import stock_snapshot

from prajnatrade.plugins import load_plugin_registry
from prajnatrade.strategies import normalize_strategy_spec


def test_record_date_dividend_funds_reinvestment_only_after_receipt(tmp_path: Path) -> None:
    run = partial(cli, use_subprocess=True)
    stock, reinvestment = "600001", "000001"

    def day(number: int) -> str:
        return f"2099-01-{number:02d}"

    payload = stock_snapshot()
    payload = json.loads(json.dumps(payload).replace("2024", "2099"))
    for row in payload["raw_bars"]:
        price = 5 if row["symbol"] == reinvestment else (10 if row["date"] < day(3) else 1)
        row.update(open=price, high=price, low=price, close=price)
    implementation = {
        "symbol": stock, "event_id": "annual", "stage": "implementation",
        "date": day(2), "available_at": day(2) + "T14:00:00+08:00",
        "collected_at": day(11) + "T14:00:00+08:00",
        "availability_evidence": "original filing", "source": "issuer",
        "security_class": "A_share", "currency": "CNY", "amount_unit": "per_10_shares",
        "amount": 20, "record_date": day(2), "ex_date": day(4), "pay_date": None,
    }
    correction = {
        **implementation, "stage": "correction", "date": day(6),
        "available_at": day(6) + "T14:00:00+08:00",
        "availability_evidence": "revised filing", "amount": 25, "pay_date": day(8),
    }
    payload["dividend_facts"] = [
        implementation,
        {**implementation, "source": "exchange", "amount": 2, "amount_unit": "per_share"},
        correction,
        {**correction, "date": day(9), "available_at": day(9) + "T15:01:00+08:00",
         "availability_evidence": "second revised filing", "amount": 30},
        {**implementation, "event_id": "unknown-currency", "currency": None, "ex_date": day(5)},
        {**implementation, "source": "unverified", "pay_date": day(5),
         "availability_evidence": None},
    ]
    legacy_row = {
        "symbol": stock, "type": "cash_dividend", "date": day(4),
        "available_at": day(2) + "T14:00:00+08:00", "collected_at": implementation["collected_at"],
        "availability_evidence": "copied from notice", "terms_evidence": "copied from notice",
        "cash_per_share": 2, "record_date": day(2), "pay_date": day(8),
    }
    payload["corporate_actions"] = [
        {**legacy_row, "event_id": "annual"},
        {**legacy_row, "event_id": "unlinked", "date": day(7)},
    ]
    snapshots = tmp_path / "snapshots"
    store = ("--store", str(snapshots))
    sid = ok(run("snapshot", "seal", *store, "--input",
                 str(write_json(tmp_path / "stock.json", payload))))["snapshot_id"]
    project = ("--project", str(tmp_path / "project"))
    ok(run("project", "init", *project))
    plugin = tmp_path / "reinvest.py"
    plugin.write_text(
        f"""
def make(params):
    def strategy(history, state):
        cash = state["cash"]
        session = state["signal_date"]
        progress = state["plugin_state"]
        progress[session] = cash
        orders = {{}}
        if session == {day(1)!r}:
            orders[{stock!r}] = dict(purpose="core", side="buy", amount=2000)
        if session == {day(2)!r}:
            orders[{stock!r}] = dict(purpose="core", side="sell", amount=200)
        if session == {day(7)!r}:
            orders[{reinvestment!r}] = dict(purpose="swing", side="buy", amount=500)
        if session > {day(2)!r} and cash >= 500 and state["dividends"]["payments"]:
            orders[{reinvestment!r}] = dict(purpose="core", side="buy", amount=500)
        return dict(purpose_orders=orders, plugin_state=progress) if orders else dict(
            weights=None, plugin_state=progress,
        )
    return strategy
""",
        encoding="utf-8",
    )
    config = write_json(tmp_path / "plugins.json", {
        "plugins": [{"family": "reinvest", "entrypoint": "reinvest.py:make"}],
    })
    ok(run("plugin", "register", *project, "--plugin-config", str(config)))
    campaign = ok(run(
        "campaign", "create", *project, *store, "--snapshot-id", sid, "--attempts", "1",
        "--max-seconds", "30", "--initial-cash", "2000", "--transaction-cost-bps", "0",
    ))
    request = write_json(tmp_path / "request.json", {
        "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": "reinvest",
        "hypothesis": "Buy another stock only with settled cash", "strategy": {"family": "reinvest"},
        "parameters": {},
    })
    receipt = ok(run("experiment", "submit", *project, "--input", str(request), agent=True))
    assert receipt["status"] == "succeeded", receipt.get("error")
    discovery = receipt["discovery"]
    historical = {item["date"]: item for item in discovery["equity_curve"]}
    # Quantities in the two stocks, spendable cash, outstanding dividend, and NAV.
    expected = [
        (0, 0, 2000, 0, 2000), (200, 0, 0, 0, 2000), (0, 0, 200, 0, 200),
        (0, 0, 200, 400, 600), (0, 0, 200, 400, 600), (0, 0, 200, 500, 700),
        (0, 0, 200, 500, 700), (0, 0, 700, 0, 700), (0, 100, 200, 0, 700),
        (0, 100, 300, 0, 800),
    ]
    for index, golden in enumerate(expected, start=1):
        point = historical[day(index)]
        assert (
            *(point["holdings"].get(symbol, {}).get("quantity", 0)
              for symbol in (stock, reinvestment)),
            point["cash"], point["dividend_receivables"], point["nav"],
        ) == golden, point
    assert [(fill["date"], fill["symbol"], fill["side"], fill["quantity"])
            for fill in discovery["fills"]] == [
        (day(2), stock, "buy", 200), (day(3), stock, "sell", 200),
        (day(9), reinvestment, "buy", 100),
    ]
    assert [signal["date"] for signal in discovery["signals"]] == [
        day(1), day(2), day(7), day(8),
    ]
    premature = next(attempt for attempt in discovery["order_attempts"] if attempt["date"] == day(8))
    assert premature["lot_orders"][0]["reason"] == "cash_constrained"
    recorded = historical[day(2)]["dividends"]["record_entitlements"]
    assert {(row["event_id"], row["quantity"]) for row in recorded} == {
        ("annual", 200), ("unknown-currency", 200),
    }
    assert all(row["record_date"] == day(2) for row in recorded)
    pending, = historical[day(4)]["dividends"]["receivables"]
    assert pending["status"] == "pending_verification" and pending["pay_date"] is None
    assert pending["record_date"] == day(2) and pending["quantity"] == 200
    assert {row["source"] for row in pending["evidence"]} == {"issuer", "exchange"}
    gap, = historical[day(5)]["dividends"]["evidence_gaps"]
    assert (gap["event_id"], gap["reason"]) == ("unknown-currency", "cash_amount_unverified")
    unlinked, = (gap for gap in historical[day(7)]["dividends"]["evidence_gaps"]
                 if gap["event_id"] == "unlinked")
    assert unlinked["reason"] == "stock_cash_action_unlinked"
    for index, before, after, target in [(6, 400, 500, "receivable"), (10, 500, 600, "cash")]:
        change, = historical[day(index)]["dividends"]["corrections"]
        assert (change["event_id"], change["target"], change["amount"]) == ("annual", target, 100)
        assert (change["before"]["amount"], change["after"]["amount"]) == (before, after)
        assert change["before"]["evidence"] and change["after"]["evidence"]
    payment, = historical[day(8)]["dividends"]["payments"]
    assert (payment["event_id"], payment["amount"]) == ("annual", 500)
    assert historical[day(10)]["dividends"]["cash_total"] == 600

    release_store, ledger, feed, report = [
        tmp_path / name for name in ("releases", "ledger", "feed.json", "report.json")
    ]
    strategy = normalize_strategy_spec(
        {"family": "reinvest", "parameters": {}},
        plugin_registry=load_plugin_registry(plugin_config=config),
    )
    release_id = build_manual_tracking_release(
        release_store, [day(i) for i in range(1, 12)], strategy=strategy,
        rules=campaign["execution_rules"], initial_cash=2000, signal_window_sessions=1,
        snapshot_id=sid,
    )["release_id"]
    ok(run("shadow", "export-feed", *store, "--snapshot-id", sid,
           "--through-date", day(11), "--output", str(feed)))
    update = (
        "shadow", "update", "--store", str(release_store), "--ledger", str(ledger),
        "--corrections-store", str(snapshots), "--plugin-config", str(config),
        "--release-id", release_id, "--data", str(feed),
    )
    for index in range(1, 11):
        updated = ok(run(*update, "--date", day(index)))["versions"][0]
        assert updated["committed_date"] == day(index), updated
    replayed = ok(run(*update, "--date", day(10)))["versions"][0]
    assert replayed["result_hash"] == updated["result_hash"]
    report_result = ok(run("shadow", "report", "--ledger", str(ledger),
                           "--version", release_id, "--output", str(report)))
    assert report_result["integrity"]["verified"] is True
    days = json.loads(report.read_text())["days"]
    for entry, golden in zip(days, expected, strict=True):
        point = entry["result"]
        assert (
            *(point["positions"][symbol]["quantity"] for symbol in (stock, reinvestment)),
            point["cash"], point["dividend_receivables"], point["nav"],
        ) == golden
        assert point["dividends"] == historical[entry["date"]]["dividends"]
    assert days[7]["result"]["settlement_attempt"] == premature
