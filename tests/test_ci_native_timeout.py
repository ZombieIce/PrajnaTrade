"""The Mac timeout hint is a bounded projection, never a success receipt."""
import json
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from scripts import ci


def test_subcommand_observer_preserves_timeout_and_does_not_record_arguments():
    from scripts.ci_isolation_probe import NativeTiming

    cmd = [Path("/OWNER/SECRET_PATH/prajna-discovery"), "etf", "--workspace", "SECRET_OWNER_PATH", "run", "--strategy", "SECRET_STRATEGY"]
    exc = subprocess.TimeoutExpired(cmd, 60, output=b"SECRET_PAYLOAD")

    def expired(*args, **kwargs):
        assert args == (cmd,) and kwargs == {"timeout": 60, "check": False}
        raise exc

    timing = NativeTiming()
    with pytest.raises(subprocess.TimeoutExpired) as raised:
        timing.run(expired, (cmd,), {"timeout": 60, "check": False})
    assert raised.value is exc
    report = timing.summary(exc)
    assert report["command"] == "etf_run" and report["budget_s"] == 60
    assert report["exit"] == "timeout" and "strategy" in report["phase_wall_s"]
    assert "SECRET" not in json.dumps(report)


def test_unknown_shell_and_thread_timeouts_do_not_gain_a_product_identity():
    from scripts.ci_isolation_probe import NativeTiming

    for exc in (TimeoutError("SECRET_FULL_LOG"), subprocess.TimeoutExpired("SECRET_SHELL", float("nan"))):
        report = NativeTiming().summary(exc)
        assert report["command"] == "unknown" and report["budget_s"] is None
        assert report["phase_wall_s"] == {}
        assert "SECRET" not in json.dumps(report)


def failed_junit(path, payload):
    root = ET.Element("testsuites")
    case = ET.SubElement(ET.SubElement(root, "testsuite"), "testcase", classname="SECRET_CASE", name="SECRET_NAME")
    props = ET.SubElement(case, "properties")
    ET.SubElement(props, "property", name="native_timeout_v1", value=payload)
    ET.SubElement(case, "failure", message="subprocess.TimeoutExpired: SECRET_ARG and /SECRET_PATH")
    ET.SubElement(case, "system-err").text = "SECRET_LOG"
    ET.ElementTree(root).write(path)


def body():
    return dict(command="etf_run", budget_s=60, exit="timeout", wall_s=74, cpu_s=52, cmd_wall_s=60, interval_cpu_s=40, phase_wall_s={"strategy": 60})


@pytest.mark.parametrize("mutate", [
    lambda b: b.update(command="SECRET_ARG"),
    lambda b: b.update(budget_s=True),
    lambda b: b.update(cpu_s=10**20),
    lambda b: b.update(wall_s=-1),
    lambda b: b.update(exit="SECRET_EXIT"),
    lambda b: b.update(phase_wall_s={"SECRET_PATH": 11}),
    lambda b: b.update(phase_wall_s={"strategy": float("inf")}),
    lambda b: b.update(argv=["SECRET_ARG"]),
])
def test_invalid_facts_never_emit_a_partial_trace(tmp_path, capsys, mutate):
    summary = body()
    mutate(summary)
    path = tmp_path / "report.xml"
    failed_junit(path, json.dumps(summary))
    with pytest.raises(SystemExit) as denied:
        ci.checked_cases(path, 1, "mac")
    output = capsys.readouterr().err
    assert denied.value.code == 1 and "no coverage receipt" in output
    assert "native_timeout_v1=" not in output and "SECRET" not in output


def test_valid_mac_timeout_is_redacted_and_still_refuses_coverage(tmp_path, capsys):
    path = tmp_path / "report.xml"
    failed_junit(path, json.dumps(body()))
    for code, lane, emits in ((1, "mac", True), (1, "fast", False), (0, "mac", False)):
        with pytest.raises(SystemExit) as denied:
            ci.checked_cases(path, code, lane)
        output = capsys.readouterr().err
        assert denied.value.code == 1 and "no coverage receipt" in output
        assert "SECRET" not in output and ("native_timeout_v1=" in output) is emits
        if emits:
            assert json.loads(output.split("native_timeout_v1=")[-1]) == body()


