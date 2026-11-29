"""Synthetic public CLI acceptance for a zero-day operator handoff."""

import json
import sqlite3
from pathlib import Path

import pytest
from cli_helpers import agent_cli, cli, digest, ok, write_json
from test_actual_open_cli import day_at, make_confirmed_suspension, schema_v3_fixture
from test_formal_validation_cli import (
    add_version,
    formal_scenario,
    legacy_scenario,
    validate_current,
    validate_version_id,
)
from test_research_loop_cli import trending_snapshot
from test_validation_feedback_cli import add_split_round, lock_and_read
from test_version_review_cli import approve_version, calendar_file, observation_input

from prajnatrade.data import ETF_SYMBOLS
from prajnatrade.shadow import Ledger
from prajnatrade.snapshot_baseline import ACTUAL_OPEN_LOT_RULES


@pytest.fixture
def approved_report(tmp_path: Path) -> tuple[dict, list[str], Path, dict]:
    scenario = formal_scenario(tmp_path)
    receipt = ok(validate_current(scenario))
    assert receipt["outcome"] == "passed"
    calendar, _ = calendar_file(tmp_path)
    approval = ok(approve_version(
        scenario["project"], scenario["store"], scenario["opened"]["round_id"],
        scenario["version"]["version_id"], calendar,
        write_json(tmp_path / "observation.json", observation_input()),
    ))
    ledger = tmp_path / "ledger"
    database = Ledger(ledger)
    database.close()
    output = tmp_path / "report.json"
    args = [
        "release", "report", "--project", str(scenario["project"]),
        "--store", str(scenario["store"]), "--ledger", str(ledger),
        "--release-id", approval["tracking"]["release_id"], "--output", str(output),
    ]
    return scenario, args, output, receipt


def test_approved_release_zero_day_report(approved_report) -> None:
    scenario, args, output, receipt = approved_report
    approval_date = json.loads(
        next((scenario["store"] / "releases").glob("*/artifact.json")).read_text()
    )["tracking"]["enabled_signal_date"]
    ok(cli(*args))
    first = output.read_bytes()
    report = json.loads(first)
    assert report["shadow"]["status"] == "zero_days"
    assert report["shadow"]["committed_days"] == 0
    assert report["release"]["enabled_signal_date"] == approval_date
    assert report["discovery"]["experiment_id"] == scenario["experiment"]["experiment_id"]
    assert report["validation"]["receipt_hash"] == receipt["receipt_hash"]
    assert report["validation"]["usage"]["sequence"] == 1
    assert report["validation_use"]["counted"] is True
    assert report["validation"]["query_debited"] is False
    assert "curves" not in report["validation"]
    assert report["approval"]["reason"]
    ok(cli(*args))
    assert output.read_bytes() == first


def test_independent_preview_does_not_change_formal_counts(approved_report, tmp_path: Path) -> None:
    _, args, output, _ = approved_report
    release_id = args[args.index("--release-id") + 1]
    preview = tmp_path / "preview"
    db = Ledger(preview)
    day = "2024-01-02"
    frozen = {"version_id": release_id, "date": day}
    result = {
        "version_id": release_id, "date": day, "status": "committed", "scope": "synthetic",
        "input_hash": digest(frozen), "execution": {"initial_cash": 100.0},
        "nav": 110.0, "cash": 10.0, "fees": {"total": 0.0},
        "slippage": {"total": 0.0}, "dividends": {"cash_total": 0.0},
        "fills": [{"symbol": "synthetic"}], "orders": [], "anomalies": [],
    }
    db.connection.execute(
        "INSERT INTO input_snapshots VALUES (?, ?, ?, ?, ?)",
        (release_id, day, json.dumps(frozen), digest(frozen), day),
    )
    db.connection.execute(
        "INSERT INTO days VALUES (?, ?, ?, ?, ?, ?)",
        (release_id, day, json.dumps(result), digest(result), day, "committed"),
    )
    db.connection.execute(
        "INSERT INTO progress VALUES (?, ?, ?, ?, ?)",
        (release_id, release_id, day, day, "enabled"),
    )
    db.close()
    markdown = tmp_path / "handoff.md"
    ok(cli(*args, "--preview-ledger", str(preview), "--markdown", str(markdown)))
    report = json.loads(output.read_text())
    assert report["shadow"]["committed_days"] == report["shadow"]["fills"] == 0
    assert report["shadow"]["ending_nav"] is None
    assert report["historical_preview"]["summary"]["days"] == 1
    assert report["historical_preview"]["summary"]["fills"] == 1
    assert report["historical_preview"]["summary"]["ending_nav"] == 110.0
    assert report["historical_preview"]["scopes"] == ["synthetic"]
    assert "zero committed days" in markdown.read_text()


