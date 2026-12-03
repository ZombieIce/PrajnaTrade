"""Offline acceptance for the fixed project Discovery report."""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cli_helpers import digest, ok, subprocess_cli, write_json
from test_experiment_cli import campaign_options, snapshot_file


def test_first_discovery_submission_writes_offline_report(tmp_path: Path) -> None:
    project = tmp_path / "project"
    snapshot_file(source := tmp_path / "discovery.json")
    ok(subprocess_cli("project", "init", "--project", str(project)))
    campaign = ok(subprocess_cli(*campaign_options(project, source)))
    request = write_json(tmp_path / "submission.json", {
        "schema_version": 1,
        "campaign_id": campaign["campaign_id"],
        "submission_id": "first",
        "hypothesis": "Equal weights match the benchmark.",
        "strategy": {"family": "equal_weight"},
        "parameters": {},
    })
    submit = ("experiment", "submit", "--project", str(project), "--input", str(request))
    submitted = subprocess_cli(*submit)
    receipt = ok(submitted)
    destination = project / "reports" / "discovery_report.html"
    report = destination.read_text()
    assert receipt["status"] == "succeeded"
    assert str(receipt["experiment_id"]) in report
    assert "synthetic" in report
    assert "<canvas" in report
    assert "<table" in report
    assert "<details" in report
    assert "Monetary NAV" in report
    assert "conflicting frozen Discovery evidence" not in report
    assert '"comparable":true' in report
    assert "validation" not in report.lower()
    assert "http://" not in report and "https://" not in report

    # Same committed evidence regenerates identical bytes. The opt-out leaves
    # the report file inode intact, which distinguishes it from a refresh.
    replay = subprocess_cli(*submit, agent=True)
    assert replay.stdout == submitted.stdout
    assert replay.returncode == submitted.returncode
    assert destination.read_text() == report
    inode = destination.stat().st_ino
    opted_out = subprocess_cli(*submit, "--no-html", agent=True)
    assert opted_out.stdout == submitted.stdout
    assert destination.stat().st_ino == inode

    resume = (
        "experiment", "resume", "--project", str(project),
        "--campaign-id", campaign["campaign_id"], "--submission-id", "first",
    )
    assert subprocess_cli(*resume, "--no-html").stdout == submitted.stdout
    assert destination.stat().st_ino == inode
    destination.unlink()
    resumed = subprocess_cli(*resume)
    assert resumed.stdout == submitted.stdout
    assert digest(ok(resumed)) == digest(receipt)
    assert destination.read_text() == report


def test_failure_refreshes_report_and_publication_errors_preserve_receipt(tmp_path: Path) -> None:
    project = tmp_path / "project"
    snapshot_file(source := tmp_path / "discovery.json")
    ok(subprocess_cli("project", "init", "--project", str(project)))
    campaign = ok(subprocess_cli(*campaign_options(project, source, max_seconds=0.000001)))
    request = write_json(tmp_path / "timed.json", {
        "schema_version": 1,
        "campaign_id": campaign["campaign_id"],
        "submission_id": "timed",
        "hypothesis": "Equal weights match the benchmark.",
        "strategy": {"family": "equal_weight"},
        "parameters": {},
    })
    submit = ("experiment", "submit", "--project", str(project), "--input", str(request))
    result = subprocess_cli(*submit)
    assert result.returncode == 2
    assert not result.stderr
    report_path = project / "reports" / "discovery_report.html"
    original = report_path.read_bytes()
    assert b"Discovery failed (BUDGET_EXHAUSTED)" in original
    assert b'aria-label="Evidence warnings"' in original

    # Reject hard-linked lock files before reading or replacing the report.
    lock = report_path.with_name(f".{report_path.name}.lock")
    alias = tmp_path / "alias"
    alias.hardlink_to(lock)
    failed_refresh = subprocess_cli(*submit)
    assert failed_refresh.returncode == result.returncode
    assert failed_refresh.stdout == result.stdout
    assert str(report_path) in failed_refresh.stderr
    assert "unlinked regular file" in failed_refresh.stderr
    assert report_path.read_bytes() == original


def test_concurrent_submissions_end_with_latest_committed_report(tmp_path: Path) -> None:
    project = tmp_path / "project"
    snapshot_file(source := tmp_path / "discovery.json")
    ok(subprocess_cli("project", "init", "--project", str(project)))
    campaign = ok(subprocess_cli(*campaign_options(project, source, attempts=4)))
    requests = [
        write_json(tmp_path / f"{index}.json", {
            "schema_version": 1,
            "campaign_id": campaign["campaign_id"],
            "submission_id": f"experiment-{index}",
            "hypothesis": "Equal weights match the benchmark.",
            "strategy": {"family": "equal_weight"},
            "parameters": {},
        })
        for index in range(4)
    ]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(subprocess_cli, "experiment", "submit", "--project", str(project),
                        "--input", str(request))
            for request in requests
        ]
        results = [future.result() for future in futures]
    assert not any(result.stderr for result in results)
    receipt_ids = [ok(result)["experiment_id"] for result in results]
    report = (project / "reports" / "discovery_report.html").read_text()
    assert "4 succeeded" in report
    assert all(identifier in report for identifier in receipt_ids)



def test_stock_dashboard_keeps_same_bps_cost_schedules_separate(tmp_path: Path) -> None:
    from test_stock_validation_cli import lock, scenario

    stock = scenario(tmp_path)
    first, _ = lock(stock, "first")
    policy = {
        "version": "dated-trading-cost-v1",
        "schedule": [{
            "effective_from": "2024-01-01",
            "policy_id": "minimum-commission",
            "commission_rate": 0.0005,
            "minimum_commission": 6,
            "buy_tax_rate": 0,
            "sell_tax_rate": 0,
            "transfer_fee_rate": 0,
        }],
    }
    second_campaign = ok(subprocess_cli(
        *stock["create_args"], "--trading-cost-policy", json.dumps(policy),
    ))
    request = write_json(tmp_path / "with-schedule.json", {
        "schema_version": 1, "campaign_id": second_campaign["campaign_id"],
        "submission_id": "with-schedule", "hypothesis": "Compare equal quoted fees.",
        "strategy": {"family": "candidate_stock"}, "parameters": {"label": "first"},
    })
    second = ok(subprocess_cli("experiment", "submit", *stock["project"], "--input", str(request)))
    fixed = tmp_path / "project" / "reports" / "discovery_report.html"
    comparison = tmp_path / "comparison.html"
    ok(subprocess_cli(
        "experiment", "compare", *stock["project"], "--output", str(comparison.with_suffix(".json")),
        "--html", str(comparison), "--experiment-id", first["experiment_id"],
        "--experiment-id", second["experiment_id"],
    ))

    for path in (fixed, comparison):
        match = re.search(r'id="performance-data">(.*?)</script>', path.read_text())
        groups = json.loads(match[1])["sections"][0]["groups"]
        assert len(groups) == len({group["basis_id"] for group in groups}) == 2
        assert len({group["label"] for group in groups}) == 2
        assert all(group["label"].startswith("5 bps fee / 0 bps slippage") for group in groups)
        assert {frozenset(item["id"] for item in group["series"] if item["role"] == "candidate")
                for group in groups} == {frozenset([first["experiment_id"]]), frozenset([second["experiment_id"]])}
        assert all(group["series"][0]["label"] == "Dividend Baseline V1" for group in groups)
