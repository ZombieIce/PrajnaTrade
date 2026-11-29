#!/usr/bin/env python3
"""Measure the real offline overview CLI on large synthetic Discovery receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "src"))

from cli_helpers import ok, write_json  # noqa: E402
from test_discovery_split_cli import split_campaign  # noqa: E402
from test_formal_validation_cli import add_version, formal_scenario, validate_version_id  # noqa: E402
from test_research_loop_cli import trending_snapshot  # noqa: E402
from test_version_review_cli import approve_version, calendar_file, observation_input  # noqa: E402

from prajnatrade.decision_window import AFTER_CLOSE_COMMON_POLICY, normalize_decision_policy  # noqa: E402
from prajnatrade.shadow import Ledger  # noqa: E402

COUNTS = (1, 5, 10)
OBSERVATIONS_PER_DECISION = 30_000


def _fixture(root: Path) -> tuple[dict, list[str], list[int]]:
    policy = normalize_decision_policy(AFTER_CLOSE_COMMON_POLICY)
    campaign = split_campaign(
        root, trending_snapshot(15), attempts=12, max_seconds=600, decision_policy=policy,
    )
    scenario = formal_scenario(root, limit=10, frozen_campaign=campaign)
    calendar, _ = calendar_file(root)
    observation = write_json(root / "measurement-observation.json", observation_input())
    releases = []
    experiment_ids = []
    for index in range(10):
        version = (
            {"version": scenario["version"], "experiment": scenario["experiment"]}
            if index == 0 else add_version(scenario, submission_id=f"measure-{index:02d}")
        )
        version_id = version["version"]["version_id"]
        receipt = ok(validate_version_id(scenario, version_id))
        if receipt["outcome"] != "passed":
            raise RuntimeError(f"Synthetic validation failed: {receipt['outcome']}")
        approval = ok(approve_version(
            scenario["project"], scenario["store"], scenario["opened"]["round_id"],
            version_id, calendar, observation,
        ))
        releases.append(approval["tracking"]["release_id"])
        experiment_ids.append(version["experiment"]["experiment_id"])

    # Enlarge only existing decision observation lists in this disposable synthetic
    # database, without adding receipt fields or changing any production writer.
    database = scenario["project"] / ".prajnatrade" / "project.sqlite"
    sizes = []
    with sqlite3.connect(database) as db:
        for experiment_id in experiment_ids:
            raw = db.execute(
                "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,)
            ).fetchone()[0]
            result = json.loads(raw)
            runs = [result["discovery"], result["discovery"]["baseline_comparison"]["baseline"]]
            for run in runs:
                decisions = run.get("decision_records") or []
                if not decisions:
                    raise RuntimeError("Synthetic policy did not produce decision records")
                for decision in decisions:
                    decision["observation_dates"] = ["2024-01-01"] * OBSERVATIONS_PER_DECISION
            encoded = json.dumps(result, separators=(",", ":"), allow_nan=False)
            db.execute("UPDATE experiments SET result_json = ? WHERE experiment_id = ?", (encoded, experiment_id))
            sizes.append(len(encoded.encode()))
    ledger = root / "ledger"
    Ledger(ledger).close()
    scenario["ledger"] = ledger
    scenario["feed"] = root / "unused-feed.json"
    return scenario, releases, sizes


def _input_hashes(scenario: dict) -> dict[str, str]:
    result = {}
    for name in ("project", "store", "ledger"):
        root = scenario[name]
        for path in sorted(root.rglob("*")):
            if path.is_file():
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                result[f"{name}/{path.relative_to(root)}"] = digest.hexdigest()
    return result


def _run_cli(command: list[str], log: Path) -> tuple[float, int]:
    start = time.perf_counter()
    with log.open("wb") as stream:
        process = subprocess.Popen(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT)
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
    elapsed = time.perf_counter() - start
    if process.returncode:
        raise RuntimeError(f"Overview CLI failed: {log.read_text()}")
    peak = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    return elapsed, peak


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path, help="new, empty fixture directory")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    root = args.work_dir.resolve()
    if root.exists() and any(root.iterdir()):
        parser.error("--work-dir must be new or empty")
    root.mkdir(parents=True, exist_ok=True)
    if args.output.resolve().is_relative_to(root):
        parser.error("--output must be outside the fixture directory")
    os.environ["TMPDIR"] = str(root)
    tempfile.tempdir = str(root)
    scenario, releases, sizes = _fixture(root)
    before = _input_hashes(scenario)
    rows = []
    for count in COUNTS:
        output, html, log = (root / f"overview-{count}{suffix}" for suffix in (".json", ".html", ".log"))
        command = [
            sys.executable, "-m", "prajnatrade", "release", "overview",
            "--project", str(scenario["project"]), "--store", str(scenario["store"]),
            "--ledger", str(scenario["ledger"]), "--data", str(scenario["feed"]),
            "--output", str(output), "--html", str(html),
        ]
        for release_id in releases[:count]:
            command.extend(("--release-id", release_id))
        elapsed, peak = _run_cli(command, log)
        first_json, first_html = output.read_bytes(), html.read_bytes()
        _run_cli(command, log)
        identical = first_json == output.read_bytes() and first_html == html.read_bytes()
        unchanged = before == _input_hashes(scenario)
        if not identical or not unchanged or len(first_json) >= 10_000_000:
            raise RuntimeError("Overview determinism, read-only, or output bound failed")
        if str(root).encode() in first_json or str(root).encode() in first_html:
            raise RuntimeError("Overview exposed a local fixture path")
        if any(marker in content for marker in (b"decision_records", b"observation_dates")
               for content in (first_json, first_html)):
            raise RuntimeError("Overview included verbose Discovery decisions")
        rows.append({
            "inputs": count,
            "receipt_bytes_each_min": min(sizes[:count]),
            "receipt_bytes_each_max": max(sizes[:count]),
            "input_bytes_total": sum(sizes[:count]),
            "json_output_bytes": len(first_json),
            "html_output_bytes": len(first_html),
            "json_sha256": hashlib.sha256(first_json).hexdigest(),
            "html_sha256": hashlib.sha256(first_html).hexdigest(),
            "elapsed_seconds": round(elapsed, 6),
            "peak_rss_bytes": peak,
            "repeat_outputs_identical": identical,
            "inputs_unchanged": unchanged,
        })
    result = {
        "schema_version": 1,
        "conditions": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "processor": platform.processor(),
            "cpu_count": os.cpu_count(),
            "measurement": "one real operator CLI process per count, including startup and atomic JSON/HTML writes",
            "peak_memory": "wait4 ru_maxrss for the measured process; bytes on macOS, KiB converted to bytes on Linux",
            "input": "existing synthetic result_json records, with 30000 observation dates per decision in candidate and baseline",
            "preparation": "fixtures prepared before timing; zero committed Shadow days",
        },
        "results": rows,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
