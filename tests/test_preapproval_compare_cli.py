"""Synthetic, operator-only pre-approval Discovery comparison."""

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from cli_helpers import agent_cli, cli, cli_env, ok, write_json
from test_experiment_cli import campaign_options, snapshot_file
from test_experiment_python import FakeExecutor
from test_formal_validation_cli import add_version, formal_scenario, legacy_scenario


@pytest.fixture
def successful_experiments(tmp_path: Path) -> tuple[Path, dict, list[dict]]:
    project = tmp_path / "project"
    snapshot = tmp_path / "synthetic-snapshot.json"
    snapshot_file(snapshot)
    project_info = ok(cli("project", "init", "--project", str(project)))
    campaign = ok(cli(*campaign_options(project, snapshot)))
    experiments = []
    for submission in ("first", "second"):
        request = write_json(tmp_path / f"{submission}.json", {
            "schema_version": 1,
            "campaign_id": campaign["campaign_id"],
            "submission_id": submission,
            "hypothesis": "Compare synthetic equal-weight runs.",
            "strategy": {"family": "equal_weight"},
            "parameters": {},
        })
        experiments.append(ok(cli(
            "experiment", "submit", "--project", str(project), "--input", str(request),
        )))
    return project, project_info, experiments


def compare_args(project: Path, experiment_ids: list[str], output: Path) -> list[str]:
    args = ["experiment", "compare", "--project", str(project), "--output", str(output)]
    for experiment_id in experiment_ids:
        args.extend(["--experiment-id", experiment_id])
    return args


@pytest.fixture
def cost_scenario(tmp_path: Path) -> tuple[Path, dict[str, dict[str, str]]]:
    project = tmp_path / "project"
    snapshot = tmp_path / "synthetic-snapshot.json"
    snapshot_file(snapshot)
    ok(cli("project", "init", "--project", str(project)))
    options = campaign_options(project, snapshot, attempts=3)
    ids: dict[str, dict[str, str]] = {}
    for label, fee, slippage in (("base", "5", "0"), ("stress", "20", "10")):
        campaign = ok(cli(*options, "--transaction-cost-bps", fee, "--slippage-bps", slippage))
        ids[label] = {}
        for name, strategy, parameters in (
            ("A", {"family": "equal_weight"}, {}),
            ("B", {"family": "momentum"}, {
                "lookback": 2, "top_k": 1, "cash_if_negative": False,
            }),
        ):
            request = write_json(tmp_path / f"{label}-{name}.json", {
                "schema_version": 1,
                "campaign_id": campaign["campaign_id"],
                "submission_id": f"{label}-{name}",
                "hypothesis": "Compare synthetic cost sensitivity.",
                "strategy": strategy,
                "parameters": parameters,
            })
            result = ok(cli(
                "experiment", "submit", "--project", str(project), "--input", str(request),
            ))
            assert result["status"] == "succeeded"
            ids[label][name] = result["experiment_id"]
    # Synthetic receipt values deliberately exercise a known reversal, including
    # the official negative max_drawdown convention.
    values = {
        ("base", "A"): (0.15, -0.05, 2.0),
        ("base", "B"): (0.10, -0.20, 1.0),
        ("stress", "A"): (0.02, -0.30, 0.4),
        ("stress", "B"): (0.06, -0.10, 0.8),
    }
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        for (label, name), (total_return, drawdown, sharpe) in values.items():
            experiment_id = ids[label][name]
            row = db.execute(
                "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
            ).fetchone()
            result = json.loads(row[0])
            run = result["discovery"]
            ending = 100_000 * (1 + total_return)
            run["ending_equity"] = ending
            run["equity_curve"][-1]["nav"] = ending
            run["metrics"].update(
                total_return=total_return, ending_equity=ending,
                max_drawdown=drawdown, sharpe=sharpe,
            )
            db.execute(
                "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
                (json.dumps(result), experiment_id),
            )
    return project, ids


@pytest.mark.parametrize("experiment_ids", [[], ["one"], ["one", "one"]])
def test_compare_is_operator_only_and_requires_distinct_experiments(
    tmp_path: Path, experiment_ids: list[str],
) -> None:
    operator_help = cli("experiment", "--help")
    agent_help = agent_cli("experiment", "--help")
    assert "compare" in operator_help.stdout
    assert "compare" not in agent_help.stdout

    project = tmp_path / "project"
    output = tmp_path / "comparison.json"
    args = compare_args(project, experiment_ids, output)

    denied = agent_cli(*args)
    assert denied.returncode != 0
    result = cli(*args)
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "rejected"
    assert not output.exists()
    assert not project.exists()


def test_successful_experiments_publish_compact_read_only_evidence(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path,
) -> None:
    project, project_info, experiments = successful_experiments
    database = project / ".prajnatrade" / "project.sqlite"
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    output = tmp_path / "comparison.json"
    args = compare_args(project, [item["experiment_id"] for item in experiments], output)

    written = ok(cli(*args, use_subprocess=True))
    report_bytes = output.read_bytes()
    report = json.loads(report_bytes)
    assert written["status"] == "written"
    assert report["kind"] == "preapproval_discovery_comparison"
    assert report["project_id"] == project_info["project_id"]
    assert {item["experiment_id"] for item in report["experiments"]} == {
        item["experiment_id"] for item in experiments
    }
    original_by_id = {item["experiment_id"]: item for item in experiments}
    for item in report["experiments"]:
        assert item["scope"] == "synthetic"
        assert item["baseline_status"] == "verified"
        assert item["vs_baseline"]["total_return"] == pytest.approx(0)
        assert item["trust"]["campaign_evaluation_hash_verified"] is True
        assert item["trust"]["project_campaign_membership"] is True
        assert item["trust"]["locked_or_trusted_cross_checked"] is False
        assert item["basis"]["execution_rules"]["signal"]["source"] == "sealed_partition.derived.value"
        assert item["basis"]["valuation_policy"] == item["basis"]["execution_rules"]["valuation"]
        original = original_by_id[item["experiment_id"]]
        assert item["fingerprints"]["campaign_evaluation_sha256"] == original["fingerprints"]["evaluation"]
        assert item["fingerprints"]["campaign_snapshot_sha256"] == original["fingerprints"]["snapshot"]
        assert item["basis"]["runtime_sha256"] == original["fingerprints"]["runtime_dependencies"]
    assert report["discovery_comparisons"][0]["comparable"] is True
    assert b"decision_records" not in report_bytes
    assert str(tmp_path).encode() not in report_bytes
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before

    ok(cli(*args, use_subprocess=True))
    assert output.read_bytes() == report_bytes


