"""Offline #327 public selector probe: a real two-parent, synthetic PR checkout."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / "scripts/ci.py"


def git(path, *args):
    return subprocess.check_output(
        ["git", "-c", "user.email=ci@example.invalid", "-c", "user.name=Test",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=path, text=True,
    ).strip()


@pytest.fixture
def candidate(tmp_path):
    git(tmp_path, "init", "-q", "-b", "integration")
    (tmp_path / "tests").mkdir()
    for source in (ROOT / "tests").rglob("test_*.py"):
        path = tmp_path / source.relative_to(ROOT)
        path.parent.mkdir(exist_ok=True)
        path.touch()
    for name in ("README.md", "src/prajna/engine.py", "scripts/ci.py", "pyproject.toml"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("base")
    shutil.copy2(CI, tmp_path / "scripts/ci.py")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "-qb", "feature")

    def merge(*changes):
        for name in changes:
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("updated")
            git(tmp_path, "add", ".")
            git(tmp_path, "commit", "-qm", "change")
        head = git(tmp_path, "rev-parse", "HEAD")
        git(tmp_path, "checkout", "-q", "integration")
        git(tmp_path, "merge", "-q", "--no-ff", "feature", "-m", "merge")
        return dict(CI_FORCE_FULL="false", GITHUB_EVENT_NAME="pull_request", GITHUB_BASE_REF="codex/issue-218-v2",
                    CI_BASE=base, CI_HEAD=head, GITHUB_SHA=git(tmp_path, "rev-parse", "HEAD"))

    return merge


def plan(path, env):
    result = subprocess.check_output(
        [sys.executable, str(CI), "plan"], cwd=path, env={**os.environ, **env},
    )
    return json.loads(result)


@pytest.mark.parametrize(("path", "mode"), [
    ("src/prajna/engine.py", "quick"), ("pyproject.toml", "full"),
    ("src/prajna/app.py", "full"), ("tests/test_new.py", "full"), (".github/workflows/tests.yml", "full"),
])
def test_short_branch_routes_only_known_impact(candidate, tmp_path, path, mode):
    env = dict(candidate(path), GITHUB_BASE_REF="refactor/minimal", GITHUB_RUN_ATTEMPT="1", CI_DRAFT="false")
    decision = plan(tmp_path, env)
    assert decision["mode"] == mode
    if mode == "quick":
        assert "tests/test_rebuild_execution.py" in decision["selected"]
    for changes in ({"GITHUB_RUN_ATTEMPT": "2"}, {"GITHUB_SHA": "a"*40},
                    {"CI_FORCE_FULL": "true"}, {"GITHUB_BASE_REF": "main"}):
        assert plan(tmp_path, env | changes)["mode"] == "full"


def test_ready_and_unknown_history_fail_closed(candidate, tmp_path):
    env = dict(candidate("README.md"), GITHUB_BASE_REF="main", CI_DRAFT="false", GITHUB_RUN_ATTEMPT="1")
    assert plan(tmp_path, env)["mode"] == "docs"
    assert plan(tmp_path, env | {"CI_BASE": ""})["mode"] == "full"


def test_expression_quick_includes_unchanged_projected_consumers(candidate, tmp_path):
    env = dict(candidate("src/prajna/features/expression.py"), GITHUB_BASE_REF="refactor/minimal",
               CI_DRAFT="true", GITHUB_RUN_ATTEMPT="1")
    selected = plan(tmp_path, env)
    assert selected["mode"] == "quick"
    assert {"tests/single_data/test_single_daily_lake.py", "tests/single_features/test_compare.py",
            "tests/single_features/test_expression.py", "tests/test_rebuild_factor.py"} <= set(selected["selected"])
    assert plan(tmp_path, env | {"GITHUB_BASE_REF": "main", "CI_DRAFT": "false"})["mode"] == "full"


def test_push_history_cannot_hide_transient_unknown_source(candidate, tmp_path):
    env = candidate("src/prajna/app.py", "README.md")
    git(tmp_path, "rm", "src/prajna/app.py")
    git(tmp_path, "commit", "-qm", "remove temporary change")
    tested = git(tmp_path, "rev-parse", "HEAD")
    push = env | dict(GITHUB_EVENT_NAME="push", CI_HEAD=tested, GITHUB_SHA=tested, GITHUB_RUN_ATTEMPT="1")
    assert plan(tmp_path, push | {"GITHUB_REF": "refs/heads/main"})["mode"] == "full"
    assert plan(tmp_path, push | {"GITHUB_REF": "refs/heads/refactor/minimal"})["mode"] == "full"


def test_clean_main_docs_push_and_missing_or_forced_state(candidate, tmp_path):
    env = candidate("README.md")
    push = env | dict(GITHUB_EVENT_NAME="push", CI_HEAD=env["GITHUB_SHA"], GITHUB_REF="refs/heads/main",
                      GITHUB_RUN_ATTEMPT="1")
    assert plan(tmp_path, push)["mode"] == "docs"
    for bad in ({"CI_HEAD": env["CI_BASE"]}, {"GITHUB_REF": "refs/heads/topic"}, {"CI_FORCE_FULL": "true"}):
        assert plan(tmp_path, push | bad)["mode"] == "full"


@pytest.mark.parametrize("rows,ok", [(["one", "two"], True), (["one"], False), (["one", "one"], False),
                                     (["one", "two", "other"], False), (["one", "skip"], False)])
def test_exact_checkout_receipt_cannot_trade_cases(tmp_path, rows, ok):
    import runpy
    import xml.etree.ElementTree as ET

    suite = ET.Element("testsuite")
    for name in rows:
        case = ET.SubElement(suite, "testcase", classname="tests.test_features", name="two" if name == "skip" else name)
        if name == "skip":
            ET.SubElement(case, "skipped")
    report = tmp_path / "report.xml"
    ET.ElementTree(suite).write(report)
    check = runpy.run_path(str(CI))["receipt"]
    expected = ["tests.test_features::one", "tests.test_features::two"]
    if ok:
        assert check(expected, report) == set(expected)
    else:
        with pytest.raises(SystemExit, match="incomplete"):
            check(expected, report)


def test_mac_gate_requires_all_native_and_installed_cli_cases(monkeypatch):
    import runpy
    import xml.etree.ElementTree as ET

    required = {
        "tests/test_rebuild_installed.py::test_installed_discovery",
        "tests/single_modes/test_rebuild_named.py::test_installed_board_refresh_checks_current_rights",
        "tests/test_rebuild_worker.py::test_canaries_denied",
        "tests/test_rebuild_worker.py::test_installed_fixed_strategy",
        "tests/single_strategy/test_single_registry.py::test_external_package_in_restricted_runtime[ascii]",
        "tests/single_strategy/test_single_registry.py::test_external_package_in_restricted_runtime[unicode]",
        "tests/single_strategy/test_single_registry.py::test_external_package_in_restricted_runtime[unicode-escaped]",
        "tests/single_strategy/test_single_registry.py::test_external_strategy_uses_only_staged_features",
        "tests/single_strategy/test_single_registry.py::test_verified_dependencies_in_sandbox",
    }
    suite = runpy.run_path(str(CI))["run_suite"]
    selected = required.copy()
    failed = None

    def probe(*args, report, **kwargs):
        root = ET.Element("testsuite")
        for item in sorted(selected):
            module, name = item.split("::")
            case = ET.SubElement(root, "testcase", classname=module[:-3].replace("/", "."), name=name)
            if item == failed:
                ET.SubElement(case, "failure")
        ET.ElementTree(root).write(report)
        return 0, ""

    monkeypatch.setenv("GITHUB_SHA", "a"*40)
    monkeypatch.setitem(suite.__globals__, "collect_ids", lambda *args: sorted(selected))
    monkeypatch.setitem(suite.__globals__, "pytest_probe", probe)
    assert suite("mac", [], [])["passed"] == len(required)
    # Even agreeing collection and JUnit inventories may omit a mandatory
    # native case. A completed but failed case must not count either.
    for item in sorted(required):
        selected = required - {item}
        with pytest.raises(SystemExit, match="missing native or installed CLI evidence"):
            suite("mac", [], [])
        selected = required.copy()
        failed = item
        with pytest.raises(SystemExit, match="incomplete or ambiguous pytest evidence"):
            suite("mac", [], [])
        failed = None


def test_all_full_gate_jobs_and_semantic_events_are_preserved():
    import yaml

    flow = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text())
    on = flow.get("on", flow.get(True))
    assert set(on["pull_request"]["types"]) >= {"opened", "synchronize", "ready_for_review", "labeled", "edited"}
    assert on["push"]["branches"] == ["main", "refactor/minimal"] and "paths" not in on["pull_request"]
    jobs = flow["jobs"]
    assert jobs["package-imports"]["strategy"]["matrix"]["install"] == ["editable", "wheel"]
    assert jobs["test-isolation"]["runs-on"] == "macos-latest"
    for key in ("ml4t-fast", "package-imports", "test-isolation"):
        assert "outputs.mode == 'full'" in jobs[key]["if"]
    route = next(step for step in jobs["plan"]["steps"] if step.get("id") == "route")
    assert "ci:full" in route["env"]["CI_FORCE_FULL"]
    assert all(key in jobs for key in ("plan", "test-fast", "lint"))


def test_actual_skill_inventory_and_missing_entry(tmp_path, monkeypatch):
    import runpy

    check = runpy.run_path(str(CI))["check_skills"]
    monkeypatch.chdir(ROOT)
    check()
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit, match="missing"):
        check()


def test_full_base_lanes_cover_every_new_module_without_allowlisting(monkeypatch):
    import runpy

    main = runpy.run_path(str(CI))["main"]
    g = main.__globals__
    selected = {}
    monkeypatch.setenv("CI_FORCE_FULL", "true")
    monkeypatch.setenv("GITHUB_SHA", "a"*40)
    monkeypatch.setenv("PRAJNA_BIN", "prajna-discovery")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(g, "verify_checkout", lambda *a, **k: None)
    monkeypatch.setitem(g, "run_suite", lambda lane, paths, flags: selected.update({lane: (paths, flags)}))
    main("fast")
    main("mac")
    opt = [f"--ignore={p}" for p in g["OPTIONAL"]]
    assert selected == {"fast": (["tests"], ["-m", "not isolation", *opt]), "mac": (["tests"], opt)}
    assert set(g["ML4T"]) == {*g["OPTIONAL"], "tests/test_ml4t_audit_comparison.py"}


@pytest.mark.parametrize(("mode", "expected"), [
    ("overflow", "mapped pytest collection exceeded its byte limit"),
    ("timeout", "mapped pytest collection timed out"),
    ("closed-pipe", "mapped pytest collection timed out"),
])
def test_private_collection_stops_and_reaps_owned_hanging_process(
    tmp_path, monkeypatch, capsys, mode, expected,
):
    import runpy

    # Test the same real child-process seam as the CLI against a small budget;
    # the production CLI exposes no time or byte-limit override.
    probe = runpy.run_path(str(CI))["pytest_probe"]
    monkeypatch.setitem(probe.__globals__, "MAX_COLLECT_BYTES", 1024)
    monkeypatch.setitem(probe.__globals__, "COLLECTION_TIMEOUT_SECONDS", 1.5)
    ready = tmp_path / "ready"
    late = tmp_path / "late"
    program = """
