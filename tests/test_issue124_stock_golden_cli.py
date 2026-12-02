"""Offline golden: the public research, operator and Shadow CLIs agree on one stock ledger."""

import json
from datetime import date, timedelta
from functools import partial
from pathlib import Path

import pytest
from cli_helpers import assert_hex, cli, cli_env, digest, ok, write_json
from test_discovery_split_cli import v2_round_input
from test_formal_validation_cli import trusted_receipt
from test_research_loop_cli import version_input
from test_stock_discovery_cli import stock_snapshot
from test_version_review_cli import calendar_payload, observation_input

CORE, OTHER = "600001", "000001"
CASH = 12000
run = partial(cli, use_subprocess=True)


def sessions(start: date, count: int) -> list[str]:
    return [(start + timedelta(days=index)).isoformat() for index in range(count)]


def fixture_input(days: list[str], starts: list[int]) -> dict:
    payload = stock_snapshot()
    pool = payload["stock_pool"]
    pool["securities"][0]["lot_size"] = 100
    pool["dividend_tax_policy"] = "synthetic-a-share-disposal-v1"
    for metadata in (*payload["sources"].values(), *payload["symbol_coverage"].values()):
        for key in metadata.keys() & {"start", "end", "coverage_start", "coverage_end"}:
            metadata[key] = days[0] if key.endswith("start") else days[-1]
    for kind in ("calendar", "raw_bars", "derived"):
        template = [row for row in payload[kind] if row["date"] == "2024-01-01"]
        payload[kind] = [
            {**row, "date": day, "available_at": day + "T15:00:00+08:00"}
            for day in days for row in template
        ]
    for row in payload["raw_bars"]:
        price = 10 if row["symbol"] == CORE else 5
        row.update(open=price, high=price, low=price, close=price)
        if row["symbol"] == OTHER and row["date"] in {days[i + 1] for i in starts}:
            row["price_limits"] = {"lower": 4, "upper": 5, "evidence": "synthetic buy queue"}
        if row["symbol"] == CORE and row["date"] in {days[i + 3] for i in starts}:
            row["price_limits"] = {"lower": 10, "upper": 12, "evidence": "synthetic sell queue"}
    for row in payload["derived"]:
        row["value"] = 10
    payload["dividend_facts"] = [
        {
            "symbol": CORE, "event_id": f"cash-{index}", "stage": "implementation",
            "date": days[index + 2], "available_at": days[index + 2] + "T15:00:00+08:00",
            "collected_at": days[index + 2] + "T15:00:00+08:00",
            "availability_evidence": "synthetic filing", "source": "issuer",
            "security_class": "A_share", "currency": "CNY", "amount_unit": "per_10_shares",
            "amount": 10, "record_date": days[index + 2], "ex_date": days[index + 3],
            "pay_date": days[index + 4],
        }
        for index in starts
    ]
    payload["dividend_facts"] += [
        {**fact, "event_id": f"late-{index}", "stage": "proposal", "date": days[index],
         "available_at": days[index] + "T16:00:00+08:00"}
        for index, fact in zip(starts, payload["dividend_facts"], strict=True)
    ]
    return payload


