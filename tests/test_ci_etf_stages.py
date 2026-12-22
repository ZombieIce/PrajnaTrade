"""Only invented time, bounded counters and synthetic subprocesses."""
import json
import os
import selectors
import subprocess
import sys

import pytest
from cli_helpers import offline_env, src_path
from scripts import ci_etf_stages as stages
from scripts.ci_isolation_probe import NativeTiming


def timeout_after_fixture_ready(argv, *, timeout, capture_output, **kwargs):
    """Separate the invented child startup budget from its intentional post-ready timeout."""
    assert capture_output
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs) as child:
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(child.stdout, selectors.EVENT_READ)
                assert ready.select(30) and child.stdout.readline() == b"ready\n"
            child.communicate(timeout=timeout)
        finally:
            child.kill()
            child.communicate()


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


@pytest.mark.parametrize("action", ["run", "resume", "compare"])
def test_dead_synthetic_child_keeps_completed_stages_and_original_timeout(tmp_path, capsys, action):
    from scripts import ci
    from test_ci_native_timeout import failed_junit

    exe = tmp_path / "prajna-discovery"
    env = offline_env(tmp_path, stage_observation=True)
    env["PYTHONPATH"] += os.pathsep + str(src_path())
    exe.write_text(f"#!{sys.executable}\nfrom prajna_core.registry.runner import inject_history\n"
                   "try: inject_history(None,None,None)\nexcept AttributeError: pass\n"
                   "import time\nprint('ready', flush=True)\ntime.sleep(8)\n")
    exe.chmod(0o700)
    timing = NativeTiming()
    argv = [exe, "etf", "--workspace", "PRIVATE", action]
    with pytest.raises(subprocess.TimeoutExpired) as killed:
        timing.run(timeout_after_fixture_ready, (argv,), dict(env=env, timeout=2, capture_output=True))
    summary = timing.summary(killed.value)
    assert summary["budget_s"] == 2 and summary["exit"] == "timeout" and summary["command"] == "etf_" + action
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
print("ready", flush=True)
time.sleep(6)
""")
    exe.chmod(0o700)
    timing = NativeTiming()
    env = offline_env(tmp_path, stage_observation=True)
    with pytest.raises(subprocess.TimeoutExpired) as killed:
        timing.run(timeout_after_fixture_ready, ([exe, "etf", "run"],), dict(env=env, timeout=1, capture_output=True))
    hint = timing.summary(killed.value)
    assert stages.public(hint["etf_stages"], hint["cmd_wall_s"]) == hint["etf_stages"]
    assert {k: v[0] for k, v in hint["etf_stages"]["stages"].items()} == dict.fromkeys(
        ("legacy_projection", "input", "integrity", "history", "decision",
         "candidate", "monthly", "hold", "seal", "readback"), 1
    )


def test_success_evidence_is_scoped_to_three_operator_commands():
    import xml.etree.ElementTree as ET

    from scripts import ci
    from test_ci_native_timeout import body

    summary = {"etf_resume": {"commands": 1, "wall_ms": 120, "stages": {"readback": [1, 80]}}}
    node = ET.Element("testcase", name="SECRET")
    props = ET.SubElement(node, "properties")
    prop = ET.SubElement(props, "property", name="etf_completed_v1", value=json.dumps(summary))
    assert ci.completed_etf_totals([node, node]) == {"etf_resume": {"commands": 2, "wall_ms": 240, "stages": {"readback": [2, 160]}}}
    for invalid in ({"etf_run": body()}, {"SECRET": next(iter(summary.values()))},
                    {"etf_resume": {"commands": 1, "wall_ms": 20, "stages": {"readback": [1, 2000]}}}):
        prop.set("value", json.dumps(invalid))
        assert ci.completed_etf_totals([node]) == {}


def test_normal_processes_collect_separately_and_do_not_publish_failed_exits(tmp_path):
    exe = tmp_path / "prajna-discovery"
    env = offline_env(tmp_path, stage_observation=True)
    exe.write_text(f"#!{sys.executable}\n" + """
