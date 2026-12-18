"""Offline synthetic exercise for the disposable Mac pilot."""
import copy

import pytest
from scripts import ci_isolation as engine
from scripts import ci_mac as mac


@pytest.fixture
def context():
    return dict(scope=engine.HOSTED_CLAIM, tested="a"*40, tree="b"*40, platform="darwin",
                machine="arm64", kernel_sha256="e"*64, cpu_count=3, mac_build="25G342",
                install_profile=engine.HOSTED_INSTALL, python="3.12.10", python_build_sha256="c"*64,
                packages="d"*64, workflow_files="f"*64, workflow="a"*40, runner_os="macOS",
                runner_arch="ARM64", image="20261207.0551.1", image_os="macos26",
                command=list(engine.RUN), instrumentation="a"*64)


def test_route(context):
    from scripts.ci_427 import choose

    assert choose(context, context, "auto") == ("pair", [])
    assert choose(context, dict(context, cpu_count=4), "auto") == ("pair", [])
    drift = dict(context, image="20261215.0569.1", packages="f"*64)
    assert choose(context, drift, "auto") == ("fallback", ["image", "packages"])
    assert choose(context, context, "inject") == ("injected", ["packages"])
    assert choose(context, None, "single") == ("single", [])
    for bad in (None, {}, dict(drift, workflow="1"*40), dict(drift, tested="c"*40),
                dict(drift, tree="2"*40), dict(drift, runner_arch="X64"),
                dict(drift, instrumentation="9"*64), dict(drift, python="3.13.1"),
                dict(drift, install_profile="other"), dict(drift, extra="secret")):
        with pytest.raises((KeyError, ValueError, TypeError)):
            choose(context, bad, "auto")


def example(context, mode, *, matched=False):
    from scripts import ci_427 as trial

    inventory = {engine.NATIVE_SENTINEL: "redacted", "9"*64: "redacted"}
    weights = engine.history_weights(mac.HISTORY, mac.HISTORY_SHA)
    plan = dict(schema=engine.SCHEMA, identity=context, inventory=inventory,
                collection_skips={}, shards=engine.split(inventory, weights),
                known_weights=len(set(weights) & set(inventory)), history_sha256=mac.HISTORY_SHA)
    key = "5"*64
    ready = {"mac_a": dict(binding=key, job="mac_a", plan=plan, identity=context)}
    if mode != "single":
        peer = dict(context, packages="f"*64) if mode == "auto" and not matched else context
        ready["mac_b"] = dict(binding=key, job="mac_b", plan=None, identity=peer)
    decision = trial.preflight(ready, key, mode, context["tested"], context["tree"], context["workflow"])
    done = {}
    for job in ready:
        arm = trial.arm_for(job, decision["route"])
        payload = dict(job=job, decision=decision, identity=ready[job]["identity"], arm=arm,
                       report=None, junit_ids=[], junit_skips=[])
        if arm != "idle":
            ids = engine.validate_plan(plan)[arm]
            payload["junit_ids"] = sorted(ids)
            payload["report"] = dict(exit=0, errors=0, inventory=[], collection_skips={},
                                     worker_collections=[ids], phases={i: [[p, "passed", 10, None]
                                     for p in engine.PHASES] for i in ids})
        done[job] = payload
    return ready, done, key


@pytest.mark.parametrize("mode,route", [("single", "single"), ("auto", "fallback"), ("inject", "injected")])
def test_complete_recovery_or_nothing(context, mode, route):
    from scripts import ci_427 as trial

    ready, done, key = example(context, mode)
    def verify(items, receipts):
        return trial.audit(items, receipts, key, mode, context["tested"], context["tree"], context["workflow"])

    result = verify(ready, done)
    assert result["route"] == route and result["passed"] == 2
    for change in ("exit", "teardown", "missing", "stale", "junit", "decision", "identity", "extra"):
        bad = copy.deepcopy(done)
        a = bad["mac_a"]
        if change == "exit":
            a["report"]["exit"] = 1
        elif change == "teardown":
            a["report"]["phases"][engine.NATIVE_SENTINEL][-1][1] = "failed"
        elif change == "missing":
            del bad["mac_a"]
        elif change == "stale":
            a["decision"]["binding"] = "0"*64
        elif change == "junit":
            a["junit_ids"].pop()
        elif change == "identity":
            a["identity"]["cpu_count"] += 1
        elif change == "decision":
            a["decision"]["route"] = "pair"
        else:
            bad["mac_c"] = a
        with pytest.raises(ValueError):
            verify(ready, bad)
    if mode != "single":
        done["mac_b"]["report"] = done["mac_a"]["report"]
        with pytest.raises(ValueError):
            verify(ready, done)
        with pytest.raises(ValueError):
            verify({"mac_a": ready["mac_a"]}, done)


