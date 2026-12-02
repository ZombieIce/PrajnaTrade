"""Reconcile a two-stock synthetic Discovery account through the public CLI."""

import json
from pathlib import Path

import pytest
from cli_helpers import cli, ok, write_json
from test_protected_eval_cli import synthetic_snapshot
from test_shadow_cli import report_days
from test_shadow_feed_v3_valuation_cli import build_manual_tracking_release

from prajnatrade.plugins import load_plugin_registry
from prajnatrade.strategies import normalize_strategy_spec


def test_purpose_stock_orders_reconcile_discovery_and_shadow(tmp_path: Path) -> None:
    symbol = "600001"
    payload = synthetic_snapshot()
    for kind in ("calendar", "raw_bars", "derived"):
        payload[kind] = [
            {**row, "date": row["date"].replace("2024", "2099"),
             **({"symbol": symbol} if kind != "calendar" else {})}
            for row in payload[kind] if kind == "calendar" or row["symbol"] == "511260"
        ]
    for row in payload["raw_bars"]:
        row.update(open=10.0, high=10.0, low=10.0, close=10.0)
    for source in payload["sources"].values():
        for field in ("coverage_start", "coverage_end"):
            source[field] = source[field].replace("2024", "2099")
    sessions = [row["date"] for row in payload["calendar"]]
    payload.update(
        stock_pool={
            "version": "purpose-account-v1", "execution_policy": "actual-open-lot-v1",
            "securities": [{"symbol": symbol, "exchange": "SSE", "lot_size": 100}],
        },
        raw_price_basis="unadjusted", corporate_actions=[],
        symbol_coverage={symbol: {"start": sessions[0], "end": sessions[-1]}},
    )
    snapshots = tmp_path / "snapshots"
    sid = ok(cli("snapshot", "seal", "--store", str(snapshots), "--input",
                 str(write_json(tmp_path / "stock.json", payload))))["snapshot_id"]
    project = ("--project", str(tmp_path / "project"))
    ok(cli("project", "init", *project))
    plugin = tmp_path / "purpose.py"
    plugin.write_text(
        "def make(parameters):\n"
        "    def strategy(history, state):\n"
        "        orders = {\n"
        "            '2099-01-01': ('core', 'buy', 9005),\n"
        "            '2099-01-02': ('swing', 'buy', 1001),\n"
        "            '2099-01-03': ('swing', 'sell', 3000),\n"
        "        }\n"
        "        order = orders.get(state['signal_date'])\n"
        "        if state['signal_date'] == '2099-01-01':\n"
        "            assert state['cash'] == 20000 and state['shares']['600001'] == 0\n"
        "        if order:\n"
        "            purpose, side, amount = order\n"
        "            if side == 'sell':\n"
        "                assert state['purpose_positions']['600001'] == {'core': 900, 'swing': 100}\n"
        "            return {'purpose_orders': {'600001': dict(purpose=purpose, side=side, amount=amount)}}\n"
        "        if state['signal_date'] == '2099-01-04':\n"
        "            assert state['settlements'][-1]['attempt']['lot_orders'][0]['unfilled_quantity'] == 200\n"
        "        return None\n"
        "    return strategy\n",
        encoding="utf-8",
    )
    config = write_json(tmp_path / "plugins.json", {
        "plugins": [{"family": "purpose", "entrypoint": "purpose.py:make"}],
    })
    ok(cli("plugin", "register", *project, "--plugin-config", str(config)))
    campaign = ok(cli(
        "campaign", "create", *project, "--store", str(snapshots), "--snapshot-id", sid,
        "--attempts", "1", "--max-seconds", "30", "--initial-cash", "20000",
        "--transaction-cost-bps", "5",
    ))
    request = write_json(tmp_path / "experiment.json", {
        "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": "purpose",
        "hypothesis": "Sell only the acquired swing shares", "strategy": {"family": "purpose"},
        "parameters": {},
    })
    receipt = ok(cli("experiment", "submit", *project, "--input", str(request), agent=True))
    assert receipt["status"] == "succeeded", receipt.get("error")
    discovery = receipt["discovery"]
    store = tmp_path / "release"
    strategy = normalize_strategy_spec(
        {"family": "purpose", "parameters": {}},
        plugin_registry=load_plugin_registry(plugin_config=config),
    )
    release_id = build_manual_tracking_release(
        store, sessions[:5], strategy=strategy, rules=campaign["execution_rules"],
        initial_cash=20000, transaction_cost_bps=5, signal_window_sessions=1, snapshot_id=sid,
    )["release_id"]
    feed, ledger, report = (tmp_path / name for name in ("feed.json", "ledger", "shadow.json"))
    ok(cli("shadow", "export-feed", "--store", str(snapshots), "--snapshot-id", sid,
           "--through-date", sessions[4], "--output", str(feed)))
    shadow_update = (
        "shadow", "update", "--store", str(store), "--ledger", str(ledger),
        "--corrections-store", str(snapshots),
        "--plugin-config", str(config), "--release-id", release_id,
    )
    incompatible_feed = json.loads(feed.read_text())
    incompatible_feed["stock_pool"]["securities"][0]["lot_size"] = 200
    incompatible = cli(
        *shadow_update, "--date", sessions[0], "--data",
        str(write_json(tmp_path / "incompatible-feed.json", incompatible_feed)),
    )
    assert incompatible.returncode == 2
    assert json.loads(incompatible.stdout)["versions"][0]["reason_code"] == "FEED_POOL_MISMATCH"
    shadow_update += ("--data", str(feed))
    for day in sessions[:4]:
        updated = ok(cli(*shadow_update, "--date", day))["versions"][0]
        assert updated["committed_date"] == day, updated
    update_delta = updated["unfilled_orders"][0]["lot_execution"]
    reread = ok(cli(*shadow_update, "--date", sessions[3]))["versions"][0]
    assert reread["result_hash"] == updated["result_hash"]
    shadow = {item["date"]: item["result"] for item in report_days(ledger, release_id, report)}
    historical = {item["date"]: item for item in discovery["equity_curve"]}
    fills = discovery["fills"]
    assert [(f["date"], f["side"], f["position_purpose"], f["quantity"], f["fee"]) for f in fills] == [
        (sessions[1], "buy", "core", 900, 4.5),
        (sessions[2], "buy", "swing", 100, 0.5),
        (sessions[3], "sell", "swing", 100, 0.5),
    ]
    core, swing = (fill["acquisition_lots"][0]["lot_id"] for fill in fills[:2])
    assert fills[2]["acquisition_lots"] == [{
        "lot_id": swing, "acquired_on": sessions[2], "quantity": 100,
    }]
    assert len({core, swing}) == 2
    expected = [(900, 0, 10995.5), (900, 100, 9995.0), (900, 0, 10994.5)]
    for fill, attempt, (core_qty, swing_qty, cash) in zip(
        fills, discovery["order_attempts"], expected, strict=True,
    ):
        day = fill["date"]
        record = shadow[day]
        assert [{k: v for k, v in f.items() if k != "order_id"} for f in record["fills"]] == [fill]
        assert record["settlement_attempt"] == attempt
        assert record["lot_orders"] == attempt["lot_orders"]
        assert record["fees"] == historical[day]["fees"]
        assert record["fees"]["day"] == fill["fee"]
        assert record["cash"] == historical[day]["cash"] == cash
        assert record["nav"] == historical[day]["nav"]
        assert record["purpose_positions"] == historical[day]["purpose_positions"] == {
            symbol: {"core": core_qty, "swing": swing_qty},
        }
        assert record["acquisition_lots"] == historical[day]["acquisition_lots"]
        assert record["positions"][symbol]["quantity"] == historical[day]["holdings"][symbol][
            "quantity"
        ] == core_qty + swing_qty
    last = shadow[sessions[3]]
    assert last["acquisition_lots"] == {
        symbol: [{"lot_id": core, "acquired_on": sessions[1], "position_purpose": "core", "quantity": 900}],
    }
    sell = last["lot_orders"][0]
    assert sell == update_delta
    assert sell["target_executable_quantity"] == 300
    assert sell["actual_filled_quantity"] == 100
    assert sell["unfilled_quantity"] == 200 and sell["unfilled_amount"] == 2000
    assert sell["reason"] == last["orders"][0]["reason"] == "purpose_quantity_limit"
    assert last["orders"][0]["status"] == "partially_filled"
    assert last["batch_complete"] is False
    assert last["fees"]["total"] == discovery["metrics"]["fees_paid"] == 5.5
    print(json.dumps({
        "experiment_id": receipt["experiment_id"], "release_id": release_id,
        "shadow_report": str(report), "discovery_receipt": str(write_json(tmp_path / "receipt.json", receipt)),
        "reconciled": [
            {
                "fill": fill, "order": attempt["lot_orders"][0], "cash": historical[fill["date"]]["cash"],
                "positions": historical[fill["date"]]["purpose_positions"],
            }
            for fill, attempt in zip(fills, discovery["order_attempts"], strict=True)
        ],
    }))