import sys, types
m = types.ModuleType("prajna_core.data.etf_research_reports")
sys.modules[m.__name__] = m
exec("def save(): pass\\ndef restore(): pass", vars(m))
if sys.argv[-1] == "run": m.save()
else: m.restore()
sys.exit(3 if sys.argv[-1] == "compare" else 0)
""")
    exe.chmod(0o700)
    timing = NativeTiming()
    for action in ("run", "resume", "compare"):
        result = timing.run(subprocess.run, ([exe, "etf", action],), dict(env=env, timeout=15))
        assert result.returncode == (3 if action == "compare" else 0)
    summary = stages.completed_rows(timing.completed)
    assert set(summary) == {"etf_run", "etf_resume"}
    for cmd, field in (("etf_run", "seal"), ("etf_resume", "readback")):
        assert summary[cmd]["commands"] == 1 and summary[cmd]["stages"][field][0] == 1


def test_layout_pin_cannot_label_another_preview_or_an_unconfirmed_read():
    from cli_helpers import PreviewLayoutHint

    hint = PreviewLayoutHint()
    a, b = "1" * 64, "2" * 64
    hint.remember({"preview_id": a, "data_layout": "frozen_columns"})
    assert hint.for_run(("--preview-id", a)) == {"PRAJNA_TEST_ETF_LAYOUT": "frozen_columns"}
    assert hint.for_run(("--preview-id", b)) == {}
    hint.remember({"preview_id": b, "data_layout": "private-name"})
    assert hint.for_run(("--preview-id", b)) == {}
    assert stages.reader_bucket("member_read", ["named_projection"], "private-name") == "member_unclassified"
    assert stages.reader_bucket("member_read", ["named_projection"], "frozen_columns") == "named_frozen_columns"
    assert stages.reader_bucket("member_read", ["named_projection"], "member_file") == "named_member_file"
    assert stages.reader_bucket("daily_read", ["legacy_projection"], "frozen_columns") == "legacy_daily"
    assert stages.reader_bucket("daily_read", ["named_projection"], None) == "named_daily"
    assert stages.reader_bucket("member_read", [], "member_file") == "member_unclassified"


@pytest.mark.parametrize(("layout", "expected"), [
    ("frozen_columns", "named_frozen_columns"), ("member_file", "named_member_file"),
    ("not-a-public-enum", "member_unclassified"),
])
def test_reader_classification_needs_actual_reader_entry(tmp_path, layout, expected):
    exe = tmp_path / "prajna-discovery"
    exe.write_text(f"#!{sys.executable}\n" + """
import sys, types
def mod(name, source):
    m = types.ModuleType("prajna_core." + name)
    sys.modules[m.__name__] = m
    exec(source, vars(m))
    return m
m = mod("data.etf_members", "def _read_member(): pass")
q = mod("data.etf_personal_dataset", "class PersonalDatasetView:\\n def portfolio_projection(self): cells()")
q.cells = m._read_member
q.PersonalDatasetView().portfolio_projection()
""")
    exe.chmod(0o700)
    env = offline_env(tmp_path, stage_observation=True)
    env["PRAJNA_TEST_ETF_LAYOUT"] = layout
    t = NativeTiming()
    t.run(subprocess.run, ([exe, "etf", "run"],), dict(env=env, check=True, capture_output=True))
    rows = t.completed["etf_run"]["stages"]
    assert {k: v[0] for k, v in rows.items()} == {"named_projection": 1, expected: 1}


def test_grant_checks_are_disjoint_not_added_again_to_their_parent():
    board = bytearray(stages.SIZE)
    r = stages.Recorder(board)
    r.enter("integrity", 0)
    r.enter("grant_permission", 1_000_000)
    r.enter("grant_record", 2_000_000)
    r.leave(5_000_000)
    r.enter("expiry", 6_000_000)
    r.leave(8_000_000)
    r.leave(9_000_000)
    r.leave(11_000_000)
    rows = stages.snapshot(board)["stages"]
    assert rows == {"integrity": [1, 3], "grant_permission": [1, 3], "grant_record": [1, 3], "expiry": [1, 2]}
