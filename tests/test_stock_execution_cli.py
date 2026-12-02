"""Reconcile frozen stock execution through offline Discovery and Shadow."""

import json
from functools import partial
from pathlib import Path

import pytest
from cli_helpers import cli, ok, write_json
from test_shadow_cli import report_days
from test_shadow_feed_v3_valuation_cli import build_manual_tracking_release
from test_stock_discovery_cli import stock_snapshot


def test_frozen_stock_constraints_and_dated_costs_reconcile(tmp_path: Path) -> None:
    run = partial(cli, use_subprocess=True)
    a, b = "600001", "000001"
    payload = stock_snapshot()
    payload["stock_pool"]["securities"][0]["lot_size"] = 100
    for kind in ("calendar", "raw_bars", "derived"):
        for row in payload[kind]:
            row["date"] = row["date"].replace("2024", "2099")
    for coverage in [*payload["symbol_coverage"].values(), *payload["sources"].values()]:
        for field in coverage.keys() & {"start", "end", "coverage_start", "coverage_end"}:
            coverage[field] = coverage[field].replace("2024", "2099")
    days = ["", *(row["date"] for row in payload["calendar"])]
    raw = {(row["date"], row["symbol"]): row for row in payload["raw_bars"]}
    for (day, symbol), row in raw.items():
        opening = (12.0 if day < days[4] else 9.0) if symbol == a else 8.0
        row.update(open=opening, high=opening + 0.1, low=opening, close=opening + 0.1)
    raw[days[5], a].update(price_limits={"lower": 9, "upper": 11, "evidence": "A-down"})
    raw[days[6], a].update(high=9, low=8.9, close=8.9,
                          price_limits={"lower": 8, "upper": 9, "evidence": "A-up"})
    raw[days[7], b].update(high=8, low=7.5, close=7.8,
                          price_limits={"lower": 6, "upper": 8, "evidence": "B-up"})
    raw[days[8], b].update(open=None, high=None, low=None, close=None, volume=0,
                          trading_status="suspended")
    payload["raw_bars"].remove(raw[days[9], b])
    payload["corporate_actions"] = [{
        **payload["calendar"][0], "date": days[4], "symbol": a, "type": "share_adjustment", "ratio": 1.5,
        "terms_evidence": "synthetic 3-for-2 split",
    }]
    policy = {
        "version": "dated-trading-cost-v1",
        "schedule": [
            {"effective_from": days[1], "policy_id": "early", "commission_rate": 0.001,
             "minimum_commission": 5, "buy_tax_rate": 0, "sell_tax_rate": 0.01,
             "transfer_fee_rate": 0.001},
            {"effective_from": days[5], "policy_id": "later", "commission_rate": 0.002,
             "minimum_commission": 2, "buy_tax_rate": 0.004, "sell_tax_rate": 0.005,
             "transfer_fee_rate": 0.002},
        ],
    }
    orders = {
        days[1]: [(a, "buy", 1550)], days[2]: [(a, "sell", 600), (b, "buy", 1000)],
        days[3]: [(a, "sell", 900)], days[4]: [(a, "sell", 450)],
        days[5]: [(a, "sell", 450)], days[6]: [(b, "buy", 900)],
        days[7]: [(b, "buy", 900)], days[8]: [(b, "buy", 900)],
        days[9]: [(b, "buy", 800)], days[10]: [(b, "buy", 900)],
    }
    snapshots = tmp_path / "snapshots"
    store = ("--store", str(snapshots))
    project = ("--project", str(tmp_path / "project"))
    source = tmp_path / "stock.json"
    seal = ("snapshot", "seal", *store, "--input", str(source))
    bad_band = raw[days[7], b]["price_limits"]
    raw[days[7], b]["price_limits"] = {**bad_band, "upper": 7.9}
    write_json(source, payload)
    rejected = run(*seal)
    assert rejected.returncode == 2 and "OHLC" in rejected.stderr
    raw[days[7], b]["price_limits"] = bad_band
    write_json(source, payload)
    sid = ok(run(*seal))["snapshot_id"]
    ok(run("project", "init", *project))
    plugin = tmp_path / "orders.py"
    plugin.write_text(
        f"ORDERS = {orders!r}\n"
        "def make(params):\n"
        "    def strategy(history, state):\n"
        "        orders = ORDERS.get(state['signal_date'])\n"
        "        if orders:\n"
        "            return {'purpose_orders': {symbol: dict(purpose='swing', side=side, amount=amount)\n"
        "                                       for symbol, side, amount in orders}}\n"
        "        return None\n"
        "    return strategy\n",
        encoding="utf-8",
    )
    config = write_json(tmp_path / "plugins.json", {
        "plugins": [{"family": "stock_constraints", "entrypoint": "orders.py:make"}],
    })
    ok(run("plugin", "register", *project, "--plugin-config", str(config)))
    args = (
        "campaign", "create", *project, *store, "--snapshot-id", sid,
        "--attempts", "2", "--max-seconds", "30", "--initial-cash", "2010", "--transaction-cost-bps", "0",
    )
    campaign = ok(run(*args, "--trading-cost-policy", json.dumps(policy)))

    def observe(campaign_id: str, submission: str) -> dict:
        request = write_json(tmp_path / f"{submission}.json", {
            "schema_version": 1, "campaign_id": campaign_id, "submission_id": submission,
            "hypothesis": "Apply the frozen stock constraints at the next actual open",
            "strategy": {"family": "stock_constraints"}, "parameters": {},
        })
        receipt = ok(run("experiment", "submit", *project, "--input", str(request), agent=True))
        assert receipt["status"] == "succeeded", receipt.get("error")
        return receipt

    receipt = observe(campaign["campaign_id"], "original")
    discovery = receipt["discovery"]
    attempts = {item["date"]: item for item in discovery["order_attempts"]}
    fills = discovery["fills"]
    assert [(f["date"], f["side"], f["quantity"], f["raw_open"], f["cost_policy_id"]) for f in fills] == [
        (days[2], "buy", 100, 12, "early"),
        (days[4], "sell", 100, 9, "early"),
        (days[6], "sell", 50, 9, "later"),
        (days[11], "buy", 100, 8, "later"),
    ]
    for fill, charge, tax, transfer, total, effective in zip(
        fills, [5, 5, 2, 2], [0, 9, 2.25, 3.2], [1.2, 0.9, 0.9, 1.6],
        [6.2, 14.9, 5.15, 6.8], [days[1], days[1], days[5], days[5]], strict=True,
    ):
        assert [fill[k] for k in ("commission", "tax", "transfer_fee", "fee")] == pytest.approx(
            [charge, tax, transfer, total]
        )
        assert fill["price"] == fill["raw_open"]
        assert fill["price_basis"] == "unadjusted_open"
        assert fill["cost_policy_effective_from"] == effective
    rules = campaign["execution_rules"]
    assert rules["execution"]["trading_cost_policy"] == policy
    assert rules["execution"]["stock_execution"]["limit_queue"] == "no_fill_at_own_side_limit"

    lots = {day: item["lot_orders"][-1] for day, item in attempts.items()}
    assert lots[days[2]]["sellable_quantity_after"] == 0
    assert lots[days[2]]["t_plus_one_locked_quantity_after"] == 100
    next_session_sale = attempts[days[3]]["lot_orders"][0]
    assert next_session_sale["sellable_quantity_before"] == 100
    assert next_session_sale["t_plus_one_locked_quantity_before"] == 0
    assert next_session_sale["actual_filled_quantity"] == 0
    assert next_session_sale["requested_quantity"] == 50
    assert next_session_sale["reason"] == "lot_rounding_residual"
    assert lots[days[4]]["sellable_quantity_before"] == 150
    assert lots[days[6]]["sellable_quantity_before"] == 50
    assert fills[2]["acquisition_lots"] == [{
        "lot_id": fills[0]["acquisition_lots"][0]["lot_id"], "acquired_on": days[2], "quantity": 50,
    }]
    assert lots[days[2]]["unfilled_amount"] == pytest.approx(343.8)
    assert lots[days[3]]["unfilled_amount"] == 1000
    assert lots[days[3]]["unfilled_quantity"] == 100
    assert lots[days[6]]["unfilled_amount"] == 0
    assert [lots[days[i]]["status"] for i in (2, 3, 6)] == ["partially_filled", "unfilled", "filled"]
    assert [attempts[days[i]]["status"] for i in (2, 3, 6)] == ["partially_filled", "not_filled", "filled"]
    assert lots[days[5]]["cost_policy_id"] == "later"  # the signal preceded the switch
    assert [lots[days[i]]["reason"] for i in (3, 5, 7, 8, 9, 10)] == [
        "cash_constrained", "limit_down_queue_unproven", "limit_up_queue_unproven",
        "confirmed_no_trade", "missing_bar", "lot_rounding_residual",
    ]
    assert lots[days[7]]["price_evidence"]["raw_open"] == 8
    assert lots[days[7]]["price_evidence"]["price_limits"] == raw[days[7], b]["price_limits"]
    for i, status in ((8, "suspended"), (9, None)):
        evidence = lots[days[i]]["price_evidence"]
        assert evidence["raw_open"] is evidence["price_basis"] is None
        assert evidence["trading_status"] == status
    equity = {point["date"]: point for point in discovery["equity_curve"]}
    assert [equity[days[i]]["cash"] for i in (2, 3, 4, 6, 11)] == pytest.approx(
        [803.8, 803.8, 1688.9, 2133.75, 1326.95]
    )

    revised_policy = {**policy, "schedule": [{**policy["schedule"][0], "minimum_commission": 7},
                                             policy["schedule"][1]]}
    revised = ok(run(*args, "--trading-cost-policy", json.dumps(revised_policy)))
    assert revised["campaign_id"] != campaign["campaign_id"]
    assert observe(revised["campaign_id"], "revised")["discovery"]["fills"][0]["fee"] == 8.2
    replay = observe(campaign["campaign_id"], "replay")
    assert replay["fingerprints"] == receipt["fingerprints"]
    assert replay["discovery"] == discovery

    release_store, ledger, feed, report = (tmp_path / name for name in ("release", "ledger", "feed", "report"))
    release_id = build_manual_tracking_release(
        release_store, days[1:12], strategy={**receipt["strategy"], "parameters": {}}, rules=rules,
        initial_cash=2010, transaction_cost_bps=0, signal_window_sessions=1, snapshot_id=sid,
    )["release_id"]
    ok(run("shadow", "export-feed", *store, "--snapshot-id", sid,
           "--through-date", days[11], "--output", str(feed)))
    update = (
        "shadow", "update", "--store", str(release_store), "--ledger", str(ledger),
        "--corrections-store", str(snapshots), "--plugin-config", str(config),
        "--release-id", release_id, "--data", str(feed),
    )
    for day in days[1:12]:
        updated = ok(run(*update, "--date", day))["versions"][0]
        assert updated["committed_date"] == day, updated
    assert ok(run(*update, "--date", days[11]))["versions"][0]["result_hash"] == updated["result_hash"]
    shadow = {item["date"]: item["result"] for item in report_days(ledger, release_id, report)}
    for day, attempt in attempts.items():
        result = shadow[day]
        assert result["settlement_attempt"] == attempt
        assert [o["lot_execution"] for o in result["orders"]] == attempt["lot_orders"]
        assert [o["status"] for o in result["orders"]] == [o["status"] for o in attempt["lot_orders"]]
        assert [{k: v for k, v in f.items() if k != "order_id"} for f in result["fills"]] == [
            f for f in fills if f["date"] == day
        ]
        for field in ("cash", "fees", "purpose_positions", "acquisition_lots"):
            assert result[field] == equity[day][field]
