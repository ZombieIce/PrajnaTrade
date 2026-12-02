"""Operator-only formal comparison of two synthetic stocks."""

import json
from pathlib import Path

import pytest
from cli_helpers import cli, ok, write_json
from test_discovery_split_cli import v2_round_input
from test_research_loop_cli import version_input
from test_stock_discovery_cli import stock_snapshot
from test_version_review_cli import calendar_file, observation_input


def run(*args, **kwargs):
    return cli(*args, use_subprocess=True, **kwargs)


def scenario(root: Path, *, gap=None, imported=False, late_cash=False, confirmed_baseline=False) -> dict:
    payload = stock_snapshot()
    payload["stock_pool"]["dividend_tax_policy"] = "synthetic-a-share-disposal-v1"
    end = "2024-01-10"
    for kind in ("calendar", "raw_bars", "derived"):
        payload[kind] = [row for row in payload[kind] if row["date"] <= "2024-01-11"]
    for row in payload["raw_bars"]:
        price = 10.0 if row["date"] < "2024-01-08" else 12.0
        row.update(open=price, high=price, low=price, close=price)
        if gap == "open" and (row["date"], row["symbol"]) == ("2024-01-08", "600001"):
            row["open"] = None
        if gap == "close" and (row["date"], row["symbol"]) == ("2024-01-10", "600001"):
            row["close"] = None
    if gap == "feature":
        for row in payload["derived"]:
            if (row["date"], row["symbol"]) == ("2024-01-10", "600001"):
                row["value"] = None
    if gap == "cash" or imported:
        payload["dividend_facts"] = [{
            "symbol": "600001" if imported else "000001",
            "event_id": "unpaid-tail", "stage": "implementation",
            "date": "2024-01-08", "available_at": "2024-01-08T15:00:00+08:00",
            "collected_at": "2024-01-08T15:00:00+08:00", "availability_evidence": "test filing",
            "source": "issuer", "security_class": "A_share", "currency": "CNY",
            "amount": 0.5, "amount_unit": "per_share", "record_date": "2024-01-08",
            "ex_date": "2024-01-09", "pay_date": None,
        }]
    if imported:
        payload["dividend_facts"][0].update(
            date="2024-01-05", available_at="2024-01-05T15:00:00+08:00",
            record_date="2024-01-05", ex_date="2024-01-06", pay_date="2024-01-09",
        )
    if late_cash:
        payload["corporate_actions"] = [{
            "date": "2024-01-10", "symbol": "600001", "type": "cash_dividend",
            "event_id": "late-action", "record_date": "2024-01-09",
            "cash_per_share": 0.5, "pay_date": "2024-01-10", "terms_evidence": "test filing",
            "available_at": "2024-01-10T16:00:00+08:00",
            "collected_at": "2024-01-10T16:00:00+08:00", "availability_evidence": "test filing",
        }]
        payload["dividend_facts"] = [{
            "date": "2024-01-10", "symbol": "600001", "event_id": "late-action",
            "stage": "implementation", "source": "issuer", "security_class": "A_share",
            "currency": "CNY", "amount": 0.5, "amount_unit": "per_share",
            "record_date": "2024-01-09", "ex_date": "2024-01-10", "pay_date": "2024-01-10",
            "available_at": "2024-01-10T16:00:00+08:00",
            "collected_at": "2024-01-10T16:00:00+08:00", "availability_evidence": "test filing",
        }]
    start = "2024-01-02" if confirmed_baseline else "2024-01-01"
    if confirmed_baseline:
        payload["discovery_start"] = start
    snapshot_args = ("--store", str(root / "snapshots"))
    sid = ok(run("snapshot", "seal", *snapshot_args, "--full-history",
                 "--authorization-id", "stock-operator",
                 "--authorized-start", start, "--authorized-end", end, "--input",
                 str(write_json(root / "snapshot.json", payload))))["snapshot_id"]
    project = ("--project", str(root / "project"))
    trusted = ("--store", str(root / "trusted"))
    ok(run("project", "init", *project))
    plugin = root / "candidate.py"
    plugin.write_text(
        "def make(params):\n"
        "    def strategy(history, state):\n"
        "        day = state['signal_date']\n"
        "        if day == '2024-01-02' or (day == '2024-01-03' and params['label'] == 'confirmed'):\n"
        "            return {'weights': {'600001': 0.9, 'CASH': 0.1}, "
        "'plugin_state': {'remaining': 123}}\n"
        "        if day == '2024-01-07':\n"
        "            assert state['plugin_state'] == {'remaining': 123}\n"
        "            return {'purpose_orders': {'600001': "
        "dict(purpose='swing', side='buy', amount=9000)}}\n"
        "        if day == '2024-01-08':\n"
        "            if params['label'] != 'late':\n"
        "                assert set(history['date']) == {'2024-01-07'}\n"
        "            assert not state['plugin_state'] and not state['settlements']\n"
        "            assert state['previous_order_attempted'] is None\n"
        "            if params['label'] == 'imported':\n"
        "                assert state['cash'] == 3000 and state['shares']['600001'] == 200\n"
        "                assert state['acquisition_lots']['600001'][0]['lot_id'] == 'opening-lot'\n"
        "                assert state['dividends']['receivables'][0]['amount'] == 100\n"
        "            else:\n"
        "                assert state['cash'] == 10000 and not any(state['shares'].values())\n"
        "            return {'600001': 0.6, 'CASH': 0.4}\n"
        "        return None\n"
        "    return strategy\n",
        encoding="utf-8",
    )
    plugins = [{"family": "candidate_stock", "entrypoint": "candidate.py:make"}]
    candidate_config = write_json(root / "candidate-plugin.json", {"plugins": plugins})
    baseline_args = ()
    if confirmed_baseline:
        (root / "baseline.py").write_text(
            "def make(params):\n"
            "    return lambda history, state: {'000001': params['allocation'], 'CASH': 1 - params['allocation']}\n",
            encoding="utf-8",
        )
        plugins.append({"family": "stock_baseline", "entrypoint": "baseline.py:make"})
        baseline_args = ("--dividend-baseline-strategy", str(write_json(root / "baseline.json", {
            "family": "stock_baseline", "parameters": {"allocation": 0.6},
            "history_requirements": [{"id": "prices", "observations": 2, "mode": "valid_observations"}],
        })), "--plugin-config", str(root / "plugins.json"))
    config = write_json(root / "plugins.json", {"plugins": plugins})
    ok(run("plugin", "register", *project, "--plugin-config", str(config)))
    opening_args = ()
    account = None
    if imported:
        account = ok(run(
            "shadow", "freeze-opening", *trusted, "--snapshot-store", snapshot_args[1],
            "--snapshot-id", sid, "--input", str(write_json(root / "opening.json", {
                "schema_version": 1, "scope": "synthetic", "start_date": "2024-01-08",
                "cash": 3000, "cash_evidence": "test custody statement",
                "lots": [{"symbol": "600001", "lot_id": "opening-lot", "position_purpose": "core",
                          "quantity": 200, "acquired_on": "2023-12-01", "cost_per_share": 9,
                          "evidence": "test trade confirmation"}],
                "record_entitlements": [{"symbol": "600001", "event_id": "unpaid-tail",
                                         "record_date": "2024-01-05", "quantity": 200,
                                         "evidence": "test record entitlement"}],
            })),
        ))
        opening_args = ("--validation-opening-account-id", account["opening_account_id"])
    create_args = (
        "campaign", "create", *project, *snapshot_args, "--snapshot-id", sid,
        "--attempts", "4", "--max-seconds", "30", "--initial-cash", "10000",
        "--transaction-cost-bps", "5", "--discovery-split", "70/30",
        "--discovery-warmup-sessions", "1", *opening_args,
        *(("--decision-policy", "after-close-common-v1", "--signal-cutoff", "17:00") if late_cash else ()),
        *baseline_args,
    )
    campaign = ok(run(*create_args))
    campaign_args = ("--campaign-id", campaign["campaign_id"])
    opened = ok(run(
        "round", "open", *project, *trusted, *campaign_args, "--direction-key", "stock-test",
        "--name", "Stock comparison", "--authorization-id", "stock-operator",
        "--input", str(write_json(root / "round.json", v2_round_input(limit=1))),
    ))
    round_args = ("--round-id", opened["round_id"])
    return {
        "root": root, "payload": payload, "project": project, "trusted": trusted,
        "create_args": create_args, "campaign": campaign, "snapshot_args": snapshot_args,
        "round_args": round_args, "opened": opened, "config": config, "plugin": plugin,
        "account": account,
        "candidate_config": candidate_config,
    }