def test_cost_groups_rank_absolute_drawdown_and_report_strict_reversals(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    output = tmp_path / "cost-comparison.json"
    selected = [experiment for group in ids.values() for experiment in group.values()]
    ok(cli(*compare_args(project, selected, output)))
    report = json.loads(output.read_text())

    groups = {group["costs"]["transaction_cost_bps"]: group for group in report["cost_groups"]}
    base, stress = groups[5.0], groups[20.0]
    assert base["costs"]["slippage_bps"] == 0
    assert stress["costs"]["slippage_bps"] == 10
    for group, expected in ((base, ids["base"]), (stress, ids["stress"])):
        rows = group["rankings"]["abs_max_drawdown"]["rows"]
        assert [row["experiment_id"] for row in rows] == (
            [expected["A"], expected["B"]] if group is base else [expected["B"], expected["A"]]
        )
    assert [row["value"] for row in base["rankings"]["abs_max_drawdown"]["rows"]] == [0.05, 0.20]

    comparison = report["stress_comparisons"][0]
    assert comparison["base_cost_group_id"] == base["group_id"]
    assert comparison["stress_cost_group_id"] == stress["group_id"]
    assert {
        (pair["base_experiment_id"], pair["stress_experiment_id"])
        for pair in comparison["strict_pairs"]
    } == {(ids["base"]["A"], ids["stress"]["A"]), (ids["base"]["B"], ids["stress"]["B"])}
    for metric in ("total_return", "abs_max_drawdown", "sharpe", "excess_total_return"):
        reversal = next(item for item in comparison["ranking_reversals"] if item["metric"] == metric)
        assert reversal["flipped"] is True
    cross_cost = next(
        pair for pair in report["discovery_comparisons"]
        if set(pair["versions"]) == {ids["base"]["A"], ids["stress"]["A"]}
    )
    assert cross_cost["reason"] == "COST_MISMATCH"
    assert cross_cost["candidate_delta"] is None
    assert cross_cost["candidate_vs_baseline"] is None
    assert all(value["vs_baseline"] is not None for value in cross_cost["per_version"].values())


def test_strict_pairing_uses_historical_plugin_identity_not_current_workspace(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    snapshot = tmp_path / "synthetic-snapshot.json"
    snapshot_file(snapshot)
    ok(cli("project", "init", "--project", str(project)))
    options = campaign_options(project, snapshot, attempts=3)
    base = ok(cli(*options))
    stress = ok(cli(*options, "--transaction-cost-bps", "20", "--slippage-bps", "10"))
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    plugin = plugin_dir / "strategy.py"
    plugin.write_text(
        "from prajnatrade.data import CASH, ETF_SYMBOLS\n"
        "def make(parameters):\n"
        "    def strategy(history, state):\n"
        "        return {**{s: 0.0 for s in ETF_SYMBOLS}, CASH: 1.0}\n"
        "    return strategy\n",
        encoding="utf-8",
    )
    config = write_json(plugin_dir / "plugins.json", {
        "plugins": [{"family": "synthetic_plugin", "entrypoint": "strategy.py:make"}],
    })
    ok(cli("plugin", "register", "--project", str(project), "--plugin-config", str(config)))

    def submit(campaign_id: str, submission: str) -> dict:
        request = write_json(tmp_path / f"{submission}.json", {
            "schema_version": 1, "campaign_id": campaign_id, "submission_id": submission,
            "hypothesis": "Synthetic local plugin.", "strategy": {"family": "synthetic_plugin"},
            "parameters": {},
        })
        result = ok(cli("experiment", "submit", "--project", str(project), "--input", str(request)))
        assert result["status"] == "succeeded"
        return result

    first = submit(base["campaign_id"], "base-plugin")
    same = submit(stress["campaign_id"], "stress-same-plugin")
    plugin.write_text(plugin.read_text() + "\n# second frozen implementation\n", encoding="utf-8")
    ok(cli("plugin", "register", "--project", str(project), "--plugin-config", str(config)))
    changed = submit(stress["campaign_id"], "stress-changed-plugin")
    assert first["strategy"]["plugin"]["plugin_id"] == same["strategy"]["plugin"]["plugin_id"]
    assert first["strategy"]["plugin"]["plugin_id"] != changed["strategy"]["plugin"]["plugin_id"]

    # Reporting must use frozen identities, even if the current file cannot load.
    plugin.write_text("raise RuntimeError('must never execute during reporting')\n", encoding="utf-8")
    output = tmp_path / "plugin-comparison.json"

    def compare(other: dict) -> dict:
        ok(cli(*compare_args(project, [first["experiment_id"], other["experiment_id"]], output)))
        return json.loads(output.read_text())

    same_report = compare(same)
    assert len(same_report["stress_comparisons"][0]["strict_pairs"]) == 1
    changed_report = compare(changed)
    assert changed_report["stress_comparisons"][0]["strict_pairs"] == []
    assert {
        issue["reason"] for issue in changed_report["stress_comparisons"][0]["pairing_issues"]
    } == {"NO_STRICT_MATCH"}
    assert str(tmp_path) not in output.read_text()

    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        row = db.execute(
            "SELECT request_json FROM experiments WHERE experiment_id = ?", (first["experiment_id"],),
        ).fetchone()
        request = json.loads(row[0])
        del request["strategy"]["plugin"]["plugin_id"]
        db.execute(
            "UPDATE experiments SET request_json = ? WHERE experiment_id = ?",
            (json.dumps(request), first["experiment_id"]),
        )
    missing_report = compare(same)
    assert missing_report["stress_comparisons"][0]["strict_pairs"] == []
    assert any(
        issue["experiment_id"] == first["experiment_id"]
        and issue["reason"] == "MISSING_FROZEN_PLUGIN_IDENTITY"
        for issue in missing_report["stress_comparisons"][0]["pairing_issues"]
    )


def test_limited_baseline_evidence_cannot_enter_strict_cost_pairing(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    experiment_id = ids["base"]["A"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        row = db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()
        result = json.loads(row[0])
        del result["discovery"]["baseline_comparison"]["baseline"]["snapshot_id"]
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output = tmp_path / "limited.json"
    ok(cli(*compare_args(project, [experiment_id, ids["stress"]["A"]], output)))
    report = json.loads(output.read_text())
    limited = next(item for item in report["experiments"] if item["experiment_id"] == experiment_id)
    assert limited["baseline_status"] == "limited_evidence"
    assert "snapshot_id" in limited["unverified_dimensions"]
    assert limited["vs_baseline"] is not None
    comparison = report["stress_comparisons"][0]
    assert comparison["strict_pairs"] == []
    assert {"experiment_id": experiment_id, "reason": "BASELINE_NOT_VERIFIED"} in comparison["pairing_issues"]


@pytest.mark.parametrize("target", ["inside-project", "symlink", "hardlink", "same-output"])
def test_outputs_cannot_overwrite_inputs_or_alias_each_other(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path, target: str,
) -> None:
    project, _, experiments = successful_experiments
    database = project / ".prajnatrade" / "project.sqlite"
    original = hashlib.sha256(database.read_bytes()).hexdigest()
    output = tmp_path / "output.json"
    html: Path | None = None
    if target == "inside-project":
        output = project / "output.json"
    elif target == "symlink":
        output.symlink_to(database)
    elif target == "hardlink":
        output.hardlink_to(database)
    else:
        html = output
    args = compare_args(project, [item["experiment_id"] for item in experiments], output)
    if html is not None:
        args.extend(["--html", str(html)])

    failed = cli(*args)
    assert failed.returncode == 2
    error = json.loads(failed.stdout)["error"]["message"].lower()
    assert ("outside" if target == "inside-project" else
            "distinct" if target == "same-output" else "link") in error
    assert hashlib.sha256(database.read_bytes()).hexdigest() == original
    if target in {"inside-project", "same-output"}:
        assert not output.exists()


def test_offline_html_isolates_cost_groups_and_displays_derived_metrics(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    output = tmp_path / "comparison.json"
    html = tmp_path / "comparison.html"
    selected = [experiment for group in ids.values() for experiment in group.values()]
    args = [*compare_args(project, selected, output), "--html", str(html)]
    ok(cli(*args, use_subprocess=True))
    report = json.loads(output.read_text())
    page = html.read_text()

    panels = re.findall(r'<section class="cost-panel".*?</section>', page, re.DOTALL)
    assert len(panels) == 2
    for group in report["cost_groups"]:
        panel = next(part for part in panels if group["group_id"] in part)
        assert panel.count("<svg ") == 2
        assert 'data-series="Baseline' in panel
        nav_chart, drawdown_chart = re.findall(r"<svg .*?</svg>", panel, re.DOTALL)
        def colors(svg: str) -> dict[str, str]:
            return dict(re.findall(
                r'data-series="([^"]+)" points="[^"]*" fill="none" stroke="([^"]+)"', svg,
            ))
        assert colors(nav_chart) == colors(drawdown_chart)
        for experiment_id in group["experiment_ids"]:
            assert experiment_id in panel
        other_ids = set(selected) - set(group["experiment_ids"])
        assert not any(experiment_id in panel for experiment_id in other_ids)
    assert 'data-cost-target=' in page
    assert "<noscript>" in page
    for label in (
        "Annualized Return (derived)", "Calmar Ratio (derived)", "max_drawdown",
        "sharpe", "turnover", "fees_paid", "vs_baseline", "Ranking reversals",
    ):
        assert label in page
    assert "http://" not in page and "https://" not in page
    assert "decision_records" not in page
    assert str(tmp_path) not in page
    previous_json, previous_html = output.read_bytes(), html.read_bytes()
    ok(cli(*args, use_subprocess=True))
    assert output.read_bytes() == previous_json
    assert html.read_bytes() == previous_html


@pytest.mark.parametrize(
    "condition", ["missing", "failed", "running", "empty-result", "missing-table", "missing-freeze-table"],
)
def test_invalid_experiments_and_missing_schema_refuse_before_either_write(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path, condition: str,
) -> None:
    project, _, experiments = successful_experiments
    ids = [item["experiment_id"] for item in experiments]
    database = project / ".prajnatrade" / "project.sqlite"
    if condition == "missing":
        ids[0] = "unknown-experiment"
    else:
        with sqlite3.connect(database) as db:
            if condition == "missing-table":
                db.execute("DROP TABLE experiments")
            elif condition == "missing-freeze-table":
                db.execute("DROP TABLE frozen_candidates")
            elif condition == "empty-result":
                db.execute("UPDATE experiments SET result_json = NULL WHERE experiment_id = ?", (ids[0],))
            else:
                db.execute(
                    "UPDATE experiments SET status = ? WHERE experiment_id = ?", (condition, ids[0]),
                )
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    output = tmp_path / "out.json"
    html = tmp_path / "out.html"
    output.write_text("previous JSON", encoding="utf-8")
    html.write_text("previous HTML", encoding="utf-8")
    result = cli(*compare_args(project, ids, output), "--html", str(html))
    assert result.returncode == 2
    assert json.loads(result.stdout)["status"] == "rejected"
    assert output.read_text() == "previous JSON"
    assert html.read_text() == "previous HTML"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_nonempty_sqlite_logs_refuse_read_only_reporting(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path, suffix: str,
) -> None:
    project, _, experiments = successful_experiments
    database = project / ".prajnatrade" / "project.sqlite"
    Path(f"{database}{suffix}").write_bytes(b"synthetic active log")
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    output = tmp_path / "out.json"
    result = cli(*compare_args(project, [item["experiment_id"] for item in experiments], output))
    assert result.returncode == 2
    assert suffix[1:] in json.loads(result.stdout)["error"]["message"].lower()
    assert not output.exists()
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before


def test_second_atomic_write_failure_reports_the_published_json(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prajnatrade import report_io

    project, _, experiments = successful_experiments
    output = tmp_path / "out.json"
    html = tmp_path / "out.html"
    output.write_text("previous JSON", encoding="utf-8")
    html.write_text("previous HTML", encoding="utf-8")
    replace = report_io.os.replace

    def fail_html(source, destination):
        if Path(destination) == html:
            raise OSError("synthetic filesystem failure")
        return replace(source, destination)

    monkeypatch.setattr(report_io.os, "replace", fail_html)
    result = cli(
        *compare_args(project, [item["experiment_id"] for item in experiments], output),
        "--html", str(html),
    )
    assert result.returncode == 2
    message = json.loads(result.stdout)["error"]["message"]
    assert "Published" in message and str(output) in message and str(html) in message
    assert json.loads(output.read_text())["kind"] == "preapproval_discovery_comparison"
    assert html.read_text() == "previous HTML"
    assert not list(tmp_path.glob(".out.html.*.tmp"))


def test_first_atomic_write_failure_preserves_both_existing_outputs(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prajnatrade import report_io

    project, _, experiments = successful_experiments
    output, html = tmp_path / "out.json", tmp_path / "out.html"
    output.write_text("previous JSON", encoding="utf-8")
    html.write_text("previous HTML", encoding="utf-8")
    replace = report_io.os.replace

    def fail_json(source, destination):
        if Path(destination) == output:
            raise OSError("synthetic filesystem failure")
        return replace(source, destination)

    monkeypatch.setattr(report_io.os, "replace", fail_json)
    result = cli(
        *compare_args(project, [item["experiment_id"] for item in experiments], output),
        "--html", str(html),
    )
    assert result.returncode == 2
    assert "Published" not in json.loads(result.stdout)["error"]["message"]
    assert output.read_text() == "previous JSON"
    assert html.read_text() == "previous HTML"
    assert not list(tmp_path.glob(".out.json.*.tmp"))


def test_frozen_candidate_identity_is_cross_checked_without_overclaiming_result_integrity(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path,
) -> None:
    project, _, experiments = successful_experiments
    first = experiments[0]
    ok(cli(
        "candidate", "freeze", "--project", str(project), "--campaign-id", first["campaign_id"],
        "--submission-id", first["submission_id"], "--name", "Synthetic",
        "--conclusion", "Freeze the recorded strategy identity.",
    ))
    output = tmp_path / "trust.json"
    html = tmp_path / "trust.html"
    args = compare_args(project, [item["experiment_id"] for item in experiments], output)
    ok(cli(*args, "--html", str(html)))
    report = json.loads(output.read_text())
    checked = next(item for item in report["experiments"] if item["experiment_id"] == first["experiment_id"])
    unchecked = next(item for item in report["experiments"] if item["experiment_id"] != first["experiment_id"])
    assert checked["trust"]["locked_or_trusted_cross_checked"] is True
    assert "frozen_candidate" in checked["trust"]["cross_checked_records"]
    assert unchecked["trust"]["locked_or_trusted_cross_checked"] is False
    assert "do not prove earlier database immutability" in checked["trust"]["note"]
    assert "identity and configuration only" in checked["trust"]["cross_checked_scope"]
    page = html.read_text()
    assert "Campaign evaluation hash verified" in page
    assert "Project/Campaign membership" in page
    assert "Locked identity cross-check" in page
    assert first["experiment_id"] in page

    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        row = db.execute(
            "SELECT request_json FROM experiments WHERE experiment_id = ?", (first["experiment_id"],),
        ).fetchone()
        request = json.loads(row[0])
        request["hypothesis"] = "Changed after the candidate was frozen."
        db.execute(
            "UPDATE experiments SET request_json = ? WHERE experiment_id = ?",
            (json.dumps(request), first["experiment_id"]),
        )
    previous = output.read_bytes()
    failed = cli(*args)
    assert failed.returncode == 2
    assert "frozen" in json.loads(failed.stdout)["error"]["message"].lower()
    assert output.read_bytes() == previous


@pytest.mark.parametrize("tamper", ["experiment_hash", "history_policy"])
@pytest.mark.parametrize("protocol", ["legacy", "formal"])
def test_locked_research_submissions_are_cross_checked_without_validation_reads(
    tmp_path: Path, tamper: str, protocol: str,
) -> None:
    scenario = legacy_scenario(tmp_path) if protocol == "legacy" else formal_scenario(tmp_path)
    second = add_version(scenario)
    project = scenario["project"]
    database = project / ".prajnatrade" / "project.sqlite"
    ids = [scenario["experiment"]["experiment_id"], second["experiment"]["experiment_id"]]
    output = tmp_path / "locked-comparison.json"
    args = compare_args(project, ids, output)
    before = hashlib.sha256(database.read_bytes()).hexdigest()

    ok(cli(*args))
    report = json.loads(output.read_text())
    for experiment in report["experiments"]:
        assert experiment["trust"]["locked_or_trusted_cross_checked"] is True
        assert "research_loop_submission" in experiment["trust"]["cross_checked_records"]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT COUNT(*) FROM research_loop_validation_uses").fetchone()[0] == 0
        version_id = scenario["version"]["version_id"]
        row = db.execute(
            "SELECT submission_json FROM research_loop_submissions WHERE version_id = ?", (version_id,),
        ).fetchone()
        locked = json.loads(row[0])
        if tamper == "experiment_hash":
            locked["experiment_hash"] = "0" * 64
        else:
            locked["locked"]["history_policy"] = {"scoring_start": "1999-01-01"}
        db.execute(
            "UPDATE research_loop_submissions SET submission_json = ? WHERE version_id = ?",
            (json.dumps(locked), version_id),
        )
    previous = output.read_bytes()
    failed = cli(*args)
    assert failed.returncode == 2
    assert "locked" in json.loads(failed.stdout)["error"]["message"].lower()
    assert output.read_bytes() == previous


def test_compact_outputs_do_not_expose_source_or_host_paths(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path,
) -> None:
    project, _, experiments = successful_experiments
    experiment_id = experiments[0]["experiment_id"]
    source = "def decide(history, state):\n    return 'synthetic secret strategy source'\n"
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        row = db.execute(
            "SELECT request_json, result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()
        request, result = map(json.loads, row)
        request["strategy"] = {
            "family": "python", "source": source,
            "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "parameter_schema": {"type": "object"},
        }
        request["parameters"] = {
            "model": str(tmp_path / "private-model"),
            "notes": f"File is {tmp_path}/inputs.",
            "source": source,
            "decision_records": [{"reason": "synthetic nested decision"}],
        }
        strategy_identity = {
            "family": "python",
            "parameters": request["parameters"],
            "source_sha256": request["strategy"]["source_sha256"],
            "parameter_schema": request["strategy"]["parameter_schema"],
        }
        result["fingerprints"]["strategy_and_parameters"] = hashlib.sha256(json.dumps(
            {"strategy": strategy_identity, "runtime": result["fingerprints"]["runtime_dependencies"]},
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
        result["quarterly_summary"]["identity"]["strategy"] = {
            "family": "python", "parameters": request["parameters"],
        }
        result["quarterly_summary"]["identity"]["fingerprints"] = dict(result["fingerprints"])
        result["discovery"]["decision_records"] = [{
            "source": source, "file": str(tmp_path / "input"),
        }]
        expected_digest = hashlib.sha256(json.dumps(
            result, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
        ).encode()).hexdigest()
        db.execute(
            "UPDATE experiments SET request_json = ?, result_json = ? WHERE experiment_id = ?",
            (json.dumps(request), json.dumps(result), experiment_id),
        )
    output, html = tmp_path / "redacted.json", tmp_path / "redacted.html"
    ok(cli(
        *compare_args(project, [item["experiment_id"] for item in experiments], output),
        "--html", str(html),
    ))
    report = json.loads(output.read_text())
    projected = next(item for item in report["experiments"] if item["experiment_id"] == experiment_id)
    assert projected["fingerprints"]["result_normalized_sha256"] == expected_digest
    for text in (output.read_text(), html.read_text()):
        assert source not in text
        assert "synthetic secret strategy source" not in text
        assert "decision_records" not in text
        assert str(tmp_path) not in text


@pytest.mark.parametrize("dimension", ["decision_policy", "history_policy", "valuation_policy"])
@pytest.mark.parametrize("same_cost", [False, True])
def test_frozen_basis_changes_block_pairing_and_direct_comparison(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
    dimension: str, same_cost: bool,
) -> None:
    project, ids = cost_scenario
    experiment_id = ids["stress"]["A"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        campaign_id = db.execute(
            "SELECT campaign_id FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0]
        evaluation = json.loads(db.execute(
            "SELECT evaluation_json FROM campaigns WHERE campaign_id = ?", (campaign_id,),
        ).fetchone()[0])
        evaluation[dimension] = {"version": "synthetic-different-policy"}
        if same_cost:
            evaluation.update(transaction_cost_bps=5.0, slippage_bps=0.0)
        encoded = json.dumps(evaluation, sort_keys=True, separators=(",", ":"), allow_nan=False)
        evaluation_hash = hashlib.sha256(encoded.encode()).hexdigest()
        db.execute(
            "UPDATE campaigns SET evaluation_json = ?, evaluation_hash = ? WHERE campaign_id = ?",
            (encoded, evaluation_hash, campaign_id),
        )
        for selected_id in ids["stress"].values():
            result = json.loads(db.execute(
                "SELECT result_json FROM experiments WHERE experiment_id = ?", (selected_id,),
            ).fetchone()[0])
            result["fingerprints"]["evaluation"] = evaluation_hash
            result["quarterly_summary"]["identity"]["fingerprints"]["evaluation"] = evaluation_hash
            result["quarterly_summary"]["identity"]["evaluation_protocol"] = evaluation_hash
            db.execute(
                "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
                (json.dumps(result), selected_id),
            )
    output = tmp_path / "basis.json"
    ok(cli(*compare_args(project, [ids["base"]["A"], experiment_id], output)))
    report = json.loads(output.read_text())
    assert report["stress_comparisons"] == []
    comparison = report["discovery_comparisons"][0]
    assert comparison["comparable"] is False
    assert comparison["candidate_delta"] is None
    assert dimension in comparison["strict_basis_mismatches"]
    assert report["excluded_cost_comparisons"][0]["reason"] == "FROZEN_BASIS_MISMATCH"
    assert dimension in report["excluded_cost_comparisons"][0]["mismatched_dimensions"]


def test_conflicting_candidate_basis_is_not_ranked_or_plotted(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path,
) -> None:
    project, _, experiments = successful_experiments
    experiment_id = experiments[0]["experiment_id"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        result["discovery"]["snapshot_id"] = "different-snapshot"
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output, html = tmp_path / "conflict.json", tmp_path / "conflict.html"
    ok(cli(
        *compare_args(project, [item["experiment_id"] for item in experiments], output),
        "--html", str(html),
    ))
    report = json.loads(output.read_text())
    conflicting = next(item for item in report["experiments"] if item["experiment_id"] == experiment_id)
    assert conflicting["baseline_status"] == "conflict"
    group = next(group for group in report["cost_groups"] if experiment_id in group["experiment_ids"])
    for ranking in group["rankings"].values():
        assert experiment_id not in {row["experiment_id"] for row in ranking["rows"]}
        assert {"experiment_id": experiment_id, "reason": "BASELINE_CONFLICT"} in ranking["excluded"]
    assert f'data-series="Candidate {experiment_id}"' not in html.read_text()


def test_duplicate_matches_remain_ambiguous_across_baseline_evidence_variants(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        campaign_id = db.execute(
            "SELECT campaign_id FROM experiments WHERE experiment_id = ?", (ids["base"]["A"],),
        ).fetchone()[0]
    request = write_json(tmp_path / "duplicate.json", {
        "schema_version": 1, "campaign_id": campaign_id, "submission_id": "base-A-duplicate",
        "hypothesis": "A duplicate synthetic attempt.", "strategy": {"family": "equal_weight"},
        "parameters": {},
    })
    duplicate = ok(cli("experiment", "submit", "--project", str(project), "--input", str(request)))
    assert duplicate["status"] == "succeeded"
    with sqlite3.connect(database) as db:
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (duplicate["experiment_id"],),
        ).fetchone()[0])
        del result["discovery"]["baseline_comparison"]["baseline"]["snapshot_id"]
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), duplicate["experiment_id"]),
        )
    output = tmp_path / "ambiguous.json"
    selected = [experiment for group in ids.values() for experiment in group.values()]
    selected.append(duplicate["experiment_id"])
    ok(cli(*compare_args(project, selected, output)))
    report = json.loads(output.read_text())
    comparisons = report["stress_comparisons"]
    pairs = [pair for comparison in comparisons for pair in comparison["strict_pairs"]]
    assert all(pair["base_experiment_id"] != ids["base"]["A"] for pair in pairs)
    assert all(pair["base_experiment_id"] != duplicate["experiment_id"] for pair in pairs)
    issues = [issue for comparison in comparisons for issue in comparison["pairing_issues"]]
    assert {"experiment_id": ids["base"]["A"], "reason": "AMBIGUOUS_DUPLICATE"} in issues
    assert {"experiment_id": duplicate["experiment_id"], "reason": "BASELINE_NOT_VERIFIED"} in issues


def test_ties_and_missing_metrics_are_not_reported_as_reversals(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        for experiment_id, changes in (
            (ids["base"]["B"], {"total_return": 0.15}),
            (ids["stress"]["A"], {"sharpe": None, "max_drawdown": -0.05}),
        ):
            result = json.loads(db.execute(
                "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
            ).fetchone()[0])
            result["discovery"]["metrics"].update(changes)
            db.execute(
                "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
                (json.dumps(result), experiment_id),
            )
    output, html = tmp_path / "ties.json", tmp_path / "ties.html"
    selected = [experiment for group in ids.values() for experiment in group.values()]
    ok(cli(*compare_args(project, selected, output), "--html", str(html)))
    report = json.loads(output.read_text())
    base = next(group for group in report["cost_groups"] if group["costs"]["transaction_cost_bps"] == 5)
    tied = base["rankings"]["total_return"]["rows"]
    assert [row["rank"] for row in tied] == [1, 1]
    assert all(row["tied"] for row in tied)
    stress = next(group for group in report["cost_groups"] if group["costs"]["transaction_cost_bps"] == 20)
    assert stress["rankings"]["sharpe"]["missing"] == [ids["stress"]["A"]]
    reversals = {item["metric"]: item for item in report["stress_comparisons"][0]["ranking_reversals"]}
    assert reversals["total_return"]["flipped"] is None
    assert reversals["total_return"]["reason"] == "TIED_RANK"
    assert reversals["sharpe"]["flipped"] is None
    assert reversals["sharpe"]["reason"] == "METRIC_MISSING"
    assert reversals["abs_max_drawdown"]["flipped"] is False
    assert "TIED_RANK" in html.read_text() and "METRIC_MISSING" in html.read_text()


@pytest.mark.parametrize("record", ["runtime_fingerprint", "runtime_dependencies"])
def test_recorded_runtime_conflict_is_rejected_before_publication(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path, record: str,
) -> None:
    project, ids = cost_scenario
    experiment_id = ids["stress"]["A"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        if record == "runtime_fingerprint":
            result["fingerprints"]["runtime_dependencies"] = "0" * 64
        else:
            result["runtime_dependencies"]["python"] = "synthetic-other-runtime"
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output = tmp_path / "runtime-conflict.json"
    failed = cli(*compare_args(project, [ids["base"]["A"], experiment_id], output))
    assert failed.returncode == 2
    assert "runtime" in json.loads(failed.stdout)["error"]["message"].lower()
    assert not output.exists()


def test_large_receipts_are_projected_one_at_a_time_by_real_cli(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    database = project / ".prajnatrade" / "project.sqlite"
    selected = [experiment for group in ids.values() for experiment in group.values()]
    source = "synthetic strategy code that must not appear"
    decision_records = [
        {"index": index, "detail": "synthetic-" + "x" * 1024}
        for index in range(12_000)
    ]
    receipt_sizes = []
    with sqlite3.connect(database) as db:
        for experiment_id in selected:
            result = json.loads(db.execute(
                "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
            ).fetchone()[0])
            result["discovery"]["decision_records"] = decision_records
            result["strategy"] = {"source": source, "file": str(tmp_path / "secret")}
            encoded = json.dumps(result)
            receipt_sizes.append(len(encoded.encode()))
            db.execute(
                "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
                (encoded, experiment_id),
            )
    del decision_records, result, encoded
    with database.open("rb") as stream:
        before = hashlib.file_digest(stream, "sha256").hexdigest()

    measurement = (
        "import resource,sys\n"
        "from prajnatrade.cli import main\n"
        "code=main(sys.argv[1:])\n"
        "rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss\n"
        "rss=rss if sys.platform=='darwin' else rss*1024\n"
        "print('PEAK_RSS_BYTES='+str(rss),file=sys.stderr)\n"
        "raise SystemExit(code)\n"
    )

    def run(label: str, experiment_ids: list[str]) -> tuple[int, Path, Path]:
        output, html = tmp_path / f"{label}.json", tmp_path / f"{label}.html"
        args = [*compare_args(project, experiment_ids, output), "--html", str(html)]
        process = subprocess.run(
            [sys.executable, "-c", measurement, *args], env=cli_env(),
            text=True, capture_output=True, check=False, timeout=120,
        )
        assert process.returncode == 0, (process.stdout, process.stderr)
        assert json.loads(process.stdout)["status"] == "written"
        match = re.search(r"PEAK_RSS_BYTES=(\d+)", process.stderr)
        assert match is not None, process.stderr
        return int(match.group(1)), output, html

    two_rss, _, _ = run("two", [ids["base"]["A"], ids["stress"]["A"]])
    four_rss, output, html = run("four", selected)
    for path in (output, html):
        data = path.read_bytes()
        assert 0 < len(data) < 1_000_000
        assert b"decision_records" not in data
        assert source.encode() not in data
        assert str(tmp_path).encode() not in data
    assert min(receipt_sizes) > 10_000_000
    assert 0 < four_rss < 350 * 1024 * 1024
    assert four_rss < two_rss + 32 * 1024 * 1024
    with database.open("rb") as stream:
        assert hashlib.file_digest(stream, "sha256").hexdigest() == before
    print(
        f"preapproval measurement: input_bytes={sum(receipt_sizes)} "
        f"peak_rss_two={two_rss} peak_rss_four={four_rss} "
        f"json_bytes={output.stat().st_size} html_bytes={html.stat().st_size}"
    )


def test_container_python_pairing_binds_source_and_parameter_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prajnatrade import experiment

    project = tmp_path / "project"
    snapshot, store = tmp_path / "snapshot.json", tmp_path / "snapshot-store"
    snapshot_file(snapshot)
    ok(cli("project", "init", "--project", str(project)))
    sealed = ok(cli("snapshot", "seal", "--input", str(snapshot), "--store", str(store)))
    executor = FakeExecutor()
    monkeypatch.setattr(experiment, "executor_from_config", lambda config: executor)
    base = experiment.campaign_create(
        project, store, sealed["snapshot_id"], 2, 30, 100_000, 5, 0,
        strategy_executor="container", strategy_image="fake/issue27:test", executor=executor,
    )
    stress = experiment.campaign_create(
        project, store, sealed["snapshot_id"], 4, 30, 100_000, 20, 10,
        strategy_executor="container", strategy_image="fake/issue27:test", executor=executor,
    )
    source = "def strategy(history, state):\n    return {'CASH': 1.0}\n"
    schema = {
        "parameters": {
            "weight": {"type": "number", "default": 0.5, "min": 0, "max": 1, "step": 0.5},
        },
        "constraints": [],
    }

    def submit(campaign_id: str, name: str, code: str, specification: dict) -> dict:
        request = write_json(tmp_path / f"{name}.json", {
            "schema_version": 1, "campaign_id": campaign_id, "submission_id": name,
            "hypothesis": "Synthetic container strategy.",
            "strategy": {"family": "python", "source": code, "parameter_schema": specification},
            "parameters": {"weight": 0.5},
        })
        receipt = ok(cli("experiment", "submit", "--project", str(project), "--input", str(request)))
        assert receipt["status"] == "succeeded"
        return receipt

    first = submit(base["campaign_id"], "base-python", source, schema)
    same = submit(stress["campaign_id"], "same-python", source, schema)
    different_code = submit(stress["campaign_id"], "other-source", source + "# changed\n", schema)
    changed_schema = json.loads(json.dumps(schema))
    changed_schema["parameters"]["weight"]["max"] = 2
    different_schema = submit(stress["campaign_id"], "other-schema", source, changed_schema)
    executor.failure = AssertionError("reporting must not run a strategy")
    output = tmp_path / "python.json"

    def compare(other: dict) -> dict:
        ok(cli(*compare_args(project, [first["experiment_id"], other["experiment_id"]], output)))
        return json.loads(output.read_text())

    same_report = compare(same)
    assert len(same_report["stress_comparisons"][0]["strict_pairs"]) == 1
    first_identity = next(
        item["strategy_identity"] for item in same_report["experiments"]
        if item["experiment_id"] == first["experiment_id"]
    )
    assert first_identity["source_sha256"] == hashlib.sha256(source.encode()).hexdigest()
    expected_schema_hash = hashlib.sha256(json.dumps(
        schema, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    assert first_identity["parameter_schema_sha256"] == expected_schema_hash
    for changed in (different_code, different_schema):
        assert compare(changed)["stress_comparisons"][0]["strict_pairs"] == []
    assert source not in output.read_text()


def test_embedded_baseline_must_not_conflict_with_frozen_campaign_baseline(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    experiment_id = ids["base"]["A"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        result["discovery"]["baseline_comparison"]["baseline"]["metrics"]["total_return"] = 0.99
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output = tmp_path / "baseline-conflict.json"
    ok(cli(*compare_args(project, [experiment_id, ids["stress"]["A"]], output)))
    report = json.loads(output.read_text())
    invalid = next(item for item in report["experiments"] if item["experiment_id"] == experiment_id)
    assert invalid["baseline_status"] == "conflict"
    assert invalid["vs_baseline"] is None
    assert any("campaign" in warning.lower() for warning in invalid["basis_warnings"])
    assert report["stress_comparisons"][0]["strict_pairs"] == []
    entry = report["discovery_comparisons"][0]["per_version"][experiment_id]
    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None


def test_recorded_strategy_fingerprint_conflict_is_rejected(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path,
) -> None:
    project, _, experiments = successful_experiments
    experiment_id = experiments[0]["experiment_id"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        request = json.loads(db.execute(
            "SELECT request_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        request["parameters"] = {"unrecorded": 1}
        db.execute(
            "UPDATE experiments SET request_json = ? WHERE experiment_id = ?",
            (json.dumps(request), experiment_id),
        )
    output = tmp_path / "strategy-conflict.json"
    failed = cli(*compare_args(project, [item["experiment_id"] for item in experiments], output))
    assert failed.returncode == 2
    assert "strategy" in json.loads(failed.stdout)["error"]["message"].lower()
    assert not output.exists()


@pytest.mark.parametrize("record", ["request", "result", "baseline-comparison", "metrics", "curve"])
def test_malformed_recorded_evidence_is_cleanly_rejected(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path, record: str,
) -> None:
    project, _, experiments = successful_experiments
    experiment_id = experiments[0]["experiment_id"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        if record in {"request", "result"}:
            column = "request_json" if record == "request" else "result_json"
            db.execute(
                f"UPDATE experiments SET {column} = ? WHERE experiment_id = ?",
                ("[]", experiment_id),
            )
        else:
            result = json.loads(db.execute(
                "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
            ).fetchone()[0])
            if record == "baseline-comparison":
                result["discovery"]["baseline_comparison"] = ["malformed"]
            elif record == "metrics":
                result["discovery"]["metrics"] = ["malformed"]
            else:
                result["discovery"]["equity_curve"] = {"malformed": True}
            db.execute(
                "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
                (json.dumps(result), experiment_id),
            )
    output = tmp_path / "malformed.json"
    failed = cli(*compare_args(project, [item["experiment_id"] for item in experiments], output))
    assert failed.returncode == 2
    assert json.loads(failed.stdout)["status"] == "rejected"
    assert not output.exists()


def test_different_campaign_discovery_payloads_cannot_form_cost_pairs(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    experiment_id = ids["stress"]["A"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        campaign_id = db.execute(
            "SELECT campaign_id FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0]
        snapshot = json.loads(db.execute(
            "SELECT snapshot FROM campaigns WHERE campaign_id = ?", (campaign_id,),
        ).fetchone()[0])
        snapshot["derived"][0]["value"] += 1
        snapshot_bytes = json.dumps(snapshot).encode()
        snapshot_hash = hashlib.sha256(snapshot_bytes).hexdigest()
        db.execute(
            "UPDATE campaigns SET snapshot = ?, snapshot_hash = ? WHERE campaign_id = ?",
            (snapshot_bytes, snapshot_hash, campaign_id),
        )
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        result["fingerprints"]["snapshot"] = snapshot_hash
        result["quarterly_summary"]["identity"]["fingerprints"]["snapshot"] = snapshot_hash
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output = tmp_path / "snapshot-basis.json"
    ok(cli(*compare_args(project, [ids["base"]["A"], experiment_id], output)))
    report = json.loads(output.read_text())
    assert report["stress_comparisons"] == []
    assert "campaign_snapshot_hash" in report["discovery_comparisons"][0]["strict_basis_mismatches"]
    assert "campaign_snapshot_hash" in report["excluded_cost_comparisons"][0]["mismatched_dimensions"]


def test_drawdown_chart_starts_from_frozen_initial_cash(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path,
) -> None:
    project, _, experiments = successful_experiments
    experiment_id = experiments[0]["experiment_id"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        first_date = result["discovery"]["equity_curve"][0]["date"]
        result["discovery"]["equity_curve"][0]["nav"] = 95_000
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output, html = tmp_path / "drawdown.json", tmp_path / "drawdown.html"
    ok(cli(
        *compare_args(project, [item["experiment_id"] for item in experiments], output),
        "--html", str(html),
    ))
    details = html.read_text().split("<summary>Daily drawdown (derived)</summary>", 1)[1].split("</details>", 1)[0]
    section = re.search(
        rf"<h4>Candidate {re.escape(experiment_id)}</h4>(.*?)(?:<h4>|$)", details, re.DOTALL,
    )
    assert section is not None
    cells = re.findall(r"<td[^>]*>(.*?)</td>", section.group(1), re.DOTALL)
    assert cells[0] == first_date
    assert float(cells[1]) == pytest.approx(-0.05)


def test_many_candidates_have_visible_chart_legends(tmp_path: Path) -> None:
    project = tmp_path / "project"
    snapshot = tmp_path / "snapshot.json"
    snapshot_file(snapshot)
    ok(cli("project", "init", "--project", str(project)))
    campaign = ok(cli(*campaign_options(project, snapshot, attempts=6)))
    ids = []
    for index in range(6):
        request = write_json(tmp_path / f"request-{index}.json", {
            "schema_version": 1, "campaign_id": campaign["campaign_id"],
            "submission_id": f"candidate-{index}", "hypothesis": "Synthetic comparison.",
            "strategy": {"family": "equal_weight"}, "parameters": {},
        })
        receipt = ok(cli("experiment", "submit", "--project", str(project), "--input", str(request)))
        ids.append(receipt["experiment_id"])
    output, html = tmp_path / "many.json", tmp_path / "many.html"
    ok(cli(*compare_args(project, ids, output), "--html", str(html)))
    page = html.read_text()
    svg = re.search(r'<svg viewBox="0 0 (\d+) (\d+)".*?</svg>', page, re.DOTALL)
    assert svg is not None
    width, height = map(int, svg.group(1, 2))
    legends = re.findall(r'<text class="legend" x="([\d.]+)" y="([\d.]+)"', svg.group(), re.DOTALL)
    assert len(legends) == 7
    assert all(float(x) < width and float(y) < height for x, y in legends)
    # Full experiment IDs must not overlap adjacent legend columns.
    assert len({float(y) for _, y in legends}) == len(legends)


def test_cost_group_curves_break_at_valuation_gaps(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path,
) -> None:
    project, _, experiments = successful_experiments
    database = project / ".prajnatrade" / "project.sqlite"

    def gap(run: dict) -> None:
        run["equity_curve"][1]["nav"] = None
        run["metrics"].update(
            max_drawdown=None, valued_sessions=len(run["equity_curve"]) - 1, valuation_gaps=1,
        )

    with sqlite3.connect(database) as db:
        campaign_id = experiments[0]["campaign_id"]
        baseline = json.loads(db.execute(
            "SELECT baseline_json FROM campaigns WHERE campaign_id = ?", (campaign_id,),
        ).fetchone()[0])
        gap(baseline)
        db.execute(
            "UPDATE campaigns SET baseline_json = ? WHERE campaign_id = ?",
            (json.dumps(baseline), campaign_id),
        )
        for experiment in experiments:
            result = json.loads(db.execute(
                "SELECT result_json FROM experiments WHERE experiment_id = ?",
                (experiment["experiment_id"],),
            ).fetchone()[0])
            gap(result["discovery"])
            gap(result["discovery"]["baseline_comparison"]["baseline"])
            db.execute(
                "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
                (json.dumps(result), experiment["experiment_id"]),
            )
    output, html = tmp_path / "gaps.json", tmp_path / "gaps.html"
    ok(cli(
        *compare_args(project, [item["experiment_id"] for item in experiments], output),
        "--html", str(html),
    ))
    report = json.loads(output.read_text())
    assert all(item["baseline_status"] == "verified" for item in report["experiments"])
    svg = re.search(r'<svg .*?</svg>', html.read_text(), re.DOTALL)
    assert svg is not None
    for experiment in experiments:
        assert svg.group().count(f'data-series="Candidate {experiment["experiment_id"]}"') == 2
    assert svg.group().count('data-series="Baseline (same-cost)"') == 2


def test_same_cost_groups_with_different_evidence_are_visibly_distinct(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path,
) -> None:
    project, _, experiments = successful_experiments
    experiment_id = experiments[0]["experiment_id"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        del result["discovery"]["baseline_comparison"]["baseline"]["snapshot_id"]
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output, html = tmp_path / "distinct.json", tmp_path / "distinct.html"
    ok(cli(
        *compare_args(project, [item["experiment_id"] for item in experiments], output),
        "--html", str(html),
    ))
    report = json.loads(output.read_text())
    assert len(report["cost_groups"]) == 2
    buttons = re.findall(r'<button type="button" data-cost-target="[^"]+">(.*?)</button>', html.read_text())
    assert len(set(buttons)) == 2
    for group in report["cost_groups"]:
        assert group["basis"]["scope"] == "synthetic"
        assert group["group_id"][:8] in html.read_text()


def test_non_finite_representable_metrics_are_disclosed_as_unavailable(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    experiment_id = ids["stress"]["A"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        result["discovery"]["metrics"]["sharpe"] = 10 ** 400
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output, html = tmp_path / "large-number.json", tmp_path / "large-number.html"
    selected = [experiment for group in ids.values() for experiment in group.values()]
    ok(cli(*compare_args(project, selected, output), "--html", str(html)))
    report = json.loads(output.read_text())
    group = next(group for group in report["cost_groups"] if experiment_id in group["experiment_ids"])
    assert experiment_id in group["rankings"]["sharpe"]["missing"]
    assert any(
        entry["metric"] == "sharpe" and entry["reason"] == "METRIC_MISSING"
        for entry in report["stress_comparisons"][0]["ranking_reversals"]
    )


def test_recorded_experiment_identity_echo_must_match_project_membership(
    successful_experiments: tuple[Path, dict, list[dict]], tmp_path: Path,
) -> None:
    project, _, experiments = successful_experiments
    experiment_id = experiments[0]["experiment_id"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        result["quarterly_summary"]["identity"]["campaign_id"] = "different-campaign"
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output = tmp_path / "membership-conflict.json"
    failed = cli(*compare_args(project, [item["experiment_id"] for item in experiments], output))
    assert failed.returncode == 2
    assert "identity" in json.loads(failed.stdout)["error"]["message"].lower()
    assert not output.exists()


def test_verified_baseline_without_comparable_financial_metrics_cannot_pair_strictly(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    experiment_id = ids["base"]["A"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        metrics = result["discovery"]["baseline_comparison"]["baseline"]["metrics"]
        for key in ("total_return", "ending_equity", "max_drawdown", "sharpe", "turnover"):
            metrics.pop(key, None)
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output = tmp_path / "no-comparable-metric.json"
    ok(cli(*compare_args(project, [experiment_id, ids["stress"]["A"]], output)))
    report = json.loads(output.read_text())
    base = next(item for item in report["experiments"] if item["experiment_id"] == experiment_id)
    assert base["baseline_status"] == "verified"
    assert base["strict_ranking_eligible"] is False
    comparison = report["stress_comparisons"][0]
    assert comparison["strict_pairs"] == []
    assert {
        "experiment_id": experiment_id, "reason": "NO_COMPARABLE_FINANCIAL_METRIC",
    } in comparison["pairing_issues"]


def test_missing_history_declaration_is_not_treated_as_an_explicit_empty_declaration(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    experiment_id = ids["stress"]["A"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        row = db.execute(
            "SELECT request_json, result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()
        request, result = map(json.loads, row)
        request["strategy"]["history_requirements"] = []
        identity = {"family": "equal_weight", "parameters": {}, "history_requirements": []}
        fingerprint = hashlib.sha256(json.dumps(
            {"strategy": identity, "runtime": result["fingerprints"]["runtime_dependencies"]},
            sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
        result["fingerprints"]["strategy_and_parameters"] = fingerprint
        result["quarterly_summary"]["identity"]["fingerprints"]["strategy_and_parameters"] = fingerprint
        db.execute(
            "UPDATE experiments SET request_json = ?, result_json = ? WHERE experiment_id = ?",
            (json.dumps(request), json.dumps(result), experiment_id),
        )
    output = tmp_path / "history-identity.json"
    ok(cli(*compare_args(project, [ids["base"]["A"], experiment_id], output)))
    report = json.loads(output.read_text())
    assert report["stress_comparisons"][0]["strict_pairs"] == []
    assert any(
        issue["reason"] == "NO_STRICT_MATCH"
        for issue in report["stress_comparisons"][0]["pairing_issues"]
    )


def test_crossing_fee_and_slippage_changes_have_no_automatic_base_group(
    cost_scenario: tuple[Path, dict[str, dict[str, str]]], tmp_path: Path,
) -> None:
    project, ids = cost_scenario
    experiment_id = ids["base"]["A"]
    database = project / ".prajnatrade" / "project.sqlite"
    with sqlite3.connect(database) as db:
        campaign_id = db.execute(
            "SELECT campaign_id FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0]
        evaluation = json.loads(db.execute(
            "SELECT evaluation_json FROM campaigns WHERE campaign_id = ?", (campaign_id,),
        ).fetchone()[0])
        evaluation["slippage_bps"] = 20
        encoded = json.dumps(evaluation, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        db.execute(
            "UPDATE campaigns SET evaluation_json = ?, evaluation_hash = ? WHERE campaign_id = ?",
            (encoded, digest, campaign_id),
        )
        result = json.loads(db.execute(
            "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
        ).fetchone()[0])
        result["fingerprints"]["evaluation"] = digest
        result["quarterly_summary"]["identity"]["fingerprints"]["evaluation"] = digest
        result["quarterly_summary"]["identity"]["evaluation_protocol"] = digest
        db.execute(
            "UPDATE experiments SET result_json = ? WHERE experiment_id = ?",
            (json.dumps(result), experiment_id),
        )
    output = tmp_path / "ambiguous-cost.json"
    ok(cli(*compare_args(project, [experiment_id, ids["stress"]["A"]], output)))
    report = json.loads(output.read_text())
    assert report["stress_comparisons"] == []
    assert report["excluded_cost_comparisons"][0]["reason"] == "COST_DIRECTION_AMBIGUOUS"
