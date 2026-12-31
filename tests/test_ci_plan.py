"""Offline #327 public selector probe: a real two-parent, synthetic PR checkout."""

import hashlib
import json
import os
import runpy
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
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
    for source in (ROOT / "tests").glob("test_*.py"):
        if source.name != "test_v2_shared_pinned_sdk.py":  # Optional SDK has its own exact inventory.
            (tmp_path / "tests" / source.name).touch()
    for name in ("README.md", ".github/skills/prajna-data/SKILL.md", "src/prajna_core/factor/trend.py", "src/prajna_core/factor/expression.py", "src/prajna_core/data/indicators.py",
                 "src/prajna_core/universe/analysis.py", "src/prajna_core/contracts/data.py",
                 "src/prajna_core/adapters/decision_runtime.py", "src/prajna_core/workspace/storage.py",
                 "uv.lock", ".github/workflows/tests.yml", "scripts/ci.py", "tests/conftest.py"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("" if name == "tests/conftest.py" else "base")
    shutil.copy2(CI, tmp_path / "scripts/ci.py")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "base")
    base = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "checkout", "-qb", "feature")

    def merge(*changes, prepare=None):
        nonlocal base
        if prepare is not None:
            prepare()
            git(tmp_path, "add", ".")
            git(tmp_path, "commit", "-qm", "synthetic baseline fixtures")
            base = git(tmp_path, "rev-parse", "HEAD")
            git(tmp_path, "branch", "-f", "integration", base)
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


