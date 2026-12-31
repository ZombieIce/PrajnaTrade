"""Synthetic request/response and cleanup checks for the fixed strategy."""
import subprocess
import sys

import pytest
from test_rebuild_worker import installed as installed

from prajna import worker


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox")
def test_installed_session_one_process_and_only_current_window(installed, tmp_path):
    script = """
from prajna import worker
children = []
launch = worker.subprocess.Popen
def observe(*args, **kw):
    child = launch(*args, **kw)
    children.append(child)
    return child
worker.subprocess.Popen = observe
with worker.session() as decide:
    quotes = {"A": [100, 103], "B": [100, 105]}
    assert decide(quotes, 1)[1] == "B"
    assert len(children) == 1 and children[0].poll() is None
    quotes["A"][-1] = 110
    assert decide(quotes, 1)[1] == "A"
    assert decide(quotes, 1, "reversal")[1] == "B"
    assert decide({"C": [100] * 30000}, 1) == ({"C": 0}, "C")
assert len(children) == 1 and children[0].returncode == 0
"""
    subprocess.run([installed, "-IB", "-c", script], cwd=tmp_path, env={}, check=True, timeout=15)


@pytest.mark.parametrize(("script", "error"), [
    ("import time; time.sleep(30)", subprocess.TimeoutExpired),
    ("raise SystemExit(1)", RuntimeError),
])
def test_failed_exchange_reaps_child_before_caller_resumes(monkeypatch, script, error):
    children = []
    launch = subprocess.Popen

    def faulty(command, **options):
        child = launch([sys.executable, "-IB", "-c", script], **options)
        children.append(child)
        return child

    monkeypatch.setattr(worker.subprocess, "Popen", faulty)
    monkeypatch.setattr(worker, "_TIMEOUT", 0.5)
    with worker.session() as decide:
        with pytest.raises(error):
            decide({"A": [100] * 30000}, 1)
        assert len(children) == 1 and children[0].returncode is not None
        with pytest.raises(RuntimeError):
            decide({"A": [1, 2]}, 1)
