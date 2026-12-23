"""Fail-closed checks for the opt-in adaptive Mac route."""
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
    from scripts.ci_adaptive import choose

    assert choose(context, context) == ("pair", [])
    assert choose(context, dict(context, cpu_count=4)) == ("pair", [])
    drift = dict(context, image="20261215.0569.1", packages="f"*64)
    assert choose(context, drift) == ("fallback", ["image", "packages"])
    for bad in (None, {}, dict(drift, workflow="1"*40), dict(drift, tested="c"*40),
                dict(drift, tree="2"*40), dict(drift, runner_arch="X64"),
                dict(drift, instrumentation="9"*64), dict(drift, python="3.13.1"),
                dict(drift, install_profile="other"), dict(drift, extra="secret"),
                dict(drift, kernel_sha256="6"*64), dict(drift, python="3.12.11")):
        with pytest.raises((KeyError, ValueError, TypeError)):
            choose(context, bad)


def example(context, *, matched=False):
    from scripts import ci_adaptive as trial
    from test_ci_native_groups import plan_for, sample

    plan = plan_for(context)
    key = "5"*64
    ready = {"mac_a": dict(binding=key, job="mac_a", plan=plan, identity=context)}
    peer = context if matched else dict(context, packages="f"*64)
    ready["mac_b"] = dict(binding=key, job="mac_b", plan=None, identity=peer)
    decision = trial.preflight(ready, key, context["tested"], context["tree"], context["workflow"])
    done = {}
    for job in ready:
        arm = trial.arm_for(job, decision["route"])
        payload = dict(job=job, decision=decision, identity=ready[job]["identity"], arm=arm,
                       report=None, junit_ids=[], junit_skips=[])
        if matched:
            payload["report"] = sample(plan, job, ready[job]["identity"], key)
            payload["junit_ids"] = sorted(i for row in payload["report"] for i in row["junit_ids"])
        elif arm != "idle":
            ids = engine.validate_plan(plan)[arm]
            payload["junit_ids"] = sorted(ids)
            payload["report"] = dict(exit=0, errors=0, inventory=[], collection_skips={},
                                     worker_collections=[ids], phases={i: [[p, "passed", 10, None]
                                     for p in engine.PHASES] for i in ids})
        done[job] = payload
    return ready, done, key


def test_complete_recovery_or_nothing(context):
    from scripts import ci_adaptive as trial

    ready, done, key = example(context)

    def verify(items, receipts):
        return trial.audit(items, receipts, key, context["tested"], context["tree"], context["workflow"])

    result = verify(ready, done)
    assert result["route"] == "fallback" and result["passed"] == len(ready["mac_a"]["plan"]["inventory"])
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
    done["mac_b"]["report"] = done["mac_a"]["report"]
    with pytest.raises(ValueError):
        verify(ready, done)
    with pytest.raises(ValueError):
        verify({"mac_a": ready["mac_a"]}, done)


def test_pair_and_fallback_are_phase_identical(context):
    from scripts import ci_adaptive as trial

    summaries = []
    for matched in (True, False):
        ready, done, key = example(context, matched=matched)
        args = key, context["tested"], context["tree"], context["workflow"]
        summaries.append(trial.audit(ready, done, *args))
        if matched:
            assert summaries[-1]["route"] == "pair"
            done["mac_b"]["report"] = done["mac_a"]["report"]
            with pytest.raises(ValueError):
                trial.audit(ready, done, *args)
    assert summaries[0]["phase_digest"] == summaries[1]["phase_digest"]


def test_aggregate_binds_digests_and_producer_results(context, tmp_path):
    from scripts import ci_adaptive as trial

    ready, done, _ = example(context)
    needs = {"mac_plan": {"result": "success"}}
    for role in ready:
        engine.write(tmp_path / f"{role}.ready.json", ready[role])
        engine.write(tmp_path / f"{role}.done.json", done[role])
        needs[role] = dict(result="success", outputs=dict(ready_digest=mac.digest(ready[role]),
                                                         result_digest=mac.digest(done[role])))
    assert trial.gather(tmp_path, needs) == (ready, done)
    for role in needs:
        for status in ("cancelled", "failure", "skipped", "timed_out"):
            with pytest.raises(ValueError):
                trial.gather(tmp_path, {**needs, role: dict(result=status)})
    for field in ("ready_digest", "result_digest"):
        bad = copy.deepcopy(needs)
        bad["mac_b"]["outputs"][field] = "0"*64
        with pytest.raises(ValueError):
            trial.gather(tmp_path, bad)