def exact_fixture_env(**settings):
    """Model a clean job; intentional synthetic overrides go in settings."""
    refused = {"PYTHONPATH", "PYTHONHOME", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"}
    return {**{key: value for key, value in os.environ.items() if key not in refused}, **settings}


def test_all_commits_and_consumers_in_active_plan(tmp_path, candidate):
    env = candidate("README.md", "tests/test_v2_factor_trend.py")
    decision = plan(tmp_path, env)
    assert decision["tested"] == env["GITHUB_SHA"] != decision["head"]
    assert decision["base"] == env["CI_BASE"]
    assert decision["eligible"] and decision["execute"] == "selected"
    assert set(decision["changes"]) == {"README.md", "tests/test_v2_factor_trend.py"}
    assert {"tests/test_v2_factor_trend.py", "tests/test_v2_factor_registry.py",
            "tests/test_v2_data_contracts.py"} <= set(decision["selected"])
    assert "tests/test_discovery_workspace.py" in decision["selected"]
    assert "tests/test_backtest.py" in decision["omitted"]
    for flag in ("true", "unknown", ""):
        assert plan(tmp_path, {**env, "CI_FORCE_FULL": flag})["execute"] == "full"


def test_wrong_identity_317_and_push_do_not_select(tmp_path, candidate):
    env = candidate("README.md")
    for key, value in (("CI_BASE", env["CI_HEAD"]), ("GITHUB_SHA", env["CI_HEAD"]),
                       ("CI_HEAD", ""), ("GITHUB_BASE_REF", "main"), ("GITHUB_EVENT_NAME", "push"),
                       ("CI_FORCE_FULL", "true")):
        decision = plan(tmp_path, {**env, key: value})
        assert not decision["eligible"] and decision["selected"] == ["all"]


@pytest.mark.parametrize("name", [
    "src/prajna_core/contracts/data.py", "src/prajna_core/adapters/decision_runtime.py",
    "src/prajna_core/workspace/storage.py", "uv.lock", ".github/workflows/tests.yml",
    "scripts/ci.py", "tests/conftest.py", "src/prajna_core/universe/analysis.py", "new\nfile.py", "tests/test_new.py",
])
def test_unmapped_or_added_changes_dominate_low_risk(tmp_path, candidate, name):
    decision = plan(tmp_path, candidate(name, "README.md"))
    assert not decision["eligible"] and decision["changes"][name] == "full"


def test_rename_and_missing_dependency_escalate(tmp_path, candidate):
    (tmp_path / "README.md").rename(tmp_path / "README.zh-CN.md")
    decision = plan(tmp_path, candidate("tests/test_v2_indicators.py"))
    assert not decision["eligible"]
    assert set(decision["changes"]) == {
        "README.md", "README.zh-CN.md", "tests/test_v2_indicators.py",
    }


def test_missing_mapping_or_git_failure_never_runs_a_subset(tmp_path, candidate):
    git(tmp_path, "rm", "tests/test_v2_factor_registry.py")
    git(tmp_path, "commit", "-qm", "move dependency")
    # Start a new complete candidate with the dependency absent from its baseline.
    git(tmp_path, "branch", "-f", "integration", "HEAD")
    env = candidate("tests/test_v2_factor_trend.py")
    env["CI_BASE"] = git(tmp_path, "rev-parse", "HEAD^1")
    assert plan(tmp_path, env)["reason"] == "missing test mapping"
    assert not plan(tmp_path, {**env, "PATH": ""})["eligible"]


def test_ci_rejects_an_all_skipped_run_and_reports_first_failure(tmp_path):
    for body, expected in [
        ("import pytest; pytest.skip('not available')", "no passing tests"),
        ("assert 1 == 0", "pytest reported a case failure"),
    ]:
        (tmp_path / "test_synthetic.py").write_text(f"def test_PRIVATE_FAILURE():\n    {body}\n")
        result = subprocess.run(
            [sys.executable, str(CI), "fast"], cwd=tmp_path,
            env={**os.environ, "GITHUB_EVENT_NAME": "push", "GITHUB_SHA": "",
                 "PYTEST_XDIST_AUTO_NUM_WORKERS": "1"},
            capture_output=True, text=True,
        )
        assert result.returncode != 0
        assert "PRIVATE_FAILURE" not in result.stdout + result.stderr
        assert expected in result.stderr
        if "failure" in expected:
            case = b"test_synthetic::test_PRIVATE_FAILURE"
            assert f"first_failed_id_sha256={hashlib.sha256(case).hexdigest()}" in result.stderr


_NATIVE_ETF_CLASS = "tests.test_v2_native_etf_validation"
_NATIVE_ETF_TEST = "test_installed_freeze_locked_risk_and_external_etf_and_batch"
_NATIVE_ETF_PROPERTY = "p424_native_etf_cli_v1"
_NATIVE_ETF_PREFIX = "native_etf_cli_failure_v1="
_NATIVE_ETF_PRIVATE = "synthetic-private-token:/fixtures/raw-receipt"
_NATIVE_ETF_TIMEOUT_ROW = {"stage": "low_vol_preview", "elapsed_ms": 60_000, "return_code": None,
                           "failure": "timeout"}


@pytest.fixture
def native_etf_junit(tmp_path):
    report = tmp_path / "private.xml"
    checked_cases = runpy.run_path(str(CI))["checked_cases"]

    def build(value, *, name=_NATIVE_ETF_TEST, failed=True, duplicate=False, extra_attribute=False,
              duplicate_case=False, extra_status=None):
        suite = ET.Element("testsuite")
        case = ET.SubElement(suite, "testcase", {"classname": _NATIVE_ETF_CLASS, "name": name})
        if failed:
            ET.SubElement(case, "failure").text = _NATIVE_ETF_PRIVATE
        if extra_status:
            ET.SubElement(case, extra_status).text = _NATIVE_ETF_PRIVATE
        if duplicate_case:
            ET.SubElement(suite, "testcase", case.attrib)
        ET.SubElement(case, "system-out").text = _NATIVE_ETF_PRIVATE
        properties = ET.SubElement(case, "properties")
        ET.SubElement(properties, "property", {"name": "other", "value": _NATIVE_ETF_PRIVATE})
        prop = ET.SubElement(properties, "property", {"name": _NATIVE_ETF_PROPERTY, "value": value})
        if duplicate:
            ET.SubElement(properties, "property", prop.attrib)
        if extra_attribute:
            prop.set("extra", _NATIVE_ETF_PRIVATE)
        ET.ElementTree(suite).write(report)
        return report, checked_cases, hashlib.sha256(f"{_NATIVE_ETF_CLASS}::{name}".encode()).hexdigest()

    return build


@pytest.mark.parametrize("lane,name,publish", [
    ("mac", _NATIVE_ETF_TEST, True),
    ("fast", _NATIVE_ETF_TEST, False),
    ("mac", "test_different_native_case", False),
])
def test_ci_only_surfaces_vetted_diagnostics_for_known_failing_mac_case(native_etf_junit, capsys, lane, name, publish):
    rows = [_NATIVE_ETF_TIMEOUT_ROW]
    report, checked_cases, digest = native_etf_junit(json.dumps(rows), name=name)
    with pytest.raises(SystemExit) as exc:
        checked_cases(report, 17, lane)
    output = capsys.readouterr()
    assert exc.value.code == 17
    assert f"first_failed_id_sha256={digest}; category=unknown stage=call; no coverage receipt" in output.err
    assert _NATIVE_ETF_PRIVATE not in output.out + output.err
    lines = [line.removeprefix(_NATIVE_ETF_PREFIX) for line in output.err.splitlines()
             if line.startswith(_NATIVE_ETF_PREFIX)]
    assert [json.loads(line) for line in lines] == ([rows] if publish else [])


def test_ci_public_mac_verifier_does_not_forward_child_streams_or_traceback(tmp_path):
    directory = tmp_path / "tests"
    directory.mkdir()
    (directory / "__init__.py").touch()
    case_file = directory / "test_v2_native_etf_validation.py"
    case_file.write_text(
        f"import pytest, sys\n"
        f"@pytest.mark.isolation\n"
        f"def {_NATIVE_ETF_TEST}(record_property):\n"
        f"    record_property({_NATIVE_ETF_PROPERTY!r}, {json.dumps([_NATIVE_ETF_TIMEOUT_ROW])!r})\n"
        f"    print({_NATIVE_ETF_PRIVATE!r})\n"
        f"    print({_NATIVE_ETF_PRIVATE!r}, file=sys.stderr)\n"
        f"    raise AssertionError({_NATIVE_ETF_PRIVATE!r})\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        [sys.executable, "-I", str(CI), "mac"], cwd=tmp_path,
        env=exact_fixture_env(GITHUB_EVENT_NAME="push", GITHUB_SHA="", PYTEST_XDIST_AUTO_NUM_WORKERS="1"),
        capture_output=True, text=True,
    )
    assert result.returncode == 1
    assert _NATIVE_ETF_PRIVATE not in result.stdout + result.stderr
    assert _NATIVE_ETF_TEST not in result.stdout + result.stderr
    assert "first_failed_id_sha256=" in result.stderr and "passed_ids_sha256=" not in result.stdout
    lines = [line.removeprefix(_NATIVE_ETF_PREFIX) for line in result.stderr.splitlines()
             if line.startswith(_NATIVE_ETF_PREFIX)]
    assert [json.loads(line) for line in lines] == [[_NATIVE_ETF_TIMEOUT_ROW]]


def test_ci_does_not_surface_diagnostics_on_success(native_etf_junit, capsys):
    report, checked_cases, _ = native_etf_junit(json.dumps([_NATIVE_ETF_TIMEOUT_ROW]), failed=False)
    _, passed, skipped, _ = checked_cases(report, 0, "mac")
    assert passed == [f"{_NATIVE_ETF_CLASS}::{_NATIVE_ETF_TEST}"] and not skipped
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("row", [
    {"stage": _NATIVE_ETF_PRIVATE}, {"elapsed_ms": True}, {"elapsed_ms": 120_001}, {"elapsed_ms": -1},
    {"return_code": False}, {"return_code": _NATIVE_ETF_PRIVATE}, {"return_code": 999},
    {"failure": _NATIVE_ETF_PRIVATE}, {"failure": "expected_refusal", "return_code": 2},
    {"failure": "timeout", "return_code": 0}, {"artifact": _NATIVE_ETF_PRIVATE},
])
def test_ci_drops_malformed_native_etf_diagnostic_rows(native_etf_junit, capsys, row):
    report, checked_cases, digest = native_etf_junit(json.dumps([_NATIVE_ETF_TIMEOUT_ROW | row]))
    with pytest.raises(SystemExit) as exc:
        checked_cases(report, 1, "mac")
    log = capsys.readouterr().err
    assert exc.value.code == 1
    assert digest in log and _NATIVE_ETF_PREFIX not in log and _NATIVE_ETF_PRIVATE not in log


def test_ci_vets_full_ordered_native_etf_diagnostic_stage_sequence(native_etf_junit, capsys):
    stages = [
        f"{strategy}_{phase}"
        for strategy in ("low_vol", "risk_parity", "external_mix")
        for phase in ("preview", "run", "freeze", "freeze_pinned", "reject_unknown_lock")
    ] + [
        "authorize_first", "authorize_second", "reject_tampered_lock", "history_before_use",
        "run_batch", "reuse_batch", "history_after_use", "admit", "reject_revoked_report", "reject_shadow",
    ]
    rows = []
    for stage in stages:
        rejected = "reject" in stage
        rows.append({"stage": stage, "elapsed_ms": 42, "return_code": 2 if rejected else 0,
                     "failure": "expected_refusal" if rejected else None})
    rows[-1]["failure"] = "postcondition_error"
    report, checked_cases, digest = native_etf_junit(json.dumps(rows))
    with pytest.raises(SystemExit) as exc:
        checked_cases(report, 1, "mac")
    log = capsys.readouterr().err
    assert exc.value.code == 1
    assert len(rows) == 25 and digest in log and _NATIVE_ETF_PRIVATE not in log
    assert [json.loads(line.removeprefix(_NATIVE_ETF_PREFIX)) for line in log.splitlines()
            if line.startswith(_NATIVE_ETF_PREFIX)] == [rows]


def test_ci_drops_diagnostic_when_exit_disagrees_with_junit_failure(native_etf_junit, capsys):
    report, checked_cases, digest = native_etf_junit(json.dumps([_NATIVE_ETF_TIMEOUT_ROW]))
    with pytest.raises(SystemExit) as exc:
        checked_cases(report, 0, "mac")
    log = capsys.readouterr().err
    assert exc.value.code == 1
    assert digest in log and _NATIVE_ETF_PREFIX not in log and _NATIVE_ETF_PRIVATE not in log


@pytest.mark.parametrize("value,options", [
    (json.dumps([_NATIVE_ETF_TIMEOUT_ROW]), {"duplicate_case": True}),
    (json.dumps([_NATIVE_ETF_TIMEOUT_ROW]), {"extra_status": "failure"}),
    (json.dumps([_NATIVE_ETF_TIMEOUT_ROW]), {"extra_status": "error"}),
    (json.dumps([_NATIVE_ETF_TIMEOUT_ROW]), {"extra_status": "skipped"}),
    (json.dumps([_NATIVE_ETF_TIMEOUT_ROW]), {"duplicate": True}),
    (json.dumps([_NATIVE_ETF_TIMEOUT_ROW]), {"extra_attribute": True}),
    (json.dumps([_NATIVE_ETF_TIMEOUT_ROW] * 26), {}),
    (json.dumps([_NATIVE_ETF_TIMEOUT_ROW] * 2), {}),
    (json.dumps([_NATIVE_ETF_TIMEOUT_ROW]) + " " * 4096, {}),
    ('[{"stage":"low_vol_preview","stage":"low_vol_preview","elapsed_ms":3,"return_code":null,"failure":"timeout"}]', {}),
    ("[" * 1100 + "0" + "]" * 1100, {}),
])
def test_ci_drops_ambiguous_or_unbounded_native_etf_diagnostics(native_etf_junit, capsys, value, options):
    report, checked_cases, digest = native_etf_junit(value, **options)
    with pytest.raises(SystemExit) as exc:
        checked_cases(report, 7, "mac")
    log = capsys.readouterr().err
    assert exc.value.code == 7
    assert digest in log and _NATIVE_ETF_PREFIX not in log and _NATIVE_ETF_PRIVATE not in log


def test_recovery_requires_passing_boundary_and_still_rejects_failed_teardown(tmp_path):
    example = tmp_path / "test_import_boundaries.py"
    for body, success in [
        ("import pytest\n@pytest.fixture\ndef cleanup():\n    yield\n    assert False\n"
         "def test_ok(cleanup): pass", False),
        ("def test_ok(): pass", True),
    ]:
        example.write_text(body)
        result = subprocess.run(
            [sys.executable, str(CI), "fast"], cwd=tmp_path,
            env={**os.environ, "GITHUB_EVENT_NAME": "push", "GITHUB_SHA": "",
                 "PYTEST_XDIST_AUTO_NUM_WORKERS": "1"},
            capture_output=True, text=True,
        )
        assert (result.returncode == 0) == success
        if success:
            assert "passed_ids_sha256" in result.stdout


def test_protected_checks_and_no_event_path_filter():
    import yaml

    workflows = ROOT / ".github/workflows"
    assert {p.name for p in workflows.glob("*.y*ml")} == {"tests.yml"}
    workflow = yaml.safe_load((workflows / "tests.yml").read_text())
    assert workflow[True] == {"push": {"branches": ["main", "refactor/minimal"]}, "workflow_dispatch": None, "pull_request": {
        "types": ["opened", "synchronize", "reopened", "ready_for_review", "labeled", "edited"]}}
    assert workflow["concurrency"] == {
        "group": ("${{ github.workflow }}-${{ github.run_attempt == '1' && github.event.pull_request.number && "
                  "format('pr-{0}', github.event.pull_request.number) || "
                  "format('run-{0}-{1}', github.run_id, github.run_attempt) }}"),
        "cancel-in-progress": "${{ github.event_name == 'pull_request' && github.run_attempt == '1' }}",
    }
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    route = next(s for s in jobs["plan"]["steps"] if s.get("id") == "route")
    assert route["run"] == "python -I scripts/ci.py route"
    assert jobs["plan"]["outputs"]["mode"] == "${{ steps.route.outputs.mode }}"
    assert route["env"]["CI_DRAFT"] == "${{ toJSON(github.event.pull_request.draft) }}"
    assert route["env"]["CI_FORCE_FULL"] == (
        "${{ github.run_attempt != '1' || (github.event_name == 'push' && "
        "(toJSON(github.event.forced) != 'false' || toJSON(github.event.deleted) != 'false' || "
        "toJSON(github.event.created) != 'false')) || (github.event_name != 'push' && "
        "(github.event_name != 'pull_request' || !github.event.pull_request.number || "
        "!github.event.pull_request.labels || contains(github.event.pull_request.labels.*.name, 'ci:full'))) }}")
    assert jobs["plan"]["steps"][-1]["if"] == "steps.route.outputs.mode == 'skills' || steps.route.outputs.skills == 'true'"
    assert jobs["plan"]["steps"][-1]["run"].strip().endswith("python -I scripts/ci.py skills")
    fast = jobs["test-fast"]
    assert fast["if"] == ("${{ !cancelled() && (needs.plan.result != 'success' || "
                          "(needs.plan.outputs.mode != 'docs' && needs.plan.outputs.mode != 'skills')) }}")
    assert fast["steps"][0]["run"] == "exit 1"
    assert fast["steps"][-1]["run"] == "python -I scripts/ci.py ${{ needs.plan.outputs.mode == 'quick' && 'quick' || needs.plan.outputs.mode == 'draft' && 'draft' || 'fast' }}"
    assert fast["steps"][-1]["env"]["CI_FORCE_FULL"] == "${{ needs.plan.outputs.mode != 'draft' && needs.plan.outputs.mode != 'quick' }}"
    assert jobs["lint"]["if"] == "${{ needs.plan.outputs.mode == 'draft' || needs.plan.outputs.mode == 'quick' || needs.plan.outputs.mode == 'full' }}"
    assert jobs["lint"]["steps"][-1]["run"] == "ruff check ."
    for job in ("package-imports", "ml4t-fast", "mac_plan"):
        assert jobs[job]["if"] == "${{ needs.plan.outputs.mode == 'full' }}"
    assert jobs["package-imports"]["strategy"]["matrix"]["install"] == ["editable", "wheel"]
    assert jobs["ml4t-fast"]["steps"][-1]["run"] == "python -I scripts/ci.py ml4t --extras-only"
    assert jobs["ml4t-fast"]["steps"][-2]["run"].splitlines() == [
        'python -m pip install -e ".[test,ml4t,daily]"', "python -I scripts/ci_daily.py"]
    assert fast["steps"][-2]["run"].splitlines() == [
        'python -m pip install -e ".[test,daily]"', "python -I scripts/ci_daily.py"]
    for key in ("mac_plan", "mac_a", "mac_b"):
        install = next(step for step in jobs[key]["steps"] if step.get("name") == "Install isolation dependencies")
        assert "--no-cache-dir -e '.[test,daily]'" in install["run"]
    for key in ("package-imports", "ml4t-fast", "mac_plan", "test-fast", "lint"):
        assert jobs[key]["needs"] == "plan"
    for key in ("plan", "test-fast", "ml4t-fast", "mac_plan", "mac_a", "mac_b", "test-isolation"):
        job = jobs[key]
        checkout = next(s for s in job["steps"] if s.get("uses", "").startswith("actions/checkout@"))
        assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
        env = route["env"] if key == "plan" else fast["steps"][-1]["env"] if key == "test-fast" else job["env"]
        if key in {"plan", "test-fast"}:
            assert env["CI_BASE"] == "${{ github.event_name == 'push' && github.event.before || github.event.pull_request.base.sha }}"
            assert env["CI_HEAD"] == "${{ github.event_name == 'push' && github.event.after || github.event.pull_request.head.sha }}"
            assert env["CI_DRAFT"] == "${{ toJSON(github.event.pull_request.draft) }}"
        else:
            assert env["CI_BASE"] == "${{ github.event.pull_request.base.sha }}"
            assert env["CI_HEAD"] == "${{ github.event.pull_request.head.sha }}"
            assert env["CI_FORCE_FULL"] == "true"
    names = {job.get("name", key):job["runs-on"] for key,job in jobs.items()}
    assert names == {
        "plan": "ubuntu-latest",
        "pytest (fast, ubuntu)": "ubuntu-latest", "pytest (isolation, macos)": "ubuntu-latest",
        "macOS isolation plan or single run": (
            "${{ vars.PRAJNA_MAC_ADAPTIVE == 'enabled' && !vars.PRAJNA_MAC_MODE && "
            "github.run_attempt == '1' && github.repository == 'ZombieIce/PrajnaTrade' && "
            "((github.event_name == 'push' && github.ref == 'refs/heads/main')"
            " || (github.event_name == 'pull_request' && github.base_ref == 'main' && "
            "github.event.pull_request.head.repo.full_name == github.repository)) && 'ubuntu-latest' || 'macos-latest' }}"
        ),
        "mac_a": "macos-latest", "mac_b": "macos-latest",
        "fast suite with ML4T research dependencies": "ubuntu-latest",
        "Python imports (${{ matrix.install }})": "ubuntu-latest", "ruff": "ubuntu-latest",
    }


def test_off_dag_ml4t_probe_uses_stock_pip_environment_and_junit(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy2(ROOT / "scripts/test.sh", scripts)
    (tmp_path / "test_ml4t_research_extra.py").write_text(
        "import os\n"
        "def test_stock_shell():\n"
        "    assert os.environ['PYTHONPATH'] == 'src'\n"
        "    assert os.environ['PYTHONDONTWRITEBYTECODE'] == '1'\n"
    )
    result = subprocess.run(
        [sys.executable, str(CI), "ml4t"], cwd=tmp_path,
        env={**os.environ, "GITHUB_EVENT_NAME": "push", "GITHUB_SHA": "",
             "PYTHON": str(tmp_path / "wrong-python"), "PYTEST_WORKERS": "0"},
        check=True, capture_output=True, text=True,
    )
    receipt = json.loads(result.stdout.splitlines()[-1])
    assert receipt["passed"] == 1 and not receipt["skipped"]


@pytest.fixture
def receipt_checkout(tmp_path):
    git(tmp_path, "init", "-q", "-b", "fixture")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy2(CI, scripts / "ci.py")
    testfile = tmp_path / "test_import_boundaries.py"
    testfile.write_text("def test_expected(): pass\n")
    (tmp_path / "README.md").write_text("tracked input\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "synthetic exact source")
    return testfile


def exact_probe(path, lane, script=None):
    env = exact_fixture_env(GITHUB_EVENT_NAME="push", GITHUB_SHA=git(path, "rev-parse", "HEAD"),
                            PYTEST_XDIST_AUTO_NUM_WORKERS="1")
    return subprocess.run(
        [sys.executable, "-I", str(script or path / "scripts/ci.py"), lane],
        cwd=path, env=env, capture_output=True, text=True,
    )


@pytest.mark.parametrize("change", ("clean", "body", "staged", "hidden", "foreign-tool"))
def test_exact_receipt_is_bound_to_checked_out_inputs(tmp_path, receipt_checkout, change):
    if change in ("body", "staged"):
        # Same collected ID; even Git's assume-unchanged bit must not hide it.
        if change == "body":
            git(tmp_path, "update-index", "--assume-unchanged", receipt_checkout.name)
        receipt_checkout.write_text("def test_expected(): assert False\n")
        if change == "staged":
            git(tmp_path, "add", receipt_checkout.name)
    if change == "hidden":
        (tmp_path / ".git/info/exclude").write_text("test_hidden.py\n")
        (tmp_path / "test_hidden.py").write_text("def test_hidden(): pass\n")
    result = exact_probe(tmp_path, "lint", CI if change == "foreign-tool" else None)
    if change == "clean":
        assert result.returncode == 0
        assert json.loads(result.stdout)["source_verified"] is True
    else:
        assert result.returncode != 0
        assert "no exact CI evidence" in result.stderr and not result.stdout


def test_successful_pytest_cannot_emit_complete_receipt_after_input_changes(tmp_path, receipt_checkout):
    receipt_checkout.write_text(
        "from pathlib import Path\n"
        "def test_expected(): Path('README.md').write_text('changed during test')\n"
    )
    git(tmp_path, "add", receipt_checkout.name)
    git(tmp_path, "commit", "-qm", "synthetic test mutates exact input")
    result = exact_probe(tmp_path, "fast")
    assert result.returncode != 0 and "no exact CI evidence" in result.stderr
    assert "passed_ids_sha256" not in result.stdout


def test_low_risk_leaves_select_both_consumers(tmp_path, candidate):
    decision = plan(tmp_path, candidate(
        "src/prajna_core/data/indicators.py", "src/prajna_core/factor/trend.py",
    ))
    assert decision["eligible"]
    assert {"tests/test_v2_factor_trend.py", "tests/test_v2_market_versions.py",
            "tests/test_v2_universe_plan.py"} <= set(decision["selected"])


def test_mode_change_is_not_a_documentation_edit(tmp_path, candidate):
    (tmp_path / "README.md").chmod(0o755)
    env = candidate("README.md")
    assert not plan(tmp_path, env)["eligible"]


def test_shadow_refuses_empty_consumers_even_when_a_boundary_passed(tmp_path, candidate):
    (tmp_path / "tests/conftest.py").write_text("")
    (tmp_path / "tests/test_import_boundaries.py").write_text("def test_boundary(): pass\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "only boundary has tests")
    git(tmp_path, "branch", "-f", "integration", "HEAD")
    env = candidate("README.md")
    env["CI_BASE"] = git(tmp_path, "rev-parse", "HEAD^1")
    assert plan(tmp_path, env)["eligible"]
    result = subprocess.run(
        [sys.executable, str(tmp_path / "scripts/ci.py"), "fast"], cwd=tmp_path,
        env=exact_fixture_env(**env, PYTEST_XDIST_AUTO_NUM_WORKERS="1"),
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "test_v2_define_cli" in result.stderr


@pytest.mark.parametrize(("action", "ok"), [
    ("all", True), ("skip", False), ("clip", False), ("fake_optional", False),
])
def test_shadow_checks_every_mapped_consumer_and_only_the_expected_skip(tmp_path, candidate, action, ok):
    (tmp_path / "tests/conftest.py").write_text("")
    for path in (tmp_path / "tests").glob("test_*.py"):
        text = "def test_planned(): pass\n"
        if path.name in {"test_ml4t_research_extra.py"}:
            text = "import pytest\npytest.importorskip('ml4t.backtest')\n" + text
            if action == "fake_optional":
                text = "import pytest\npytest.skip('other', allow_module_level=True)\n"
        if path.name == "test_v2_define_cli.py":
            body = "import pytest; pytest.skip('consumer')" if action == "skip" else "pass"
            text += f"def test_clipped(): {body}\n"
        path.write_text(text)
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "synthetic consumers")
    git(tmp_path, "branch", "-f", "integration", "HEAD")
    env = candidate("README.md")
    env["CI_BASE"] = git(tmp_path, "rev-parse", "HEAD^1")
    if action == "clip":
        env["PYTEST_ADDOPTS"] = '-k "not clipped"'
    result = subprocess.run(
        [sys.executable, str(tmp_path / "scripts/ci.py"), "fast"], cwd=tmp_path,
        env=exact_fixture_env(**env, PYTEST_XDIST_AUTO_NUM_WORKERS="1"),
        capture_output=True, text=True,
    )
    assert (result.returncode == 0) == ok, result.stderr
    if ok:
        assert "mapped_ids_sha256" in result.stdout
    elif action == "clip":
        assert "overridden test inputs" in result.stderr and "passed_ids_sha256" not in result.stdout
    else:
        assert "mapped" in result.stderr


def test_data_skill_includes_minimal_etf_and_acquisition_consumers(tmp_path, candidate):
    decision = plan(tmp_path, candidate(".github/skills/prajna-data/SKILL.md"))
    assert decision["eligible"] and decision["execute"] == "selected"
    assert {"tests/test_v2_minimal_etf.py", "tests/test_v2_acquire_daily.py",
            "tests/test_v2_sourced_packs.py", "tests/test_v2_standard_selection.py",
            "tests/test_v2_standard_handoff.py", "tests/test_v2_standard_plan.py",
            "tests/test_v2_etf_handoff.py", "tests/test_v2_standard_coordination.py",
            "tests/test_workspace_setup.py"} <= set(decision["selected"])


@pytest.mark.parametrize("lane", ["fast", "ml4t"])
@pytest.mark.parametrize("subset", [False, True])
def test_factor_skip_is_specific_to_linux_case_lane_and_reason(monkeypatch, lane, subset):
    import runpy
    import xml.etree.ElementTree as ET

    verify = runpy.run_path(str(CI))["verify_mapped_cases"]
    module = "tests.test_v2_python_factor"
    name = "test_wrong_dependency_closure_and_changed_payload_cannot_start_worker"
    reason = "macOS restricted Discovery required"
    case = ET.Element("testcase", classname=module, name=name)
    skipped = ET.SubElement(case, "skipped", type="pytest.skip", message=reason)
    scope = ({module}, [f"{module}::{name}"], set())

    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(SystemExit, match="entirely skipped"):
        verify(lane, scope, [case], subset=subset)
    passed = ET.Element("testcase", classname=module, name="test_other_coverage")
    scope[1].append(f"{module}::test_other_coverage")
    verify(lane, scope, [passed, case], subset=subset)
    for cases in ([passed], [passed, case, case]):
        with pytest.raises(SystemExit, match="missing, extra or duplicated"):
            verify(lane, scope, cases, subset=subset)
    with pytest.raises(SystemExit, match="unexpected mapped skip"):
        verify("mac", scope, [case], subset=subset)
    skipped.set("type", "pytest.xfail")
    with pytest.raises(SystemExit, match="unexpected mapped skip"):
        verify(lane, scope, [case], subset=subset)
    skipped.set("type", "pytest.skip")
    skipped.set("message", "other")
    with pytest.raises(SystemExit, match="unexpected mapped skip"):
        verify(lane, scope, [case], subset=subset)
    skipped.set("message", reason)
    case.set("name", "test_other")
    with pytest.raises(SystemExit, match="unexpected mapped skip"):
        verify(lane, scope, [case], subset=subset)
    case.set("name", name)
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(SystemExit, match="unexpected mapped skip"):
        verify(lane, scope, [case], subset=subset)


def test_full_run_records_redacted_skip_types_and_reasons_without_a_mapping(tmp_path):
    (tmp_path / "test_import_boundaries.py").write_text("def test_boundary(): pass\n")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_container_executor.py").write_text(
        "import pytest\n"
        "def test_real_container_strategy_runs_discovery_and_records_boundary(): "
        "pytest.skip('docker CLI is not installed')\n"
        "def test_container_cannot_read_a_host_sentinel_or_open_a_network_socket(): "
        "pytest.skip('docker CLI is not installed /private/secret')\n"
        "def test_trusted_side_rejects_invalid_container_weights(): pytest.xfail('private-message')\n"
    )
    (tests / "test_ml4t_research_extra.py").write_text(
        "import pytest\npytest.skip('/private/collection', allow_module_level=True)\n"
    )
    result = subprocess.run(
        [sys.executable, str(CI), "fast"], cwd=tmp_path,
        env={**os.environ, "GITHUB_EVENT_NAME": "push", "GITHUB_SHA": "",
             "PYTEST_XDIST_AUTO_NUM_WORKERS": "1"},
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout.splitlines()[-1])
    assert receipt["passed"] == 1
    assert "private-message" not in result.stdout and "/private/" not in result.stdout
    assert dict(zip(receipt["skipped"], receipt["skip_details"], strict=True)) == {
        "tests.test_container_executor::test_real_container_strategy_runs_discovery_and_records_boundary":
            ["pytest.skip", "docker_cli"],
        "tests.test_container_executor::test_container_cannot_read_a_host_sentinel_or_open_a_network_socket":
            ["pytest.skip", "unknown"],
        "tests.test_container_executor::test_trusted_side_rejects_invalid_container_weights":
            ["pytest.xfail", "unknown"],
        "::tests.test_ml4t_research_extra": ["untyped", "unknown"],
    }


@pytest.mark.parametrize("ids", [[str(n) for n in range(33)], ["/private/case"]])
def test_full_receipt_refuses_oversized_or_path_bearing_skip_ids(tmp_path, ids):
    (tmp_path / "test_import_boundaries.py").write_text("def test_boundary(): pass\n")
    (tmp_path / "test_optional.py").write_text(
        f"import pytest\n@pytest.mark.parametrize('arg', {ids!r})\n"
        "def test_case(arg): pytest.skip('private-message')\n"
    )
    result = subprocess.run(
        [sys.executable, str(CI), "fast"], cwd=tmp_path,
        env={**os.environ, "GITHUB_EVENT_NAME": "push", "GITHUB_SHA": "",
             "PYTEST_XDIST_AUTO_NUM_WORKERS": "1"},
        capture_output=True, text=True,
    )
    assert result.returncode != 0 and "unsafe skip evidence" in result.stderr
    assert "/private/case" not in result.stdout and "private-message" not in result.stdout
    assert "passed_ids_sha256" not in result.stdout


def test_fast_receipt_separates_optional_sdk_from_passing_cases():
    import importlib.util

    # Exercise the real public parameters, importorskip and xdist JUnit output.
    result = subprocess.run(
        [sys.executable, "-I", str(CI), "fast"], cwd=ROOT,
        env=exact_fixture_env(
            GITHUB_EVENT_NAME="push", GITHUB_SHA="", PYTEST_XDIST_AUTO_NUM_WORKERS="1",
            PYTEST_ADDOPTS="tests/test_v2_shared_pinned_sdk.py "
                           "tests/test_import_boundaries.py::test_repository_packages_respect_the_import_boundary",
        ), text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout.splitlines()[-1])
    if importlib.util.find_spec("baostock") is None:
        assert receipt["passed"] == 1 and len(set(receipt["skipped"])) == 11
        assert receipt["skip_details"] == [["pytest.skip", "missing_baostock"]] * 11
    else:
        assert receipt["passed"] == 12 and not receipt["skipped"]


@pytest.mark.parametrize("lane", ["fast", "ml4t"])
def test_optional_sdk_receipt_requires_all_exact_cases_and_actual_absence(lane, monkeypatch):
    import importlib.metadata
    import runpy

    ci = runpy.run_path(str(CI))
    verify = ci["verify_case_ids"]
    ids = sorted(ci["SDK_CASES"])
    missing = ("pytest.skip", "missing_baostock")
    details = [missing] * len(ids)
    passed = ["tests.test_import_boundaries::test_boundary"]
    assert ci["sdk_expectation"]("mac", []) is None
    assert ci["sdk_expectation"](lane, ["tests/test_import_boundaries.py"]) is None
    verify(lane, passed, [])

    def absent(_package):
        raise importlib.metadata.PackageNotFoundError

    monkeypatch.setattr(importlib.metadata, "version", absent)
    monkeypatch.setattr(importlib.util, "find_spec", lambda _: None)
    assert ci["sdk_expectation"](lane, []) == "missing"
    verify(lane, passed, ids, sdk="missing", details=details)
    for bad_ids, bad_details in (
        ([], []), (ids[1:], details[1:]), (ids * 2, details * 2), (ids, []),
        (ids, [("pytest.xfail", missing[1])] + details[1:]),
        (ids, [("pytest.skip", "unknown")] + details[1:]),
        (ids[1:] + [ids[0] + "PRIVATE_CASE"], details),
    ):
        with pytest.raises(SystemExit) as error:
            verify(lane, passed, bad_ids, sdk="missing", details=bad_details)
        assert "PRIVATE_CASE" not in str(error.value)
    for sdk in (None, "installed"):
        with pytest.raises(SystemExit):
            verify(lane, passed, ids, sdk=sdk, details=details)
    with pytest.raises(SystemExit):
        verify(lane, passed + ids, [], sdk="missing")
    with pytest.raises(SystemExit):
        verify(lane, passed + ids[1:], [], sdk="installed")
    verify(lane, passed + ids, [], sdk="installed")

    monkeypatch.setattr(importlib.metadata, "version", lambda _: "0.9.4")
    with pytest.raises(SystemExit):
        ci["sdk_expectation"](lane, [])
    monkeypatch.setattr(importlib.util, "find_spec", lambda _: object())
    assert ci["sdk_expectation"](lane, []) == "installed"
    monkeypatch.setattr(importlib.metadata, "version", lambda _: "other")
    with pytest.raises(SystemExit):
        ci["sdk_expectation"](lane, [])


def test_redacted_types_do_not_turn_unknowns_into_exemptions():
    import runpy
    import xml.etree.ElementTree as ET

    project = runpy.run_path(str(CI))["skip_detail"]
    case = ET.Element("skipped", type="/private/type", message="macOS restricted Discovery required")
    assert project(case) == ("unknown", "unknown")
    case.set("type", "pytest.skip")
    case.set("message", "runner image 'private-workstation' is not built")
    assert project(case) == ("pytest.skip", "unknown")
    case.set("message", "runner image 'prajnatrade-issue27-runner:local' is not built")
    assert project(case) == ("pytest.skip", "docker_image")
    missing = ET.Element("skipped", message="collection skipped")
    missing.text = """('/private/path', 14, "Skipped: could not import 'ml4t.backtest': No module named 'ml4t'")"""
    assert project(missing) == ("untyped", "missing_ml4t")
    missing.text += " unexpected suffix"
    assert project(missing) == ("untyped", "unknown")


def test_public_legacy_skip_reason_cannot_publish_a_private_parameter_id(tmp_path):
    (tmp_path / "test_import_boundaries.py").write_text("def test_boundary(): pass\n")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_legacy_etf_artifacts_cli.py").write_text(
        "import pytest\n@pytest.mark.parametrize('arg', ['CANARY_SENSITIVE_7'])\n"
        "def test_historical_etf_artifacts_continue_on_current_cli(arg): "
        "pytest.skip('Set PRAJNATRADE_TEST_LEGACY_ETF_SRC to src/ from 2bd3dcf, bcf337f, or c5c0517.')\n"
    )
    result = subprocess.run(
        [sys.executable, str(CI), "fast"], cwd=tmp_path,
        env=exact_fixture_env(GITHUB_EVENT_NAME="push", GITHUB_SHA="",
                              PYTEST_XDIST_AUTO_NUM_WORKERS="1", PYTEST_ADDOPTS="--durations-min=0"),
        capture_output=True, text=True,
    )
    assert result.returncode != 0 and "unsafe skip evidence" in result.stderr
    assert "CANARY_" not in result.stdout + result.stderr
    assert "passed_ids_sha256" not in result.stdout


def test_identity_sets_are_strict_before_any_coverage_summary():
    import runpy

    verify = runpy.run_path(str(CI))["verify_case_ids"]
    good = "tests.test_import_boundaries::test_boundary"
    legacy = ("tests.test_legacy_etf_artifacts_cli::test_historical_etf_artifacts_continue_on_current_cli"
              "[strict-close-discovery-replay]")
    optional = "::tests.test_ml4t_research_extra"
    verify("fast", [good], [legacy, optional])
    for passing, skipped in (
        ([good, good], []), ([good, "tests.test_case::"], []), ([good, "::test_case"], []),
        ([good, "::"], []), ([good], ["::"]), ([good], [legacy, legacy]), ([good, legacy], [legacy]),
        ([good], ["::tests.test_ml4t_other_extra"]), ([good], [legacy + "x"]),
        ([good], [legacy.replace("legacy_etf_artifacts_cli", "other")]),
    ):
        with pytest.raises(SystemExit, match="unsafe"):
            verify("fast", passing, skipped)
    with pytest.raises(SystemExit, match="unsafe"):
        verify("ml4t", [good], [optional])


def test_shadow_ml4t_process_reports_status_without_test_transcript(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy2(ROOT / "scripts/test.sh", scripts)
    (tmp_path / "test_ml4t_research_extra.py").write_text(
        "import os, warnings\n"
        "def test_kept_in_stock_shell():\n"
        "    os.write(1, b'PRIVATE_CHILD_STDOUT\\n')\n"
        "    os.write(2, b'PRIVATE_CHILD_STDERR\\n')\n"
        "    warnings.warn('PRIVATE_CHILD_WARNING', stacklevel=1)\n"
        "    assert os.environ['PYTHONPATH'] == 'src'\n"
    )
    launches = []
    for _ in range(2):
        result = subprocess.run(
            [sys.executable, str(CI), "ml4t"], cwd=tmp_path, check=True, capture_output=True, text=True,
            env=exact_fixture_env(GITHUB_EVENT_NAME="push", GITHUB_SHA="", PYTEST_WORKERS="0",
                                  PYTEST_ADDOPTS="-s -W default --durations-min=0"),
        )
        assert "PRIVATE_CHILD_" not in result.stdout + result.stderr
        header, command, completion, receipt = map(json.loads, result.stdout.splitlines())
        assert header["lane"] == "ml4t" and header["execute"] == "full"
        assert command["pytest_phase"] == "run" and len(command["argv_sha256"]) == 64
        assert completion["pytest_phase"] == "run" and completion["pytest_exit"] == 0
        assert type(completion["elapsed_ms"]) is int and completion["elapsed_ms"] >= 0
        assert receipt["passed"] == 1 and "passed_ids_sha256" in receipt
        launches.append(command["argv_sha256"])
    assert launches[0] == launches[1]


@pytest.mark.parametrize(("scenario", "expected"), [
    ("startup", "mapped pytest collection failed"),
    ("truncated", "incomplete mapped pytest collection"),
    ("oversized", "mapped pytest collection exceeded its byte limit"),
    ("inconsistent", "incomplete or inconsistent mapped pytest collection"),
    ("encoding", "unreadable mapped pytest collection"),
])
def test_mapped_collection_failure_exposes_only_its_status(tmp_path, candidate, scenario, expected):
    if scenario == "startup":
        conftest = (
            "import pytest\n"
            "def pytest_configure(config):\n"
            "    if config.option.collectonly:\n"
            "        raise pytest.UsageError('PRIVATE_COLLECTION_DIAGNOSTIC')\n"
        )
    else:
        trailer = {
            "truncated": "b'PRIVATE_COLLECTION_DIAGNOSTIC'",
            "oversized": "b'X' * (8 * 1024 * 1024 + 1) + b'\\n'",
            "inconsistent": "b'2 tests collected in 0.01s\\n'",
            "encoding": "b'PRIVATE_COLLECTION_DIAGNOSTIC\\xff\\n'",
        }
        conftest = (
            "import os, sys\n"
            "def pytest_unconfigure(config):\n"
            "    if config.option.collectonly:\n"
            "        sys.stdout.flush()\n"
            f"        os.write(1, {trailer[scenario]})\n"
        )
    (tmp_path / "tests/conftest.py").write_text(conftest)
    (tmp_path / "tests/test_v2_define_cli.py").write_text("def test_known_consumer(): pass\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "synthetic collection failure")
    git(tmp_path, "branch", "-f", "integration", "HEAD")
    env = candidate("README.md")
    env["CI_BASE"] = git(tmp_path, "rev-parse", "HEAD^1")
    result = subprocess.run(
        [sys.executable, "-I", str(tmp_path / "scripts/ci.py"), "fast"],
        cwd=tmp_path, env=exact_fixture_env(**env), capture_output=True, text=True,
    )
    assert result.returncode != 0 and expected in result.stderr
    assert "PRIVATE_COLLECTION_DIAGNOSTIC" not in result.stdout + result.stderr
    assert "passed_ids_sha256" not in result.stdout
    telemetry = [json.loads(line) for line in result.stdout.splitlines()]
    assert telemetry[0]["source_verified"] is True
    assert telemetry[-1]["pytest_phase"] == "collect"
    if scenario == "oversized":
        assert "pytest_exit" not in telemetry[-1]
    else:
        assert (telemetry[-1]["pytest_exit"] != 0) == (scenario == "startup")

@pytest.mark.parametrize(("scenario", "expected"), [
    ("launch", "could not launch or read pytest run"),
    ("missing", "missing pytest report"),
    ("encoding", "unreadable pytest report"),
    ("signal", "missing pytest report"),
])
def test_shadow_probe_aborts_safely_without_a_readable_report(tmp_path, scenario, expected):
    # Deliberately use an unverified synthetic shell; the real stock shell is
    # exercised by the success test. No malformed report can act as approval.
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    if scenario != "launch":
        shell = scripts / "test.sh"
        script = "#!/bin/sh\nprintf 'PRIVATE_SHELL_STDOUT\\n'\nprintf 'PRIVATE_SHELL_STDERR\\n' >&2\n"
        if scenario == "encoding":
            script += """
for argument in "$@"; do
  case "$argument" in
    --junitxml=*) printf '%s' '<?xml version="1.0" encoding="PRIVATE-XML-ENCODING"?><testsuite/>' > "${argument#*=}";;
  esac
done
"""
        elif scenario == "signal":
            script += "kill -TERM $$\n"
        shell.write_text(script)
        shell.chmod(0o755)
    result = subprocess.run(
        [sys.executable, "-I", str(CI), "ml4t"], cwd=tmp_path, capture_output=True, text=True,
        env=exact_fixture_env(GITHUB_EVENT_NAME="push", GITHUB_SHA="", PYTEST_WORKERS="0"),
    )
    assert result.returncode != 0 and expected in result.stderr
    text = result.stdout + result.stderr
    assert "PRIVATE_" not in text and "PRIVATE-" not in text and "Traceback" not in text
    assert "passed_ids_sha256" not in result.stdout
    if scenario == "signal":
        assert json.loads(result.stdout.splitlines()[-1])["pytest_exit"] < 0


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


@pytest.mark.parametrize("suffix,ok", [(" (0:01:02)", True), (" (0:01:02) extra", False)])
def test_collection_count_with_elapsed_clock(monkeypatch, suffix, ok):
    import runpy

    # Model pytest's duration suffix without making CI sleep for a minute.
    ci = runpy.run_path(str(CI))
    output = f"tests/test_ci_plan.py::test_one\n1 test collected in 62.51s{suffix}\n"
    monkeypatch.setitem(ci["expected_cases"].__globals__, "pytest_probe", lambda *a, **kw: (0, output))
    if ok:
        assert ci["expected_cases"]("fast", "not isolation", ["tests/test_ci_plan.py"])[1] == [
            "tests.test_ci_plan::test_one"
        ]
    else:
        with pytest.raises(SystemExit, match="inconsistent"):
            ci["expected_cases"]("fast", "not isolation", ["tests/test_ci_plan.py"])


@pytest.mark.parametrize(("error", "category"), [
    ("assert False, 'CANARY'", "assertion"),
    ("raise TimeoutError('CANARY')", "timeout"),
    ("raise subprocess.CalledProcessError(7, 'CANARY')", "subprocess_exit"),
    ("raise FileNotFoundError('CANARY')", "environment"),
])
def test_failure_taxonomy_keeps_junit_private(tmp_path, error, category):
    (tmp_path / "test_import_boundaries.py").write_text(
        "import subprocess\ndef test_failure():\n    " + error + "\n")
    result = subprocess.run(
        [sys.executable, str(CI), "fast"], cwd=tmp_path, capture_output=True, text=True,
        env=exact_fixture_env(GITHUB_SHA="", PYTEST_XDIST_AUTO_NUM_WORKERS="1"), timeout=30,
    )
    assert result.returncode and "first_failed_id_sha256=" in result.stderr
    assert f"category={category} stage=call" in result.stderr
    assert "CANARY" not in result.stdout + result.stderr
    assert "passed_ids_sha256" not in result.stdout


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

    from scripts.ci import pytest_probe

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


@pytest.mark.parametrize("mutation", [
    "extra_container", "container_attribute", "child", "unknown_status",
    "passed_attribute", "nested_property", "nested_skip", "nested_failure",
])
def test_trace_rejects_ambiguous_xml_shape(native_etf_junit, capsys, mutation):
    report, check, digest = native_etf_junit(json.dumps([_NATIVE_ETF_TIMEOUT_ROW]))
    doc = ET.parse(report)
    case = doc.find("testcase")
    if mutation == "passed_attribute":
        case.set("status", "passed")
    elif mutation == "nested_property":
        ET.SubElement(case.find("properties/property"), "property", name=_NATIVE_ETF_PROPERTY)
    elif mutation == "nested_skip":
        ET.SubElement(case.find("properties"), "skipped")
    elif mutation == "nested_failure":
        ET.SubElement(case.find("system-out"), "error")
    elif mutation == "child":
        prop = case.find(f"./properties/property[@name='{_NATIVE_ETF_PROPERTY}']")
        ET.SubElement(prop, "unknown").text = _NATIVE_ETF_PRIVATE
    elif mutation == "container_attribute":
        case.find("properties").set("unknown", _NATIVE_ETF_PRIVATE)
    else:
        ET.SubElement(case, "properties" if mutation == "extra_container" else "passed")
    doc.write(report)
    with pytest.raises(SystemExit) as stopped:
        check(report, 7, "mac")
    log = capsys.readouterr().err
    assert stopped.value.code == 7 and digest in log
    assert _NATIVE_ETF_PREFIX not in log and _NATIVE_ETF_PRIVATE not in log


@pytest.mark.parametrize(("files", "expected"), [
    (["README.md", "docs/guide.md", "CODING_STANDARDS.md", "tests/README.md"], "docs"),
    ([".github/skills/prajna-data/SKILL.md"], "skills"),
    (["docs/a.md", "src/prajna_core/factor/trend.py"], "draft"),
    (["docs/instructions.py"], "draft"),
    ([".github/skills/new/SKILL.md"], "full"),
    (["src/prajna_core/contracts/data.py"], "draft"),
    ([".github/workflows/tests.yml"], "draft"),
])
def test_pr_modes_on_exact_main_merge(tmp_path, candidate, files, expected):
    env = dict(candidate(*files), GITHUB_BASE_REF="main")
    module = runpy.run_path(str(CI))
    with pytest.MonkeyPatch.context() as mp:
        mp.chdir(tmp_path)
        for k, v in env.items():
            mp.setenv(k, v)
        plan_for = module["plan"]
        assert plan_for("unknown")["mode"] == "full"
        trial = plan_for("draft")
        assert trial["mode"] == expected
        if expected == "draft":
            assert "tests/test_import_boundaries.py" in trial["selected"]
            assert trial["execute"] == "selected"
        assert plan_for("ready")["mode"] == ("full" if expected == "draft" else expected)
        mp.setenv("CI_FORCE_FULL", "true")
        assert plan_for("draft")["mode"] == plan_for("ready")["mode"] == "full"
        mp.setenv("CI_FORCE_FULL", "false")
        mp.setenv("CI_HEAD", env["CI_BASE"])
        assert plan_for("draft")["mode"] == "full"


def test_doc_checks_reject_missing_local_links_and_bad_whitespace(tmp_path, candidate, monkeypatch):
    env = candidate("README.md")
    monkeypatch.chdir(tmp_path)
    doc = tmp_path / "README.md"
    check = runpy.run_path(str(CI))["check_docs"]
    doc.write_text("[guide](missing.md)\n")
    with pytest.raises(SystemExit):
        check(env["CI_BASE"], ["README.md"])
    doc.write_text("[guide](README.md#overview)\n")
    check(env["CI_BASE"], ["README.md"])
    doc.write_text("bad spacing   \n")
    with pytest.raises(SystemExit):
        check(env["CI_BASE"], ["README.md"])


def test_extras_only_requires_research_module_and_excludes_unrelated_suite(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_other.py").write_text("def test_unrelated(): assert False\n")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy2(ROOT / "scripts/test.sh", scripts)
    research = tests / "test_ml4t_research_extra.py"

    def run():
        return subprocess.run([sys.executable, "-I", str(CI), "ml4t", "--extras-only"], cwd=tmp_path,
                              env=exact_fixture_env(GITHUB_EVENT_NAME="push", GITHUB_SHA="", PYTEST_WORKERS="0"),
                              capture_output=True, text=True)

    assert run().returncode
    research.write_text("import pytest\npytest.importorskip('missing_optional_fixture')\n")
    failed = run()
    assert failed.returncode and "passed_ids_sha256" not in failed.stdout
    research.write_text("def test_probe(): pass\n")
    success = run()
    assert success.returncode == 0, success.stderr
    assert json.loads(success.stdout.splitlines()[-1])["passed"] == 1


@pytest.mark.parametrize("name", [
    "test_compare_cli", "test_v2_shared_pinned_sdk", "test_container_executor",
])
def test_draft_does_not_guess_marker_or_optional_dependency_ownership(tmp_path, candidate, monkeypatch, name):
    path = f"tests/{name}.py"
    env = candidate(path)
    monkeypatch.chdir(tmp_path)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    choose = runpy.run_path(str(CI))["plan"]
    draft = choose("draft")
    assert draft["mode"] == "draft" and path in draft["omitted"]
    assert "tests/test_import_boundaries.py" in draft["selected"]
    assert choose("ready")["execute"] == "full"


def test_docs_fail_on_incoming_links_to_removed_files(tmp_path, candidate, monkeypatch):
    env = candidate("docs/guide.md")
    monkeypatch.chdir(tmp_path)
    page = tmp_path / "docs/guide.md"
    page.write_text("[root](../README.md#intro)\n")
    (tmp_path / "README.md").unlink()
    with pytest.raises(SystemExit, match="missing local"):
        runpy.run_path(str(CI))["check_docs"](env["CI_BASE"], ["README.md"])


def test_skill_check_rejects_a_skipped_installation(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_workspace_setup.py").write_text(
        "def test_workspace_only_registers_v2_skills_and_retro_is_opt_in():\n"
        "    import pytest; pytest.skip('synthetic')\n")
    result = subprocess.run([sys.executable, "-I", str(CI), "skills"], cwd=tmp_path,
                            env=exact_fixture_env(GITHUB_SHA=""), capture_output=True, text=True)
    assert result.returncode and "no passing tests" in result.stderr


QUICK_CORE = {
    "tests/test_import_boundaries.py", "tests/test_v2_data_contracts.py",
    "tests/test_v2_factor_returns.py", "tests/test_v2_etf_portfolio.py",
    "tests/test_etf_personal_dataset_cli_boundary.py",
}


def invoke_route(path, env, lane="route"):
    output = path.parent / (path.name + ".route")
    return subprocess.run(
        [sys.executable, "-IB", "scripts/ci.py", lane], cwd=path, capture_output=True, text=True,
        env=exact_fixture_env(GITHUB_OUTPUT=str(output), PYTEST_XDIST_AUTO_NUM_WORKERS="1",
                              **{"GITHUB_RUN_ATTEMPT": "1", **env}),
    )


@pytest.mark.parametrize("event,draft", [("push", ""), ("pull_request", "true"), ("pull_request", "false")])
def test_short_branch_route_and_runner_use_identical_impact(tmp_path, candidate, event, draft):
    extra = "tests/test_new_batch.py"
    (tmp_path / extra).write_text("def test_added_consumer(): pass\n")
    for path in QUICK_CORE:
        (tmp_path / path).write_text("def test_core(): pass\n")
    env = candidate("docs/a.md")
    env.update(GITHUB_EVENT_NAME=event, GITHUB_BASE_REF="refactor/minimal", CI_DRAFT=draft,
               GITHUB_REF="refs/heads/refactor/minimal" if event == "push" else "refs/pull/77/merge")
    if event == "push":
        env["CI_HEAD"] = env["GITHUB_SHA"]
    route = invoke_route(tmp_path, env)
    assert route.returncode == 0, route.stderr
    choice = json.loads(route.stdout)
    assert choice["mode"] == "quick" and set(choice["selected"]) == QUICK_CORE | {extra}
    actual = invoke_route(tmp_path, env, "quick")
    assert actual.returncode == 0, actual.stderr
    lines = [json.loads(line) for line in actual.stdout.splitlines() if line.startswith("{")]
    assert lines[0]["selected"] == choice["selected"] and lines[-1]["passed"] == len(QUICK_CORE) + 1


@pytest.mark.parametrize("files,expected", [
    (["docs/start.md", "README.md"], "docs"),
    ([".github/skills/prajna-data/SKILL.md", "docs/end.md"], "skills"),
    (["tests/test_v2_indicators.py", "docs/end.md"], "full"),
    ([".github/skills/new/SKILL.md", "README.md"], "full"),
])
def test_main_push_checks_entire_range_and_identity(tmp_path, candidate, files, expected):
    env = candidate(*files)
    env.update(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/main", CI_HEAD=env["GITHUB_SHA"])
    result = invoke_route(tmp_path, env)
    assert result.returncode == 0, result.stderr
    decision = json.loads(result.stdout)
    assert decision["mode"] == expected and decision["base"] == env["CI_BASE"]
    for patch in ({"CI_BASE": "0" * 40}, {"CI_BASE": env["CI_HEAD"]}, {"CI_HEAD": env["CI_BASE"]},
                  {"GITHUB_REF": "refs/tags/refactor/minimal"}, {"GITHUB_REF": "refs/heads/refactor/minimal-2"},
                  {"CI_FORCE_FULL": "true"}, {"GITHUB_RUN_ATTEMPT": "2"},
                  {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
        result = invoke_route(tmp_path, {**env, **patch})
        assert result.returncode == 0 and json.loads(result.stdout)["mode"] == "full", patch


def test_short_branch_is_never_inferred_from_pr_head(tmp_path, candidate):
    env = candidate("src/prajna_core/factor/trend.py")
    env.update(GITHUB_BASE_REF="main", GITHUB_HEAD_REF="refactor/minimal", CI_DRAFT="false")
    assert json.loads(invoke_route(tmp_path, env).stdout)["mode"] == "full"
    env["GITHUB_BASE_REF"] = "refactor/minimal"
    for patch in ({"CI_FORCE_FULL": "true"}, {"CI_DRAFT": "null"}, {"CI_HEAD": env["CI_BASE"]},
                  {"GITHUB_RUN_ATTEMPT": "2"}, {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
        assert json.loads(invoke_route(tmp_path, {**env, **patch}).stdout)["mode"] == "full", patch


def test_main_push_rejects_deleted_page_backlink_and_transient_code(tmp_path, candidate):
    (tmp_path / "README.md").write_text("[guide](docs/old.md)\n")
    old = tmp_path / "docs/old.md"
    old.parent.mkdir()
    old.write_text("old\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "existing guide")
    before = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "rm", "docs/old.md")
    git(tmp_path, "commit", "-qm", "delete")
    sha = git(tmp_path, "rev-parse", "HEAD")
    env = dict(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/main", CI_FORCE_FULL="false",
               CI_BASE=before, CI_HEAD=sha, GITHUB_SHA=sha)
    result = invoke_route(tmp_path, env)
    assert result.returncode and "missing local Markdown target" in result.stderr
    path = tmp_path / "code.py"
    path.write_text("pass")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "add code")
    git(tmp_path, "revert", "--no-edit", "HEAD")
    sha = git(tmp_path, "rev-parse", "HEAD")
    assert json.loads(invoke_route(tmp_path, dict(env, CI_HEAD=sha, GITHUB_SHA=sha)).stdout)["mode"] == "full"


def test_short_branch_cannot_sign_an_incomplete_graph_or_quick_mapping(tmp_path, candidate):
    env = candidate("docs/readme.md")
    env.update(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/refactor/minimal", CI_HEAD=env["GITHUB_SHA"])
    for base in ("1" * 40, "bad", "0" * 40):
        assert json.loads(invoke_route(tmp_path, dict(env, CI_BASE=base)).stdout)["mode"] == "full"
    prefix = git(tmp_path, "rev-parse", "HEAD^1")
    (tmp_path / ".git/shallow").write_text(prefix + "\n")
    assert json.loads(invoke_route(tmp_path, env).stdout)["mode"] == "full"
    (tmp_path / ".git/shallow").unlink()
    git(tmp_path, "rm", "tests/test_v2_data_contracts.py")
    git(tmp_path, "commit", "-qm", "remove mandatory probe")
    sha = git(tmp_path, "rev-parse", "HEAD")
    choice = json.loads(invoke_route(tmp_path, dict(env, CI_HEAD=sha, GITHUB_SHA=sha)).stdout)
    assert choice["mode"] == "full" and choice["reason"] == "missing test mapping"


def test_short_branch_pure_skill_still_checks_skill_install_and_four_modules(tmp_path, candidate):
    env = candidate(".github/skills/prajna-data/SKILL.md")
    env.update(GITHUB_BASE_REF="refactor/minimal", CI_DRAFT="false")
    route = invoke_route(tmp_path, env)
    choice = json.loads(route.stdout)
    assert choice["mode"] == "quick" and QUICK_CORE <= set(choice["selected"])
    assert "tests/test_v2_standard_coordination.py" in choice["selected"]
    assert (tmp_path.parent / (tmp_path.name + ".route")).read_text().splitlines() == ["mode=quick", "skills=true"]


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_quick_requires_unchanged_affected_expression_consumers(tmp_path, candidate, event):
    consumer = "tests/test_v2_etf_framework.py"
    expected = {"tests/test_v2_factor_expression.py", consumer, "tests/test_v2_factor_fixed.py",
                "tests/test_v2_etf_multi_study.py", "tests/test_v2_etf_multi_board.py"}
    def prepare():
        (tmp_path / "tests/conftest.py").write_text("")
        for path in (tmp_path / "tests").glob("test_*.py"):
            path.write_text("def test_fixture(): pass\n")
        (tmp_path / consumer).write_text("def test_regression(): assert False\n")
    env = candidate("src/prajna_core/factor/expression.py", prepare=prepare)
    env.update(GITHUB_EVENT_NAME=event, GITHUB_BASE_REF="refactor/minimal", CI_DRAFT="false",
               GITHUB_REF="refs/heads/refactor/minimal" if event == "push" else "refs/pull/77/merge")
    if event == "push":
        env["CI_HEAD"] = env["GITHUB_SHA"]
    route = json.loads(invoke_route(tmp_path, env).stdout)
    assert route["mode"] == "quick" and expected <= set(route["selected"])
    assert expected.isdisjoint(route["changes"])
    actual = invoke_route(tmp_path, env, "quick")
    assert actual.returncode and "pytest reported a case failure" in actual.stderr


@pytest.mark.parametrize("path", [
    "src/prajna_core/unmapped/returns.py", "src/prajna_core/data/new_module.py",
    "tests/conftest.py", "uv.lock", "src/prajna_core/registry/packages.py",
    "src/prajna_core/factor/operators.py",
])
def test_short_branch_does_not_guess_unknown_impact(tmp_path, candidate, path):
    env = candidate(path)
    env.update(GITHUB_BASE_REF="refactor/minimal", CI_DRAFT="false")
    assert json.loads(invoke_route(tmp_path, env).stdout)["mode"] == "full"


def test_ready_pr_retarget_to_main_never_keeps_the_short_branch_plan(tmp_path, candidate):
    env = candidate("src/prajna_core/factor/expression.py")
    env.update(GITHUB_BASE_REF="refactor/minimal", CI_DRAFT="false")
    for target, mode in (("refactor/minimal", "quick"), ("main", "full"), ("refactor/minimal", "quick")):
        decision = json.loads(invoke_route(tmp_path, dict(env, GITHUB_BASE_REF=target)).stdout)
        assert decision["mode"] == mode and decision["tested"] == env["GITHUB_SHA"]


@pytest.mark.parametrize("mutation", ["delete", "rename", "repeat"])
def test_quick_unions_known_impact_across_source_changes(tmp_path, candidate, mutation):
    env = candidate("src/prajna_core/factor/trend.py")
    # The push starts after the earlier modification; all affected paths
    # now arrive only through removal, rename or remove/re-add statuses.
    env["CI_BASE"] = env["GITHUB_SHA"]
    source = "src/prajna_core/factor/trend.py"
    if mutation == "rename":
        git(tmp_path, "rm", "src/prajna_core/factor/expression.py")
        git(tmp_path, "mv", source, "src/prajna_core/factor/expression.py")
    else:
        git(tmp_path, "rm", source)
    git(tmp_path, "commit", "-qm", "remove or rename mapped source")
    if mutation == "repeat":
        (tmp_path / source).write_text("replacement")
        git(tmp_path, "add", source)
        git(tmp_path, "commit", "-qm", "restore after removal")
    sha = git(tmp_path, "rev-parse", "HEAD")
    env.update(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/refactor/minimal", CI_HEAD=sha, GITHUB_SHA=sha)
    route = json.loads(invoke_route(tmp_path, env).stdout)
    assert route["mode"] == "quick"
    assert {"tests/test_v2_factor_trend.py", "tests/test_v2_factor_registry.py"} <= set(route["selected"])
    assert "tests/test_v2_factor_trend.py" not in route["changes"]
