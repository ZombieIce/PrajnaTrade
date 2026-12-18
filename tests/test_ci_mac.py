"""Workflow-level controls. Local examples do not certify hosted macOS."""
from pathlib import Path

import pytest


@pytest.mark.parametrize(("attempt", "mode", "selected", "route"), [
    ("1", "", False, "pair"), ("1", "", True, "selected"),
    ("1", "single", False, "full"), ("1", "single", True, "full"),
    ("2", "", False, "full"), ("2", "", True, "full"),
    ("1", "unknown", True, "full"),
])
def test_primary_route_never_splits_selected_or_recovery(attempt, mode, selected, route):
    from scripts.ci_mac import choose_route

    decision = dict(eligible=selected, execute="selected" if selected else "full")
    assert choose_route(decision, attempt, mode) == route


def test_gate_never_counts_missing_cancelled_or_stale_work_as_success():
    from scripts.ci_mac import validate_jobs

    needs = {
        "mac_plan": {"result": "success", "outputs": {"route": "pair", "binding": "a"}},
        "mac_a": {"result": "success"}, "mac_b": {"result": "success"},
    }
    validate_jobs(needs, "pair", "a")
    with pytest.raises(ValueError):
        validate_jobs(needs, "pair", "b")
    for job, record in needs.items():
        for bad in ("skipped", "cancelled", "failure", ""):
            with pytest.raises(ValueError):
                validate_jobs({**needs, job: {**record, "result": bad}}, "pair", "a")
    needs["mac_plan"]["outputs"]["route"] = "full"
    with pytest.raises(ValueError):
        validate_jobs(needs, "full", "a")
    for job in ("mac_a", "mac_b"):
        needs[job]["result"] = "skipped"
    validate_jobs(needs, "full", "a")


@pytest.fixture
def runtime():
    from scripts import ci_isolation as engine
    context = dict(
        scope=engine.HOSTED_CLAIM, tested="a"*40, tree="b"*40, platform="darwin",
        machine="arm64", kernel_sha256="e"*64, cpu_count=3, mac_build="25G342",
        install_profile=engine.HOSTED_INSTALL, python="3.12.10", python_build_sha256="c"*64,
        packages="d"*64, workflow_files="f"*64, workflow="a"*40,
        runner_os="macOS", runner_arch="ARM64", image="20261207.0551.1", image_os="macos26",
        command=list(engine.RUN), instrumentation="a"*64,
    )
    return context


def test_timing_protocol_and_coverage_have_separate_cpu_requirements(runtime):
    from scripts import ci_isolation as engine
    from scripts.ci_mac import check_runtime

    context = runtime
    check_runtime(context, dict(context, cpu_count=4))
    for bad in ({"cpu_count": 0}, {"tested": "f"*40}, {"tree": "d"*40},
                {"workflow": "b"*40}, {"image": "20261207.0552.1"}, {"packages": "a"*64},
                {"scope": engine.LOCAL_ENGINE}, {"runner_os": "Linux"}):
        with pytest.raises(ValueError):
            check_runtime(context, dict(context, **bad))


def test_raw_plan_must_match_digest_from_the_producing_job(tmp_path):
    from scripts.ci_mac import digest, read_bound

    path = tmp_path / "receipt.json"
    path.write_text('{"value":1}\n')
    assert read_bound(path, digest({"value": 1})) == {"value": 1}
    path.write_text('{"value":2}\n')
    for bad in ("", digest({"value": 1})):
        with pytest.raises(ValueError):
            read_bound(path, bad)


