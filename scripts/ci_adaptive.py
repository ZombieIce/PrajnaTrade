"""Native preflight and audit for the opt-in two-Mac path."""

import json
import os
import tempfile
from pathlib import Path

from scripts import ci
from scripts import ci_isolation as engine
from scripts import ci_mac as mac
from scripts import ci_native_groups as groups
from scripts.ci_isolation import require

A, B = "mac_a", "mac_b"
DRIFT = {"image", "packages"}


def supported(identity):
    engine.validate_identity(identity)
    require(identity["scope"] == engine.HOSTED_CLAIM and identity["machine"] == "arm64"
            and identity["runner_arch"] == "ARM64" and identity["image_os"] == "macos26"
            and identity["python"].startswith("3.12."), "unsupported class")


def choose(planner, peer):
    supported(planner)
    supported(peer)
    different = {k for k in planner if k != "cpu_count" and planner[k] != peer[k]}
    require(different <= DRIFT, "mismatched inputs")
    return ("fallback" if different else "pair"), sorted(different)


def preflight(ready, key, tested, tree, workflow):
    require(set(ready) == {A, B}, "missing or extra peer")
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
    route, fields = choose(identity, ready[B]["identity"])
    # The decision is derived and bound independently on both actual runners
    # before execution; do not expand opaque per-case assignments in public logs.
    group_plan = {"group_plan": mac.digest(groups.frozen(plan))} if route == "pair" else {}
    return dict(**group_plan, binding=key, route=route, fields=fields,
                origins={job: mac.digest(entry) for job, entry in ready.items()})


def arm_for(job, route):
    if route == "pair":
        return mac.ARMS[job]
    return "full" if job == A else "idle"


def audit(ready, done, *inputs):
    decision = preflight(ready, *inputs)
    require(set(done) == set(ready), "incomplete receipts")
    plan = ready[A]["plan"]
    splits = engine.validate_plan(plan)
    passed = {}
    workers = {}
    for job, item in done.items():
        engine.exact_keys(item, {"job", "decision", "identity", "arm", "report", "junit_ids", "junit_skips"},
                          "invalid receipt")
        arm = arm_for(job, decision["route"])
        require(item["job"] == job and item["decision"] == decision and item["arm"] == arm
                and item["identity"] == ready[job]["identity"], "stale receipt")
        if arm == "idle":
            require(item["report"] is None and item["junit_ids"] == [] and item["junit_skips"] == [],
                    "unexpected second execution")
            continue
        if decision["route"] == "pair":
            observed = groups.verify(plan, job, item["identity"], decision["binding"], item["report"])
            workers[job] = {g["group"]: len(g["report"]["worker_collections"]) for g in item["report"]}
        else:
            observed = engine.validate_execution(plan, item["report"], splits[arm])
            workers[job] = len(item["report"]["worker_collections"])
        require(item["junit_ids"] == sorted(observed) and item["junit_skips"] == mac.collection_skips(plan),
                "wrong JUnit cases")
        require(not passed.keys() & observed.keys(), "duplicate phase evidence")
        passed.update(observed)
    require(set(passed) == set(plan["inventory"]), "incomplete union")
    return dict(**decision, passed=len(passed), phase_digest=mac.digest(passed),
                skipped=mac.collection_skips(plan), ids=ci.digest(passed), workers=workers)


def produce(root, job, ready, inputs):
    decision = preflight(ready, *inputs)
    arm = arm_for(job, decision["route"])
    identity = ready[job]["identity"]
    require(engine.identity(False) == identity, "pre-test drift")
    print(json.dumps(dict(route=decision["route"], fields=decision["fields"], arm=arm)), flush=True)
    report, ids, skips = None, [], []
    if decision["route"] == "pair":
        plan = ready[A]["plan"]
        report = groups.execute(plan, job, identity, decision["binding"], mac.junit_node_ids)
        ids = sorted(i for row in report for i in row["junit_ids"])
        skips = mac.collection_skips(plan)
    elif arm != "idle":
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


def gather(root, needs):
    require(set(needs) == {"mac_plan", A, B} and needs["mac_plan"]["result"] == "success", "wrong jobs")
    roles = [A, B]
    expect = {f"{job}.{phase}.json" for job in roles for phase in ("ready", "done")}
    require({f.name for f in root.iterdir()} == expect, "wrong artifacts")
    require(all(needs[role]["result"] == "success" for role in roles), "failed producer")

    def bound(job, phase, key):
        return mac.read_bound(root / f"{job}.{phase}.json", needs[job]["outputs"][key])

    return ({job: bound(job, "ready", "ready_digest") for job in roles},
            {job: bound(job, "done", "result_digest") for job in roles})


def verify_source(env, decision):
    tested = env["GITHUB_SHA"]
    require(env["GITHUB_REPOSITORY"] == "ZombieIce/PrajnaTrade"
            and env["GITHUB_RUN_ATTEMPT"] == "1" and env["GITHUB_WORKFLOW_SHA"] == tested
            and decision["tested"] == tested and decision["execute"] == "full"
            and not decision["eligible"] and not env.get("MAC_MODE"), "unsupported event")
    if env["GITHUB_EVENT_NAME"] == "push":
        require(env["GITHUB_REF"] == "refs/heads/main", "wrong push")
        return
    require(env["GITHUB_EVENT_NAME"] == "pull_request" and env["GITHUB_BASE_REF"] == "main"
            and env["MAC_HEAD_REPO"] == env["GITHUB_REPOSITORY"], "foreign PR")
    require(ci.git("rev-list", "--parents", "-1", "HEAD").split()
            == [tested, decision["base"], decision["head"]], "wrong parents")


def run(job, binding, tested, prepare):
    env = os.environ
    if job == "mac_plan":
        mac.output("binding", binding)
        mac.output("route", "adaptive")
        return
    tree = ci.git("rev-parse", "HEAD^{tree}").strip()
    inputs = binding, tested, tree, env["GITHUB_WORKFLOW_SHA"]
    root = Path(env["RUNNER_TEMP"]) / "adaptive"
    root.mkdir(exist_ok=True)
    if job == "test-isolation":
        needs = json.loads(env["MAC_JOBS"])
        mac.validate_jobs(needs, "adaptive", binding)
        ready, done = gather(root, needs)
        summary = audit(ready, done, *inputs)
        print(json.dumps(dict(**summary, tested=tested, tree=tree, attempt="1", execute="full")))
        return
    require(job in {A, B} and env["PLANNER_BINDING"] == binding, "foreign producer")
    if prepare:
        plan = None
        if job == A:
            path = root.parent / "native-plan.json"
            engine.collect(path, mac.HISTORY, mac.HISTORY_SHA, False)
            plan = engine.read(path)
        identity = engine.identity(False)
        supported(identity)
        if plan is not None:
            require(identity == plan["identity"], "collection drift")
        payload = dict(binding=binding, job=job, identity=identity, plan=plan)
        engine.write(root / f"{job}.ready.json", payload)
        mac.output("ready_digest", mac.digest(payload))
        mac.output("peer", B if job == A else A)
        return
    ready = {role: engine.read(root / f"{role}.ready.json") for role in (A, B)}
    require(mac.digest(ready[job]) == env["OWN"], "changed producer")
    produce(root, job, ready, inputs)
