"""Reconcile independently opened stock Shadow accounts through the operator CLI."""

import json
from functools import partial
from pathlib import Path

import pytest
from cli_helpers import cli, cli_env, ok, write_json
from test_shadow_feed_v3_valuation_cli import build_manual_tracking_release
from test_stock_discovery_cli import stock_snapshot

from prajnatrade.plugins import load_plugin_registry
from prajnatrade.strategies import normalize_strategy_spec

STOCK = "600001"


def day(number: int) -> str:
    return f"2099-01-{number:02d}"


@pytest.fixture
def operator(tmp_path: Path, request: pytest.FixtureRequest):
    run = partial(cli, use_subprocess=True)
    payload = json.loads(json.dumps(stock_snapshot()).replace("2024", "2099"))
    income_enabled = getattr(request, "param", False)
    funding_only = income_enabled == "funding-only"
    for row in payload["raw_bars"]:
        price = 11 if income_enabled and not funding_only and row["symbol"] == STOCK and row["date"] >= day(4) else 10
        row.update(open=price, high=price, low=price, close=price)
    if income_enabled:
        payload["stock_pool"]["dividend_tax_policy"] = "synthetic-a-share-disposal-v1"
        payload["external_cash_flows"] = [
            {"flow_id": "deposit", "date": day(3), "direction": "inflow", "amount": 400},
            {"flow_id": "withdrawal", "date": day(4), "direction": "outflow", "amount": 100},
        ]
    if funding_only:
        payload["external_cash_flows"] = [
            {"flow_id": "deposit", "date": day(4), "direction": "inflow", "amount": 400},
            {"flow_id": "withdrawal", "date": day(5), "direction": "outflow", "amount": 800},
        ]
    payload["dividend_facts"] = [
        {
            "symbol": STOCK, "event_id": "annual", "stage": "implementation",
            "date": day(1), "available_at": day(1) + "T14:00:00+08:00",
            "collected_at": day(11) + "T14:00:00+08:00",
            "availability_evidence": "original filing", "source": "issuer",
            "security_class": "A_share", "currency": "CNY", "amount_unit": "per_10_shares",
            "amount": 20, "record_date": day(2), "ex_date": day(4), "pay_date": day(6),
        },
    ]
    payload["dividend_facts"].append({
        **payload["dividend_facts"][0], "event_id": "already-paid",
        "record_date": day(1), "ex_date": day(2), "pay_date": day(2),
    })
    snapshots = ("--store", str(tmp_path / "snapshots"))
    sid = ok(run("snapshot", "seal", *snapshots, "--input",
                 str(write_json(tmp_path / "stock.json", payload))))["snapshot_id"]
    project = ("--project", str(tmp_path / "project"))
    ok(run("project", "init", *project))
    (tmp_path / "opening.py").write_text(
        f"""
def make(params):
    def strategy(history, state):
        date = state["signal_date"]
        progress = state["plugin_state"]
        progress["days"] = progress.get("days", 0) + 1
        order = None
        if date == {day(1)!r}:
            order = dict(purpose="core", side="buy", amount=4000)
        if date == {day(3)!r} and params.get("sell"):
            order = dict(purpose="swing", side="sell", amount={2200 if income_enabled else 2000})
        return (dict(purpose_orders={{{STOCK!r}: order}}, plugin_state=progress)
                if order else dict(weights=None, plugin_state=progress))
    return strategy
""",
        encoding="utf-8",
    )
    config = write_json(tmp_path / "plugins.json", {
        "plugins": [{"family": "opening", "entrypoint": "opening.py:make"}],
    })
    ok(run("plugin", "register", *project, "--plugin-config", str(config)))
    campaign = ok(run(
        "campaign", "create", *project, *snapshots, "--snapshot-id", sid, "--attempts", "1",
        "--max-seconds", "30", "--initial-cash", "5000", "--transaction-cost-bps", "0",
    ))
    receipt = ok(run("experiment", "submit", *project, "--input", str(write_json(
        tmp_path / "experiment.json", {
            "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": "opening",
            "hypothesis": "Leave historical shares that must not enter Shadow",
            "strategy": {"family": "opening"}, "parameters": {},
        },
    )), agent=True))
    assert receipt["status"] == "succeeded", receipt.get("error")
    assert receipt["discovery"]["equity_curve"][-1]["holdings"][STOCK]["quantity"] == 400

    trusted = tmp_path / "trusted"
    store = ("--store", str(trusted))
    ledger = ("--ledger", str(tmp_path / "ledger"))
    feed = str(tmp_path / "feed.json")
    ok(run("shadow", "export-feed", *snapshots, "--snapshot-id", sid,
           "--through-date", day(11), "--output", feed))

    def approve(variant: str, *, sell: bool = False) -> str:
        strategy = normalize_strategy_spec(
            {"family": "opening", "parameters": {"variant": variant, "sell": sell}},
            plugin_registry=load_plugin_registry(plugin_config=config),
        )
        return build_manual_tracking_release(
            trusted, [day(i) for i in range(1, 12)], strategy=strategy,
            rules=campaign["execution_rules"], initial_cash=5000, signal_window_sessions=1,
            snapshot_id=sid,
        )["release_id"]

    def freeze(**fields):
        source = write_json(tmp_path / "opening.json", {
            "schema_version": 1, "scope": "synthetic", "start_date": day(3),
            "cash": 1234, "cash_evidence": "opening cash statement", **fields,
        })
        return run("shadow", "freeze-opening", *store, "--snapshot-store", snapshots[1],
                   "--snapshot-id", sid, "--input", str(source))

    def bind(version: str, account_id: str):
        return run("shadow", "open", *store, *ledger,
                   "--release-id", version, "--opening-account-id", account_id)

    def update(version: str, number: int, **kwargs):
        return run("shadow", "update", *store, *ledger,
                   "--corrections-store", snapshots[1], "--plugin-config", str(config),
                   "--release-id", version, "--data", feed, "--date", day(number), **kwargs)

    def report(version: str, *, full: bool = False):
        output = tmp_path / "report.json"
        result = ok(run("shadow", "report", *ledger, "--version", version, "--output", str(output)))
        assert result["integrity"]["verified"] is True
        document = json.loads(output.read_text(encoding="utf-8"))
        return document if full else document["days"]

    return approve, freeze, bind, update, report


