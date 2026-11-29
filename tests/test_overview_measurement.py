from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from cli_helpers import cli_env, repo_root


def test_measurement_manifest_is_reproducible_and_live_measurements_match(tmp_path: Path) -> None:
    script = repo_root() / "scripts" / "measure_overview.py"
    outputs = [tmp_path / name for name in ("first.json", "second.json", "measured.json")]
    for output, extra in zip(outputs, ([], [], ["--measure"]), strict=True):
        subprocess.run(
            [sys.executable, str(script), "--output", str(output), *extra],
            env=cli_env(), cwd=repo_root(), check=True, capture_output=True, text=True,
        )

    assert outputs[0].read_bytes() == outputs[1].read_bytes()
    assert outputs[0].read_bytes() == (
        repo_root() / "docs" / "acceptance" / "issue-97-overview-measurement.json"
    ).read_bytes()
    manifest = json.loads(outputs[0].read_text())
    measured = json.loads(outputs[2].read_text())
    assert [row["inputs"] for row in manifest["results"]] == [1, 5, 10]
    assert measured["conditions"]["python"]
    assert measured["conditions"]["platform"]
    for expected, actual in zip(manifest["results"], measured["results"], strict=True):
        assert actual["generation_seconds"] > 0
        assert actual["peak_traced_memory_bytes"] > 0
        assert {k: v for k, v in actual.items() if k not in {
            "generation_seconds", "peak_traced_memory_bytes"
        }} == expected

    manifest_path = repo_root() / "docs" / "acceptance" / "issue-97-overview-measurement.json"
    refused = subprocess.run(
        [sys.executable, str(script), "--measure", "--output", str(manifest_path)],
        env=cli_env(), cwd=repo_root(), capture_output=True, text=True,
    )
    assert refused.returncode != 0
    assert "must not overwrite" in refused.stderr
    assert manifest_path.read_bytes() == outputs[0].read_bytes()