def lock(s: dict, label: str) -> tuple[dict, tuple[str, ...]]:
    root = s["root"]
    experiment = ok(run("experiment", "submit", *s["project"], "--input", str(write_json(
        root / f"experiment-{label}.json", {
            "schema_version": 1, "campaign_id": s["campaign"]["campaign_id"],
            "submission_id": f"stock-{label}", "hypothesis": "Warm the stock feature from Discovery.",
            "strategy": {"family": "candidate_stock"}, "parameters": {"label": label},
        },
    )), agent=True))
    assert experiment["status"] == "succeeded", experiment
    version = ok(run("round", "submit", *s["project"], *s["round_args"],
                     "--submission-id", label, "--input", str(write_json(
                         root / f"version-{label}.json", version_input(experiment["experiment_id"]),
                     )), agent=True))
    return experiment, ("--version-id", version["version_id"])


def validate(s, version, *, agent=False, approve_plugin=True):
    return run("round", "validate", *s["project"], *s["trusted"], *s["round_args"],
               "--snapshot-store", s["snapshot_args"][1], *version,
               *(("--plugin-config", str(s["config"])) if approve_plugin else ()), agent=agent)


def test_frozen_stock_comparison_restarts_after_discovery(tmp_path: Path):
    s = scenario(tmp_path)
    experiment, version = lock(s, "first")
    discovery = experiment["discovery"]
    assert discovery["end_date"] == "2024-01-07"
    assert discovery["equity_curve"][-1]["holdings"]["600001"]["quantity"] == 800
    assert discovery["order_attempts"][-1]["status"] == "not_filled"
    assert discovery["strategy_state"]["plugin_state"] == {"remaining": 123}
    assert validate(s, version, agent=True).returncode == 2
    unapproved_plugin = validate(s, version, approve_plugin=False)
    assert unapproved_plugin.returncode == 2
    assert json.loads(unapproved_plugin.stdout)["error"]["code"] == "PLUGIN_NOT_REGISTERED"
    original = s["plugin"].read_text()
    s["plugin"].write_text(original + "\n# A different source revision.\n")
    changed = validate(s, version)
    assert changed.returncode == 2
    assert json.loads(changed.stdout)["error"]["code"] == "PLUGIN_CONTENT_CHANGED"
    s["plugin"].write_text(original)
    receipt = ok(validate(s, version))
    assert receipt["outcome"] == "passed", receipt["checks"]
    assert receipt["scoring"]["start"] == receipt["warmup"]["first_ready_date"] == "2024-01-08"
    assert receipt["scoring"]["sessions"] == 3
    baseline = s["campaign"]["dividend_baseline"]
    assert baseline["name"] == "Dividend Baseline V1"
    assert receipt["provenance"]["dividend_baseline"] == baseline
    assert receipt["runs"]["candidate"]["initial_cash"] == receipt["runs"]["benchmark"]["initial_cash"] == 10000
    assert receipt["runs"]["candidate"]["fills"][0]["date"] == "2024-01-08"
    assert receipt["summary"]["delta"]["total_return"] == pytest.approx(0.00024)
    assert receipt["summary"]["delta"]["max_drawdown"] == pytest.approx(0.00024)
    assert receipt["provenance"]["execution_rules"]["stock_universe"]["stock_pool"] == s["payload"]["stock_pool"]
    assert receipt["runs"]["candidate"]["opening_account_id"] == receipt["runs"]["benchmark"]["opening_account_id"]
    assert receipt["summary"]["candidate"]["fees_paid"] == pytest.approx(2.4)
    assert receipt["summary"]["benchmark"]["fees_paid"] == pytest.approx(4.8)
    assert receipt["allowance"]["automatic_used"] == 1
    status = ok(run("round", "status", *s["project"], *s["round_args"], agent=True))
    summary = status["submissions"][0]["validation"]
    assert summary["validation_id"] == receipt["validation_id"]
    assert not {"curves", "runs", "checks", "opening_account"} & summary.keys()
    repeat = ok(validate(s, version))
    assert repeat["reused"] and repeat["receipt_hash"] == receipt["receipt_hash"]
    _, second = lock(s, "second")
    blocked = validate(s, second)
    assert blocked.returncode == 2
    assert json.loads(blocked.stdout)["error"]["code"] == "VALIDATION_ALLOWANCE_EXHAUSTED"
    calendar, _ = calendar_file(tmp_path, start_offset=0)
    approved = ok(run(
        "round", "review", *s["project"], *s["trusted"], *s["round_args"], *version,
        "--decision", "approve", "--reviewer", "stock-operator", "--reason", "Evidence reconciled",
        "--calendar", str(calendar), "--input",
        str(write_json(tmp_path / "observation.json", observation_input())),
    ))
    assert approved["review_state"] == "approved"
    second_campaign = ok(run(*s["create_args"]))
    assert second_campaign["dividend_baseline"]["baseline_id"] == baseline["baseline_id"]
    second_round = ok(run(
        "round", "open", *s["project"], *s["trusted"], "--campaign-id", second_campaign["campaign_id"],
        "--direction-key", "stock-reuse", "--name", "Stock comparison reuse",
        "--authorization-id", "stock-operator", "--input", str(tmp_path / "round.json"),
    ))
    disclosure = second_round["reuse_disclosure"]["previous_rounds"][0]
    assert disclosure["match"] == "same_snapshot" and disclosure["round_id"] == s["opened"]["round_id"]


