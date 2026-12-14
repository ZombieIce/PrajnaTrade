"""Offline tests of the trusted worker's refusal-only process protocol."""

import json
import os
import select
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from time import monotonic

import pytest

from prajna_core.registry import PluginExecutionError, RunnerLimits
from prajna_core.registry.worker_protocol import ReplayChannel, WorkerLimitExceeded

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src"
WORKER = SOURCE / "prajna_core/registry/_worker.py"
DENIAL = b'{"status":"isolation_unavailable"}\n'


@contextmanager
def child_process(args, cwd):
    with subprocess.Popen(
        [sys.executable, "-I", "-S", *args], cwd=cwd,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env={"LC_ALL": "C"}, close_fds=True,
    ) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)


def request(tmp_path, operation):
    """A missing synthetic sandbox library can only enter the denial path."""
    return json.dumps({
        "runtime": str(SOURCE),
        "operation": operation,
        "sandbox_library": str(tmp_path / "absent-synthetic-sandbox.dylib"),
        "cpu_seconds": 5,
        "output_bytes": 1024,
    })


def send(child, line):
    child.stdin.write(line + b"\n")
    child.stdin.flush()


def receive(child):
    ready, _, _ = select.select([child.stdout], [], [], 8)
    assert ready
    return os.read(child.stdout.fileno(), 1024)


@pytest.mark.parametrize("operation", ("replay", "factor"))
def test_streaming_denial_remains_observable_until_parent_closed(operation, tmp_path):
    with child_process([str(WORKER)], tmp_path) as child:
        send(child, request(tmp_path, operation).encode())
        assert receive(child) == DENIAL
        try:
            # The refusal frame is the barrier. Reaping before the trusted
            # parent can sample this PID would mask that already-known denial.
            with pytest.raises(subprocess.TimeoutExpired):
                child.wait(timeout=1)
        finally:
            # Normal parent disconnect must not leave an orphan behind.
            child.stdin.close()
            assert child.wait(timeout=5) == 0
        assert child.stdout.read() == child.stderr.read() == b""


@pytest.mark.parametrize("operation", ("probe", "normalize"))
def test_one_shot_denial_exits_even_with_input_pipe_open(operation, tmp_path):
    with child_process([str(WORKER)], tmp_path) as child:
        send(child, request(tmp_path, operation).encode())
        assert child.wait(timeout=5) == 0
        assert child.stdout.read() == DENIAL
        assert child.stderr.read() == b""


def test_streaming_denial_worker_stops_when_orchestrator_dies(tmp_path):
    # The referee sees the worker's real stdout directly. The only writer to
    # worker stdin is this simulated orchestrator and the kernel closes it
    # on exit, independent of application cleanup or a follow-up command.
    orchestrator = r'''
import os, subprocess, sys
p = subprocess.Popen([sys.executable, "-I", "-S", sys.argv[1]], stdin=subprocess.PIPE)
p.stdin.write(sys.argv[2].encode() + b"\n")
p.stdin.flush()
sys.stdin.buffer.read(1)
os._exit(0)
'''
    args = ["-c", orchestrator, str(WORKER), request(tmp_path, "replay")]
    with child_process(args, tmp_path) as parent:
        assert receive(parent) == DENIAL
        parent.stdin.close()
        assert parent.wait(timeout=5) == 0
        assert receive(parent) == b""
        assert parent.stderr.read() == b""


MACOS = pytest.mark.skipif(sys.platform != "darwin", reason="native resource accounting required")


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("frame", ('{"status":"ready"}', '{"status":"ok"}', '{"status":"unknown"}'))
def test_unaccountable_process_cannot_use_a_buffered_response(frame, tmp_path):
    with child_process(["-c", "import sys; print(sys.argv[1])", frame], tmp_path) as child:
        channel = ReplayChannel(child, RunnerLimits(), monotonic())
        assert child.wait(timeout=5) == 0
        with pytest.raises(PluginExecutionError, match="^worker_accounting_unavailable$"):
            channel.exchange({"operation": "replay"})


@pytest.mark.isolation
@MACOS
def test_accountable_process_with_malformed_frame_is_still_refused(tmp_path):
    emit = "import sys; sys.stdin.readline(); print('{', flush=True); sys.stdin.read()"
    with child_process(["-c", emit], tmp_path) as child:
        channel = ReplayChannel(child, RunnerLimits(init_seconds=5), monotonic())
        with pytest.raises(PluginExecutionError, match="^invalid_worker_response$"):
            channel.exchange({"operation": "replay"})


@pytest.mark.isolation
@MACOS
def test_accountable_process_without_frame_still_expires(tmp_path):
    stall = "import sys; sys.stdin.readline(); sys.stdin.read()"
    with child_process(["-c", stall], tmp_path) as child:
        channel = ReplayChannel(child, RunnerLimits(init_seconds=0.2), monotonic())
        with pytest.raises(WorkerLimitExceeded) as e:
            channel.exchange({"operation": "replay"})
        assert e.value.detail["stage"] == "initialization"
        assert e.value.detail["resource"] == "init_seconds"
