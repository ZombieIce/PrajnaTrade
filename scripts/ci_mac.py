"""Run the selected macOS lane once or reconcile two native full-suite shards."""
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

if not __package__:
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import ci  # noqa: E402
from scripts import ci_isolation as isolation  # noqa: E402
from scripts.ci_isolation import require  # noqa: E402

ARMS = {"mac_a": "0", "mac_b": "1"}
HISTORY = Path(".github/ci/mac-weights.json")
HISTORY_SHA = "a04d837c758dc42b611db4a22af220b08c698e42cb08e521bd0f1cca2532ee70"


def choose_route(decision, attempt, mode):
    if attempt != "1" or mode:
        return "full"
    if decision["execute"] == "selected":
        return "selected"
    return "full" if decision["eligible"] else "pair"


def validate_jobs(needs, route, binding):
    require(set(needs) == {"mac_plan", *ARMS}, "incomplete isolation jobs")
    planner = needs["mac_plan"]
    require(planner["result"] == "success" and planner["outputs"]["binding"] == binding
            and planner["outputs"]["route"] == route, "wrong plan or attempt")
    expected = "success" if route in {"pair", "adaptive"} else "skipped"
    require(all(needs[job]["result"] == expected for job in ARMS), "incomplete isolation route")


def collection_skips(plan):
    return sorted("::" + name.removesuffix(".py").replace("/", ".") for name in plan["collection_skips"])


def coverage(plan, reports):
    assignments = isolation.validate_plan(plan)
    require(set(reports) == set(ARMS.values()), "missing or extra shard")
    passed = set()
    for arm, report in reports.items():
        outcomes = isolation.validate_execution(plan, report, assignments[arm])
        require(passed.isdisjoint(outcomes), "duplicate shard coverage")
        passed.update(outcomes)
    require(passed == set(plan["inventory"]), "incomplete isolation coverage")
    skips = collection_skips(plan)
    return dict(passed=len(passed), nodeid_hashes_sha256=ci.digest(passed),
                skipped=skips, skip_details=[["untyped", "missing_ml4t"] for _ in skips])


def check_runtime(reference, actual):
    # Standard runners can expose different core counts. Coverage is by exact
    # test ID, independent of worker count. Never use this as a timing match.
    isolation.validate_identity(actual)
    require(actual["scope"] == isolation.HOSTED_CLAIM, "invalid native scope")
    # validate_identity enforces a closed key set. Never print the values.
    fields = sorted(k for k in actual if k != "cpu_count" and actual[k] != reference[k])
    if fields:
        drift = ",".join(fields)
        kind = "environment" if set(fields) <= {
            "image", "image_os", "mac_build", "kernel_sha256", "python",
            "python_build_sha256", "packages",
        } else "identity"
        print(json.dumps(dict(stage="runtime_check", category=kind, fields=drift)),
              file=sys.stderr, flush=True)
        raise ValueError("different source or native runtime: " + drift)


def digest(payload):
    return hashlib.sha256(isolation.encoded(payload).encode()).hexdigest()


def read_bound(path, expected):
    require(isolation.matches(isolation.HEX, expected), "missing producer digest")
    return isolation.read(path, expected_sha256=expected)


def output(key, value):
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as handle:
        print(f"{key}={value}", file=handle)


def verified_plan(path, expected, tested):
    plan = read_bound(path, expected)
    isolation.validate_plan(plan)
    identity = plan["identity"]
    require(identity["scope"] == isolation.HOSTED_CLAIM and identity["tested"] == tested
            and identity["tree"] == ci.git("rev-parse", "HEAD^{tree}").strip()
            and identity["workflow"] == os.environ["GITHUB_WORKFLOW_SHA"], "foreign plan")
    weights = isolation.history_weights(HISTORY, HISTORY_SHA)
    require(plan["history_sha256"] == HISTORY_SHA
            and plan["shards"] == isolation.split(plan["inventory"], weights), "different assignment")
    return plan


def plan_or_run(directory, decision, route, binding):
    if route == "pair":
        path = directory / "mac_plan.json"
        isolation.collect(path, HISTORY, HISTORY_SHA, False)
        output("checksum", digest(isolation.read(path)))
    else:
        require(sys.platform == "darwin", "macOS required")
        ci.run_tests("mac", decision)
    output("binding", binding)
    output("route", route)


def junit_node_ids(passing, assigned):
    """Match JUnit module/class dots to the exact pytest paths, including parameters."""
    expected = set(assigned)
    matched = []
    for name in passing:
        owner, _, test = name.partition("::")
        parts = owner.split(".")
        # JUnit flattens package and class components into a single classname.
        # Only the independently collected hashes may disambiguate them.
        candidates = set()
        for i in range(1, len(parts) + 1):
            path = "/".join(parts[:i]) + ".py"
            node = "::".join([path, *parts[i:], test])
            candidates.add(hashlib.sha256(node.encode()).hexdigest())
        hits = candidates & expected
        require(len(hits) == 1, "missing or ambiguous JUnit case")
        matched.append(hits.pop())
    require(sorted(matched) == sorted(assigned), "JUnit coverage differs")
    return sorted(matched)