@pytest.mark.parametrize(("gap", "purpose", "reason"), [
    ("open", "execution", "missing_required_open"),
    ("cash", "cash", "pay_date_unverified"),
    ("close", "evaluation", "missing_or_unconfirmed_unadjusted_close"),
    ("feature", "feature", "derived_input_unavailable"),
])
def test_formal_stock_evidence_is_classified_by_use(tmp_path: Path, gap, purpose, reason):
    s = scenario(tmp_path, gap=gap)
    _, version = lock(s, gap)
    receipt = ok(validate(s, version))
    assert receipt["outcome"] == ("passed" if gap == "feature" else "insufficient_evidence")
    evidence = receipt["checks"]["stock_evidence"]
    issues = evidence["disclosures" if gap == "feature" else "blocking"]
    symbol = "000001" if gap == "cash" else "600001"
    assert {
        row["side"] for row in issues
        if row["purpose"] == purpose and row["reason"] == reason and row["symbol"] == symbol
    } == ({"benchmark"} if gap == "cash" else {"candidate", "benchmark"})
    assert evidence["coverage"]["candidate"]["scored_sessions"] == 3
    assert evidence["coverage"]["candidate"]["valued_sessions"] == (2 if gap == "close" else 3)
    assert receipt["allowance"]["automatic_used"] == 1
    if gap != "feature":
        assert receipt["summary"]["delta"]["total_return"] is None


