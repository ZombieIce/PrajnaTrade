"""Isolated reproduction only, never integrate."""
import os
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import ci  # noqa: E402

case = "tests/test_v2_universe.py::test_bounded_rank_cannot_bypass_frozen_missing_policy"


def run(_):
    with tempfile.TemporaryDirectory() as root:
        try:
            result = subprocess.run(
                [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-q", case],
                env={**os.environ, "TMPDIR": root, "PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1"},
                capture_output=True, timeout=90,
            )
        except subprocess.TimeoutExpired:
            return "deadline"
        data = result.stdout + result.stderr
        if result.returncode == 0 and b"1 passed" in data:
            return "passed"
        if b"terminate called" in data:
            return "runtime_termination"
        if b"TimeoutExpired" in data:
            return "child_timeout"
        if b"returncode" in data:
            return "cli_status"
        if b"AssertionError" in data:
            return "assertion"
        return "other"


if __name__ == "__main__":
    fingerprint = ci.evidence("ml4t")
    print("environment", fingerprint["packages_sha256"], flush=True)
    with ThreadPoolExecutor(4) as pool:
        outcomes = Counter(pool.map(run, range(100)))
    print("outcomes", dict(outcomes), flush=True)
    sys.exit(int(outcomes["passed"] != 100))