def stock_snapshot() -> dict:
    """Two synthetic stocks using the same frozen prices and lots in CLI acceptance."""
    first, second = "600001", "000001"
    payload = synthetic_snapshot()
    mapping = {"511260": first, "518880": second}
    coverage = {target: payload["symbol_coverage"][source] for source, target in mapping.items()}
    pool = {
        "version": "synthetic-stocks-v1",
        "securities": [
            {"symbol": first, "exchange": "SSE", "lot_size": 200},
            {"symbol": second, "exchange": "SZSE", "lot_size": 100},
        ],
        "execution_policy": "actual-open-lot-v1",
    }
    payload.update(stock_pool=pool, raw_price_basis="unadjusted", symbol_coverage=coverage,
                   corporate_actions=[])
    for kind in ("raw_bars", "derived"):
        payload[kind] = [
            {**row, "symbol": mapping[row["symbol"]]}
            for row in payload[kind] if row["symbol"] in mapping
        ]
    opens_and_closes = {
        "2024-01-01": (11.0, 11.0),
        "2024-01-02": (12.0, 12.1),
        "2024-01-03": (13.0, 13.1),
    }
    for row in payload["raw_bars"]:
        if row["symbol"] == first:
            opening, closing = opens_and_closes.get(row["date"], (13.1, 13.1))
            row.update(open=opening, low=opening, close=closing, high=closing)
    for row in payload["derived"]:
        if row["symbol"] == first:
            row["value"] = opens_and_closes.get(row["date"], (13.1, 13.1))[1]
    return payload


