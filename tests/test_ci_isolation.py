"""Synthetic engineering controls; not native macOS acceptance."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from scripts.ci_isolation import INSTRUMENTATION_FILES

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def suite(tmp_path):
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    (root / "tests").mkdir()
    for name in INSTRUMENTATION_FILES:
        shutil.copyfile(ROOT / "scripts" / name, root / "scripts" / name)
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


@pytest.fixture
def foreign_spool(suite, monkeypatch):
    # The assignment already exists by pytest's bootstrap/config discovery.
    # Include a separate absolute pytest config with no isolation registration.
    spool = (suite.parent / "foreign temp" / "deeper").resolve()
    spool.mkdir(parents=True)
    (spool / "pytest.ini").write_text("[pytest]\n")
    monkeypatch.setenv("TMPDIR", str(spool))


def relocated_checkout(suite):
    alternate = suite.parent / "different absolute checkout" / "deep" / "source"
    alternate.parent.mkdir(parents=True)
    return shutil.copytree(suite, alternate)


def invoke(root, *args, expected=0, fixture=True):
    env = {name: value for name, value in os.environ.items() if not name.startswith((
        "CI_", "GITHUB_", "PYTEST_", "PYTHONPATH", "PYTHONHOME", "RUNNER_",
    ))}
    env.update(PYTHONDONTWRITEBYTECODE="1")
    command = [sys.executable, "-I", "scripts/ci_isolation.py"]
    if fixture:
        command.append("--engine-fixture")
    result = subprocess.run(
        [*command, *map(str, args)],
        cwd=root, env=env, capture_output=True, text=True, timeout=45,
    )
    assert (result.returncode == 0) == (expected == 0), result.stdout + result.stderr
    return result


def test_collection_is_independent_deterministic_and_redacted(suite):
    first = suite.parent / "first.json"
    second = suite.parent / "second.json"
    invoke(suite, "collect", first)
    invoke(relocated_checkout(suite), "collect", second)
    manifest = json.loads(first.read_text())
    assert first.read_bytes() == second.read_bytes()
    assert sorted(map(len, manifest["shards"])) == [2, 2]
    assigned = [ident for shard in manifest["shards"] for ident in shard]
    assert len(assigned) == len(set(assigned)) == len(manifest["inventory"]) == 4
    assert set(assigned) == set(manifest["inventory"])
    assert "canary-do-not-disclose" not in first.read_text()


@pytest.mark.usefixtures("foreign_spool")
def test_real_pytest_phases_and_shard_partition(suite):
    plan = suite.parent / "plan.json"
    receipts = [suite.parent / f"{arm}.json" for arm in ("single", "first", "second")]
    summary = suite.parent / "summary.json"
    invoke(suite, "collect", plan)
    for arm, receipt in zip(("full", "0", "1"), receipts, strict=True):
        observed = invoke(suite, "run", plan, arm, receipt)
        assert "PytestUnknownMarkWarning" not in observed.stdout + observed.stderr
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
    mutations = {
        "unknown-origin": lambda case: case["origin"].update(external="redacted-input-canary"),
        "unknown-identity": lambda case: case["identity"].update(secret="redacted-input-canary"),
        "raw-run-field": lambda case: case["origin"].update(run="redacted-input-canary"),
        "missing-collection": lambda case: case["report"]["worker_collections"].pop(),
        "extra-phase": lambda case: next(iter(case["report"]["phases"].values())).append(
            ["teardown", "passed", 1, None],
        ),
        "missing-execution": lambda case: case["report"]["phases"].pop(next(iter(case["report"]["phases"]))),
        "nonpassing-job": lambda case: case["report"].update(exit=124),
        "quiet-errors": lambda case: case["report"].update(errors=1),
        "wrong-skip": lambda case: case["report"]["collection_skips"].update(
            {"tests/test_ml4t_research_extra.py": "unknown"},
        ),
    }
    malformed = []
    for name, alter in mutations.items():
        altered = json.loads(receipts[2].read_text())
        alter(altered)
        artifact = suite.parent / f"{name}.json"
        artifact.write_text(json.dumps(altered))
        malformed.append(artifact)
    for last in (receipts[1], bad, suite.parent / "absent.json", *malformed):
        failure = suite.parent / "not-green.json"
        result = invoke(suite, "compare", plan, *receipts[:2], last, failure, expected=1)
        assert "redacted-input-canary" not in result.stdout + result.stderr
        assert not failure.exists()


def test_history_is_content_pinned_and_deterministic_for_new_cases(suite):
    plan = suite.parent / "case-plan.json"
    invoke(suite, "collect", plan)
    inventory = json.loads(plan.read_text())["inventory"]
    by_name = {name.split("::")[1]: ident for ident, name in inventory.items()}
    history = suite.parent / "past.json"
    history.write_text(json.dumps({
        "schema": 2, "scope": "local-calibration",
        "weights_us": {by_name["test_a"]: 100, by_name["test_b"]: 1, by_name["test_c"]: 1},
        "matched": 3,
    }))
    before = suite.parent / "bad-plan.json"
    invoke(suite, "collect", before, "--history", history, "--history-sha256", "a" * 64, expected=1)
    assert not before.exists()
    digest = hashlib.sha256(history.read_bytes()).hexdigest()
    output = suite.parent / "weighted.json"
    invoke(suite, "collect", output, "--history", history, "--history-sha256", digest)
    result = json.loads(output.read_text())
    assert [len(bucket) for bucket in result["shards"]] == [1, 3]
    assert result["shards"][0] == [by_name["test_a"]]
    assert result["history_sha256"] == digest
    relocated = suite.parent / "weighted-elsewhere.json"
    invoke(relocated_checkout(suite), "collect", relocated, "--history", history, "--history-sha256", digest)
    assert relocated.read_bytes() == output.read_bytes()
    stale = json.loads(history.read_text())
    stale.update(schema=1, scope="hosted-macos")
    history.write_text(json.dumps(stale))
    stale_hash = hashlib.sha256(history.read_bytes()).hexdigest()
    legacy = suite.parent / "stale-output.json"
    rejected = invoke(suite, "collect", legacy, "--history", history, "--history-sha256", stale_hash, expected=1)
    assert "unapproved history provenance" in rejected.stderr
    assert not legacy.exists()


def test_setup_skip_and_teardown_failure_are_not_normalized_into_a_pass(suite):
    fixture = suite / "tests" / "test_native.py"
    with fixture.open("a") as stream:
        stream.write(
            "@pytest.fixture\n"
            "def setup_skip():\n    pytest.skip('macOS bootstrap failure simulation')\n"
            "def test_e(setup_skip):\n    assert False\n"
            "@pytest.fixture\n"
            "def teardown_error():\n    yield\n    raise RuntimeError('phase-failure-canary')\n"
            "def test_f(teardown_error):\n    assert True\n"
        )
    subprocess.run(["git", "add", str(fixture)], cwd=suite, check=True)
    subprocess.run(
        ["git", "-c", "user.name=CI", "-c", "user.email=ci@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "-qm", "synthetic phase controls"],
        cwd=suite, check=True,
    )
    plan = suite.parent / "phase-plan.json"
    full = suite.parent / "phase-full.json"
    invoke(suite, "collect", plan)
    invoke(suite, "run", plan, "full", full, expected=1)
    assert "phase-failure-canary" not in full.read_text()
    ledger = json.loads(full.read_text())["report"]
    inventory = json.loads(plan.read_text())["inventory"]
    by_name = {name.split("::")[1]: ident for ident, name in inventory.items()}
    skipped = ledger["phases"][by_name["test_e"]]
    assert [row[:2] for row in skipped] == [["setup", "skipped"], ["teardown", "passed"]]
    assert skipped[0][3] == ["pytest.skip", "macos_bootstrap"]
    failed = ledger["phases"][by_name["test_f"]]
    assert [row[:2] for row in failed] == [["setup", "passed"], ["call", "passed"], ["teardown", "failed"]]
    assert ledger["exit"] != 0
    result = suite.parent / "phase-result.json"
    invoke(suite, "compare", plan, full, full, full, result, expected=1)
    assert not result.exists()


def test_structural_fixture_never_certifies_hosted_or_missing_native_sentinel(suite):
    plan = suite.parent / "forged-plan.json"
    invoke(suite, "collect", plan)
    observed = json.loads(plan.read_text())
    observed["identity"]["scope"] = "hosted-macos"
    observed["identity"]["platform"] = "darwin"
    forged = suite.parent / "forged-hosted.json"
    forged.write_text(json.dumps(observed))
    output = suite.parent / "forged-verdict.json"
    invoke(suite, "compare", forged, forged, forged, forged, output,
           "--expected-run", 1, "--expected-attempt", 1, "--expected-round", 1,
           "--require-hosted", expected=1)
    assert not output.exists()
    if sys.platform == "darwin":
        result = invoke(suite, "collect", output, expected=1, fixture=False)
        assert "missing native isolation sentinel" in result.stderr
        assert not output.exists()


@pytest.mark.usefixtures("foreign_spool")
def test_all_arms_with_matching_unapproved_skips_still_fail(suite):
    fixture = suite / "tests" / "test_native.py"
    fixture.write_text(
        "import pytest\npytestmark = pytest.mark.isolation\n"
        "@pytest.fixture(autouse=True)\n"
        "def approval_is_not_inferred_from_text():\n"
        "    pytest.skip('macOS bootstrap failure simulation')\n"
        "def test_a(): assert True\n"
        "def test_b(): assert True\n"
    )
    subprocess.run(["git", "add", str(fixture)], cwd=suite, check=True)
    subprocess.run(
        ["git", "-c", "user.name=CI", "-c", "user.email=ci@example.invalid",
         "-c", "commit.gpgsign=false", "commit", "-qm", "synthetic all-skipped lane"],
        cwd=suite, check=True,
    )
    plan = suite.parent / "all-skip-plan.json"
    invoke(suite, "collect", plan)
    receipts = [suite.parent / f"all-skip-{arm}.json" for arm in ("full", "0", "1")]
    for arm, receipt in zip(("full", "0", "1"), receipts, strict=True):
        result = invoke(suite, "run", plan, arm, receipt, expected=1)
        assert "unapproved runtime item/phase skip" in result.stderr
        assert json.loads(receipt.read_text())["report"]["exit"] == 0
    output = suite.parent / "all-skip-verdict.json"
    invoke(suite, "compare", plan, *receipts, output, expected=1)
    assert not output.exists()


def test_two_shards_prove_full_execution_without_a_third_run(suite):
    from scripts import ci_isolation, ci_mac

    path = suite.parent / "plan.json"
    invoke(suite, "collect", path)
    plan = ci_isolation.read(path)
    reports = {}
    for arm in ("0", "1"):
        dest = suite.parent / (arm + ".json")
        invoke(suite, "run", path, arm, dest)
        reports[arm] = ci_isolation.read(dest)["report"]
    result = ci_mac.coverage(plan, reports)
    assert result["passed"] == 4 and result["skipped"] == []
    with pytest.raises(ValueError):
        ci_mac.coverage(plan, {"0": reports["0"]})
    with pytest.raises(ValueError):
        ci_mac.coverage(plan, {"0": reports["0"], "1": reports["0"]})
    records = next(iter(reports["1"]["phases"].values()))
    records[-1][1] = "failed"
    with pytest.raises(ValueError):
        ci_mac.coverage(plan, reports)


def test_native_collection_failure_has_a_private_stage(suite, monkeypatch, capsys):
    from scripts import ci_isolation as engine

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.chdir(suite)
    (suite / "tests/test_broken.py").write_text("raise RuntimeError('PRIVATE_COLLECTION')\n")
    report, _ = engine.probe(engine.COLLECT)
    with pytest.raises(ValueError):
        engine.validate_collection(report)
    out, err = capsys.readouterr()
    assert "stage=native_collect" in err and "PRIVATE_COLLECTION" not in out + err

    monkeypatch.setattr(sys, "executable", str(suite / "PRIVATE_MISSING"))
    with pytest.raises(FileNotFoundError):
        engine.probe(engine.COLLECT)
    out, err = capsys.readouterr()
    assert "category=environment stage=native_collect" in err and "PRIVATE_MISSING" not in out + err


@pytest.mark.parametrize("collecting,fail", [(True, False), (False, False), (False, True)])
def test_mac_probe_private_workspaces_preserve_observer_and_assignment(tmp_path, monkeypatch, collecting, fail):
    from types import SimpleNamespace

    from scripts import ci_isolation as engine

    if sys.platform != "darwin":
        # Exercise the command builder only, never simulate native acceptance.
        monkeypatch.setattr(engine, "sys", SimpleNamespace(platform="darwin", executable=sys.executable, stderr=sys.stderr))
        monkeypatch.setattr(engine, "MAC_TEMP", str(tmp_path))
    args = engine.COLLECT if collecting else engine.RUN
    workspaces = []

    def capture(command, env, *, phase, timeout, quiet):
        assert command[6:6 + len(args)] == list(args)
        assert timeout == (300 if collecting else engine.ci.RUN_TIMEOUT_SECONDS)
        assert env.get("TMPDIR") == os.environ.get("TMPDIR")
        report = Path(command[5].split("=", 1)[1])
        options = [Path(x.split("=", 1)[1]) for x in command if x.startswith("--basetemp=")]
        if collecting:
            assert not options
        else:
            path, = options
            assert path.parent.parent == Path(engine.MAC_TEMP)
            assert not path.exists() and path.parent.stat().st_mode & 0o777 == 0o700
            assert path.parent != report.parent
            assignment, = [Path(x.split("=", 1)[1]) for x in command if x.startswith("--isolation-assignment=")]
            assert json.loads(assignment.read_text()) == ["example"]
            workspaces.append(path.parent)
            path.mkdir()
            (path / "sentinel").touch()
            if fail:
                raise TimeoutError
        report.write_text('{"exit":0}')
        return 0, ""

    monkeypatch.setattr(engine.ci, "supervised_pytest", capture)
    for _ in range(2):
        if fail:
            with pytest.raises(TimeoutError):
                engine.probe(args, assignment={"example"})
        else:
            engine.probe(args, assignment=None if collecting else {"example"})
    if not collecting:
        assert len(set(workspaces)) == 2 and all(not p.exists() for p in workspaces)
