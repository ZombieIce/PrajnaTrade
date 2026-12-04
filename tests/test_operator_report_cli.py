"""Synthetic public CLI acceptance for a zero-day operator handoff."""

import hashlib
import json
import sqlite3
from datetime import date, timedelta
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
from test_shadow_cli import shadow_feed, shadow_update
from test_validation_feedback_cli import add_split_round, lock_and_read
from test_version_review_cli import approve_version, calendar_file, observation_input

from prajnatrade.data import ETF_SYMBOLS
from prajnatrade.release import pause
from prajnatrade.shadow import Ledger
from prajnatrade.snapshot_baseline import ACTUAL_OPEN_LOT_RULES


@pytest.fixture
def approved_report(tmp_path: Path, request) -> tuple[dict, list[str], Path, dict]:
    scenario = formal_scenario(tmp_path, valuation_policy=getattr(request, "param", None))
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


def test_compact_v1_report_is_versioned_redacted_and_reproducible(
    approved_report, tmp_path: Path,
) -> None:
    from prajnatrade import operator_report

    scenario, args, _, _ = approved_report
    inputs = [
        scenario["project"], scenario["store"],
        Path(args[args.index("--ledger") + 1]),
    ]
    full_report = operator_report.build_report(
        scenario["project"], scenario["store"], inputs[2],
        args[args.index("--release-id") + 1],
    )
    before = {
        path: path.read_bytes()
        for root in inputs for path in root.rglob("*") if path.is_file()
    }
    output = tmp_path / "compact.json"

    ok(cli(*args, "--output", str(output), "--format", "compact-v1"))

    encoded = output.read_bytes()
    compact = json.loads(encoded)
    assert compact["format_version"] == "compact-v1"
    assert "signals" not in compact["discovery"]
    assert "source" not in compact["discovery"].get("strategy", {})
    assert compact["sources"]  # Logical source names, never machine paths.
    assert not [
        value for value in _walk_strings(compact)
        if value.startswith("/") and value not in {
            "/release", "/discovery", "/validation", "/approval", "/shadow",
        }
    ]
    assert compact["source_fingerprints"]
    for reference in compact["source_fingerprints"]:
        assert reference["sha256"]
        assert reference["covers"] in {
            "database_record", "cli_export_file", "normalized_object_bytes",
        }
    normalized = next(
        item for item in compact["source_fingerprints"]
        if item["covers"] == "normalized_object_bytes"
    )
    value = compact
    for segment in normalized["json_pointer"].strip("/").split("/"):
        value = value[segment]
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert normalized["sha256"] == hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert normalized["canonicalization"] == (
        "UTF-8 JSON; sort_keys=true; separators=(',', ':'); "
        "ensure_ascii=true; allow_nan=false"
    )
    discovery_reference = next(
        item for item in compact["source_fingerprints"]
        if item["source"] == "discovery_record"
    )
    discovery_bytes = json.dumps(
        full_report["discovery"], sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")
    assert discovery_reference["covers"] == "normalized_object_bytes"
    assert discovery_reference["record_field"] == "discovery_receipt"
    assert discovery_reference["canonicalization"] == (
        "UTF-8 JSON; sort_keys=true; separators=(',', ':'); "
        "ensure_ascii=true; allow_nan=false"
    )
    assert discovery_reference["sha256"] == hashlib.sha256(discovery_bytes).hexdigest()
    references = {
        item["source"]: item["sha256"] for item in compact["source_fingerprints"]
    }
    release_id = args[args.index("--release-id") + 1]
    artifact = json.loads(
        (scenario["store"] / "releases" / release_id / "artifact.json").read_text()
    )
    assert references["trusted_release_artifact"] == digest({
        key: value for key, value in artifact.items() if key != "artifact_hash"
    })
    receipt = json.loads(
        (scenario["store"] / "research-loop-validations" /
         f"{artifact['validation_id']}.json").read_text()
    )
    assert references["trusted_validation_receipt"] == digest({
        key: value for key, value in receipt.items() if key != "receipt_hash"
    })
    for source in ("trusted_release_artifact", "trusted_validation_receipt"):
        reference = next(
            item for item in compact["source_fingerprints"] if item["source"] == source
        )
        assert reference["canonicalization"] == (
            "UTF-8 JSON; sort_keys=true; separators=(',', ':'); "
            "ensure_ascii=false; allow_nan=false"
        )
    assert all(
        item["covers"] in {
            "database_record", "cli_export_file", "normalized_object_bytes",
        }
        for item in compact["source_fingerprints"]
    )

    second = tmp_path / "compact-second.json"
    ok(cli(*args, "--output", str(second), "--format", "compact-v1"))
    assert second.read_bytes() == encoded
    assert before == {
        path: path.read_bytes()
        for root in inputs for path in root.rglob("*") if path.is_file()
    }


def test_discovery_source_fingerprint_covers_escaped_non_ascii_receipt(
    approved_report,
) -> None:
    from prajnatrade import operator_report

    scenario, args, _, _ = approved_report
    full_report = operator_report.build_report(
        scenario["project"], scenario["store"],
        Path(args[args.index("--ledger") + 1]),
        args[args.index("--release-id") + 1],
    )
    full_report["discovery"]["hypothesis"] = "策略策略—原始收据"
    compact = operator_report.compact_report(full_report)
    reference = next(
        item for item in compact["source_fingerprints"]
        if item["source"] == "discovery_record"
    )
    expected = json.dumps(
        full_report["discovery"], sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")
    assert b"\\u7b56" in expected
    assert reference["sha256"] == hashlib.sha256(expected).hexdigest()
    assert reference["canonicalization"] == (
        "UTF-8 JSON; sort_keys=true; separators=(',', ':'); "
        "ensure_ascii=true; allow_nan=false"
    )


def test_approval_fingerprints_keep_source_and_projection_unicode_rules(
    approved_report,
) -> None:
    from prajnatrade import operator_report

    scenario, args, _, _ = approved_report
    full_report = operator_report.build_report(
        scenario["project"], scenario["store"],
        Path(args[args.index("--ledger") + 1]),
        args[args.index("--release-id") + 1],
    )
    approval_record = dict(full_report["approval"])
    approval_record["reason"] = "审批理由—原始记录"
    approval_record["decision_id"] = digest({
        key: value for key, value in approval_record.items() if key != "decision_id"
    })
    full_report["approval"] = approval_record
    compact = operator_report.compact_report(full_report)
    reference = next(
        item for item in compact["source_fingerprints"]
        if item["source"] == "approval_record"
    )
    encoded = json.dumps(
        full_report["approval"], sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")
    escaped_record = json.dumps(
        full_report["approval"], sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")
    assert "审批理由—原始记录".encode() in encoded
    assert b"\\u5ba1" in escaped_record
    assert encoded != escaped_record
    assert reference["covers"] == "normalized_object_bytes"
    assert reference["record_id"] == full_report["approval"]["decision_id"]
    assert reference["record_field"] == "decision_record"
    assert reference["canonicalization"] == (
        "UTF-8 JSON; sort_keys=true; separators=(',', ':'); "
        "ensure_ascii=false; allow_nan=false"
    )
    assert reference["sha256"] == hashlib.sha256(encoded).hexdigest()
    projection = next(
        item for item in compact["source_fingerprints"]
        if item["source"] == "approval_projection"
    )
    assert projection["covers"] == "normalized_object_bytes"
    assert projection["json_pointer"] == "/approval"
    projection_bytes = json.dumps(
        compact["approval"], sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")
    assert b"\\u5ba1" in projection_bytes
    assert projection["sha256"] == hashlib.sha256(projection_bytes).hexdigest()


def test_compact_report_rejects_tampered_trusted_approval_record(
    approved_report, tmp_path: Path,
) -> None:
    scenario, args, _, _ = approved_report
    release_id = args[args.index("--release-id") + 1]
    artifact = json.loads(
        (scenario["store"] / "releases" / release_id / "artifact.json").read_text()
    )
    decision_id = artifact["decision"]["decision_id"]
    path = scenario["store"] / "research-loop-reviews" / f"{decision_id}.json"
    decision = json.loads(path.read_text(encoding="utf-8"))
    decision["reason"] += " tampered"
    path.chmod(0o600)
    path.write_text(json.dumps(decision), encoding="utf-8")

    failed = cli(*args, "--output", str(tmp_path / "tampered-compact.json"), "--format", "compact-v1")

    assert json.loads(failed.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"
    assert not (tmp_path / "tampered-compact.json").exists()


def _walk_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for nested in value.values():
            yield from _walk_strings(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _walk_strings(nested)


def test_in_memory_report_skips_serializing_the_complete_document(
    approved_report, monkeypatch,
) -> None:
    from prajnatrade import operator_report

    scenario, args, _, _ = approved_report
    original_dumps = json.dumps

    def reject_full_report(value, *dump_args, **dump_kwargs):
        if isinstance(value, dict) and {"sources", "shadow", "handoff"} <= value.keys():
            raise AssertionError("an in-memory report must not serialize the full document")
        return original_dumps(value, *dump_args, **dump_kwargs)

    monkeypatch.setattr(operator_report.json, "dumps", reject_full_report)
    document = operator_report.build_report(
        scenario["project"], scenario["store"],
        Path(args[args.index("--ledger") + 1]),
        args[args.index("--release-id") + 1],
    )
    assert document["kind"] == "zero_day_operator_report"


def test_report_write_failure_keeps_previous_json_and_removes_staging_file(
    approved_report, tmp_path: Path, monkeypatch,
) -> None:
    from prajnatrade import operator_report

    scenario, args, _, _ = approved_report
    output = tmp_path / "atomic.json"
    output.write_text("previous report", encoding="utf-8")
    _fail_atomic_replace(output, monkeypatch)
    with pytest.raises(OSError, match="simulated atomic replace failure"):
        operator_report.write_report(
            scenario["project"], scenario["store"],
            Path(args[args.index("--ledger") + 1]),
            args[args.index("--release-id") + 1], output,
        )
    assert output.read_text(encoding="utf-8") == "previous report"
    assert sorted(path.name for path in tmp_path.glob(".atomic.json.*.tmp")) == []


def _fail_atomic_replace(target: Path, monkeypatch) -> None:
    from prajnatrade import report_io

    original_replace = report_io.os.replace

    def fail_replace(source, destination):
        if Path(destination) == target:
            raise OSError("simulated atomic replace failure")
        return original_replace(source, destination)

    monkeypatch.setattr(report_io.os, "replace", fail_replace)


@pytest.mark.parametrize("kind", ["markdown", "html"])
def test_document_write_failure_keeps_previous_file(
    approved_report, tmp_path: Path, monkeypatch, kind: str,
) -> None:
    from prajnatrade import operator_report

    scenario, args, _, _ = approved_report
    target = tmp_path / f"atomic.{kind}"
    target.write_text("previous document", encoding="utf-8")
    output = tmp_path / f"report-{kind}.json"
    _fail_atomic_replace(target, monkeypatch)
    options = {"markdown": target} if kind == "markdown" else {"html": target}
    with pytest.raises(OSError, match="simulated atomic replace failure"):
        operator_report.write_report(
            scenario["project"], scenario["store"],
            Path(args[args.index("--ledger") + 1]),
            args[args.index("--release-id") + 1], output, **options,
        )
    assert target.read_text(encoding="utf-8") == "previous document"
    assert sorted(path.name for path in tmp_path.glob(f".atomic.{kind}.*.tmp")) == []


def test_compact_committed_report_preserves_trade_pause_and_record_hash_evidence(
    approved_report, tmp_path: Path,
) -> None:
    scenario, args, _, _ = approved_report
    ledger, release_id, sessions = commit_two_days(approved_report, tmp_path)
    pause(scenario["store"], release_id, sessions[32], "Synthetic operator pause")
    ok(shadow_update(
        ledger, scenario["store"], tmp_path / "feed.json", sessions[32], at_close=True,
    ))
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        encoded_result = db.execute(
            "SELECT result_json FROM days WHERE version_id = ? AND date = ?",
            (release_id, sessions[32]),
        ).fetchone()[0]
        result = json.loads(encoded_result)
        result["audit_label"] = "策略—非 ASCII"
        db.execute(
            "UPDATE days SET result_json = ?, result_hash = ? "
            "WHERE version_id = ? AND date = ?",
            (json.dumps(result), digest(result), release_id, sessions[32]),
        )
    output = tmp_path / "committed-compact.json"
    ok(cli(*args, "--output", str(output), "--format", "compact-v1"))

    compact = json.loads(output.read_text(encoding="utf-8"))
    assert len(compact["shadow"]["equity_curve"]) == 3
    assert compact["shadow"]["trades"]
    assert compact["shadow"]["pauses"]
    assert "days" not in compact["shadow"]
    assert "signals" not in compact["discovery"]
    assert "baseline_comparison" not in compact["discovery"]["candidate"]

    references = {
        item["record_id"]["date"]: item["sha256"]
        for item in compact["source_fingerprints"]
        if item["covers"] == "database_record"
    }
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        rows = db.execute(
            "SELECT date, result_json, result_hash FROM days WHERE version_id = ?",
            (release_id,),
        ).fetchall()
    assert set(references) == {row[0] for row in rows}
    for day, encoded_result, stored_hash in rows:
        canonical = json.dumps(
            json.loads(encoded_result), sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        )
        recomputed = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        assert references[day] == stored_hash == recomputed
        reference = next(
            item for item in compact["source_fingerprints"]
            if isinstance(item.get("record_id"), dict)
            and item["record_id"].get("date") == day
        )
        assert reference["canonicalization"] == (
            "UTF-8 JSON; sort_keys=true; separators=(',', ':'); "
            "ensure_ascii=false; allow_nan=false"
        )
    assert json.loads(next(
        encoded for day, encoded, _ in rows if day == sessions[32]
    ))["audit_label"] == "策略—非 ASCII"
    assert str(tmp_path).encode() not in output.read_bytes()


def test_offline_html_zero_day_is_deterministic(approved_report, tmp_path: Path) -> None:
    scenario, args, _, receipt = approved_report
    html = tmp_path / "report.html"
    ok(cli(*args, "--html", str(html)))
    first = html.read_text()
    assert "<svg" in first
    summary = first.split("<details>", 1)[0]
    assert "Latest booked date" in summary and "Not yet recorded" in summary
    assert "Observation progress" in summary and "0 / 20 sessions" in summary
    assert "Closing NAV" in summary
    assert "No Shadow days recorded yet." in summary
    assert "No recorded anomalies" not in summary
    for label in (
        "Shadow close accounts and audit hashes", "Discovery candidate and same-cost baseline",
        "Published Validation", "Approval and frozen observation", "Audit metadata and frozen parameters",
    ):
        assert f"<details><summary>{label}</summary>" in first
    assert receipt["receipt_hash"] in first
    assert str(tmp_path) not in first
    assert "Trusted Validation daily curves" not in first
    assert "daily_account" not in first
    second = tmp_path / "second.html"
    ok(cli(*args, "--html", str(second)))
    assert second.read_text() == first
    assert scenario["experiment"]["experiment_id"] in first


def test_controlled_validation_curves_require_verified_bound_receipt(
    approved_report, tmp_path: Path,
) -> None:
    scenario, args, output, receipt = approved_report
    html = tmp_path / "controlled.html"
    html.write_text("existing output")
    html.chmod(0o644)
    ok(cli(*args, "--html", str(html), "--controlled-validation-curves"))
    text = html.read_text()
    assert "Controlled operator output" in text.split("<details>", 1)[0]
    assert "Trusted Validation daily curves" in text
    assert html.stat().st_mode & 0o777 == 0o600
    path = scenario["store"] / "research-loop-validations" / f"{receipt['validation_id']}.json"
    trusted = json.loads(path.read_text())
    assert trusted["curves"]["candidate"][0]["date"] in text
    assert "curves" not in json.loads(output.read_text())["validation"]
    assert agent_cli("release", "report").returncode != 0
    assert cli(*args, "--controlled-validation-curves").returncode != 0
    sentinel = tmp_path / "do-not-overwrite.html"
    sentinel.write_text("outside target", encoding="utf-8")
    linked_html = tmp_path / "controlled-link.html"
    linked_html.symlink_to(sentinel)
    rejected_link = cli(
        *args, "--html", str(linked_html), "--controlled-validation-curves",
    )
    assert rejected_link.returncode != 0
    assert linked_html.is_symlink()
    assert sentinel.read_text(encoding="utf-8") == "outside target"
    content = path.read_text().replace('"outcome":"passed"', '"outcome":"failed"')
    path.unlink()
    path.write_text(content)
    html.unlink()
    failed = cli(*args, "--html", str(html), "--controlled-validation-curves")
    assert json.loads(failed.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"
    assert not html.exists()


def test_html_gaps_break_curve_and_omit_unrelated_decisions(approved_report) -> None:
    from prajnatrade.operator_html import render_html

    _, args, output, _ = approved_report
    ok(cli(*args))
    report = json.loads(output.read_text())
    run = report["discovery"]["discovery"]
    run["equity_curve"] = [
        {"date": "2024-01-01", "nav": 100.0},
        {"date": "2024-01-02", "nav": None},
        {"date": "2024-01-03", "nav": 120.0},
    ]
    run["signals"] = [{"details": "UNRELATED_DECISION_SENTINEL"}]
    report["discovery"]["strategy"]["source"] = "UNRELATED_STRATEGY_SOURCE_SENTINEL"
    report["approval"]["observation"]["unrelated"] = "UNRELATED_OBSERVATION_SENTINEL"
    text = render_html(report)
    graph = text.split('aria-label="Discovery NAV">', 1)[1].split("</svg>", 1)[0]
    assert graph.count('data-series="Candidate"') == 2
    assert 'data-series="Baseline"' in graph
    assert "2024-01-02" in text
    assert "after a valuation gap it is unavailable" in text
    assert "UNRELATED_DECISION_SENTINEL" not in text
    assert "UNRELATED_STRATEGY_SOURCE_SENTINEL" not in text
    assert "UNRELATED_OBSERVATION_SENTINEL" not in text
    run["equity_curve"] = [{"date": "1999-01-01", "nav": None}]
    assert "1999-01-01" in render_html(report)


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
    html = tmp_path / "preview.html"
    ok(cli(*args, "--preview-ledger", str(preview), "--html", str(html)))
    content = html.read_text()
    assert "Independent historical preview" in content
    assert "110.000000" in content
    assert str(tmp_path) not in content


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


def test_multi_release_overview_is_deterministic_and_keeps_releases_independent(
    approved_report, tmp_path: Path, monkeypatch,
) -> None:
    scenario, args, _, _ = approved_report
    first_release = args[args.index("--release-id") + 1]
    second = add_version(scenario, submission_id="overview-v2")
    second_id = second["version"]["version_id"]
    receipt = ok(validate_version_id(scenario, second_id))
    assert receipt["outcome"] == "passed"
    calendar, _ = calendar_file(tmp_path)
    second_approval = ok(approve_version(
        scenario["project"], scenario["store"], scenario["opened"]["round_id"],
        second_id, calendar, write_json(tmp_path / "overview-observation.json", observation_input()),
    ))
    enabled = json.loads(
        (scenario["store"] / "releases" / first_release / "artifact.json").read_text()
    )["tracking"]["enabled_signal_date"]
    enabled_date = date.fromisoformat(enabled)
    shadow_sessions = [
        enabled,
        (enabled_date + timedelta(days=1)).isoformat(),
        (enabled_date + timedelta(days=2)).isoformat(),
    ]
    data = write_json(
        tmp_path / "overview-feed.json",
        shadow_feed(shadow_sessions),
    )
    ledger = Path(args[args.index("--ledger") + 1])
    ok(shadow_update(
        ledger, scenario["store"], data, enabled,
        release_ids=(first_release,), at_close=True,
    ))
    output = tmp_path / "overview.json"
    html = tmp_path / "overview.html"
    overview_args = [
        "release", "overview",
        "--project", str(scenario["project"]),
        "--store", str(scenario["store"]),
        "--ledger", str(ledger),
        "--data", str(data),
        "--release-id", first_release,
        "--release-id", second_approval["tracking"]["release_id"],
        "--output", str(output),
        "--html", str(html),
    ]

    before_project = (scenario["project"] / ".prajnatrade" / "project.sqlite").read_bytes()
    before_ledger = Path(ledger, "shadow.sqlite").read_bytes()
    ok(cli(*overview_args))
    first_json, first_html = output.read_bytes(), html.read_bytes()
    report = json.loads(first_json)
    assert report["release_ids"] == sorted([first_release, second_approval["tracking"]["release_id"]])
    assert len(report["releases"]) == 2
    assert all(item["format_version"] == "compact-v1" for item in report["releases"])
    assert str(tmp_path).encode() not in first_json
    assert all("discovery" not in item["discovery"] for item in report["releases"])
    assert all("source" not in item["discovery"]["strategy"] for item in report["releases"])
    assert report["discovery_comparisons"][0]["comparable"] is True
    days_by_release = {
        item["release"]["release_id"]: item["shadow"]["committed_days"]
        for item in report["releases"]
    }
    assert days_by_release[first_release] == 1
    assert days_by_release[second_approval["tracking"]["release_id"]] == 0
    assert report["shadow_comparison"]["reason"] == "INSUFFICIENT_TRACKING_HISTORY"
    assert str(tmp_path).encode() not in first_html
    assert b"Trusted Validation daily curves" not in first_html
    assert b"<svg" in first_html
    assert b"<td>100000.000000</td>" in first_html
    ok(cli(*overview_args))
    assert output.read_bytes() == first_json
    assert html.read_bytes() == first_html
    assert (scenario["project"] / ".prajnatrade" / "project.sqlite").read_bytes() == before_project
    assert Path(args[args.index("--ledger") + 1], "shadow.sqlite").read_bytes() == before_ledger

    second_release = second_approval["tracking"]["release_id"]
    ok(shadow_update(
        ledger, scenario["store"], data, enabled,
        release_ids=(second_release,), at_close=True,
    ))
    next_session = shadow_sessions[1]
    ok(shadow_update(
        ledger, scenario["store"], data, next_session,
        release_ids=(first_release, second_release), at_close=True,
    ))
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        db.execute("DROP TABLE state_migrations")
    before_legacy = (ledger / "shadow.sqlite").read_bytes()
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        before_schema = db.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall()
        before_days = db.execute("SELECT * FROM days ORDER BY version_id, date").fetchall()
    ok(cli(*overview_args))
    assert (ledger / "shadow.sqlite").read_bytes() == before_legacy
    comparable = json.loads(output.read_text())
    assert comparable["shadow_comparison"]["comparable"] is True
    assert comparable["shadow_comparison"]["common_interval"] == {
        "start": enabled,
        "end": next_session,
        "sessions": 2,
    }
    for report in comparable["releases"]:
        comparison = comparable["shadow_comparison"]["per_version"][
            report["release"]["release_id"]
        ]
        assert comparison["starting_nav"] == report["overview_shadow"]["days"][0]["result"]["nav"]

    compare_args = [
        "shadow", "compare", "--ledger", str(ledger), "--data", str(data),
        "--versions", f"{first_release},{second_release}",
    ]
    comparison_output = ledger / "comparison.json"
    comparison_response = cli(*compare_args, "--output", str(comparison_output))
    assert comparison_response.returncode == 0, comparison_response.stdout
    assert json.loads(comparison_output.read_text())["comparable"] is True
    assert (ledger / "shadow.sqlite").read_bytes() == before_legacy

    feed_before = data.read_bytes()
    rejected_feed_output = cli(*compare_args, "--output", str(data))
    assert rejected_feed_output.returncode != 0
    assert data.read_bytes() == feed_before

    linked_ledger = tmp_path / "linked-shadow.sqlite"
    linked_ledger.hardlink_to(ledger / "shadow.sqlite")
    linked_before = linked_ledger.read_bytes()
    rejected_linked_output = cli(*compare_args, "--output", str(linked_ledger))
    assert rejected_linked_output.returncode != 0
    assert linked_ledger.read_bytes() == linked_before
    assert (ledger / "shadow.sqlite").read_bytes() == before_legacy

    linked_feed = tmp_path / "linked-feed.json"
    linked_feed.hardlink_to(data)
    linked_feed_before = linked_feed.read_bytes()
    rejected_linked_feed_output = cli(*compare_args, "--output", str(linked_feed))
    assert rejected_linked_feed_output.returncode != 0
    assert linked_feed.read_bytes() == linked_feed_before

    ledger.chmod(0o555)
    try:
        assert ok(cli(*compare_args))["comparable"] is True
        assert cli(*compare_args, "--output", str(ledger / "shadow.sqlite")).returncode != 0
        assert (ledger / "shadow.sqlite").read_bytes() == before_legacy
        short_feed = write_json(tmp_path / "short-feed.json", shadow_feed([enabled]))
        rejected_compare = compare_args.copy()
        rejected_compare[rejected_compare.index(str(data))] = str(short_feed)
        assert json.loads(cli(*rejected_compare).stdout)["error"]["code"] == "FEED_CALENDAR_MISMATCH"
        rejected_overview = overview_args.copy()
        rejected_overview[rejected_overview.index(str(data))] = str(short_feed)
        assert json.loads(cli(*rejected_overview).stdout)["error"]["code"] == "FEED_CALENDAR_MISMATCH"
    finally:
        ledger.chmod(0o755)
    assert (ledger / "shadow.sqlite").read_bytes() == before_legacy
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        assert db.execute("SELECT sql FROM sqlite_master ORDER BY name").fetchall() == before_schema
        assert db.execute("SELECT * FROM days ORDER BY version_id, date").fetchall() == before_days

    from prajnatrade import operator_report, overview_report

    original_build = operator_report.build_report
    original_iter = Ledger.iter_days
    reads = []
    built = []
    writing = False

    def count_reads(self, version_id=None):
        if not writing:
            reads.append(version_id)
        yield from original_iter(self, version_id)

    def commit_after_reports(*args, **kwargs):
        nonlocal writing
        report = original_build(*args, **kwargs)
        built.append(report)
        if len(built) == 2:
            writing = True
            ok(shadow_update(
                ledger, scenario["store"], data, shadow_sessions[2],
                release_ids=(first_release, second_release), at_close=True,
            ))
            writing = False
        return report

    monkeypatch.setattr(Ledger, "iter_days", count_reads)
    monkeypatch.setattr(operator_report, "build_report", commit_after_reports)
    overview_report.write_overview(
        scenario["project"], scenario["store"], ledger, data,
        [first_release, second_release], output, html=html,
    )
    concurrent = json.loads(output.read_text())
    assert sorted(reads) == sorted([first_release, second_release])
    assert concurrent["shadow_comparison"]["common_interval"]["end"] == next_session
    assert all(item["shadow"]["committed_days"] == 2 for item in concurrent["releases"])


def test_multi_release_overview_rejects_duplicate_ids_without_creating_output(
    approved_report, tmp_path: Path,
) -> None:
    scenario, args, _, _ = approved_report
    release_id = args[args.index("--release-id") + 1]
    missing_ledger = tmp_path / "not-created-ledger"
    output = tmp_path / "overview.json"
    failed = cli(
        "release", "overview",
        "--project", str(scenario["project"]),
        "--store", str(scenario["store"]),
        "--ledger", str(missing_ledger),
        "--data", str(tmp_path / "not-read-feed.json"),
        "--release-id", release_id,
        "--release-id", release_id,
        "--output", str(output),
    )
    assert failed.returncode == 2
    assert "only once" in failed.stderr
    assert not output.exists()
    assert not missing_ledger.exists()


def test_multi_release_overview_does_not_create_a_missing_ledger(approved_report, tmp_path: Path) -> None:
    scenario, args, _, _ = approved_report
    release_id = args[args.index("--release-id") + 1]
    missing_ledger = tmp_path / "missing-overview-ledger"
    output = tmp_path / "missing-overview.json"
    result = cli(
        "release", "overview",
        "--project", str(scenario["project"]),
        "--store", str(scenario["store"]),
        "--ledger", str(missing_ledger),
        "--data", str(tmp_path / "feed-not-opened.json"),
        "--release-id", release_id,
        "--release-id", "f" * 64,
        "--output", str(output),
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_EVIDENCE_MISSING"
    assert not missing_ledger.exists()
    assert not output.exists()


def test_overview_accepts_one_release(approved_report, tmp_path: Path) -> None:
    scenario, args, _, _ = approved_report
    release_id = args[args.index("--release-id") + 1]
    output = tmp_path / "single-overview.json"
    ok(cli(
        "release", "overview", "--project", str(scenario["project"]),
        "--store", str(scenario["store"]),
        "--ledger", args[args.index("--ledger") + 1],
        "--data", str(tmp_path / "unused-feed.json"),
        "--release-id", release_id, "--output", str(output),
    ))
    report = json.loads(output.read_text())
    assert report["release_ids"] == [release_id]
    assert report["releases"][0]["format_version"] == "compact-v1"
    assert report["discovery_comparisons"] == []


@pytest.mark.parametrize("failed_output", ["json", "html"])
def test_overview_atomic_replace_failure_preserves_existing_file(
    approved_report, tmp_path: Path, monkeypatch, failed_output: str,
) -> None:
    from prajnatrade import overview_report

    scenario, args, _, _ = approved_report
    release_id = args[args.index("--release-id") + 1]
    output, html = tmp_path / "atomic-overview.json", tmp_path / "atomic-overview.html"
    target = output if failed_output == "json" else html
    target.write_text("previous document")
    _fail_atomic_replace(target, monkeypatch)
    with pytest.raises(OSError, match="simulated atomic replace failure"):
        overview_report.write_overview(
            scenario["project"], scenario["store"],
            Path(args[args.index("--ledger") + 1]), tmp_path / "unused-feed.json",
            [release_id], output, html=html,
        )
    assert target.read_text() == "previous document"
    assert not list(tmp_path.glob(f".{target.name}.*.tmp"))


def commit_two_days(approved_report, tmp_path: Path) -> tuple[Path, str, list[str]]:
    scenario, args, _, _ = approved_report
    ledger = Path(args[args.index("--ledger") + 1])
    release_id = args[args.index("--release-id") + 1]
    artifact = json.loads((scenario["store"] / "releases" / release_id / "artifact.json").read_text())
    enabled = date.fromisoformat(artifact["tracking"]["enabled_signal_date"])
    sessions = [(enabled + timedelta(days=i)).isoformat() for i in range(-30, 4)]
    feed = write_json(tmp_path / "feed.json", shadow_feed(sessions))
    ok(shadow_update(ledger, scenario["store"], feed, sessions[30], at_close=True))
    ok(shadow_update(ledger, scenario["store"], feed, sessions[31], at_close=True))
    return ledger, release_id, sessions


def test_offline_html_reconciles_formal_days_and_next_session_weights(
    approved_report, tmp_path: Path,
) -> None:
    scenario, args, output, _ = approved_report
    ledger, release_id, sessions = commit_two_days(approved_report, tmp_path)
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        day = json.loads(db.execute(
            "SELECT result_json FROM days WHERE version_id = ? AND date = ?",
            (release_id, sessions[31]),
        ).fetchone()[0])
        day["signal"]["unrelated_decision"] = "UNRELATED_LEDGER_DECISION_SENTINEL"
        db.execute(
            "UPDATE days SET result_json = ?, result_hash = ? WHERE version_id = ? AND date = ?",
            (json.dumps(day), digest(day), release_id, sessions[31]),
        )
    roots = [scenario["project"], scenario["store"], ledger]
    before = {str(p): p.read_bytes() for root in roots for p in root.rglob("*") if p.is_file()}
    html = tmp_path / "report.html"
    ok(cli(*args, "--html", str(html)))
    text = html.read_text()
    report = json.loads(output.read_text())
    latest = report["shadow"]["days"][-1]
    summary = text.split("<details>", 1)[0]
    assert latest["date"] == sessions[31]
    assert sessions[31] in summary and "2 / 20 sessions" in summary
    assert f"¥{latest['result']['nav']:,.2f}" in summary
    assert "No recorded anomalies" in summary and "No pending orders" in summary
    assert "Discovery return" not in summary
    positions = text.split("<summary>Latest closing positions</summary>", 1)[1].split("</details>", 1)[0]
    held = next(p for p in latest["result"]["positions"].values() if p["quantity"] > 0)
    assert f"{held['quantity']:.6f}" in positions
    history = text.split("<summary>Shadow close accounts and audit hashes</summary>", 1)[1]
    assert str(latest["result"]["nav"]) in history and latest["result_hash"] in history
    assert sessions[31] in text and sessions[32] in text
    assert "99950.024988" in text
    assert "Close actual weight" in text
    assert "Next-session target weight" in text
    assert "Dividend receivables" in text
    assert "Execution fills" in text
    assert "49.975012" in text
    assert "Drawdown" in text
    assert "UNRELATED_LEDGER_DECISION_SENTINEL" not in text
    assert before == {str(p): p.read_bytes() for root in roots for p in root.rglob("*") if p.is_file()}


def test_html_keeps_dated_corporate_action_anomaly_without_raw_id(approved_report, tmp_path: Path) -> None:
    scenario, args, output, _ = approved_report
    ledger = Path(args[args.index("--ledger") + 1])
    release_id = args[args.index("--release-id") + 1]
    artifact = json.loads((scenario["store"] / "releases" / release_id / "artifact.json").read_text())
    enabled = date.fromisoformat(artifact["tracking"]["enabled_signal_date"])
    sessions = [(enabled + timedelta(days=i)).isoformat() for i in range(-30, 4)]
    symbol = sorted(ETF_SYMBOLS)[-1]
    action_id = "/operator/private/actions/reference.json"
    feed = write_json(tmp_path / "feed.json", shadow_feed(sessions, actions=[{
        "type": "cash_dividend", "symbol": symbol, "date": sessions[31], "action_id": action_id,
    }]))
    for session in sessions[30:32]:
        ok(shadow_update(ledger, scenario["store"], feed, session, at_close=True))

    html = tmp_path / "report.html"
    ok(cli(*args, "--html", str(html)))
    text = html.read_text()
    day = json.loads(output.read_text())["shadow"]["days"][-1]
    assert day["date"] == sessions[31]
    assert {
        "action_id": action_id, "code": "corporate_action_terms_unavailable",
        "held": False, "symbol": symbol,
    } in day["result"]["anomalies"]
    historical_day = text.split(f"<h3>Close {sessions[31]}</h3>", 1)[1].split("<h3>", 1)[0]
    assert f"<td>corporate_action_terms_unavailable</td><td>{symbol}</td>" in historical_day
    assert action_id not in text


@pytest.mark.parametrize("forged_close", [20.0, None])
def test_forged_position_valuation_is_rejected(approved_report, tmp_path: Path, forged_close) -> None:
    _, args, output, _ = approved_report
    ledger, release_id, sessions = commit_two_days(approved_report, tmp_path)
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        day = json.loads(db.execute(
            "SELECT result_json FROM days WHERE version_id = ? AND date = ?",
            (release_id, sessions[31]),
        ).fetchone()[0])
        position = next(p for p in day["positions"].values() if p["quantity"] > 0)
        position["close"] = forged_close
        position["market_value"] = position["quantity"] * 20.0
        day["market_value"] = sum(p["market_value"] for p in day["positions"].values())
        day["nav"] = day["cash"] + day["market_value"] + day["dividend_receivables"]
        db.execute(
            "UPDATE days SET result_json = ?, result_hash = ? WHERE version_id = ? AND date = ?",
            (json.dumps(day), digest(day), release_id, sessions[31]),
        )
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"
    assert not output.exists()


def test_missing_frozen_close_is_not_invented(approved_report, tmp_path: Path) -> None:
    _, args, output, _ = approved_report
    ledger, release_id, sessions = commit_two_days(approved_report, tmp_path)
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        day = json.loads(db.execute(
            "SELECT result_json FROM days WHERE version_id = ? AND date = ?",
            (release_id, sessions[31]),
        ).fetchone()[0])
        frozen = json.loads(db.execute(
            "SELECT input_json FROM input_snapshots WHERE version_id = ? AND date = ?",
            (release_id, sessions[31]),
        ).fetchone()[0])
        symbol = next(symbol for symbol, position in day["positions"].items() if position["quantity"] > 0)
        frozen["session"]["raw_bars"][symbol]["close"] = None
        day["input_hash"] = digest(frozen)
        db.execute(
            "UPDATE input_snapshots SET input_json = ?, input_hash = ? WHERE version_id = ? AND date = ?",
            (json.dumps(frozen), digest(frozen), release_id, sessions[31]),
        )
        db.execute(
            "UPDATE days SET result_json = ?, result_hash = ? WHERE version_id = ? AND date = ?",
            (json.dumps(day), digest(day), release_id, sessions[31]),
        )
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"
    assert not output.exists()


@pytest.mark.parametrize("approved_report", ["carry-forward-suspended-v1"], indirect=True)
def test_report_reconciles_confirmed_suspension_against_prior_close(approved_report, tmp_path: Path) -> None:
    scenario, args, output, _ = approved_report
    ledger, release_id, sessions = commit_two_days(approved_report, tmp_path)
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        day = json.loads(db.execute(
            "SELECT result_json FROM days WHERE version_id = ? AND date = ?",
            (release_id, sessions[31]),
        ).fetchone()[0])
    symbol = next(symbol for symbol, position in day["positions"].items() if position["quantity"] > 0)
    feed = shadow_feed(
        sessions,
        raw_overrides={(sessions[32], symbol): {
            "trading_status": "suspended", "open": None, "high": None, "low": None,
            "close": None, "volume": None,
        }},
        actions=[{"date": sessions[32], "symbol": symbol, "type": "cash_dividend",
                  "cash_per_share": 0.2, "pay_date": sessions[33], "action_id": "dividend"}],
    )
    feed_path = write_json(tmp_path / "suspended-feed.json", feed)
    pause(scenario["store"], release_id, sessions[32], "Pause during suspension")
    ok(shadow_update(ledger, scenario["store"], feed_path, sessions[32], at_close=True))
    ok(cli(*args))
    position = json.loads(output.read_text())["shadow"]["days"][2]["result"]["positions"][symbol]
    assert position["valuation_basis"] == "carried_forward_prior_close"
    assert position["valuation_price"] == pytest.approx(9.8)
    assert position["close"] is None
    html = tmp_path / "suspension.html"
    ok(cli(*args, "--html", str(html)))
    content = html.read_text()
    assert "carried_forward_prior_close" in content
    assert sessions[32] in content
    assert "Dividend receivables" in content
    assert sessions[31] in content
    assert "source_close_price" in content
    assert "97951.024488" in content
    assert "1999.000500" in content
    assert "99950.024988" in content
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        day = json.loads(db.execute(
            "SELECT result_json FROM days WHERE version_id = ? AND date = ?",
            (release_id, sessions[32]),
        ).fetchone()[0])
        position = day["positions"][symbol]
        position["valuation_price"] = 20.0
        position["market_value"] = position["quantity"] * 20.0
        day["market_value"] = sum(p["market_value"] for p in day["positions"].values())
        day["nav"] = day["cash"] + day["market_value"] + day["dividend_receivables"]
        db.execute(
            "UPDATE days SET result_json = ?, result_hash = ? WHERE version_id = ? AND date = ?",
            (json.dumps(day), digest(day), release_id, sessions[32]),
        )
    assert json.loads(cli(*args).stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"


def test_committed_orders_are_reconciled_in_operator_report(approved_report, tmp_path: Path) -> None:
    _, args, output, _ = approved_report
    ledger, release_id, sessions = commit_two_days(approved_report, tmp_path)
    preview = tmp_path / "preview"
    preview_db = Ledger(preview)
    historical_date = "2024-01-02"
    frozen = {"version_id": release_id, "date": historical_date}
    historical = {
        "version_id": release_id, "date": historical_date, "status": "committed",
        "scope": "synthetic", "input_hash": digest(frozen), "execution": {"initial_cash": 100.0},
        "nav": 110.0, "cash": 10.0, "fees": {"total": 0.0}, "slippage": {"total": 0.0},
        "dividends": {"cash_total": 0.0}, "fills": [{"symbol": "synthetic"}],
        "orders": [], "anomalies": [],
    }
    preview_db.connection.execute("INSERT INTO input_snapshots VALUES (?, ?, ?, ?, ?)",
                                  (release_id, historical_date, json.dumps(frozen),
                                   digest(frozen), historical_date))
    preview_db.connection.execute("INSERT INTO days VALUES (?, ?, ?, ?, ?, ?)",
                                  (release_id, historical_date, json.dumps(historical),
                                   digest(historical), historical_date, "committed"))
    preview_db.connection.execute("INSERT INTO progress VALUES (?, ?, ?, ?, ?)",
                                  (release_id, release_id, historical_date, historical_date, "enabled"))
    preview_db.close()
    markdown = tmp_path / "handoff.md"
    ok(cli(*args, "--markdown", str(markdown), "--preview-ledger", str(preview)))
    report = json.loads(output.read_text())
    assert report["shadow"]["committed_days"] == 2
    assert report["shadow"]["last_committed_date"] == sessions[31]
    assert report["historical_preview"]["summary"]["fills"] == 1
    assert report["shadow"]["fills"] == 1
    orders = report["shadow"]["orders"]
    assert orders
    assert all(o["signal_date"] == sessions[30] for o in orders)
    assert all(o["execution"]["date"] == sessions[31] for o in orders)
    assert all(o["persistence"]["committed_at"] for o in orders)
    assert any(o["execution"]["status"] == "filled" for o in orders)
    fill = orders[0]["execution"]["fill"]
    assert fill["quantity"] == pytest.approx(9995.002498750626)
    assert fill["fee"] == pytest.approx(49.97501249375313)
    account = report["shadow"]["days"][1]["result"]
    assert account["cash"] == pytest.approx(0)
    assert account["positions"][fill["symbol"]]["quantity"] == pytest.approx(fill["quantity"])
    assert account["nav"] == pytest.approx(99950.02498750626)
    assert sessions[31] in markdown.read_text()


def test_pending_and_unfilled_orders_do_not_invent_fills(approved_report, tmp_path: Path) -> None:
    scenario, args, output, _ = approved_report
    ledger = Path(args[args.index("--ledger") + 1])
    release_id = args[args.index("--release-id") + 1]
    artifact = json.loads((scenario["store"] / "releases" / release_id / "artifact.json").read_text())
    enabled = date.fromisoformat(artifact["tracking"]["enabled_signal_date"])
    sessions = [(enabled + timedelta(days=i)).isoformat() for i in range(-30, 4)]
    overrides = {(sessions[31], symbol): {"open": None} for symbol in ETF_SYMBOLS}
    feed = write_json(tmp_path / "feed.json", shadow_feed(sessions, raw_overrides=overrides))
    html = tmp_path / "orders.html"
    ok(shadow_update(ledger, scenario["store"], feed, sessions[30], at_close=True))
    ok(cli(*args, "--html", str(html)))
    pending = json.loads(output.read_text())["shadow"]
    assert pending["orders"][0]["status"] == "pending_next_day"
    assert pending["orders"][0]["execution"] is None
    text = html.read_text()
    assert "1 pending order" in text.split("<details>", 1)[0]
    orders = text.split("<summary>Pending orders</summary>", 1)[1].split("</details>", 1)[0]
    assert pending["orders"][0]["order_id"] in orders
    assert sessions[30] in orders and sessions[31] in orders
    ok(shadow_update(ledger, scenario["store"], feed, sessions[31], at_close=True))
    ok(cli(*args, "--html", str(html)))
    report = json.loads(output.read_text())["shadow"]
    assert report["fills"] == 0
    assert report["orders"][0]["status"] == "missing_open"
    assert report["orders"][0]["execution"]["reason"]
    assert report["days"][1]["result"]["cash"] == 100000.0
    assert report["ending_nav"] == 100000.0
    summary = html.read_text().split("<details>", 1)[0]
    assert "Missing open" in summary
    assert report["orders"][0]["order_id"] not in summary

    ok(shadow_update(ledger, scenario["store"], feed, sessions[32], at_close=True))
    ok(cli(*args, "--html", str(html)))
    text = html.read_text()
    summary = text.split('<section class="latest-shadow"', 1)[1].split("<details>", 1)[0]
    assert sessions[32] in summary and "No recorded anomalies" in summary
    assert "Missing open" not in summary and sessions[31] not in summary
    anomalous_day = text.split(f"<h3>Close {sessions[31]}</h3>", 1)[1].split("<h3>", 1)[0]
    assert "missing_open" in anomalous_day and report["orders"][0]["order_id"] in anomalous_day


def test_missing_terminal_order_and_corrupt_day_are_rejected(approved_report, tmp_path: Path) -> None:
    scenario, args, output, _ = approved_report
    ledger = Path(args[args.index("--ledger") + 1])
    release_id = args[args.index("--release-id") + 1]
    artifact = json.loads((scenario["store"] / "releases" / release_id / "artifact.json").read_text())
    enabled = date.fromisoformat(artifact["tracking"]["enabled_signal_date"])
    sessions = [(enabled + timedelta(days=i)).isoformat() for i in range(-30, 4)]
    feed = write_json(tmp_path / "feed.json", shadow_feed(sessions))
    for session in sessions[30:32]:
        ok(shadow_update(ledger, scenario["store"], feed, session, at_close=True))
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        day = json.loads(db.execute("SELECT result_json FROM days WHERE date = ?", (sessions[31],)).fetchone()[0])
        day["orders"] = []
        db.execute("UPDATE days SET result_json = ?, result_hash = ? WHERE date = ?",
                   (json.dumps(day), digest(day), sessions[31]))
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_EVIDENCE_MISSING"
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        db.execute("UPDATE days SET result_hash = 'corrupt' WHERE date = ?", (sessions[31],))
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"
    assert not output.exists()


def test_missing_intermediate_committed_day_is_reported(approved_report, tmp_path: Path) -> None:
    scenario, args, output, _ = approved_report
    ledger = Path(args[args.index("--ledger") + 1])
    release_id = args[args.index("--release-id") + 1]
    artifact = json.loads((scenario["store"] / "releases" / release_id / "artifact.json").read_text())
    enabled = date.fromisoformat(artifact["tracking"]["enabled_signal_date"])
    sessions = [(enabled + timedelta(days=i)).isoformat() for i in range(-30, 5)]
    feed = write_json(tmp_path / "feed.json", shadow_feed(sessions))
    for session in sessions[30:33]:
        ok(shadow_update(ledger, scenario["store"], feed, session, at_close=True))
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        db.execute("DELETE FROM days WHERE date = ?", (sessions[31],))
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_EVIDENCE_MISSING"
    assert not output.exists()


def test_unfrozen_external_cash_cannot_reconcile_a_forged_account(approved_report, tmp_path: Path) -> None:
    _, args, _, _ = approved_report
    ledger, release_id, sessions = commit_two_days(approved_report, tmp_path)
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        day = json.loads(db.execute(
            "SELECT result_json FROM days WHERE version_id = ? AND date = ?",
            (release_id, sessions[31]),
        ).fetchone()[0])
        day["cash"] += 100
        day["nav"] += 100
        day["external_cash_flows"] = {"net": 100}
        db.execute(
            "UPDATE days SET result_json = ?, result_hash = ? WHERE version_id = ? AND date = ?",
            (json.dumps(day), digest(day), release_id, sessions[31]),
        )
    result = cli(*args, use_subprocess=True)
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"


def test_forged_account_and_cross_release_rows(approved_report, tmp_path: Path) -> None:
    scenario, args, output, _ = approved_report
    ledger, release_id, sessions = commit_two_days(approved_report, tmp_path)
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        db.execute("INSERT INTO days VALUES (?, ?, ?, ?, ?, ?)",
                   ("other-release", sessions[31], "not-json", "invalid", "time", "committed"))
    sources = [scenario["project"], scenario["store"], ledger]
    before = {str(p): p.read_bytes() for root in sources for p in root.rglob("*") if p.is_file()}
    ok(cli(*args))
    first = output.read_bytes()
    ok(cli(*args))
    assert output.read_bytes() == first
    assert before == {str(p): p.read_bytes() for root in sources for p in root.rglob("*") if p.is_file()}
    assert json.loads(first)["shadow"]["committed_days"] == 2
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        day = json.loads(db.execute("SELECT result_json FROM days WHERE version_id = ? AND date = ?",
                                    (release_id, sessions[31])).fetchone()[0])
        day["positions"][ETF_SYMBOLS[0]]["quantity"] += 1
        db.execute("UPDATE days SET result_json = ?, result_hash = ? WHERE version_id = ? AND date = ?",
                   (json.dumps(day), digest(day), release_id, sessions[31]))
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"


def test_execution_quantity_must_match_frozen_order(approved_report, tmp_path: Path) -> None:
    scenario, args, output, _ = approved_report
    ledger = Path(args[args.index("--ledger") + 1])
    release_id = args[args.index("--release-id") + 1]
    artifact = json.loads((scenario["store"] / "releases" / release_id / "artifact.json").read_text())
    enabled = date.fromisoformat(artifact["tracking"]["enabled_signal_date"])
    sessions = [(enabled + timedelta(days=i)).isoformat() for i in range(-30, 4)]
    feed = write_json(tmp_path / "feed.json", shadow_feed(sessions))
    for session in sessions[30:32]:
        ok(shadow_update(ledger, scenario["store"], feed, session, at_close=True))
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        day = json.loads(db.execute("SELECT result_json FROM days WHERE date = ?", (sessions[31],)).fetchone()[0])
        day["orders"][0]["quantity"] += 1
        db.execute("UPDATE days SET result_json = ?, result_hash = ? WHERE date = ?",
                   (json.dumps(day), digest(day), sessions[31]))
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_BINDING_MISMATCH"
    assert not output.exists()


def test_missing_persisted_opportunity_order_is_not_silently_dropped(approved_report, tmp_path: Path) -> None:
    scenario, args, output, _ = approved_report
    ledger = Path(args[args.index("--ledger") + 1])
    release_id = args[args.index("--release-id") + 1]
    artifact = json.loads((scenario["store"] / "releases" / release_id / "artifact.json").read_text())
    enabled = date.fromisoformat(artifact["tracking"]["enabled_signal_date"])
    sessions = [(enabled + timedelta(days=i)).isoformat() for i in range(-30, 4)]
    feed = write_json(tmp_path / "feed.json", shadow_feed(sessions))
    ok(shadow_update(ledger, scenario["store"], feed, sessions[30], at_close=True))
    with sqlite3.connect(ledger / "shadow.sqlite") as db:
        day = json.loads(db.execute("SELECT result_json FROM days WHERE date = ?", (sessions[30],)).fetchone()[0])
        day["next_orders"] = []
        db.execute("UPDATE days SET result_json = ?, result_hash = ? WHERE date = ?",
                   (json.dumps(day), digest(day), sessions[30]))
    result = cli(*args)
    assert json.loads(result.stdout)["error"]["code"] == "REPORT_EVIDENCE_MISSING"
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
    assert json.loads(failure.stdout)["error"]["code"] == "REPORT_EVIDENCE_MISSING"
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