def test_cash_opening_starts_on_its_own_date_without_historical_carryover(operator) -> None:
    approve, freeze, bind, update, report = operator
    version = approve("cash")
    account = ok(freeze())
    assert ok(freeze()) == account
    ok(bind(version, account["opening_account_id"]))
    assert ok(update(version, 2))["versions"][0]["status"] == "not_started"
    ok(update(version, 3))
    first, = report(version)
    result = first["result"]
    assert first["date"] == day(3)
    assert result["opening_account"]["opening_account_id"] == account["opening_account_id"]
    assert result["previous"] == {"date": None, "nav": None}
    assert result["positions"][STOCK]["quantity"] == 0
    assert (result["cash"], result["nav"], result["dividend_receivables"]) == (1234, 1234, 0)
    assert result["fills"] == [] and result["next_orders"] == []
    assert result["strategy_state"]["plugin_state"] == {"days": 1}


@pytest.mark.parametrize("operator", [True], indirect=True, ids=["income-policy"])
def test_funded_opening_uses_first_observed_nav_excluding_same_day_flows(operator) -> None:
    approve, freeze, bind, update, report = operator
    lot = {
        "symbol": STOCK, "lot_id": "opening-slip", "position_purpose": "swing", "quantity": 200,
        "acquired_on": day(1), "cost_per_share": 9, "evidence": "custodian opening share statement",
    }
    record = {
        "symbol": STOCK, "event_id": "annual", "record_date": day(2), "quantity": 300,
        "evidence": "custodian record-close statement",
    }
    account = ok(freeze(lots=[lot], record_entitlements=[record]))
    version = approve("funded-opening")
    ok(bind(version, account["opening_account_id"]))
    ok(update(version, 6))
    document = report(version, full=True)
    first, second, _, pay = [entry["result"] for entry in document["days"]]
    assert first["previous"] == {"date": None, "nav": None}
    assert (first["cash"], first["dividend_receivables"], first["nav"]) == (1634, 600, 4234)
    assert first["investment"] == {
        "opening_nav": 3834, "cumulative_pnl": 0.0, "daily_return": None, "wealth_index": 1.0,
    }
    assert second["investment"]["daily_return"] == pytest.approx(200 / 4134)
    assert (pay["cash"], pay["dividend_receivables"], pay["nav"]) == (2134, 0, 4334)
    pending, = pay["dividends"]["pending_tax"]
    assert pending["reason"] == "record_date_acquisition_lots_unavailable"
    summary = document["summary"]
    assert summary["return_base_nav"] == 3834
    assert summary["investment_pnl"] == 200 and summary["external_cash_flow_net"] == 300
    assert summary["total_return"] == pytest.approx(200 / 4134)
    assert ok(update(version, 6))["versions"][0]["result_hash"] == document["days"][-1]["result_hash"]
    replayed = report(version, full=True)
    assert (replayed["days"], replayed["summary"]) == (document["days"], summary)