def reconcile(days, points, attempts, fills, signals, private_states) -> None:
    # 1‰ fee. Only the 100 swing shares are sold (20% tax on their CNY 100
    # dividend). Paying CNY 1,000 on that day releases the CNY 1,000 receivable;
    # the 900 core shares remain held and their future tax is still unknown.
    # Cash, receivable, NAV, total fees, gross payments, withheld, net payments.
    balances = [
        (12000, 0, 12000, 0, 0, 0, 0),
        (2991, 0, 11991, 9, 0, 0, 0),
        (1990, 0, 11990, 10, 0, 0, 0),
        (1990, 1000, 12990, 10, 0, 0, 0),
        (3468.5, 0, 12968.5, 11.5, 1000, 20, 980),
        (3468.5, 0, 12968.5, 11.5, 1000, 20, 980),
    ]
    # Starting at the decision close: the staged order can still be pending
    # even when an earlier order was settled on that day's open.
    intents = [
        {(CORE, "core", "buy", 9010), (OTHER, "core", "buy", 501)},
        {(CORE, "swing", "buy", 1002)},
        {(CORE, "swing", "sell", 3000)},
        {(CORE, "swing", "sell", 3000), (OTHER, "core", "buy", 501)},
        set(), set(),
    ]
    # Symbol, purpose, executable shares, actual shares, amount left, reason.
    lot_orders = [
        set(),
        {(CORE, "core", 900, 900, 1, "lot_rounding_residual"),
         (OTHER, "core", 100, 0, 501, "limit_up_queue_unproven")},
        {(CORE, "swing", 100, 100, 1, "lot_rounding_residual")},
        {(CORE, "swing", 300, 0, 3000, "limit_down_queue_unproven")},
        {(CORE, "swing", 300, 100, 2000, "purpose_quantity_limit"),
         (OTHER, "core", 100, 100, 0.5, "lot_rounding_residual")},
        set(),
    ]
    outcomes = ["partially_filled", "partially_filled", "not_filled", "partially_filled"]
    # Define lot ids from their independently expected acquisition days.
    core_lot = (CORE, "core", days[1], 900)
    swing_lot = (CORE, "swing", days[2], 100)
    other_lot = (OTHER, "core", days[4], 100)

    def acquired(lot):
        symbol, purpose, day, quantity = lot
        return symbol, purpose, f"{symbol}:{day}:{purpose}", day, quantity

    assert [point["date"] for point in points] == days
    for i, (day, point) in enumerate(zip(days, points, strict=True)):
        dividends = point["dividends"]
        assert (
            point["cash"], point["dividend_receivables"], point["nav"], point["fees"]["total"],
            dividends["gross_cash_total"], dividends["withheld_tax_total"], dividends["net_cash_total"],
        ) == pytest.approx(balances[i])
        assert [row["amount"] for row in dividends["payments"]] == ([1000] if i == 4 else [])
        assert [row["amount"] for row in dividends["receivables"]] == ([1000] if i == 3 else [])
        assert {
            (row["position_purpose"], row["entitled_quantity"], row["reason"], row["tax_amount"])
            for row in dividends["pending_tax"]
        } == (
            {("core", 900, "disposal_date_unknown", None)} if i >= 4
            else {("core", 900, "disposal_date_unknown", None),
                  ("swing", 100, "disposal_date_unknown", None)} if i == 3 else set()
        )
        assert [
            (row["lot_id"], row["holding_days"], row["rate"], row["amount"])
            for row in dividends["tax_movements"]
        ] == ([(acquired(swing_lot)[2], 2, 0.2, 20)] if i == 4 else [])
        closing_lots = [[], [core_lot], [core_lot, swing_lot], [core_lot, swing_lot],
                        [core_lot, other_lot], [core_lot, other_lot]][i]
        assert {
            (symbol, row["position_purpose"], row["lot_id"], row["acquired_on"], row["quantity"])
            for symbol, lots in point["acquisition_lots"].items() for row in lots
        } == {acquired(lot) for lot in closing_lots}
        assert point["purpose_positions"] == {
            CORE: {"core": 900 if i else 0, "swing": 100 if i in (2, 3) else 0},
            OTHER: {"core": 100 if i >= 4 else 0, "swing": 0},
        }
        assert private_states[i] == {
            "step": min(i + 1, 5), "remaining": 3000 if i < 4 else 2000, "observed": outcomes[:i],
        }

        signal = signals.get(day)
        assert {
            (symbol, row["purpose"], row["side"], row["amount"])
            for symbol, row in (signal["purpose_orders"] if signal else {}).items()
        } == intents[i]
        if signal:
            assert signal["execution_date"] == days[i + 1]
        attempt = attempts.get(day)
        assert {
            (row["symbol"], row["position_purpose"], row["target_executable_quantity"],
             row["actual_filled_quantity"], row["unfilled_amount"], row["remainder_reason"])
            for row in (attempt["lot_orders"] if attempt else [])
        } == lot_orders[i]
        if attempt:
            assert (attempt["signal_date"], attempt["status"]) == (days[i - 1], outcomes[i - 1])
        expected_fills = [
            [], [("buy", 10, 9, core_lot)], [("buy", 10, 1, swing_lot)], [],
            [("sell", 10, 1, swing_lot), ("buy", 5, 0.5, other_lot)], [],
        ][i]
        day_fills = [fill for fill in fills if fill["date"] == day]
        assert len(day_fills) == len(expected_fills)
        for fill, (side, price, fee, lot) in zip(day_fills, expected_fills, strict=True):
            symbol, purpose, lot_id, acquisition_date, quantity = acquired(lot)
            assert (fill["symbol"], fill["position_purpose"], fill["side"],
                    fill["quantity"], fill["price"], fill["fee"]) == (
                symbol, purpose, side, quantity, price, fee,
            )
            assert fill["acquisition_lots"] == [
                {"lot_id": lot_id, "acquired_on": acquisition_date, "quantity": quantity},
            ]