import os, signal, subprocess, sys, time
from pathlib import Path
ready, late = (Path(value) for value in sys.argv[1:3])
if sys.argv[3] == "overflow":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
else:
    bridge = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(4)"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    def stop(*unused):
        bridge.wait(timeout=2)
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
ready.write_text(str(os.getpid()))
if sys.argv[3] == "overflow":
    os.write(1, b"PRIVATE_SYNTHETIC_PRODUCER " + b"X" * 32768)
    os.write(2, b"PRIVATE_SYNTHETIC_PRODUCER")
elif sys.argv[3] == "closed-pipe":
    os.close(1)
time.sleep(4)
late.touch()
"""
    sibling = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(8)"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with pytest.raises(SystemExit, match=expected):
            probe([sys.executable, "-c", program, str(ready), str(late), mode],
                  os.environ.copy(), phase="collect")
        assert sibling.poll() is None
        assert ready.is_file() and not late.exists()
        pid = int(ready.read_text())
        with pytest.raises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)
        with pytest.raises(ProcessLookupError):
            os.killpg(pid, 0)
        child_output = capsys.readouterr()
        assert "PRIVATE_SYNTHETIC_PRODUCER" not in child_output.out + child_output.err
        assert "passed_ids_sha256" not in child_output.out
    finally:
        if sibling.poll() is None:
            sibling.terminate()
            sibling.wait(timeout=3)


def test_collection_rejects_redirected_descendant_after_leader_exits(tmp_path, capsys):
    import runpy
    import threading

    probe = runpy.run_path(str(CI))["pytest_probe"]
    ready = tmp_path / "descendant-ready"
    late = tmp_path / "descendant-late"
    leader = tmp_path / "leader"
    producer = """