def test_missing_and_tampered_evidence_are_distinct_and_read_only(approved_report, tmp_path: Path) -> None:
    scenario, args, output, _ = approved_report
    ledger_index = args.index("--ledger") + 1
    missing = tmp_path / "missing-ledger"
    missing_args = args.copy()
    missing_args[ledger_index] = str(missing)
    failed = cli(*missing_args)
    assert json.loads(failed.stdout)["error"]["code"] == "REPORT_EVIDENCE_MISSING"
    assert not missing.exists()
    assert not output.exists()

    database = scenario["project"] / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        db.execute("UPDATE research_loop_reviews SET review_json = '{}'")
    before = database.read_bytes()
    failed = cli(*args)
    assert json.loads(failed.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"
    assert database.read_bytes() == before
    assert not output.exists()
    assert agent_cli("release", "report").returncode != 0


def test_old_ledger_schema_is_never_migrated(approved_report, tmp_path: Path) -> None:
    _, args, output, _ = approved_report
    old = tmp_path / "old-ledger"
    old.mkdir()
    database = old / "shadow.sqlite"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE unrelated (id INTEGER)")
    before = database.read_bytes()
    args[args.index("--ledger") + 1] = str(old)
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_EVIDENCE_MISSING"
    assert before == database.read_bytes()
    assert not output.exists()


def test_missing_or_changed_trusted_receipt_is_not_zero_days(approved_report) -> None:
    scenario, args, output, receipt = approved_report
    path = scenario["store"] / "research-loop-validations" / f"{receipt['validation_id']}.json"
    original = path.read_bytes()
    path.unlink()
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_EVIDENCE_MISSING"
    path.write_bytes(original.replace(b'"outcome":"passed"', b'"outcome":"failed"'))
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"
    assert not output.exists()


def test_nonzero_formal_ledger_is_not_a_zero_day_report(approved_report) -> None:
    _, args, output, _ = approved_report
    ledger = Path(args[args.index("--ledger") + 1])
    release_id = args[args.index("--release-id") + 1]
    database = Ledger(ledger)
    day = "2024-01-02"
    frozen = {"version_id": release_id, "date": day}
    result = {"version_id": release_id, "date": day, "status": "committed",
              "input_hash": digest(frozen)}
    database.connection.execute(
        "INSERT INTO input_snapshots VALUES (?, ?, ?, ?, ?)",
        (release_id, day, json.dumps(frozen), digest(frozen), day),
    )
    database.connection.execute(
        "INSERT INTO days VALUES (?, ?, ?, ?, ?, ?)",
        (release_id, day, json.dumps(result), digest(result), day, "committed"),
    )
    database.connection.execute(
        "INSERT INTO progress VALUES (?, ?, ?, ?, ?)",
        (release_id, release_id, day, day, "enabled"),
    )
    database.close()
    failure = cli(*args)
    assert json.loads(failure.stdout)["error"]["code"] == "REPORT_NONZERO_DAYS"
    assert not output.exists()


def test_missing_day_with_progress_is_not_zero_days(approved_report) -> None:
    _, args, output, _ = approved_report
    ledger = Path(args[args.index("--ledger") + 1])
    release_id = args[args.index("--release-id") + 1]
    database = Ledger(ledger)
    database.connection.execute(
        "INSERT INTO progress VALUES (?, ?, ?, ?, ?)",
        (release_id, release_id, "2024-01-02", "2024-01-02", "enabled"),
    )
    database.close()
    failure = cli(*args)
    assert json.loads(failure.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"
    assert not output.exists()


def test_partial_batch_counts_are_not_additive(tmp_path: Path) -> None:
    payload = schema_v3_fixture(15)
    make_confirmed_suspension(payload, day_at(6), ETF_SYMBOLS[2])
    scenario = formal_scenario(tmp_path, payload=payload, execution_rules=ACTUAL_OPEN_LOT_RULES)
    receipt = ok(validate_current(scenario))
    assert receipt["outcome"] == "passed"
    calendar, _ = calendar_file(tmp_path, data_kind="real")
    approval = ok(approve_version(
        scenario["project"], scenario["store"], scenario["opened"]["round_id"],
        scenario["version"]["version_id"], calendar,
        write_json(tmp_path / "observation.json", observation_input()),
    ))
    ledger = tmp_path / "ledger"
    database = Ledger(ledger)
    database.close()
    output = tmp_path / "report.json"
    ok(cli("release", "report", "--project", str(scenario["project"]),
           "--store", str(scenario["store"]), "--ledger", str(ledger),
           "--release-id", approval["tracking"]["release_id"], "--output", str(output)))
    report = json.loads(output.read_text())
    benchmark = report["validation"]["runs"]["benchmark"]
    assert benchmark["metrics"]["orders_unfilled"] == 1
    assert benchmark["metrics"]["orders_partially_filled"] == 1
    assert len(benchmark["order_attempts"]) == 1
    assert benchmark["order_attempts"][0]["status"] == "partially_filled"
    assert "overlap" in report["interpretation"]["partial_fills"]


def test_prior_trailing_reuse_is_disclosed(tmp_path: Path) -> None:
    project = tmp_path / "project"
    ok(cli("project", "init", "--project", str(project)))
    source = write_json(tmp_path / "snapshot.json", trending_snapshot(15))
    campaign, store, opened = add_split_round(tmp_path, project, source, name="first")
    _, first_version, first_receipt = lock_and_read(
        tmp_path, project, campaign, store, opened["round_id"], submission_id="first"
    )
    campaign, store, opened = add_split_round(tmp_path, project, source, name="second")
    _, version, _ = lock_and_read(
        tmp_path, project, campaign, store, opened["round_id"], submission_id="second"
    )
    calendar, _ = calendar_file(tmp_path)
    approval = ok(approve_version(
        project, store, opened["round_id"], version["version_id"], calendar,
        write_json(tmp_path / "observation.json", observation_input()),
    ))
    ledger = tmp_path / "ledger"
    database = Ledger(ledger)
    database.close()
    output = tmp_path / "report.json"
    ok(cli("release", "report", "--project", str(project), "--store", str(store),
           "--ledger", str(ledger), "--release-id", approval["tracking"]["release_id"],
           "--output", str(output)))
    disclosure = json.loads(output.read_text())["frozen_round"]["reuse_disclosure"]
    assert disclosure["overlapping"] is True
    use = disclosure["previous_rounds"][0]["uses"][0]
    assert use["version_id"] == first_version["version_id"]
    assert use["validation_id"] == first_receipt["validation_id"]


def test_selected_experiment_is_read_without_snapshot_access(tmp_path: Path) -> None:
    scenario = formal_scenario(tmp_path)
    selected = add_version(scenario)
    receipt = ok(validate_version_id(scenario, selected["version"]["version_id"]))
    calendar, _ = calendar_file(tmp_path)
    approval = ok(approve_version(
        scenario["project"], scenario["store"], scenario["opened"]["round_id"],
        selected["version"]["version_id"], calendar,
        write_json(tmp_path / "observation.json", observation_input()),
    ))
    ledger = tmp_path / "ledger"
    database = Ledger(ledger)
    database.close()
    scenario["snapshots"].rename(tmp_path / "unavailable-snapshots")
    sources = [scenario["project"], scenario["store"], ledger]
    before = {str(path): path.read_bytes() for root in sources
              for path in root.rglob("*") if path.is_file()}
    output = tmp_path / "report.json"
    ok(cli("release", "report", "--project", str(scenario["project"]),
           "--store", str(scenario["store"]), "--ledger", str(ledger),
           "--release-id", approval["tracking"]["release_id"], "--output", str(output)))
    after = {str(path): path.read_bytes() for root in sources
             for path in root.rglob("*") if path.is_file()}
    assert before == after
    report = json.loads(output.read_text())
    assert report["discovery"]["experiment_id"] == selected["experiment"]["experiment_id"]
    assert report["discovery"]["experiment_id"] != scenario["experiment"]["experiment_id"]
    assert report["validation"]["receipt_hash"] == receipt["receipt_hash"]


def test_legacy_replay_has_no_fabricated_trailing_use(tmp_path: Path) -> None:
    scenario = legacy_scenario(tmp_path)
    receipt = ok(validate_current(scenario))
    calendar, _ = calendar_file(tmp_path)
    approval = ok(approve_version(
        scenario["project"], scenario["store"], scenario["opened"]["round_id"],
        scenario["version"]["version_id"], calendar,
        write_json(tmp_path / "observation.json", observation_input()),
    ))
    ledger = tmp_path / "ledger"
    database = Ledger(ledger)
    database.close()
    output = tmp_path / "report.json"
    ok(cli("release", "report", "--project", str(scenario["project"]),
           "--store", str(scenario["store"]), "--ledger", str(ledger),
           "--release-id", approval["tracking"]["release_id"], "--output", str(output)))
    report = json.loads(output.read_text())
    assert report["validation"]["receipt_hash"] == receipt["receipt_hash"]
    assert report["validation_use"]["counted"] is False
    assert report["validation"]["query_debited"] is False