@pytest.mark.parametrize("operator", [True], indirect=True, ids=["income-policy"])
def test_imported_record_lot_withholds_on_post_opening_dividend_payment(operator, tmp_path) -> None:
    from prajnatrade.snapshot_baseline import run_discovery_strategy

    approve, freeze, bind, update, report = operator
    lot = {
        "symbol": STOCK, "lot_id": "known-lot", "position_purpose": "swing", "quantity": 200,
        "acquired_on": day(1), "cost_per_share": 9, "evidence": "verified trade slip",
    }
    record = {
        "symbol": STOCK, "event_id": "annual", "record_date": day(2), "quantity": 200,
        "evidence": "verified record-close balance",
    }
    account = ok(freeze(lots=[lot], record_entitlements=[record]))
    version = approve("known-lot", sell=True)
    ok(bind(version, account["opening_account_id"]))
    ok(update(version, 6))
    _, sale, _, payment = [entry["result"] for entry in report(version)]
    assert sale["fills"][0]["acquisition_lots"][0]["lot_id"] == "known-lot"
    assert sale["dividends"]["withheld_tax_total"] == 0
    tax, = payment["dividends"]["tax_movements"]
    assert (tax["lot_id"], tax["disposed_on"], tax["amount"]) == ("known-lot", day(4), 80)
    assert payment["dividends"]["pending_tax"] == []
    assert payment["cash"] - sale["cash"] == 320
    assert ok(update(version, 6))["versions"][0]["status"] == "already_committed"

    def strategy(_history, state):
        if state["signal_date"] == day(4):
            return {"purpose_orders": {STOCK: {"purpose": "swing", "side": "sell", "amount": 2200}}}
        return None

    def input_through_payment(payload):
        return {key: [row for row in payload[key] if row["date"] <= day(6)] for key in (
            "calendar", "raw_bars", "derived", "corporate_actions", "dividend_facts", "external_cash_flows",
        )}

    historical = run_discovery_strategy(
        input_through_payment(json.loads((tmp_path / "stock.json").read_text())),
        "synthetic-review", "synthetic-review", strategy, signal_window_sessions=1,
        initial_cash=1234, transaction_cost_bps=0, execution_rule_version="actual-open-lot-v1",
        lot_sizes={STOCK: 200, "000001": 100}, symbol_order=[STOCK, "000001"],
        stock_pool=account["stock_pool"], opening_account=account, history_requirements=[],
        scoring_start=day(3),
    )
    close = historical["equity_curve"][-1]
    assert close["dividends"]["tax_movements"] == [tax]
    assert close["cash"] == payment["cash"]