import os, subprocess, sys, time
from pathlib import Path
leader, ready, late = [Path(value) for value in sys.argv[1:]]
leader.write_text(str(os.getpid()))
body = "from pathlib import Path; import sys, time; Path(sys.argv[1]).touch(); time.sleep(2); Path(sys.argv[2]).touch()"
subprocess.Popen([sys.executable, "-c", body, str(ready), str(late)],
                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
while not ready.exists():
    time.sleep(.01)
print("synthetic complete collection")
"""
    try:
        with pytest.raises(SystemExit, match="mapped pytest collection left a process in its group"):
            probe([sys.executable, "-c", producer, str(leader), str(ready), str(late)],
                  os.environ.copy(), phase="collect")
    finally:
        # Let the entire harmless sentinel window elapse. Do not signal the
        # already-reaped PID from the test, even when exercising a regression.
        threading.Event().wait(2.1)
    assert ready.is_file() and not late.exists()
    with pytest.raises(ChildProcessError):
        os.waitpid(int(leader.read_text()), os.WNOHANG)
    public = capsys.readouterr()
    assert "synthetic complete collection" not in public.out + public.err
    assert "passed_ids_sha256" not in public.out


def test_run_timeout_kills_owned_group_without_issuing_receipt(tmp_path, monkeypatch, capsys):
    import runpy

    probe = runpy.run_path(str(CI))["pytest_probe"]
    monkeypatch.setitem(probe.__globals__, "RUN_TIMEOUT_SECONDS", 1.5)
    ready = tmp_path / "ready"
    program = """
import os, signal, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path(sys.argv[1]).write_text(str(os.getpid()))
print('PRIVATE_TIMEOUT', flush=True)
time.sleep(4)
"""
    with pytest.raises(SystemExit, match="timed out"):
        probe([sys.executable, "-c", program, str(ready)], os.environ.copy(), phase="run")
    with pytest.raises(ProcessLookupError):
        os.killpg(int(ready.read_text()), 0)
    out, err = capsys.readouterr()
    assert "PRIVATE_TIMEOUT" not in out + err and "passed_ids_sha256" not in out
    assert "category=timeout stage=run" in err


def test_termination_during_run_reaps_the_new_session(tmp_path):
    import signal
    import time

    ready = tmp_path / "started"
    program = """
import os, sys, runpy
runpy.run_path(sys.argv[1])["pytest_probe"](sys.argv[2:], os.environ.copy(), phase="run")
"""
    child = """
from pathlib import Path
import os, sys, time
Path(sys.argv[1]).write_text(str(os.getpid()))
time.sleep(6)
"""
    with subprocess.Popen([sys.executable, "-c", program, str(CI), sys.executable,
                           "-c", child, str(ready)], stdout=subprocess.PIPE) as supervisor:
        for _ in range(100):
            if ready.exists() and ready.stat().st_size:
                break
            time.sleep(.03)
        pid = int(ready.read_text())
        supervisor.send_signal(signal.SIGTERM)
        output, _ = supervisor.communicate(timeout=4)
        assert supervisor.returncode != 0 and b"passed_ids_sha256" not in output
        with pytest.raises(ProcessLookupError):
            os.killpg(pid, 0)


def test_interrupt_while_spawning_does_not_abandon_the_group(monkeypatch):
    import signal

    import runpy

    pytest_probe = runpy.run_path(str(CI))["pytest_probe"]

    spawn = subprocess.Popen
    children = []
    previous = signal.getsignal(signal.SIGINT)

    def interrupted(*args, **kwargs):
        child = spawn(*args, **kwargs)
        children.append(child)
        signal.raise_signal(signal.SIGINT)
        return child

    monkeypatch.setattr(subprocess, "Popen", interrupted)
    try:
        with pytest.raises(SystemExit) as stopped:
            pytest_probe([sys.executable, "-c", "import time; time.sleep(6)"],
                         os.environ.copy(), phase="run")
        assert stopped.value.code == 130 and signal.getsignal(signal.SIGINT) == previous
        assert children[0].poll() is not None
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=2)


def test_changed_checkout_after_passing_suite_emits_no_success(monkeypatch, capsys):
    import runpy

    main = runpy.run_path(str(CI))["main"]
    def verify(tested, *, after=False):
        if after:
            raise SystemExit("changed after run")
    monkeypatch.setenv("CI_FORCE_FULL", "true")
    monkeypatch.setenv("GITHUB_SHA", "a"*40)
    monkeypatch.setitem(main.__globals__, "verify_checkout", verify)
    monkeypatch.setitem(main.__globals__, "run_suite", lambda *a: {"passed_ids_sha256": "would-leak"})
    with pytest.raises(SystemExit, match="changed after run"):
        main("fast")
    assert not capsys.readouterr().out


@pytest.mark.parametrize("footer,ok", [("1 test collected in 0.35s", True),
    ("1/2 tests collected (1 deselected) in 61.02s (0:01:01)", True),
    ("2 tests collected in 0.2s", False), ("1 test collected (1 skipped) in 0.2s", False),
    ("1 test collected in 1.0s extra", False), ("", False)])
def test_independent_inventory_requires_complete_footer(monkeypatch, footer, ok):
    import runpy

    collect = runpy.run_path(str(CI))["collect_ids"]
    monkeypatch.setitem(collect.__globals__, "pytest_probe", lambda *a, **kw: (0, "tests/test_a.py::test_x\n"+footer))
    if ok:
        assert collect([], [], [], {}) == ["tests/test_a.py::test_x"]
    else:
        with pytest.raises(SystemExit, match="incomplete"):
            collect([], [], [], {})


@pytest.mark.parametrize(("path", "expected"), [
    ("tests/single_data/test_etf_disclosure_intake.py", True),
    ("src/prajna/features/expression.py", False),
])
def test_pdf_preflight_only_on_selected_lane(candidate, tmp_path, path, expected):
    env = dict(candidate(path), GITHUB_BASE_REF="refactor/minimal", GITHUB_RUN_ATTEMPT="1", CI_DRAFT="false")
    output = tmp_path.parent / f"{tmp_path.name}-route-output"
    subprocess.check_call([sys.executable, str(tmp_path / "scripts/ci.py"), "route"], cwd=tmp_path,
                          env={**os.environ, **env, "GITHUB_OUTPUT": str(output)})
    assert ("pdf=true" in output.read_text().splitlines()) is expected