def test_formal_stock_comparison_can_open_with_evidenced_lots_and_receivables(tmp_path: Path):
    s = scenario(tmp_path, imported=True)
    _, version = lock(s, "imported")
    receipt = ok(validate(s, version))
    assert receipt["outcome"] == "passed", receipt["checks"]
    for run_result in receipt["runs"].values():
        assert run_result["opening_account_id"] == s["account"]["opening_account_id"]
        assert run_result["initial_cash"] == 3000
        assert run_result["opening_equity"] == 5100
    replay = ok(run(
        "round", "revalidate", *s["project"], *s["trusted"], *s["round_args"],
        "--snapshot-store", s["snapshot_args"][1], *version,
        "--plugin-config", str(s["config"]), "--reason", "Confirm the same frozen inputs",
    ))
    assert replay["outcome"] == "passed"
    assert replay["previous_validation_id"] == receipt["validation_id"]
    for side in ("candidate", "benchmark"):
        assert replay["recomputed_validation"][side] == receipt["runs"][side]


def test_formal_stock_cash_evidence_uses_the_frozen_late_cutoff(tmp_path: Path):
    s = scenario(tmp_path, late_cash=True)
    _, version = lock(s, "late")
    receipt = ok(validate(s, version))
    assert receipt["checks"]["stock_evidence"]["blocking"] == []
    assert receipt["outcome"] == "passed"


