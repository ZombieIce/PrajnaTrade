"""Public operator report tests using committed synthetic Research Loop evidence."""

import json
import re
import stat
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cli_helpers import agent_cli, cli, ok, round_validate_argv
from test_formal_validation_cli import (
    corrected_successor,
    formal_revalidation_scenario,
    formal_scenario,
    revalidate_version,
    round_uses,
    trending_snapshot,
    trusted_receipt,
    validate_current,
    version_entry,
)
from test_stock_validation_cli import lock as lock_stock
from test_stock_validation_cli import scenario as stock_scenario
from test_stock_validation_cli import validate as validate_stock


def _report_args(scenario):
    return (
        "round", "report", "--project", str(scenario["project"]),
        "--store", str(scenario["store"]), "--round-id", scenario["opened"]["round_id"],
    )


def _default_report(scenario):
    return scenario["store"] / "reports" / f"round_{scenario['opened']['round_id']}.html"


def _performance(html):
    return json.loads(re.search(
        r'<script type="application/json" id="performance-data">(.*?)</script>', html,
    ).group(1))


def test_formal_round_report_is_private_and_rerenders_without_snapshots(tmp_path):
    scenario = formal_scenario(tmp_path)
    result = ok(validate_current(scenario))
    report = _default_report(scenario)
    original = report.read_bytes()
    assert stat.S_IMODE(report.stat().st_mode) == 0o600
    assert stat.S_IMODE(report.parent.stat().st_mode) == 0o700
    html = original.decode()
    assert "Formal trailing Validation" in html
    assert result["receipt_hash"] in html
    assert "https://" not in html and "http://" not in html

    receipt = trusted_receipt(scenario, result["validation_id"])
    group = _performance(html)["sections"][0]["groups"][0]
    candidate = next(series for series in group["series"] if series["role"] == "candidate")
    assert candidate["anchor"] == 1
    assert candidate["points"][0]["normalized"] == (
        receipt["curves"]["candidate"][0]["nav"] / receipt["runs"]["candidate"]["initial_cash"]
    )
    assert candidate["metrics"]["total_return"] == receipt["metrics"]["candidate"]["total_return"]

    uses = round_uses(scenario)
    project_db = scenario["project"] / ".prajnatrade" / "project.sqlite"
    project_evidence = project_db.read_bytes()
    scenario["snapshots"].rename(tmp_path / "offline-snapshots")
    export = tmp_path / "export" / "performance.html"
    assert ok(cli(*_report_args(scenario), "--html", str(export)))["status"] == "generated"
    assert export.read_bytes() == original
    assert ok(cli(*_report_args(scenario)))["output"] == str(report)
    assert report.read_bytes() == original
    assert project_db.read_bytes() == project_evidence
    assert round_uses(scenario) == uses
    assert agent_cli(*_report_args(scenario)).returncode == 2


def test_revalidation_auto_refresh_uses_current_receipt_when_an_older_epoch_replays(tmp_path):
    scenario = formal_revalidation_scenario(tmp_path)
    old = ok(revalidate_version(scenario))
    fixture = scenario["fixture"]
    successor = corrected_successor(
        tmp_path, scenario["snapshots"], scenario["campaign"]["snapshot_id"],
        ex_date=fixture["trailing_ex_date"], old_amount=fixture["trailing_amount"],
        new_amount=0.18, tag="report-trailing",
    )
    corrected = ok(revalidate_version(scenario, successor))
    report = _default_report(scenario)
    current = report.read_bytes()
    assert corrected["receipt_hash"].encode() in current
    assert corrected["revalidation_id"].encode() in current
    assert old["receipt_hash"].encode() not in current

    assert ok(revalidate_version(scenario))["reused"] is True
    assert report.read_bytes() == current
    assert len(round_uses(scenario)) == 1
    assert ok(cli(*_report_args(scenario)))["status"] == "generated"
    assert report.read_bytes() == current