def test_pair_and_single_are_phase_identical(context):
    from scripts import ci_427 as trial

    summaries = []
    for mode in ("auto", "single"):
        ready, done, key = example(context, mode, matched=True)
        args = key, mode, context["tested"], context["tree"], context["workflow"]
        summaries.append(trial.audit(ready, done, *args))
        if mode == "auto":
            assert summaries[-1]["route"] == "pair"
            done["mac_b"]["report"] = done["mac_a"]["report"]
            with pytest.raises(ValueError):
                trial.audit(ready, done, *args)
    assert summaries[0]["phase_digest"] == summaries[1]["phase_digest"]


def test_aggregate_binds_digests_and_producer_results(context, tmp_path):
    from scripts import ci_427 as trial

    ready, done, _ = example(context, "auto")
    needs = {"admit": {"result": "success"}}
    for role in ready:
        engine.write(tmp_path / f"{role}.ready.json", ready[role])
        engine.write(tmp_path / f"{role}.done.json", done[role])
        needs[role] = dict(result="success", outputs=dict(ready_digest=mac.digest(ready[role]),
                                                         result_digest=mac.digest(done[role])))
    assert trial.gather(tmp_path, needs, "auto") == (ready, done)
    for role in needs:
        for status in ("cancelled", "failure", "skipped", "timed_out"):
            with pytest.raises(ValueError):
                trial.gather(tmp_path, {**needs, role: dict(result=status)}, "auto")
    for field in ("ready_digest", "result_digest"):
        bad = copy.deepcopy(needs)
        bad["mac_b"]["outputs"][field] = "0"*64
        with pytest.raises(ValueError):
            trial.gather(tmp_path, bad, "auto")


def test_pilot_workflows_are_scoped_and_serial():
    from pathlib import Path

    import yaml

    root = Path(".github/workflows")
    base = "pilot/427-preflight-base-v3"
    for name in ("tests", "ml4t-research", "package-imports"):
        triggers = yaml.safe_load((root / (name + ".yml")).read_text())[True]
        assert triggers == {"pull_request": {"branches-ignore": [base]}, "push": {"branches": ["main"]}}
    pilot = yaml.safe_load((root / "427-pilot.yml").read_text())
    assert pilot[True] == {"pull_request": {"types": ["opened"], "branches": [base]}}
    arm = yaml.safe_load((root / "427-arm.yml").read_text())
    assert list(arm[True]) == ["workflow_call"]
    assert list(arm["jobs"]) == ["admit", "mac_a", "mac_b", "audit"]
    before = "admission"
    for slot in ("auto1", "auto2", "single1"):
        job = pilot["jobs"][slot]
        assert job["with"]["slot"] == slot
        assert before in job["needs"]
        before = slot
    assert set(pilot["jobs"]) == {"admission", "auto1", "auto2", "single1"}
    assert pilot["jobs"]["auto1"]["with"]["mode"] == "auto"
    assert pilot["jobs"]["auto2"]["with"]["mode"] == (
        "${{ needs.auto1.outputs.route == 'pair' && 'inject' || 'auto' }}")
    assert pilot["jobs"]["single1"]["with"]["mode"] == "single"


@pytest.mark.parametrize("fault", ["count", "state", "label", "blank", "busy", "clear"])
def test_contention_snapshot_fails_closed(monkeypatch, fault):
    import io
    import json

    from scripts import ci_346_gate as guard

    def response(request, timeout):
        if "/jobs?" in request.full_url:
            job = dict(id=77, status="novel" if fault == "state" else "queued",
                       labels=[{"blank": "  ", "label": None, "busy": "macos-latest"}.get(fault, "ubuntu-latest")])
            data = dict(total_count=2 if fault == "count" else 1, jobs=[job])
        else:
            runs = [dict(id=22)] if "status=queued" in request.full_url else []
            data = dict(total_count=len(runs), workflow_runs=runs)
        return io.BytesIO(json.dumps(data).encode())

    for name, value in {"GITHUB_API_URL": "https://example.invalid", "GH_TOKEN": "dummy",
                        "GITHUB_RUN_ID": "11", "GITHUB_REPOSITORY": "fake/fixture"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(guard.urllib.request, "urlopen", response)
    if fault == "clear":
        guard.check()
    else:
        with pytest.raises(ValueError):
            guard.check()