@pytest.mark.parametrize("broken_summary", (False, True))
def test_native_worker_forwards_only_bounded_hint_through_junit(tmp_path, capsys, broken_summary):
    """Exercise the real xdist → JUnit → checked_cases path with invented CLI inputs only."""
    import os
    import sys

    root = Path(__file__).resolve().parents[1]
    program = tmp_path / "prajna-discovery"
    program.write_text(f"#!{sys.executable}\nimport sys,time\nif sys.argv[4] == 'run': time.sleep(4)\n")
    program.chmod(0o700)
    case = tmp_path / "test_synthetic.py"
    case.write_text(
        "from pathlib import Path\nfrom cli_helpers import observed_run\n"
        "from scripts.ci_isolation_probe import NativeTiming\n"
        "def broken(*args): raise OSError('SECRET_CLOCK')\n"
        "def test_private_canary(monkeypatch):\n"
        f"    if {broken_summary}: monkeypatch.setattr(NativeTiming, 'summary', broken)\n"
        "    cmd = Path(__file__).with_name('prajna-discovery')\n"
        "    observed_run([cmd, 'etf', '--workspace', 'SECRET_OWNER_PATH', 'resume'], timeout=10, check=True)\n"
        "    observed_run([cmd, 'etf', '--workspace', 'SECRET_OWNER_PATH', 'run', 'SECRET_TOKEN'], timeout=1, check=True)\n"
    )
    junit = tmp_path / "local.xml"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-n", "1", "-p", "scripts.ci_isolation_probe",
         f"--isolation-observer={tmp_path / 'obs.json'}", f"--junitxml={junit}", str(case)],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (root, root / "tests")))},
        capture_output=True, timeout=40,
    )
    assert result.returncode == 1
    with pytest.raises(SystemExit) as denied:
        ci.checked_cases(junit, result.returncode, "mac")
    output = capsys.readouterr().err
    assert denied.value.code == 1 and "no coverage receipt" in output
    assert "category=timeout stage=call" in output and "SECRET" not in output and str(tmp_path) not in output
    if broken_summary:
        assert "native_timeout_v1=" not in output
        return
    assert "native_timeout_v1=" in output
    report = json.loads(output.split("native_timeout_v1=")[-1])
    assert report["command"] == "etf_run" and report["budget_s"] == 1
    assert set(report["phase_wall_s"]) == {"readback", "strategy"}
    assert report["wall_s"] >= 1 and report["cpu_s"] >= 0
    assert report["cmd_wall_s"] >= 1 and report["interval_cpu_s"] >= 0


@pytest.mark.parametrize(("command", "kind"), [
    (["/tmp/SYNTHETIC/prajna-setup", "init", "PRIVATE"], "setup_init"),
    (["python3.12", "-m", "prajna_core.workspace", "verify"], "setup_verify"),
    (["prajna-data", "etf-history", "PRIVATE"], "etf_history"),
    (["prajna-data", "etf-dataset", "PRIVATE"], "etf_dataset"),
    (["prajna-discovery", "etf", "preview", "PRIVATE"], "etf_preview"),
    (["prajna-discovery", "etf", "compare", "PRIVATE"], "etf_compare"),
    (["prajna-discovery", "etf", "--workspace", "SECRET", "preview"], "etf_preview"),
    (["prajna-discovery", "etf", "--workspace", "run", "compare"], "etf_compare"),
    (["prajna-discovery", "etf", "--workspace", "run"], "unknown"),
    (["prajna-discovery", "etf", "--workspace=SECRET", "run"], "unknown"),
    (["prajna-discovery", "etf", "--workspace", "SECRET", "--other", "run"], "unknown"),
    (["sh", "-c", "prajna-discovery etf run PRIVATE"], "unknown"),
    (["python", "-c", "exec(PRIVATE)", "etf", "run"], "unknown"),
    (["prajna-discovery", "etf", "PRIVATE", "run"], "unknown"),
])
def test_only_fixed_command_positions_are_classified(command, kind):
    from scripts.ci_isolation_probe import command_kind

    assert command_kind(command) == kind