def test_report_rejects_unsafe_exports_and_auto_refresh_preserves_cli_result(tmp_path):
    scenario = formal_scenario(tmp_path)
    args = tuple(round_validate_argv(
        scenario["project"], scenario["store"], scenario["snapshots"], scenario["opened"]["round_id"],
    )[3:]) + (scenario["version"]["version_id"],)
    receipt = ok(cli(*args, "--no-html"))
    report = _default_report(scenario)
    assert not report.exists()
    assert ok(validate_current(scenario))["reused"] is True
    previous = report.read_bytes()
    report.parent.chmod(0o755)
    skipped = cli(*args, "--no-html")
    failed_refresh = cli(*args)
    assert failed_refresh.returncode == skipped.returncode == 0
    assert failed_refresh.stdout == skipped.stdout
    assert str(report) in failed_refresh.stderr
    assert "0700" in failed_refresh.stderr
    assert report.read_bytes() == previous
    report.parent.chmod(0o700)

    exposed = tmp_path / "agent-roots"
    exposed.mkdir()
    target = tmp_path / "regular.html"
    target.write_text("unrelated", encoding="utf-8")
    symlink = tmp_path / "symlink.html"
    symlink.symlink_to(target)
    hardlink = tmp_path / "hardlink.html"
    hardlink.hardlink_to(target)
    receipt_dir = scenario["store"] / "research-loop-validations"
    for path, reason in (
        (scenario["project"] / "report.html", "inside a research project"),
        (exposed / "report.html", "inside an agent-accessible path"),
        (receipt_dir / "report.html", "inside trusted evidence"),
        (symlink, "symbolic link"),
        (hardlink, "unlinked regular file"),
    ):
        result = cli(*_report_args(scenario), "--html", str(path), "--agent-root", str(exposed))
        assert result.returncode == 2
        assert reason in result.stderr
    assert target.read_text(encoding="utf-8") == "unrelated"
    assert trusted_receipt(scenario, receipt["validation_id"])["receipt_hash"] == receipt["receipt_hash"]


def test_corrupt_effective_receipt_is_flagged_without_plotting_curves(tmp_path):
    scenario = formal_scenario(tmp_path)
    result = ok(validate_current(scenario))
    receipt = (
        scenario["store"] / "research-loop-validations" / f'{result["validation_id"]}.json'
    )
    corrupt = json.loads(receipt.read_text(encoding="utf-8"))
    corrupt["curves"]["candidate"][0]["nav"] = 1234567
    receipt.chmod(0o600)
    receipt.write_text(json.dumps(corrupt), encoding="utf-8")
    assert ok(cli(*_report_args(scenario)))["status"] == "generated"
    html = _default_report(scenario).read_text(encoding="utf-8")
    assert "content-address check" in html
    assert "Evidence error" in html
    assert "1234567" not in html
    assert scenario["version"]["version_id"] in html
    assert len(round_uses(scenario)) == 1


def test_parallel_revalidations_publish_the_same_view_as_a_later_explicit_report(tmp_path):
    scenario = formal_revalidation_scenario(tmp_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda reason: ok(revalidate_version(scenario, reason=reason)),
            ("Review one", "Review two"),
        ))
    assert len({result["validation_id"] for result in results}) == 2
    report = _default_report(scenario)
    refreshed = report.read_bytes()
    current = version_entry(scenario)["validation"]["validation_id"]
    assert current.encode() in refreshed
    assert ok(cli(*_report_args(scenario)))["status"] == "generated"
    assert report.read_bytes() == refreshed


def test_failed_validation_publishes_verbatim_verdict(tmp_path):
    payload = trending_snapshot(15)
    for row in payload["raw_bars"]:
        if row["date"] >= "2024-01-07":
            row.update(close=8, low=min(row["low"], 8))
    scenario = formal_scenario(
        tmp_path, payload=payload,
        hard_conditions=[{"id": "return-floor", "metric": "net_return", "operator": ">=", "value": -0.05}],
    )
    result = ok(validate_current(scenario))
    assert result["outcome"] == "failed"
    report = _default_report(scenario).read_text(encoding="utf-8")
    assert result["reason"] in report
    assert result["receipt_hash"] in report
    group = _performance(report)["sections"][0]["groups"][0]
    assert group["series"][0]["status"] == "failed"


def test_insufficient_stock_validation_retains_valuation_gap_and_actual_benchmark(tmp_path):
    scenario = stock_scenario(tmp_path, gap="close")
    _, version = lock_stock(scenario, "report-gap")
    result = ok(validate_stock(scenario, version))
    assert result["outcome"] == "insufficient_evidence"
    report = _default_report({"store": Path(scenario["trusted"][1]), "opened": scenario["opened"]})
    html = report.read_text(encoding="utf-8")
    group = _performance(html)["sections"][0]["groups"][0]
    candidate, benchmark = group["series"]
    assert benchmark["label"] == "Dividend Baseline V1"
    assert "missing valuations" in html
    assert [
        point["normalized"] is None for point in candidate["points"]
    ].count(True) == 1
    assert len(candidate["points"]) == 3
    assert result["reason"] in html


def test_stock_report_normalizes_by_opening_equity_when_positions_are_frozen(tmp_path):
    scenario = stock_scenario(tmp_path, imported=True)
    _, version = lock_stock(scenario, "imported")
    result = ok(validate_stock(scenario, version))
    report = _default_report({"store": Path(scenario["trusted"][1]), "opened": scenario["opened"]})
    candidate, benchmark = _performance(report.read_text(encoding="utf-8"))["sections"][0]["groups"][0]["series"]
    assert result["outcome"] == "passed"
    for item in (candidate, benchmark):
        assert item["method"] == "opening_equity"
        assert item["anchor"] == 1
        assert item["points"][0]["normalized"] == item["points"][0]["nav"] / 5100