def test_frozen_two_stock_pool_reconciles_regular_discovery_trades(tmp_path: Path) -> None:
    first, second = "600001", "000001"
    payload = stock_snapshot()
    pool, coverage = payload["stock_pool"], payload["symbol_coverage"]
    store = tmp_path / "snapshots"
    source = write_json(tmp_path / "stock-input.json", payload)
    snapshot_args = ("--store", str(store), "--input", str(source))
    payload["raw_bars"].append({**payload["raw_bars"][0], "symbol": "600999"})
    write_json(source, payload)
    invalid = cli("snapshot", "seal", *snapshot_args)
    assert invalid.returncode != 0
    assert "600999" in invalid.stderr and "outside the pool" in invalid.stderr
    payload["raw_bars"].pop()
    write_json(source, payload)
    sealed = ok(cli("snapshot", "seal", *snapshot_args))
    snapshot_id = sealed["snapshot_id"]
    assert ok(cli("snapshot", "seal", *snapshot_args))["snapshot_id"] == snapshot_id
    manifest = ok(cli("snapshot", "manifest", "--store", str(store), "--id", snapshot_id))
    discovery_partition = next(item for item in manifest["partitions"] if item["name"] == "discovery")

    project = tmp_path / "project"
    project_args = ("--project", str(project))
    ok(cli("project", "init", *project_args))
    plugin = tmp_path / "stocks.py"
    plugin.write_text(
        "def make(params):\n"
        "    def strategy(history, state):\n"
        "        assert set(history['symbol']) == {'600001', '000001'}\n"
        "        assert set(state['shares']) == {'600001', '000001'}\n"
        "        day = state['signal_date']\n"
        "        if day == '2024-01-01':\n"
        "            assert state['cash'] == 10000 and not any(state['shares'].values())\n"
        "            if 'fixed' in params:\n"
        "                return {'weights': {'CASH': 1.0}, 'fixed_amounts': {params['fixed']: 1000}}\n"
        "            return {params.get('symbol', '600001'): 0.65, 'CASH': 0.35}\n"
        "        if day == '2024-01-02':\n"
        "            assert state['shares']['600001'] == 400\n"
        "            return {'CASH': 1.0}\n"
        "        return None\n"
        "    return strategy\n",
        encoding="utf-8",
    )
    config = write_json(tmp_path / "plugins.json", {
        "plugins": [{"family": "synthetic_stocks", "entrypoint": f"{plugin}:make"}],
    })
    registered = ok(cli("plugin", "register", *project_args, "--plugin-config", str(config)))
    campaign_args = (
        "campaign", "create", *project_args, "--store", str(store), "--snapshot-id", snapshot_id,
        "--attempts", "4", "--max-seconds", "30", "--initial-cash", "10000", "--transaction-cost-bps", "5",
    )
    campaign = ok(cli(*campaign_args))
    incompatible = cli(*campaign_args, "--execution-rules", "next-open-v1")
    assert incompatible.returncode == 2 and "frozen stock pool policy" in incompatible.stderr
    lot_override = cli(*campaign_args, "--lot-size", "100")
    assert lot_override.returncode == 2 and "frozen stock pool lots" in lot_override.stderr
    campaign_id = campaign["campaign_id"]
    execution_rules = campaign["execution_rules"]
    assert execution_rules["version"] == pool["execution_policy"]
    assert execution_rules["execution"]["lot_sizes"] == {first: 200, second: 100}
    assert execution_rules["execution"]["symbol_order"] == [first, second]

    def submit(submission: str, *, exit_code: int = 0, **parameters: str) -> dict:
        request = write_json(tmp_path / f"{submission}.json", {
            "schema_version": 1, "campaign_id": campaign_id, "submission_id": submission,
            "hypothesis": "Buy four hundred shares and exit the next open",
            "strategy": {"family": "synthetic_stocks"}, "parameters": parameters,
        })
        completed = cli("experiment", "submit", *project_args, "--input", str(request), agent=True)
        assert completed.returncode == exit_code, (completed.stdout, completed.stderr)
        return json.loads(completed.stdout)

    first_run = submit("stock-golden")
    receipt = ok(cli(
        "experiment", "status", *project_args, "--campaign-id", campaign_id,
        "--submission-id", "stock-golden", agent=True,
    ))
    assert receipt["status"] == "succeeded", receipt.get("error")
    assert receipt["experiment_id"] == first_run["experiment_id"]
    assert receipt["strategy"]["plugin"]["plugin_id"] == registered["plugins"][0]["plugin_id"]
    assert receipt["data_kind"] == "synthetic"
    discovery = receipt["discovery"]
    assert discovery["snapshot_id"] == snapshot_id
    assert discovery["partition_content_hash"] == discovery_partition["content_hash"]
    assert receipt["fingerprints"]["partition"] == discovery_partition["content_hash"]
    assert receipt["fingerprints"]["evaluation"] == campaign["fingerprints"]["evaluation"]
    assert discovery["stock_pool"] == pool
    assert discovery["symbol_coverage"] == coverage
    assert discovery["raw_price_basis"] == "unadjusted"
    fills = discovery["fills"]
    assert [
        (f["date"], f["symbol"], f["side"], f["raw_open"], f["price"], f["quantity"])
        for f in fills
    ] == [
        ("2024-01-02", first, "buy", 12.0, 12.0, 400),
        ("2024-01-03", first, "sell", 13.0, 13.0, 400),
    ]
    assert [f["fee"] for f in fills] == pytest.approx([2.4, 2.6])
    assert [
        (attempt["signal_date"], order["actual_filled_lots"])
        for attempt in discovery["order_attempts"] for order in attempt["lot_orders"]
    ] == [("2024-01-01", 2), ("2024-01-02", 2)]
    assert discovery["metrics"]["fees_paid"] == pytest.approx(5.0)
    curve = {point["date"]: point for point in discovery["equity_curve"]}
    assert curve["2024-01-02"]["cash"] == pytest.approx(5197.6)
    assert curve["2024-01-02"]["holdings"][first]["quantity"] == 400
    assert curve["2024-01-03"]["cash"] == pytest.approx(10395.0)
    terminal = discovery["equity_curve"][-1]
    assert terminal["cash"] == pytest.approx(10395.0)
    assert {s: h["quantity"] for s, h in terminal["holdings"].items()} == {first: 0, second: 0}
    repeated = submit("stock-repeat")
    assert repeated["status"] == "succeeded"
    assert repeated["fingerprints"] == receipt["fingerprints"]
    assert repeated["discovery"] == discovery
    for kind in ("symbol", "fixed"):
        rejected = submit(f"stock-outside-{kind}", exit_code=2, **{kind: "600999"})
        assert rejected["status"] == "failed"
        assert "600999" in rejected["error"]["message"]
        assert "outside the pool" in rejected["error"]["message"]
    receipt_file = write_json(tmp_path / "stock-discovery-receipt.json", receipt)
    print(json.dumps({
        "snapshot_id": snapshot_id,
        "receipt_file": str(receipt_file),
        **{key: receipt[key] for key in ("experiment_id", "campaign_id", "fingerprints")},
    }))
