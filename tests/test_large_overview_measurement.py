from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from cli_helpers import cli_env, repo_root


def test_large_receipt_cli_measurement_is_bounded_and_reproducible(tmp_path: Path) -> None:
    output = tmp_path / "measurement.json"
    subprocess.run(
        [
            sys.executable, str(repo_root() / "scripts" / "measure_large_overview.py"),
            "--work-dir", str(tmp_path / "fixture"), "--output", str(output),
        ],
        env=cli_env(), cwd=repo_root(), check=True, capture_output=True, text=True,
    )
    result = json.loads(output.read_text())
    assert [row["inputs"] for row in result["results"]] == [1, 5, 10]
    for row in result["results"]:
        assert row["receipt_bytes_each_min"] > 1_000_000
        assert row["input_bytes_total"] >= row["inputs"] * 1_000_000
        assert 0 < row["json_output_bytes"] < 10_000_000
        assert row["html_output_bytes"] > 0
        assert row["elapsed_seconds"] > 0
        assert row["peak_rss_bytes"] > 0
        assert row["repeat_outputs_identical"] is True
        assert row["inputs_unchanged"] is True