def test_two_stock_public_cli_golden(tmp_path: Path) -> None:
    history = sessions(date(2024, 1, 1), 20)
    forward_source = sessions(date(2099, 1, 1), 14)
    forward = forward_source[1:8]
    trailing = history[14:]
    snapshots = ("--store", str(tmp_path / "snapshots"))
    trusted = ("--store", str(tmp_path / "trusted"))
    project = ("--project", str(tmp_path / "project"))
    ledger = ("--ledger", str(tmp_path / "ledger"))
    development = history[1:14]
    market = fixture_input(history, [1, 14])

    def seal(name: str, payload: dict, days: list[str]) -> str:
        return ok(run(
            "snapshot", "seal", *snapshots, "--full-history", "--authorization-id", name,
            "--authorized-start", days[0], "--authorized-end", days[-1],
            "--input", str(write_json(tmp_path / f"{name}.json", payload)),
        ))["snapshot_id"]

    sid = seal("golden-research", market, history)
    snapshot_args = (*snapshots, "--id", sid)
    visible = ok(run("snapshot", "read", *snapshot_args, "--partition", "discovery"))
    assert [row["date"] for row in visible["data"]["calendar"]] == history[:14]
    assert {row["event_id"] for row in visible["data"]["dividend_facts"]} == {"cash-1", "late-1"}
    assert {row["value"] for row in visible["data"]["derived"]} == {10}
    assert run("snapshot", "read", *snapshot_args, "--partition", "validation", agent=True).returncode == 2
    ok(run("project", "init", *project))
    (tmp_path / "golden.py").write_text(f"""\
STARTS = {{{development[0]!r}: 1, {trailing[0]!r}: 14, {forward[0]!r}: 1}}
END_DEVELOPMENT = {history[12]!r}

def make(params):
    a, b = {CORE!r}, {OTHER!r}

    def order(purpose, side, amount):
        return dict(purpose=purpose, side=side, amount=amount)

    def strategy(history, state):
        day = state["signal_date"]
        assert set(history["date"]) == {{day}}
        assert set(history["close"]) == {{10}}
        private = state["plugin_state"]
        known = {{item["event_id"] for item in state["dividend_facts"]}}
        assert "cash-14" not in known or day >= {trailing[2]!r}
        assert "late-14" not in known or day >= {trailing[1]!r}
        if day in STARTS:
            assert f"cash-{{STARTS[day]}}" not in known
            assert f"late-{{STARTS[day]}}" not in known
            assert not private and not state["settlements"]
            assert state["previous_order_attempted"] is None
            assert state["cash"] == {CASH} and not any(state["shares"].values())
            assert not state["dividends"].get("receivables")
            return dict(
                purpose_orders={{a: order("core", "buy", 9010), b: order("core", "buy", 501)}},
                plugin_state=dict(step=1, remaining=3000, observed=[]),
            )
        if day == END_DEVELOPMENT:
            return dict(
                purpose_orders={{a: order("swing", "sell", 7000)}},
                plugin_state=dict(discovery_only_remaining=7000),
            )
        step = private.get("step")
        if step not in (1, 2, 3, 4):
            return None
        episode = STARTS[max(start for start in STARTS if start <= day)]
        assert f"late-{{episode}}" in known
        assert (f"cash-{{episode}}" in known) == (step >= 2)
        settlement, = state["settlements"]
        private["step"] += 1
        private["observed"].append(settlement["attempt"]["status"])
        private["remaining"] -= sum(
            fill["quantity"] * fill["price"] for fill in settlement["fills"]
            if fill["side"] == "sell"
        )
        orders = {{
            1: {{a: order("swing", "buy", 1002)}},
            2: {{a: order("swing", "sell", 3000)}},
            3: {{a: order("swing", "sell", 3000), b: order("core", "buy", 501)}},
        }}.get(step)
        return (dict(purpose_orders=orders, plugin_state=private) if orders
                else dict(weights=None, plugin_state=private))
    return strategy
""", encoding="utf-8")
    config = str(write_json(tmp_path / "plugins.json", {
        "plugins": [{"family": "stock_golden", "entrypoint": "golden.py:make"}],
    }))
    ok(run("plugin", "register", *project, "--plugin-config", config))
    campaign = ok(run(
        "campaign", "create", *project, *snapshots, "--snapshot-id", sid, "--attempts", "1",
        "--max-seconds", "30", "--initial-cash", str(CASH), "--transaction-cost-bps", "10",
        "--discovery-split", "70/30", "--decision-policy", "after-close-common-v1",
    ))
    opened = ok(run(
        "round", "open", *project, *trusted, "--campaign-id", campaign["campaign_id"],
        "--direction-key", "stock-golden", "--name", "Synthetic stock golden",
        "--authorization-id", "golden-research",
        "--input", str(write_json(tmp_path / "round.json", v2_round_input(limit=1))),
    ))
    round_args = ("--round-id", opened["round_id"])
    experiment = ok(run(
        "experiment", "submit", *project, "--input", str(write_json(tmp_path / "experiment.json", {
            "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": "golden",
            "hypothesis": "Reconcile a staged purpose sale and a synthetic dividend.",
            "strategy": {"family": "stock_golden"}, "parameters": {},
        })), agent=True,
    ))
    assert experiment["status"] == "succeeded", experiment.get("error")
    discovery = experiment["discovery"]
    locked = ok(run(
        "round", "submit", *project, *round_args, "--submission-id", "golden",
        "--input", str(write_json(tmp_path / "version.json", version_input(experiment["experiment_id"]))),
        agent=True,
    ))
    version = ("--version-id", locked["version_id"])
    validation = (
        "round", "validate", *project, *trusted, *round_args, *version,
        "--snapshot-store", snapshots[1], "--plugin-config", config,
    )
    assert run(*validation, agent=True).returncode == 2
    status_args = ("round", "status", *project, *round_args)
    assert ok(run(*status_args, agent=True))["validation_allowance"]["automatic_used"] == 0
    boundary = "round_validation_after_terminal_receipt"
    interrupted = run(*validation, env=cli_env(PRAJNATRADE_TEST_FAILPOINT=boundary))
    assert interrupted.returncode == 2 and boundary in interrupted.stderr
    formal = ok(run(*validation))
    assert formal["outcome"] == "passed", formal["checks"]
    assert formal["resumed"] and not formal["reused"]
    assert formal["allowance"]["automatic_used"] == 1
    evidence = trusted_receipt({"store": Path(trusted[1])}, formal["validation_id"])
    assert evidence["receipt_hash"] == formal["receipt_hash"] == digest({
        key: value for key, value in evidence.items() if key != "receipt_hash"
    })
    assert formal["scoring"]["start"] == formal["warmup"]["first_ready_date"] == trailing[0]
    assert formal["development"]["sessions"] == 14 and formal["trailing"]["sessions"] == 6
    assert formal["observation"]["basis"]["rebalance_sessions"] == trailing[:4]
    assert discovery["end_date"] == history[13]
    assert discovery["strategy_state"]["plugin_state"] == {"discovery_only_remaining": 7000}
    last_attempt = discovery["order_attempts"][-1]
    assert (last_attempt["date"], last_attempt["lot_orders"][0]["unfilled_amount"]) == (history[13], 7000)
    settlement, = discovery["strategy_state"]["plugin_settlements"]
    assert settlement["attempt"] == last_attempt and settlement["fills"] == []
    assert discovery["equity_curve"][-1]["purpose_positions"][CORE]["core"] == 900
    repeat = ok(run(*validation))
    assert repeat["reused"] and repeat["receipt_hash"] == formal["receipt_hash"]
    assert repeat["allowance"]["automatic_used"] == 1
    status = ok(run(*status_args, agent=True))
    published = status["submissions"][0]["validation"]
    assert published["validation_id"] == formal["validation_id"]
    assert not {"curves", "runs", "checks", "signals", "opening_account"} & published.keys()
    assert not {"curves", "signals"} & formal.keys()

    baseline = {**campaign["dividend_baseline"]}
    assert formal["provenance"]["dividend_baseline"] == baseline
    assert baseline.pop("baseline_id") == digest(baseline)
    assert baseline["stock_pool_hash"] == digest(market["stock_pool"])
    provenance = formal["provenance"]
    assert provenance["development_content_hash"] == visible["content_hash"]
    assert discovery["snapshot_id"] == sid
    assert_hex(experiment["fingerprints"]["snapshot"])
    assert experiment["fingerprints"]["partition"] == provenance["partition_content_hash"]
    for side in ("candidate", "benchmark"):
        assert formal["runs"][side]["initial_cash"] == CASH
        assert formal["runs"][side]["opening_equity"] == CASH
        assert formal["runs"][side]["opening_account_id"] == provenance["validation_opening_account"][
            "opening_account_id"
        ]
    # Frozen V1 buys 500 core shares once (cash 6995); the other buy is
    # blocked by the same upper limit. It retains CNY 500 in dividends.
    assert [row["nav"] for row in evidence["curves"]["benchmark"]] == [
        12000, 11995, 11995, 12495, 12495, 12495,
    ]
    assert formal["runs"]["benchmark"]["ending_cash"] == 7495
    assert formal["summary"]["delta"]["total_return"] == pytest.approx(473.5 / CASH)
    for key, expected in {
        "snapshot_id": sid, "experiment_id": experiment["experiment_id"],
        "version_id": locked["version_id"], "round_id": opened["round_id"],
        "development_content_hash": formal["development"]["content_hash"],
        "trailing_content_hash": formal["trailing"]["content_hash"],
    }.items():
        assert provenance[key] == expected

    # Export only the forward snapshot's public Discovery partition; never open the research tail.
    forward_id = ok(run(
        "snapshot", "seal", *snapshots, "--input", str(write_json(
            tmp_path / "golden-forward.json", fixture_input(forward_source, [1]),
        )),
    ))["snapshot_id"]
    approval_input = (
        "round", "review", *project, *trusted, *round_args, *version, "--decision", "approve",
        "--reviewer", "synthetic-operator", "--reason", "Observe the synthetic accounting fixture only",
        "--calendar", str(write_json(tmp_path / "calendar.json", {
            **calendar_payload(), "sessions": forward,
        })),
        "--input", str(write_json(tmp_path / "observation.json", observation_input())),
    )
    assert run(*approval_input, agent=True).returncode == 2
    approved = ok(run(*approval_input))
    assert approved["review_state"] == "approved"
    assert approved["tracking"]["enabled_signal_date"] == forward[0]
    release_id = approved["tracking"]["release_id"]
    release = ("--release-id", release_id)
    artifact = ok(run("release", "fetch", *trusted, *release))["artifact"]
    assert artifact["decision"]["decision_id"] == approved["decision_id"]
    for key in ("snapshot_id", "experiment_id", "version_id", "round_id"):
        assert artifact["binding"][key] == provenance[key]
    for key in ("validation_id", "receipt_hash"):
        assert artifact["binding"][key] == formal[key]
    account = ok(run(
        "shadow", "freeze-opening", *trusted, "--snapshot-store", snapshots[1],
        "--snapshot-id", forward_id, "--input", str(write_json(tmp_path / "opening.json", {
            "schema_version": 1, "scope": "synthetic", "start_date": forward[0],
            "cash": CASH, "cash_evidence": "synthetic opening cash statement",
        })),
    ))
    opening = ok(run(
        "shadow", "open", *trusted, *ledger, *release,
        "--opening-account-id", account["opening_account_id"],
    ))
    assert opening["opening_account_id"] != provenance["validation_opening_account"]["opening_account_id"]
    feed = str(tmp_path / "feed.json")
    exported = ok(run("shadow", "export-feed", *snapshots, "--snapshot-id", forward_id,
                      "--through-date", forward[-1], "--output", feed))
    assert exported["sessions"] == 1 + len(forward)
    assert json.loads(Path(feed).read_text())["source_snapshot_id"] == forward_id

    def update(day, **kwargs):
        return run(
            "shadow", "update", *trusted, *ledger, *release, "--corrections-store", snapshots[1],
            "--data", feed, "--date", day, "--plugin-config", config, **kwargs,
        )

    def audit():
        output = tmp_path / "ledger.json"
        result = ok(run("shadow", "report", *ledger, "--version", release_id, "--output", str(output)))
        assert result["integrity"]["verified"]
        return json.loads(output.read_text())["days"]

    pre_enable, = ok(update(forward_source[0]))["versions"]
    assert pre_enable["status"] == "not_started"
    ok(update(forward[3]))
    before_sale = audit()
    for boundary, count in (("shadow_after_compute_before_commit", 4), ("shadow_after_commit_before_report", 5)):
        interrupted = update(forward[4], env=cli_env(PRAJNATRADE_TEST_FAILPOINT=boundary))
        assert interrupted.returncode == 1 and boundary in interrupted.stderr
        interrupted_days = audit()
        assert interrupted_days[:4] == before_sale and len(interrupted_days) == count
    recovered, = ok(update(forward[4]))["versions"]
    assert recovered["status"] == "already_committed"
    assert recovered["result_hash"] == interrupted_days[-1]["result_hash"]
    assert audit() == interrupted_days
    ok(update(forward[5]))
    shadow = audit()
    assert [row["date"] for row in shadow] == forward[:6]
    for row in shadow:
        assert row["result_hash"] == digest(row["result"])
        assert_hex(row["input_hash"])
        assert row["result"]["input_hash"] == row["input_hash"]
        assert row["result"]["artifact_hash"] == artifact["artifact_hash"]
    shadow_days = [row["result"] for row in shadow]
    assert shadow_days[0]["opening_account_id"] == opening["opening_account_id"]
    assert shadow_days[0]["previous"] == {"date": None, "nav": None}
    assert shadow_days[0]["scope"] == artifact["scope"] == experiment["data_kind"] == "synthetic"
    for today, tomorrow in zip(shadow_days[:-1], shadow_days[1:], strict=True):
        assert [order["order_id"] for order in today["next_orders"]] == [
            order["order_id"] for order in tomorrow["orders"]
        ]
    assert shadow_days[-1]["next_orders"] == []

    for days, points, replay, signals in (
        (development[:6], discovery["equity_curve"][:6], discovery, discovery["signals"]),
        (trailing, evidence["curves"]["candidate"], formal["runs"]["candidate"],
         evidence["signals"]["candidate"]),
    ):
        reconcile(
            days, points, {row["date"]: row for row in replay["order_attempts"]}, replay["fills"],
            {row["date"]: row for row in signals}, [row["plugin_state"] for row in points],
        )
    reconcile(
        forward[:6], shadow_days, {row["date"]: row.get("settlement_attempt") for row in shadow_days},
        [fill for row in shadow_days for fill in row["fills"]],
        {row["date"]: row["signal"] for row in shadow_days},
        [row["strategy_state"]["plugin_state"] for row in shadow_days],
    )