@pytest.mark.parametrize("operator", ["funding-only"], indirect=True)
def test_stock_shadow_comparison_excludes_deposits_and_withdrawals(operator, tmp_path) -> None:
    approve, freeze, bind, update, report = operator
    account = ok(freeze())
    versions = [approve("funding-a"), approve("funding-b")]
    for version in versions:
        ok(bind(version, account["opening_account_id"]))
        ok(update(version, 5))
        assert [row["result"]["nav"] for row in report(version)] == [1234, 1634, 834]
    comparison = ok(cli(
        "shadow", "compare", "--ledger", str(tmp_path / "ledger"),
        "--data", str(tmp_path / "feed.json"), "--versions", ",".join(versions),
        use_subprocess=True,
    ))
    assert comparison["comparable"]
    for run in comparison["per_version"].values():
        assert (run["cumulative_return"], run["strategy_return"], run["max_drawdown"]) == (0, 0, 0)
        full = run["full_history"]
        assert (full["total_return"], full["strategy_return"], full["max_drawdown"]) == (0, 0, 0)


def test_record_date_proof_and_retries_are_independent_of_current_shares(operator) -> None:
    approve, freeze, bind, update, report = operator
    lots = [
        {"symbol": STOCK, "lot_id": "core-slip", "position_purpose": "core", "quantity": 900,
         "acquired_on": day(2), "cost_per_share": 8, "evidence": "trade slip 101"},
        {"symbol": STOCK, "lot_id": "swing-slip", "position_purpose": "swing", "quantity": 200,
         "acquired_on": day(1), "cost_per_share": 9, "evidence": "trade slip 100"},
        {"symbol": STOCK, "lot_id": "legacy-statement", "position_purpose": "core", "quantity": 50,
         "acquired_on": None, "cost_per_share": None, "evidence": "opening statement without basis"},
    ]
    record = {
        "symbol": STOCK, "event_id": "annual", "record_date": day(2), "quantity": 300,
        "evidence": "record-close custodian statement 81",
    }
    proven = ok(freeze(lots=lots, record_entitlements=[
        record, {**record, "event_id": "already-paid", "record_date": day(1), "quantity": 100},
    ]))
    missing = ok(freeze(lots=lots))
    assert missing["opening_account_id"] != proven["opening_account_id"]
    sell, hold, unknown = approve("sell", sell=True), approve("hold"), approve("unknown")
    assert bind("f" * 64, proven["opening_account_id"]).returncode == 2
    for version, account in ((sell, proven), (hold, proven), (unknown, missing)):
        ok(bind(version, account["opening_account_id"]))
        ok(update(version, 3))

    sell_first = report(sell)[0]["result"]
    hold_first = report(hold)[0]["result"]
    unknown_first = report(unknown)[0]["result"]
    assert sell_first["opening_account"] == hold_first["opening_account"] == proven
    assert sell_first["purpose_positions"][STOCK] == {"core": 950, "swing": 200}
    assert sell_first["positions"][STOCK]["quantity"] == 1150
    reconciled = {lot["lot_id"]: lot for lot in sell_first["acquisition_lots"][STOCK]}
    assert (reconciled["swing-slip"]["acquired_on"], reconciled["swing-slip"]["cost_per_share"]) == (day(1), 9)
    assert reconciled["legacy-statement"]["status"] == "pending_verification"
    receivable, = sell_first["dividends"]["receivables"]
    assert receivable["record_date_evidence"] == record
    assert (receivable["quantity"], receivable["amount"], receivable["pay_date"]) == (300, 600, day(6))
    assert (sell_first["cash"], sell_first["dividend_receivables"], sell_first["nav"]) == (1234, 600, 13334)
    summary = report(sell, full=True)["summary"]
    assert (summary["return_base_nav"], summary["total_return"]) == (13334, 0)
    gap, = unknown_first["dividends"]["evidence_gaps"]
    assert (gap["event_id"], gap["reason"]) == ("annual", "record_date_holdings_unavailable")
    assert (unknown_first["cash"], unknown_first["dividend_receivables"], unknown_first["nav"]) == (1234, 0, 12734)

    interrupted = update(sell, 4, env=cli_env(PRAJNATRADE_TEST_FAILPOINT="shadow_after_compute_before_commit"))
    assert interrupted.returncode != 0 and "shadow_after_compute_before_commit" in interrupted.stderr
    assert [entry["date"] for entry in report(sell)] == [day(3)]
    assert [entry["date"] for entry in report(hold)] == [day(3)]
    for version in (sell, hold, unknown):
        ok(update(version, 6))
    sale = report(sell)[1]["result"]
    fill, = sale["fills"]
    assert (fill["side"], fill["quantity"], fill["price"]) == ("sell", 200, 10)
    assert fill["acquisition_lots"][0]["lot_id"] == "swing-slip"
    assert sale["cash"] == 3234
    assert sale["positions"][STOCK]["quantity"] == 950
    for version, expected_cash in ((sell, 3834), (hold, 1834), (unknown, 1234)):
        committed = report(version)
        replay = ok(update(version, 6))["versions"][0]
        assert replay["status"] == "already_committed"
        assert replay["result_hash"] == committed[-1]["result_hash"]
        assert report(version) == committed
        closing = committed[-1]["result"]
        assert (closing["cash"], closing["dividend_receivables"]) == (expected_cash, 0)
        assert closing["strategy_state"]["plugin_state"] == {"days": 4}
        assert [(p["event_id"], p["amount"]) for p in closing["dividends"]["payments"]] == (
            [] if version == unknown else [("annual", 600)]
        )
    assert report(hold)[-1]["result"]["positions"][STOCK]["quantity"] == 1150
    assert bind(sell, missing["opening_account_id"]).returncode == 2


