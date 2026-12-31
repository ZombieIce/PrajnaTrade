import json
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

import pytest

from prajna import worker


def test_no_backend_refuses_before_read(monkeypatch):
    monkeypatch.setattr(sys, "platform", "unsupported")
    with pytest.raises(RuntimeError, match="sandbox"):
        worker._isolate()


@pytest.fixture(scope="module")
def installed(tmp_path_factory):
    if command := os.environ.get("PRAJNA_BIN"):
        return Path(command).with_name("python")
    root = tmp_path_factory.mktemp("installed")
    venv.EnvBuilder(with_pip=False, symlinks=True).create(root)
    package = next(root.glob("lib/python*/site-packages")) / "prajna"
    package.mkdir()
    for name in ("factor.py", "worker.py"):
        shutil.copy(Path(worker.__file__).with_name(name), package)
    for name in ("contracts", "features", "market"):
        shutil.copytree(Path(worker.__file__).with_name(name), package / name,
                        ignore=shutil.ignore_patterns("__pycache__"))
    return root / "bin/python"


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox")
def test_installed_fixed_strategy(installed, tmp_path):
    script = """
from prajna.worker import decide
import json
print(json.dumps(decide({"A": [100, 103], "B": [100, 105]}, 1)))
"""
    result = subprocess.run([installed, "-I", "-B", "-c", script], cwd=tmp_path, env={},
                            check=True, capture_output=True, text=True, timeout=10)
    scores, target = json.loads(result.stdout)
    assert scores == pytest.approx({"A": .03, "B": .05})
    assert target == "B"


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox")
def test_canaries_denied(installed, tmp_path):
    script = """
from prajna.worker import _isolate
import socket
_isolate()
for path in ("main", "shared", "old-cache", "report", "other-slice"):
    for mode in ("rb", "ab"):
        try:
            with open(path, mode):
                raise AssertionError("file access")
        except PermissionError:
            pass
try:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        raise AssertionError("network access")
except PermissionError:
    pass
"""
    for name in ("main", "shared", "old-cache", "report", "other-slice"):
        (tmp_path / name).write_bytes(b"synthetic")
    for _ in range(2):
        subprocess.run([installed, "-I", "-B", "-c", script], cwd=tmp_path, env={}, check=True, timeout=10)


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox")
def test_fixed_definition_in_installed_worker(installed, tmp_path):
    script = """
from prajna.worker import decide
from prajna.features import definition
days = ["2025-01-02", "2025-01-03"]
spec = definition("reversal", 1)
panels = {"A": {"fields":{"close":[100,95]}, "available_at":{"close":[d+"T15:30:00+08:00" for d in days]}}}
scores, target = decide({}, factor=spec, sessions=days, panels=panels)
assert target == "A" and abs(scores["A"] - .05) < 1e-10
"""
    subprocess.run([installed, "-IB", "-c", script], cwd=tmp_path, env={}, check=True, timeout=10)