def test_operator_pins_a_researcher_confirmed_stock_baseline_for_formal_replay(tmp_path: Path):
    s = scenario(tmp_path, confirmed_baseline=True)
    experiment, version = lock(s, "confirmed")
    baseline = s["campaign"]["dividend_baseline"]
    assert baseline["kind"] == "researcher_confirmed_plugin"
    assert baseline["strategy"]["parameters"] == {"allocation": 0.6}
    discovery_baseline = experiment["discovery"]["baseline_comparison"]["baseline"]
    assert discovery_baseline["history_readiness"]["first_ready_date"] == "2024-01-03"
    action = (
        "round", "validate", *s["project"], *s["trusted"], *s["round_args"],
        "--snapshot-store", s["snapshot_args"][1], *version,
    )
    denied = run(*action, "--plugin-config", str(s["candidate_config"]))
    assert denied.returncode == 2
    assert json.loads(denied.stdout)["error"]["code"] == "PLUGIN_NOT_REGISTERED"
    source = tmp_path / "baseline.py"
    original = source.read_text()
    source.write_text(original + "\n# different revision\n")
    changed = validate(s, version)
    assert changed.returncode == 2
    assert json.loads(changed.stdout)["error"]["code"] == "PLUGIN_CONTENT_CHANGED"
    source.write_text(original)
    receipt = ok(validate(s, version))
    assert receipt["outcome"] == "passed"
    assert receipt["allowance"]["automatic_used"] == 1
    assert receipt["provenance"]["dividend_baseline"] == baseline
    assert [(fill["symbol"], fill["quantity"]) for fill in receipt["runs"]["benchmark"]["fills"]] == [
        ("000001", 400),
    ]
    replay = ok(run(
        "round", "revalidate", *s["project"], *s["trusted"], *s["round_args"],
        "--snapshot-store", s["snapshot_args"][1], *version,
        "--plugin-config", str(s["config"]), "--reason", "Replay the pinned baseline",
    ))
    assert replay["recomputed_validation"]["benchmark"] == receipt["runs"]["benchmark"]


def test_formal_round_rejects_an_opening_account_for_another_date(tmp_path: Path):
    s = scenario(tmp_path)
    wrong = ok(run(
        "shadow", "freeze-opening", *s["trusted"], "--snapshot-store", s["snapshot_args"][1],
        "--snapshot-id", s["campaign"]["snapshot_id"], "--input", str(write_json(
            tmp_path / "wrong-opening.json", {
                "schema_version": 1, "scope": "synthetic", "start_date": "2024-01-09",
                "cash": 3000, "cash_evidence": "test custody statement",
            },
        )),
    ))
    campaign = ok(run(
        *s["create_args"], "--validation-opening-account-id", wrong["opening_account_id"],
    ))
    refused = run(
        "round", "open", *s["project"], *s["trusted"], "--campaign-id", campaign["campaign_id"],
        "--direction-key", "bad-opening", "--name", "Wrong account date",
        "--authorization-id", "stock-operator", "--input", str(tmp_path / "round.json"),
    )
    assert refused.returncode == 2
    assert "must match the trailing start and stock pool" in refused.stderr
