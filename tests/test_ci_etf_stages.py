"""Only invented time, bounded counters and synthetic subprocesses."""
import json
import os
import subprocess
import sys

import pytest
from cli_helpers import offline_env, src_path
from scripts import ci_etf_stages as stages
from scripts.ci_isolation_probe import NativeTiming


def test_nested_intervals_count_only_exclusive_elapsed():
    board = bytearray(stages.SIZE)
    recorder = stages.Recorder(board)
    recorder.enter("projection", 0)
    recorder.enter("integrity", 2_000_000)
    recorder.leave(5_000_000)
    recorder.leave(7_000_000)
    assert stages.snapshot(board) == {
        "active": None, "stages": {"projection": [1, 4], "integrity": [1, 3]},
    }


def test_dead_synthetic_child_keeps_completed_stages_and_original_timeout(tmp_path, capsys):
    from scripts import ci
    from test_ci_native_timeout import failed_junit

    exe = tmp_path / "prajna-discovery"
    env = offline_env(tmp_path, stage_observation=True)
    env["PYTHONPATH"] += os.pathsep + str(src_path())
    exe.write_text(f"#!{sys.executable}\nfrom prajna_core.registry.runner import inject_history\n"
                   "try: inject_history(None,None,None)\nexcept AttributeError: pass\n"
                   "import time\ntime.sleep(8)\n")
    exe.chmod(0o700)
    timing = NativeTiming()
    argv = [exe, "etf", "--workspace", "PRIVATE", "run"]
    with pytest.raises(subprocess.TimeoutExpired) as killed:
        timing.run(subprocess.run, (argv,), dict(env=env, timeout=2, capture_output=True))
    summary = timing.summary(killed.value)
    assert summary["budget_s"] == 2 and summary["exit"] == "timeout"
    stages_seen = summary["etf_stages"]
    assert stages_seen["stages"]["history"][0] == 1 and stages_seen["active"] is None
    assert "PRIVATE" not in json.dumps(stages_seen)
    path = tmp_path / "timeout.xml"
    failed_junit(path, json.dumps(summary))
    with pytest.raises(SystemExit) as blocked:
        ci.checked_cases(path, 1, "mac")
    err = capsys.readouterr().err
    assert blocked.value.code == 1 and "no coverage receipt" in err and "PRIVATE" not in err
    assert json.loads(err.split("native_timeout_v1=")[1])["etf_stages"] == stages_seen


@pytest.mark.parametrize("bad", [
    {"active": "private", "stages": {"candidate": [1, 20]}},
    {"active": None, "stages": {"account-name": [1, 20]}},
    {"active": None, "stages": {"candidate": [True, 10]}},
    {"active": None, "stages": {"candidate": [0, 10]}},
    {"active": None, "stages": {"candidate": [1, 1750], "history": [2, 1000]}},
    {"active": [], "stages": {"candidate": [1, 10]}},
    {"active": None, "stages": {"candidate": [1, "SECRET"]}},
    {"active": None, "stages": {"candidate": [1, 2]}, "unexpected": "SECRET"},
])
def test_junit_never_publishes_untrusted_stage_details(tmp_path, capsys, bad):
    from scripts import ci
    from test_ci_native_timeout import body, failed_junit

    path = tmp_path / "synthetic.xml"
    base = {**body(), "command": "etf_run", "cmd_wall_s": 2, "etf_stages": bad}
    failed_junit(path, json.dumps(base))
    with pytest.raises(SystemExit):
        ci.checked_cases(path, 1, "mac")
    stderr = capsys.readouterr().err
    assert "no coverage receipt" in stderr and "native_timeout_v1=" in stderr
    assert "etf_stages" not in stderr and "SECRET" not in stderr and "private" not in stderr


def test_pending_slot_never_replaces_committed_evidence():
    board = bytearray(stages.SIZE)
    recorder = stages.Recorder(board)
    recorder.enter("candidate", 0)
    recorder.enter("history", 4_000_000)
    report = stages.snapshot(board)
    assert report == {"active": "history", "stages": {"candidate": [1, 4], "history": [1, 0]}}
    previous = board[0]
    recorder.leave(7_000_000)
    board[0] = previous  # Model death between writing inactive slot and publishing it.
    assert stages.snapshot(board) == report


def test_no_channel_without_opt_in_or_if_existing_descriptor_policy():
    for kwargs in ({}, {"env": {stages.FLAG: "0"}}, {"env": {stages.FLAG: "1"}, "close_fds": True}):
        assert stages.channel(kwargs) is None


def test_operator_buckets_use_real_code_objects_not_similarly_named_functions(tmp_path):
    # Use tiny invented bodies for each semantic call site, not real data, strategy
    # workers, or persisted receipts. The startup monitor sees normal Python calls.
    exe = tmp_path / "prajna-discovery"
    exe.write_text(f"#!{sys.executable}\n" + """
import sys, time, types
def module(name, source):
    m = types.ModuleType("prajna_core." + name)
    sys.modules[m.__name__] = m
    exec(source, vars(m))
    return m
portfolio = module("data.etf_portfolio", "def _ledger(): pass\\ndef _prepare(): pass")
cycles = module("data.etf_research_cycles", "class NativeETFDiscovery:\\n def observations(self): pass\\n def checkpoint(self): pass")
reports = module("data.etf_research_reports", "def save(): pass\\ndef restore(): pass")
channel = module("registry.worker_protocol", "class ReplayChannel:\\n def exchange(self): pass")
history = module("data.etf_valuation", "class PortfolioPanel:\\n def decision_inputs(self): pass")
def _ledger(): raise AssertionError("synthetic negative control")
try: _ledger()
except AssertionError: pass
cycles.NativeETFDiscovery().observations()
cycles.NativeETFDiscovery().checkpoint()
portfolio._prepare()
for i in range(3): portfolio._ledger()
history.PortfolioPanel().decision_inputs()
channel.ReplayChannel().exchange()
reports.save()
reports.restore()
time.sleep(6)
""")
    exe.chmod(0o700)
    timing = NativeTiming()
    env = offline_env(tmp_path, stage_observation=True)
    with pytest.raises(subprocess.TimeoutExpired) as killed:
        timing.run(subprocess.run, ([exe, "etf", "run"],), dict(env=env, timeout=1, capture_output=True))
    hint = timing.summary(killed.value)
    assert stages.public(hint["etf_stages"], hint["cmd_wall_s"]) == hint["etf_stages"]
    assert {k: v[0] for k, v in hint["etf_stages"]["stages"].items()} == dict.fromkeys(stages.STAGES, 1)