def shard(directory, tested, job, binding):
    expected = os.environ["MAC_PLAN_SHA"]
    plan = verified_plan(directory / "mac_plan.json", expected, tested)
    context = isolation.identity(False)
    check_runtime(plan["identity"], context)
    assigned = isolation.validate_plan(plan)[ARMS[job]]
    with tempfile.TemporaryDirectory() as tmp:
        xml = Path(tmp) / "report.xml"
        report, elapsed = isolation.probe(
            (*isolation.RUN, f"--junitxml={xml}"), assignment=assigned,
        )
        _, passed, skipped, details = ci.checked_cases(xml, report["exit"], "mac")
    isolation.validate_execution(plan, report, assigned)
    expected_skips = collection_skips(plan)
    junit_ids = junit_node_ids(passed, assigned)
    require(sorted(skipped) == expected_skips
            and all(detail == ("untyped", "missing_ml4t") for detail in details),
            "JUnit and observer disagree")
    ci.verify_checkout(tested, after=True)
    payload = dict(job=job, binding=binding, plan=expected, identity=context, report=report,
                   junit_ids=junit_ids, junit_digest=ci.digest(passed))
    isolation.write(directory / (job + ".json"), payload)
    output("checksum", digest(payload))
    print(json.dumps(dict(passed=len(passed), passed_ids_sha256=ci.digest(passed),
                          skipped=skipped, skip_details=details, elapsed_ms=elapsed // 1000)))


def reconcile(directory, needs, tested, binding):
    expected = needs["mac_plan"]["outputs"]["checksum"]
    plan = verified_plan(directory / "mac_plan.json", expected, tested)
    reports = {}
    for job, arm in ARMS.items():
        item = read_bound(directory / (job + ".json"), needs[job]["outputs"]["checksum"])
        require(item["job"] == job and item["binding"] == binding and item["plan"] == expected,
                "foreign shard")
        check_runtime(plan["identity"], item["identity"])
        require(item["junit_ids"] == sorted(plan["shards"][int(arm)])
                and isolation.matches(isolation.HEX, item["junit_digest"]), "wrong JUnit shard")
        reports[arm] = item["report"]
    print(json.dumps(coverage(plan, reports)), flush=True)


def main():
    job = os.environ["GITHUB_JOB"]
    tested = os.environ["GITHUB_SHA"]
    attempt = os.environ["GITHUB_RUN_ATTEMPT"]
    require(os.environ["GITHUB_ACTIONS"] == "true", "hosted runner required")
    ci.verify_checkout(tested)
    directory = Path(os.environ["RUNNER_TEMP"]) / "mac-evidence"
    directory.mkdir(exist_ok=True)
    decision = ci.plan()
    route = choose_route(decision, attempt, os.getenv("MAC_MODE", ""))
    if os.getenv("MAC_ADAPTIVE") == "true":
        from scripts import ci_adaptive

        require(route == "pair", "unsupported adaptive plan")
        ci_adaptive.verify_source(os.environ, decision)
        binding = digest([decision, "adaptive", os.environ["GITHUB_RUN_ID"], attempt,
                          os.environ["GITHUB_WORKFLOW_SHA"]])
        ci_adaptive.run(job, binding, tested, sys.argv[1:] == ["prepare"])
        return
    require(not sys.argv[1:], "unexpected producer step")
    if route == "full":
        decision = dict(decision, eligible=False, execute="full", selected=["all"],
                        omitted=[], reason="single Mac recovery")
    binding = digest([decision, route, os.environ["GITHUB_RUN_ID"], attempt,
                      os.environ["GITHUB_WORKFLOW_SHA"]])
    if job == "test-isolation":
        needs = json.loads(os.environ["MAC_JOBS"])
        validate_jobs(needs, route, binding)
        if route == "pair":
            reconcile(directory, needs, tested, binding)
        print(json.dumps(dict(route=route, tested=tested, execute=decision["execute"],
                              binding=binding, attempt=attempt)))
        return
    print(json.dumps({**decision, **ci.evidence("mac"), "route": route}, sort_keys=True), flush=True)
    if job == "mac_plan":
        plan_or_run(directory, decision, route, binding)
    else:
        require(job in ARMS and route == "pair", "wrong macOS route")
        shard(directory, tested, job, binding)


if __name__ == "__main__":
    try:
        main()
    except (Exception, SystemExit) as error:
        # Avoid printing arbitrary paths, IDs, pytest messages or process arguments.
        raise SystemExit(f"macOS evidence rejected ({type(error).__name__})") from None