def test_public_mac_check_requires_successful_jobs_and_current_attempt_artifacts():
    import yaml

    jobs = yaml.safe_load((Path(__file__).resolve().parents[1] / ".github/workflows/tests.yml").read_text())["jobs"]
    gate = jobs["test-isolation"]
    assert gate["name"] == "pytest (isolation, macos)"
    assert gate["if"] == "${{ always() }}"
    assert set(gate["needs"]) == {"mac_plan", "mac_a", "mac_b"}
    for job_id in (*gate["needs"], "test-isolation"):
        job = jobs[job_id]
        steps = job["steps"]
        if job_id == "mac_plan":
            opt_in = job["env"]["MAC_ADAPTIVE"]
            assert job["runs-on"] == opt_in[:-3] + " && 'ubuntu-latest' || 'macos-latest' }}"
        else:
            assert job["runs-on"] == ("ubuntu-latest" if job is gate else "macos-latest")
        assert any(s.get("run") == "python -I scripts/ci_mac.py" and "if" not in s for s in steps)
        if job_id in ("mac_a", "mac_b"):
            assert job["needs"] == "mac_plan"
            assert job["if"] == "${{ needs.mac_plan.outputs.route == 'pair' || needs.mac_plan.outputs.route == 'adaptive' }}"
        for step in steps:
            if "-artifact@" in step.get("uses", ""):
                key = step["with"].get("name") or step["with"]["pattern"]
                assert "github.run_attempt" in key and "github.run_id" in key


def test_complete_gate_checks_native_origin_shards_and_attempt(tmp_path, runtime, monkeypatch, capsys):
    """Pure offline inputs. No production runner or artifact claim."""
    import json

    from scripts import ci_isolation as engine
    from scripts import ci_mac as mac

    monkeypatch.setattr(mac.ci, "git", lambda *args: runtime["tree"])
    monkeypatch.setenv("GITHUB_WORKFLOW_SHA", runtime["workflow"])
    inventory = {engine.NATIVE_SENTINEL: "redacted", "9"*64: "redacted"}
    plan = dict(schema=engine.SCHEMA, identity=runtime, inventory=inventory,
                collection_skips={}, shards=engine.split(inventory, {}), known_weights=0,
                history_sha256=mac.HISTORY_SHA)
    engine.write(tmp_path / "mac_plan.json", plan)
    needs = {"mac_plan": {"outputs": {"checksum": mac.digest(plan)}}}
    for index, job in enumerate(["mac_a", "mac_b"]):
        ids = plan["shards"][index]
        report = dict(exit=0, errors=0, inventory=[], collection_skips={}, worker_collections=[ids],
                      phases={ids[0]: [[p, "passed", 5, None] for p in engine.PHASES]})
        receipt = dict(job=job, binding="current", identity=runtime, report=report, plan=mac.digest(plan),
                       junit_ids=ids, junit_digest="1"*64)
        path = tmp_path / (job + ".json")
        engine.write(path, receipt)
        needs[job] = {"outputs": {"checksum": mac.digest(receipt)}}
    mac.reconcile(tmp_path, needs, runtime["tested"], "current")
    assert json.loads(capsys.readouterr().out)["passed"] == 2
    for change in ({"binding": "prior"}, {"job": "mac_a"}, {"plan": "foreign"}, {"junit_ids": []}):
        wrong = dict(receipt, **change)
        path.write_text(engine.encoded(wrong))
        needs["mac_b"]["outputs"]["checksum"] = mac.digest(wrong)
        with pytest.raises(ValueError):
            mac.reconcile(tmp_path, needs, runtime["tested"], "current")
    assert not capsys.readouterr().out


def test_equal_length_junit_substitution_cannot_prove_assignment():
    from hashlib import sha256

    from scripts.ci_mac import junit_node_ids

    assigned = [sha256(b"tests/test_price.py::TestFoo::test_one[1.2]").hexdigest(),
                sha256(b"tests/extras/test_price.py::test_two").hexdigest()]
    cases = ["tests.test_price.TestFoo::test_one[1.2]", "tests.extras.test_price::test_two"]
    assert junit_node_ids(cases, assigned) == sorted(assigned)
    for wrong in (cases[:1] * 2, [cases[0], "tests.extras.test_price::test_three"]):
        with pytest.raises(ValueError):
            junit_node_ids(wrong, assigned)


def test_environment_drift_reports_only_changed_dimensions(runtime, capsys):
    from scripts.ci_mac import check_runtime

    changed = dict(runtime, packages="9"*64, image="20261215.0569.1", cpu_count=4)
    with pytest.raises(ValueError, match="image,packages"):
        check_runtime(runtime, changed)
    err = capsys.readouterr().err
    assert "environment" in err and "image,packages" in err
    assert "cpu_count" not in err and changed["packages"] not in err
