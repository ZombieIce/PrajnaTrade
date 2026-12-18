"""Disposable #427 experiment. No scheduler writes or production entry."""
import json
import os
import sys
import tempfile
from pathlib import Path

if not __package__:
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import ci  # noqa: E402
from scripts import ci_adaptive as candidate  # noqa: E402
from scripts import ci_isolation as engine
from scripts import ci_mac as mac
from scripts.ci_isolation import require  # noqa: E402

A, B = "mac_a", "mac_b"


def preflight(ready, key, mode, tested, tree, workflow):
    require(mode == "single" and set(ready) == {A}, "control only")
    for role, entry in ready.items():
        engine.exact_keys(entry, {"binding", "job", "plan", "identity"}, "invalid hello")
        require(entry["binding"] == key and entry["job"] == role, "foreign hello")
        require(role == A or entry["plan"] is None, "multiple planners")
    plan = ready[A]["plan"]
    engine.validate_plan(plan)
    identity = plan["identity"]
    require(identity == ready[A]["identity"] and identity["tested"] == tested
            and identity["tree"] == tree and identity["workflow"] == workflow, "wrong planner")
    weights = engine.history_weights(mac.HISTORY, mac.HISTORY_SHA)
    require(plan["history_sha256"] == mac.HISTORY_SHA
            and plan["shards"] == engine.split(plan["inventory"], weights)
            and plan["known_weights"] == len(set(plan["inventory"]) & set(weights)), "different split")
    candidate.supported(identity)
    return dict(binding=key, route="single", fields=[], origins={A: mac.digest(ready[A])})


def audit(ready, done, key, mode, tested, tree, workflow):
    if mode == "auto":
        return candidate.audit(ready, done, key, tested, tree, workflow)
    decision = preflight(ready, key, mode, tested, tree, workflow)
    require(set(done) == set(ready), "incomplete receipts")
    plan = ready[A]["plan"]
    splits = engine.validate_plan(plan)
    passed = {}
    workers = {}
    for job, item in done.items():
        engine.exact_keys(item, {"job", "decision", "identity", "arm", "report", "junit_ids", "junit_skips"},
                          "invalid receipt")
        arm = "full"
        require(item["job"] == job and item["decision"] == decision and item["arm"] == arm
                and item["identity"] == ready[job]["identity"], "stale receipt")
        expected = splits[arm]
        require(item["junit_ids"] == sorted(expected) and item["junit_skips"] == mac.collection_skips(plan),
                "wrong JUnit cases")
        observed = engine.validate_execution(plan, item["report"], expected)
        workers[job] = len(item["report"]["worker_collections"])
        require(not passed.keys() & observed.keys(), "duplicate phase evidence")
        passed.update(observed)
    require(set(passed) == set(plan["inventory"]), "incomplete union")
    return dict(**decision, passed=len(passed), phase_digest=mac.digest(passed),
                skipped=mac.collection_skips(plan), ids=ci.digest(passed), workers=workers)


def produce(root, job, ready, inputs):
    decision = preflight(ready, *inputs)
    arm = "full"
    identity = ready[job]["identity"]
    require(engine.identity(False) == identity, "pre-test drift")
    print(json.dumps(dict(route=decision["route"], fields=decision["fields"], arm=arm)), flush=True)
    report, ids, skips = None, [], []
    if arm != "idle":
        plan = ready[A]["plan"]
        expected = engine.validate_plan(plan)[arm]
        with tempfile.TemporaryDirectory() as tmp:
            xml = Path(tmp) / "report.xml"
            report, elapsed = engine.probe((*engine.RUN, f"--junitxml={xml}"),
                                           assignment=None if arm == "full" else expected)
            _, passing, skipped, details = ci.checked_cases(xml, report["exit"], "mac")
        ids = mac.junit_node_ids(passing, expected)
        skips = sorted(skipped)
        require(skips == mac.collection_skips(plan)
                and all(detail == ("untyped", "missing_ml4t") for detail in details), "unknown skip")
        engine.validate_execution(plan, report, expected)
        print(json.dumps(dict(passed=len(ids), elapsed_ms=elapsed // 1000)))
    require(engine.identity(False, after=True) == identity, "post-test drift")
    item = dict(job=job, identity=identity, arm=arm, decision=decision,
                report=report, junit_ids=ids, junit_skips=skips)
    engine.write(root / f"{job}.done.json", item)
    mac.output("result_digest", mac.digest(item))


def gather(root, needs, mode):
    require(set(needs) == {"admit", A, B} and needs["admit"]["result"] == "success", "wrong jobs")
    roles = [A] if mode == "single" else [A, B]
    expect = {f"{job}.{phase}.json" for job in roles for phase in ("ready", "done")}
    require({f.name for f in root.iterdir()} == expect, "wrong artifacts")
    require(all(needs[job]["result"] == ("success" if job in roles else "skipped")
                for job in (A, B)), "failed producer")
    def bound(job, phase, key):
        return mac.read_bound(root / f"{job}.{phase}.json", needs[job]["outputs"][key])
    return ({job: bound(job, "ready", "ready_digest") for job in roles},
            {job: bound(job, "done", "result_digest") for job in roles})


def main():
    env = os.environ
    mode, job = env["MODE"], env["GITHUB_JOB"]
    require(env["GITHUB_ACTIONS"] == "true" and env["GITHUB_RUN_ATTEMPT"] == "1"
            and mode in {"single", "auto"} and env["SLOT"] in {mode + "2", mode + "3"}, "invalid event")
    tested = env["GITHUB_SHA"]
    ci.verify_checkout(tested)
    tree = ci.git("rev-parse", "HEAD^{tree}").strip()
    workflow = env["GITHUB_WORKFLOW_SHA"]
    require(tested == workflow, "different workflow")
    key = mac.digest([env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"], env["SLOT"], mode,
                      tested, tree, workflow])
    inputs = key, mode, tested, tree, workflow
    root = Path(env["RUNNER_TEMP"]) / "adaptive"
    root.mkdir(exist_ok=True)
    if job == "audit":
        needs = json.loads(env["JOBS"])
        if mode == "auto":
            require(set(needs) == {"admit", A, B}, "unexpected pilot jobs")
            needs["mac_plan"] = needs.pop("admit")
            ready, done = candidate.gather(root, needs)
        else:
            ready, done = gather(root, needs, mode)
        summary = audit(ready, done, *inputs)
        summary.update(tested=tested, tree=tree, slot=env["SLOT"], mode=mode,
                       images={k: v["identity"]["image"] for k, v in ready.items()},
                       runtimes={k: mac.digest(v["identity"]) for k, v in ready.items()},
                       cpu={k: v["identity"]["cpu_count"] for k, v in ready.items()})
        print("PILOT427 " + json.dumps(summary, sort_keys=True))
        mac.output("route", summary["route"])
        return
    require(job in {A, B} and (job == A or mode != "single"), "invalid role")
    require(sys.argv[1:] in (["prepare"], ["execute"]), "unexpected step")
    if mode == "auto" or sys.argv[1] == "prepare":
        env["PLANNER_BINDING"] = key
        candidate.run(job, key, tested, sys.argv[1] == "prepare")
        return
    ready = {A: engine.read(root / f"{A}.ready.json")}
    require(mac.digest(ready[job]) == env["OWN"], "changed producer")
    produce(root, job, ready, inputs)


if __name__ == "__main__":
    try:
        main()
    except (Exception, SystemExit) as error:
        raise SystemExit(f"Pilot refused ({type(error).__name__})") from None