def test_unknown_acquisition_stays_pending_and_opening_cannot_replace_frozen_first_day(operator) -> None:
    approve, freeze, bind, update, report = operator
    pending_lot = {
        "symbol": STOCK, "lot_id": "unverified-acquisition", "position_purpose": "swing",
        "quantity": 200, "acquired_on": None, "cost_per_share": None,
        "evidence": "custodian opening share statement",
    }
    no_entitlement = {
        "symbol": STOCK, "event_id": "annual", "record_date": day(2),
        "quantity": 0, "evidence": "custodian record-close statement confirms zero shares",
    }
    assert "acquired before" in freeze(lots=[{**pending_lot, "acquired_on": day(3)}]).stderr
    assert "one pre-opening record date" in freeze(record_entitlements=[no_entitlement] * 2).stderr
    account = ok(freeze(lots=[pending_lot], record_entitlements=[no_entitlement]))
    version = approve("unknown-acquisition", sell=True)
    ok(bind(version, account["opening_account_id"]))
    ok(update(version, 6))
    first, sale, *_, pay = report(version)
    assert first["result"]["dividends"]["record_entitlements"][0]["record_date_evidence"] == no_entitlement
    assert sale["result"]["fills"] == []
    disposition, = sale["result"]["settlement_attempt"]["lot_orders"]
    assert disposition["reason"] == "opening_acquisition_date_unverified"
    assert disposition["unverified_acquisition_quantity_before"] == 200
    assert disposition["t_plus_one_locked_quantity_before"] == 0
    assert pay["result"]["cash"] == 1234
    assert pay["result"]["dividends"]["evidence_gaps"] == []

    frozen_first_day = approve("unbound-original")
    interrupted = update(
        frozen_first_day, 1, env=cli_env(PRAJNATRADE_TEST_FAILPOINT="shadow_after_compute_before_commit"),
    )
    assert interrupted.returncode != 0 and "shadow_after_compute_before_commit" in interrupted.stderr
    late = bind(frozen_first_day, account["opening_account_id"])
    assert late.returncode == 2
    assert json.loads(late.stdout)["error"]["code"] == "OPENING_ALREADY_STARTED"