def test_source_must_be_first_attempt_full_and_same_repo(monkeypatch):
    from scripts import ci_adaptive as trial

    repo = "ZombieIce/PrajnaTrade"
    env = dict(GITHUB_SHA="a"*40, GITHUB_WORKFLOW_SHA="a"*40, GITHUB_RUN_ATTEMPT="1",
               GITHUB_EVENT_NAME="pull_request", GITHUB_BASE_REF="main", GITHUB_REPOSITORY=repo,
               MAC_HEAD_REPO=repo)
    decision = dict(tested="a"*40, base="b"*40, head="c"*40, execute="full", eligible=False)
    monkeypatch.setattr(trial.ci, "git", lambda *args: " ".join(["a"*40, "b"*40, "c"*40]))
    trial.verify_source(env, decision)
    trial.verify_source(dict(env, GITHUB_EVENT_NAME="push", GITHUB_REF="refs/heads/main"), decision)
    for change in (dict(GITHUB_EVENT_NAME="pull_request_target"), dict(GITHUB_BASE_REF="other"),
                   dict(GITHUB_RUN_ATTEMPT="2"), dict(MAC_HEAD_REPO="fork"),
                   dict(GITHUB_WORKFLOW_SHA="9"*40), dict(MAC_MODE="single"),
                   dict(GITHUB_EVENT_NAME="push", GITHUB_REF="refs/tags/release")):
        with pytest.raises(ValueError):
            trial.verify_source(env | change, decision)
    for change in (dict(execute="selected"), dict(eligible=True), dict(head="9"*40)):
        with pytest.raises(ValueError):
            trial.verify_source(env, decision | change)


def test_gate_requires_both_receipts_and_disallows_mixed_routes():
    needs = {"mac_plan": dict(result="success", outputs=dict(binding="expected", route="adaptive")),
             "mac_a": dict(result="success"), "mac_b": dict(result="success")}
    mac.validate_jobs(needs, "adaptive", "expected")
    for route, key in (("pair", "expected"), ("adaptive", "stale")):
        with pytest.raises(ValueError):
            mac.validate_jobs(needs, route, key)
    for name in needs:
        with pytest.raises(ValueError):
            mac.validate_jobs(needs | {name: dict(result="cancelled")}, "adaptive", "expected")


@pytest.mark.parametrize("matched", [True, False])
@pytest.mark.parametrize("failure", ["none", "assertion", "timeout", "drift", "missing"])
def test_producer_does_not_retry_or_attest_failure(context, tmp_path, monkeypatch, matched, failure):
    from scripts import ci_adaptive as candidate

    ready, done, key = example(context, matched=matched)
    inputs = key, context["tested"], context["tree"], context["workflow"]
    active = []
    replies = []
    job = "mac_a"

    def identity(fixture, *, after=False):
        current = ready[job]["identity"]
        return dict(current, packages="0"*64) if after and failure == "drift" else current

    def probe(args, *, assignment, deadline=None):
        active.append(job)
        assert args[-1].startswith("--junitxml=")
        if matched:
            i = active.count(job) - 1
            row = done[job]["report"][i]
            assert args[:-1] == tuple(row["command"]) and sorted(assignment) == row["junit_ids"] and deadline is not None
        else:
            assert args[:-1] == engine.RUN and assignment is None and deadline is None
        if failure == "timeout":
            raise SystemExit(124)
        report = row["report"] if matched else done[job]["report"]
        return dict(report, exit=int(failure == "assertion")), 1000

    def check(xml, exit_code, lane):
        assert lane == "mac"
        if exit_code or failure == "missing":
            raise SystemExit(exit_code or 1)
        ids = done[job]["report"][active.count(job)-1]["junit_ids"] if matched else done[job]["junit_ids"]
        return None, ids, [], []

    monkeypatch.setattr(engine, "identity", identity)
    monkeypatch.setattr(engine, "probe", probe)
    monkeypatch.setattr(candidate.ci, "checked_cases", check)
    monkeypatch.setattr(mac, "junit_node_ids", lambda ids, expected: ids)
    monkeypatch.setattr(mac, "output", lambda name, val: replies.append((name, val)))
    if failure != "none":
        with pytest.raises(ValueError if failure == "drift" else SystemExit):
            candidate.produce(tmp_path, job, ready, inputs)
        assert active == (["mac_a", "mac_a"] if matched and failure == "drift" else ["mac_a"]) and not replies and not list(tmp_path.iterdir())
        return
    for job in ("mac_a", "mac_b"):
        candidate.produce(tmp_path, job, ready, inputs)
        assert engine.read(tmp_path / f"{job}.done.json") == done[job]
        assert replies[-1] == ("result_digest", mac.digest(done[job]))
    assert active == (["mac_a", "mac_a", "mac_b"] if matched else ["mac_a"])


def test_opt_in_job_contract():
    from pathlib import Path

    import yaml

    jobs = yaml.safe_load(Path(".github/workflows/tests.yml").read_text())["jobs"]
    bound = jobs["mac_plan"]["env"]["MAC_ADAPTIVE"]
    for role in ("mac_a", "mac_b", "test-isolation"):
        assert jobs[role]["env"]["MAC_ADAPTIVE"] == bound
    for role in ("mac_a", "mac_b"):
        node = jobs[role]
        assert node["permissions"] == {"contents": "read", "actions": "read"}
        assert set(node["outputs"]) == {"checksum", "ready_digest", "result_digest"}
        active = [s for s in node["steps"] if s.get("if") == "needs.mac_plan.outputs.route == 'adaptive'"]
        assert [s["name"] for s in active] == [
            "Prepare native identity", "Publish preflight", "Bounded peer rendezvous",
            "Read peer identity", "Publish outcome",
        ]
        assert active[2]["timeout-minutes"] == 3
        assert [s for s in node["steps"] if "GH_TOKEN" in s.get("env", {})] == [active[2]]
        assert sum(s.get("run") == "python -I scripts/ci_mac.py" for s in node["steps"]) == 1
