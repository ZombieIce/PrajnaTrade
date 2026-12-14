"""Synthetic engineering controls; not native macOS acceptance."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def suite(tmp_path):
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    (root / "tests").mkdir()
    for name in ("ci.py", "ci_isolation.py", "ci_isolation_probe.py"):
        source = ROOT / "scripts" / name
        if source.is_file():
            shutil.copyfile(source, root / "scripts" / name)
    (root / "pytest.ini").write_text("[pytest]\nmarkers =\n    isolation: isolation checks\n")
    (root / "tests" / "test_native.py").write_text(
        "import pytest\npytestmark = pytest.mark.isolation\n"
        "@pytest.mark.parametrize('value', ['canary-do-not-disclose'])\n"
        "def test_a(value):\n    assert value\n"
        "def test_b():\n    assert True\n"
        "def test_c():\n    assert True\n"
        "def test_d():\n    assert True\n"
    )
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(
        ["git", "-c", "user.name=CI", "-c", "user.email=ci@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "-qm", "synthetic engine"],
        cwd=root, check=True,
    )
    return root


def invoke(root, *args, expected=0):
    env = {name: value for name, value in os.environ.items() if not name.startswith((
        "CI_", "GITHUB_", "PYTEST_", "PYTHONPATH", "PYTHONHOME", "RUNNER_",
    ))}
    env.update(PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run(
        [sys.executable, "-I", "scripts/ci_isolation.py", *map(str, args)],
        cwd=root, env=env, capture_output=True, text=True, timeout=45,
    )
    assert (result.returncode == 0) == (expected == 0), result.stdout + result.stderr
    return result


def test_collection_is_independent_deterministic_and_redacted(suite):
    first = suite.parent / "first.json"
    second = suite.parent / "second.json"
    invoke(suite, "collect", first)
    invoke(suite, "collect", second)
    manifest = json.loads(first.read_text())
    assert first.read_bytes() == second.read_bytes()
    assert sorted(map(len, manifest["shards"])) == [2, 2]
    assigned = [ident for shard in manifest["shards"] for ident in shard]
    assert len(assigned) == len(set(assigned)) == len(manifest["inventory"]) == 4
    assert set(assigned) == set(manifest["inventory"])
    assert "canary-do-not-disclose" not in first.read_text()


def test_real_pytest_phases_and_shard_partition(suite):
    plan = suite.parent / "plan.json"
    receipts = [suite.parent / f"{arm}.json" for arm in ("single", "first", "second")]
    summary = suite.parent / "summary.json"
    invoke(suite, "collect", plan)
    for arm, receipt in zip(("full", "0", "1"), receipts, strict=True):
        invoke(suite, "run", plan, arm, receipt)
    invoke(suite, "compare", plan, *receipts, summary)
    result = json.loads(summary.read_text())
    assert result["matched"] == 4
    assert result["scope"] in {"local-macos", "local-engine"}
    assert len(result["slowest"]) == 4
    for item in result["slowest"]:
        assert set(item["phase_us"]) == {"setup", "call", "teardown"}
    assert "canary-do-not-disclose" not in summary.read_text()
    wrong = json.loads(receipts[2].read_text())
    wrong["identity"]["python"] = "different interpreter"
    bad = suite.parent / "wrong.json"
    bad.write_text(json.dumps(wrong))
    for last in (receipts[1], bad, suite.parent / "absent.json"):
        failure = suite.parent / "not-green.json"
        invoke(suite, "compare", plan, *receipts[:2], last, failure, expected=1)
        assert not failure.exists()