def test_missing_junit_still_denies_without_hint(tmp_path, capsys):
    with pytest.raises(SystemExit) as denied:
        ci.checked_cases(tmp_path / "missing", 0, "mac")
    output = capsys.readouterr().err
    assert denied.value.code == 1 and "no coverage receipt" in output and "native_timeout_v1" not in output


def test_duplicate_json_and_unrelated_exception_are_not_timeout_evidence(tmp_path, capsys):
    path = tmp_path / "failure.xml"
    failed_junit(path, json.dumps(body()).replace('"etf_run"', '"SECRET", "command": "etf_run"'))
    with pytest.raises(SystemExit):
        ci.checked_cases(path, 1, "mac")
    assert "native_timeout_v1=" not in capsys.readouterr().err
    failed_junit(path, json.dumps(body()))
    doc = ET.parse(path)
    doc.find(".//failure").set("message", "ValueError: SECRET_ETF_TIMEOUT")
    doc.write(path)
    with pytest.raises(SystemExit):
        ci.checked_cases(path, 1, "mac")
    output = capsys.readouterr().err
    assert "SECRET" not in output and "native_timeout_v1=" not in output


@pytest.mark.parametrize("metric", ["cpu", "monotonic"])
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("outcome", ["return", "exception", "timeout"])
def test_optional_sampling_failure_never_changes_execution(monkeypatch, when, outcome, metric):
    from types import SimpleNamespace

    from scripts import ci_isolation_probe as probe

    timing = probe.NativeTiming()
    calls = []
    cmd = ["prajna-discovery", "etf", "--workspace", "SECRET", "run"]
    result = object()
    exc = subprocess.TimeoutExpired(cmd, 5) if outcome == "timeout" else ValueError("ORIGINAL")

    def failed_clock():
        if bool(calls) == (when == "after"):
            raise OSError("SECRET_CLOCK")
        return 0.0

    def original(*args, **kwargs):
        calls.append(1)
        if outcome != "return":
            raise exc
        return result

    if metric == "cpu":
        monkeypatch.setattr(probe, "cpu", failed_clock)
    else:
        monkeypatch.setattr(probe, "time", SimpleNamespace(monotonic=failed_clock))
    if outcome == "return":
        assert timing.run(original, (cmd,), {"timeout": 5}) is result
    else:
        with pytest.raises(type(exc)) as seen:
            timing.run(original, (cmd,), {"timeout": 5})
        assert seen.value is exc
    assert calls == [1]


@pytest.mark.parametrize(("changes", "publishes"), [
    ({"wall_s": 1, "cpu_s": 1, "cmd_wall_s": 600, "interval_cpu_s": 400, "phase_wall_s": {"strategy": 900}}, False),
    ({"wall_s": 74, "cmd_wall_s": 75}, False),
    ({"cpu_s": 10, "interval_cpu_s": 11}, False),
    ({"phase_wall_s": {"strategy": 60, "readback": 20}}, False),
    ({"wall_s": 4, "cmd_wall_s": 2, "cpu_s": 15, "interval_cpu_s": 10,
      "phase_wall_s": {"strategy": 2, "readback": 3}}, True),
    ({"wall_s": None, "cpu_s": None}, True),
])
def test_only_coherent_accounting_is_published(tmp_path, capsys, changes, publishes):
    summary = {**body(), **changes}
    path = tmp_path / "failure.xml"
    failed_junit(path, json.dumps(summary))
    with pytest.raises(SystemExit) as denied:
        ci.checked_cases(path, 1, "mac")
    output = capsys.readouterr().err
    assert denied.value.code == 1 and "no coverage receipt" in output
    assert ("native_timeout_v1=" in output) is publishes and "SECRET" not in output


def test_workspace_value_is_opaque_even_when_it_looks_like_an_action():
    from scripts.ci_isolation_probe import command_kind

    class NeverInspect:
        def __getattribute__(self, name):
            raise AssertionError("must not inspect workspace")

        def __str__(self):
            raise AssertionError("must not render workspace")

        def __eq__(self, other):
            raise AssertionError("must not compare workspace")

    assert command_kind(["prajna-discovery", "etf", "--workspace", NeverInspect(), "resume"]) == "etf_resume"
