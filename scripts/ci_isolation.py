"""Native collection and phase checks shared with CI. The comparison CLI is experimental."""
import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

if not __package__:
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import ci  # noqa: E402

MAC_TEMP = "/private/tmp"
SCHEMA = 2
INSTRUMENTATION_FILES = ("ci.py", "ci_isolation.py", "ci_isolation_probe.py", "ci_etf_stages.py", "ci_native_groups.py")
MAX_BYTES = 16 * 1024 * 1024
COLLECT = ("-m", "isolation", "--collect-only", "-q")
RUN = ("-m", "isolation", "-n", "auto", "--maxprocesses=4", "--dist", "worksteal", "-q", "--durations=25")
HEX = re.compile("[0-9a-f]{64}")
PUBLIC_ITEM = re.compile(r"tests/(?:[a-z_0-9]+/)*test_[a-z_0-9]+\.py(?:::[A-Za-z_][A-Za-z_0-9]*)+")
COLLECTION_SKIP_FILES = {"tests/test_ml4t_research_extra.py", "tests/test_ml4t_decision_runtime_extra.py"}
HOSTED_INSTALL = "pip-no-cache-v1"
HOSTED_CLAIM = "hosted-macos-unverified"
LOCAL_ENGINE = "local-engine"
COMMIT = re.compile("[0-9a-f]{40}")
NUMBER = re.compile("[1-9][0-9]{0,19}")
MAC_RUNNER_JOBS = {f"{stage}_{arm}" for stage in ("first", "second") for arm in ("full", "zero", "one")}
ID_KEYS = {
    "scope", "tested", "tree", "platform", "machine", "kernel_sha256", "cpu_count",
    "mac_build", "install_profile", "python", "python_build_sha256", "packages", "workflow_files",
    "workflow", "runner_os", "runner_arch", "image", "image_os", "command", "instrumentation",
}
ORIGIN_KEYS = {"run", "attempt", "job", "round"}
PLAN_KEYS = {"schema", "identity", "inventory", "collection_skips", "shards", "history_sha256", "known_weights"}
RECEIPT_KEYS = {"schema", "identity", "origin", "arm", "plan_sha256", "execution_us", "report"}
REPORT_KEYS = {"exit", "errors", "inventory", "collection_skips", "worker_collections", "phases"}
SUMMARY_KEYS = {"schema", "scope", "identity", "hosted_verified", "origin", "matched", "ids_sha256",
                "weights_us", "execution_us", "workers", "collection_skips", "slowest"}
NATIVE_SENTINEL = hashlib.sha256(
    b"tests/test_discovery_workspace.py::test_discovery_identity_permission_matrix_and_symlink_escape",
).hexdigest()
# #329's native lane permits collection optional skips, not ordinary item
# skips. Any future addition requires an exact public item + phase + reason.
NATIVE_RUNTIME_SKIPS: frozenset[tuple[str, str, str]] = frozenset()
PHASES = ("setup", "call", "teardown")
OUTCOMES = {"passed", "failed", "skipped"}
ARMS = ("full", "0", "1")
MAX_PHASE_US = 60 * 60 * 1_000_000


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def exact_keys(payload, keys, error):
    require(isinstance(payload, dict) and set(payload) == keys, error)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def validate_identity(context):
    exact_keys(context, ID_KEYS, "unexpected identity fields")
    require(context["scope"] in {LOCAL_ENGINE, "local-macos", HOSTED_CLAIM}, "unverified scope claim")
    require(all(matches(COMMIT, context[key]) for key in ("tested", "tree"))
            and all(matches(HEX, context[key]) for key in (
                "kernel_sha256", "python_build_sha256", "packages", "workflow_files", "instrumentation"))
            and context["platform"] in {"linux", "darwin", "win32"}
            and context["machine"] in {"arm64", "aarch64", "x86_64", "AMD64", "i386", "armv7l"}
            and type(context["cpu_count"]) is int and 1 <= context["cpu_count"] <= 4096
            and matches(r"[0-9]{1,2}\.[0-9]{1,2}\.[0-9]{1,3}", context["python"])
            and context["command"] == list(RUN), "noncanonical environment identity")
    mac = context["platform"] == "darwin"
    require((mac and matches(r"[0-9]{2}[A-Z][0-9]{1,6}[a-z]?", context["mac_build"]))
            or (not mac and context["mac_build"] is None), "invalid macOS build identity")
    require(context["scope"] != "local-macos" or mac, "macOS label has no native environment")
    if context["scope"] == HOSTED_CLAIM:
        require(mac and context["runner_os"] == "macOS" and context["runner_arch"] in {"ARM64", "X64"}
                and matches(r"[0-9]{8}\.[0-9]{1,6}\.[0-9]{1,6}", context["image"])
                and matches(r"macos-?[0-9]{1,2}", context["image_os"])
                and matches(COMMIT, context["workflow"])
                and context["install_profile"] == HOSTED_INSTALL, "unrecognized claimed runner identity")
    else:
        require(all(context[key] is None for key in
                    ("runner_os", "runner_arch", "image", "image_os", "workflow", "install_profile")),
                "unexpected remote identity in a local report")


def validate_origin(scope, payload):
    exact_keys(payload, ORIGIN_KEYS, "unexpected artifact origin fields")
    if scope == HOSTED_CLAIM:
        require(all(matches(NUMBER, payload[key]) for key in ("run", "attempt", "round"))
                and payload["job"] in MAC_RUNNER_JOBS, "unrecognized exact origin")
    else:
        require(all(value is None for value in payload.values()), "nonlocal origin in local report")


def encoded(payload):
    return json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n"


def write(path, payload):
    # Exclusive creation: a failed or timed-out retry must not inherit a prior receipt.
    with path.open("x") as handle:
        handle.write(encoded(payload))


def unique_map(items):
    found = dict(items)
    require(len(found) == len(items), "duplicate evidence key")
    return found


def read(path, *, expected_sha256=None):
    with path.open("rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    require(len(raw) <= MAX_BYTES, "oversized evidence")
    if expected_sha256 is not None:
        require(hashlib.sha256(raw).hexdigest() == expected_sha256, "history digest differs")
    return json.loads(raw, object_pairs_hook=unique_map)


def identity(engine_fixture, *, after=False):
    root = Path.cwd().resolve()
    require(Path(__file__).resolve() == root / "scripts/ci_isolation.py", "unexpected test root")
    for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONHOME", "PYTHONPATH",
                 "PYTHONPYCACHEPREFIX", "PYTEST_DISABLE_PLUGIN_AUTOLOAD"):
        require(not os.getenv(name), "overridden pytest inputs")
    tested = ci.git("rev-parse", "HEAD").strip()
    hosted = os.getenv("GITHUB_ACTIONS") == "true"
    require(not (hosted and engine_fixture), "fixture cannot stand in for hosted macOS")
    if hosted:
        require(sys.platform == "darwin" and tested == os.getenv("GITHUB_SHA")
                and all(os.getenv(key) for key in ("RUNNER_OS", "RUNNER_ARCH", "ImageOS", "ImageVersion",
                                                  "GITHUB_WORKFLOW_SHA", "GITHUB_RUN_ID",
                                                  "GITHUB_RUN_ATTEMPT", "GITHUB_JOB")),
                "incomplete hosted macOS identity")
        require(os.getenv("CI_ISOLATION_INSTALL_PROFILE") == HOSTED_INSTALL,
                "missing comparable cold install profile")
    exact = ci.evidence("mac", after=after)
    ci.verify_checkout(tested, after=after)
    context = {
        "scope": (HOSTED_CLAIM if hosted else
                  LOCAL_ENGINE if engine_fixture or sys.platform != "darwin" else "local-macos"),
        "tested": tested, "tree": ci.git("rev-parse", "HEAD^{tree}").strip(),
        "platform": sys.platform, "machine": platform.machine(),
        "kernel_sha256": hashlib.sha256(platform.release().encode()).hexdigest(),
        "cpu_count": os.cpu_count(),
        "mac_build": subprocess.check_output(["/usr/bin/sw_vers", "-buildVersion"], text=True).strip()
        if sys.platform == "darwin" else None,
        "install_profile": os.getenv("CI_ISOLATION_INSTALL_PROFILE") if hosted else None,
        "python": platform.python_version(), "python_build_sha256": hashlib.sha256(exact["python"].encode()).hexdigest(),
        "packages": exact["packages_sha256"], "workflow_files": exact["workflow_files"],
        "workflow": exact["workflow"] if hosted else None,
        "runner_os": exact["os"] if hosted else None, "runner_arch": exact["arch"] if hosted else None,
        "image": exact["image"] if hosted else None, "image_os": os.getenv("ImageOS") if hosted else None,
        "command": list(RUN),
        "instrumentation": ci.digest([hashlib.sha256((root / "scripts" / name).read_bytes()).hexdigest()
                                      for name in INSTRUMENTATION_FILES]),
    }
    validate_identity(context)
    return context


def validate_collection(report):
    skips = report["collection_skips"]
    require(report["exit"] == 0 and report["errors"] == 0, "pytest collection or worker error")
    require(set(skips) <= COLLECTION_SKIP_FILES
            and set(skips.values()) <= {"missing_ml4t"}, "unknown collection skip")
    require(type(report["inventory"]) is list, "invalid collected inventory")
    inventory = unique_map(report["inventory"])
    validate_inventory(inventory)
    return inventory


def probe(args, *, assignment=None, deadline=None):
    with tempfile.TemporaryDirectory() as directory, ExitStack() as cleanup:
        report = Path(directory) / "observed.json"
        # Before loading this plugin, pytest uses existing path-like arguments
        # to pick its root/config. Bind external artifact paths to their option
        # so a pre-existing shard assignment cannot become a collection path.
        command = [sys.executable, "-m", "pytest", "-p", "scripts.ci_isolation_probe",
                   f"--isolation-observer={report}", *args]
        if assignment is not None:
            selection = Path(directory) / "assignment.json"
            write(selection, sorted(assignment))
            command.append(f"--isolation-assignment={selection}")
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        start = time.monotonic()
        # Hosted subprocess transcripts may contain private paths or parameters.
        collecting = "--collect-only" in args
        if not collecting and sys.platform == "darwin":
            # Workspace ownership observes each ancestor on every real read.
            # pytest may erase its basetemp, so only give it a new private child.
            private = cleanup.enter_context(tempfile.TemporaryDirectory(dir=MAC_TEMP))
            command.append(f"--basetemp={private}/work")
        phase = "native_collect" if collecting else "native_run"
        budget = 300 if collecting else ci.RUN_TIMEOUT_SECONDS
        if deadline is not None:
            budget = min(budget, int(deadline - time.monotonic()))
            require(budget > 0, "native arm time budget exhausted")
        try:
            code, _ = ci.supervised_pytest(
                command, env, phase=phase, timeout=budget,
                quiet=os.getenv("GITHUB_ACTIONS") == "true",
            )
        except OSError:
            print(f"category=environment stage={phase}", file=sys.stderr)
            raise
        if code:
            print(f"category=subprocess_exit stage={phase} code={code}", file=sys.stderr)
        elapsed_us = round((time.monotonic() - start) * 1_000_000)
        require(report.is_file(), "missing pytest process receipt")
        result = read(report)
        if result.get("errors"):
            print(f"category=observer_error stage={phase}", file=sys.stderr)
        require(result["exit"] == code, "pytest process and report disagree")
        return result, elapsed_us


def split(inventory, durations):
    known = sorted(durations[ident] for ident in inventory if ident in durations)
    default = known[len(known) // 2] if known else 1_000_000
    bins = [[], []]
    weight = [0, 0]
    for ident in sorted(inventory, key=lambda name: (-durations.get(name, default), name)):
        chosen = min(range(2), key=lambda index: (weight[index], len(bins[index]), index))
        weight[chosen] += durations.get(ident, default)
        bins[chosen].append(ident)
    return [sorted(bucket) for bucket in bins]


def history_weights(history, expected_sha256):
    require(bool(history) == bool(expected_sha256), "history needs its pinned SHA256")
    if history is None:
        return {}
    record = read(history, expected_sha256=expected_sha256)
    scope = record.get("scope")
    if scope == "local-calibration":
        # A local, bounded set of timing hints, not proof of any hosted run.
        exact_keys(record, {"schema", "scope", "weights_us", "matched"}, "unexpected calibration fields")
    elif scope in {"local-macos", LOCAL_ENGINE}:
        exact_keys(record, SUMMARY_KEYS, "unexpected local history fields")
        validate_identity(record["identity"])
        require(record["identity"]["scope"] == scope and record["hosted_verified"] is False,
                "history is not a structural local summary")
        exact_keys(record["origin"], set(ARMS), "unexpected history origins")
        for artifact in record["origin"].values():
            validate_origin(scope, artifact)
        require(record["ids_sha256"] == ci.digest(list(record["weights_us"])), "history ID fingerprint differs")
    else:
        raise ValueError("unapproved history provenance")
    weights = record["weights_us"]
    require(record["schema"] == SCHEMA and len(weights) == record["matched"] > 0 and all(
                HEX.fullmatch(ident) and type(us) is int and 0 <= us <= 3 * MAX_PHASE_US
                for ident, us in weights.items()
            ), "invalid attributed history weights")
    return {ident: max(1, us) for ident, us in weights.items()}


def collect(output, history, history_sha256, engine_fixture):
    context = identity(engine_fixture)
    weights = history_weights(history, history_sha256)
    report, _ = probe(COLLECT)
    inventory = validate_collection(report)
    require_sentinel(context, inventory)
    ci.verify_checkout(context["tested"], after=True)
    write(output, {
        "schema": SCHEMA, "identity": context, "inventory": inventory,
        "collection_skips": report["collection_skips"], "shards": split(inventory, weights),
        "history_sha256": history_sha256, "known_weights": len(set(inventory) & set(weights)),
    })


def validate_inventory(inventory):
    require(isinstance(inventory, dict) and len(inventory) >= 2 and all(
        HEX.fullmatch(ident) and (label == "redacted" or PUBLIC_ITEM.fullmatch(label))
        for ident, label in inventory.items()
    ), "empty or invalid collected test IDs")


def require_sentinel(context, inventory):
    scope = context["scope"]
    require(scope in {LOCAL_ENGINE, "local-macos", HOSTED_CLAIM}, "unverified scope claim")
    if scope != LOCAL_ENGINE:
        require(context["platform"] == "darwin" and NATIVE_SENTINEL in inventory,
                "missing native isolation sentinel")


def validate_plan(manifest):
    exact_keys(manifest, PLAN_KEYS, "unexpected plan fields")
    validate_identity(manifest["identity"])
    require(manifest["schema"] == SCHEMA, "unknown experiment schema")
    inventory = manifest["inventory"]
    validate_inventory(inventory)
    require_sentinel(manifest["identity"], inventory)
    require(set(manifest["collection_skips"]) <= COLLECTION_SKIP_FILES
            and set(manifest["collection_skips"].values()) <= {"missing_ml4t"}, "invalid collection skip evidence")
    buckets = manifest["shards"]
    require(isinstance(buckets, list)
            and len(buckets) == 2 and all(isinstance(bucket, list) and bucket for bucket in buckets)
            and Counter([*buckets[0], *buckets[1]]) == Counter(list(inventory)),
            "shard plan is not a disjoint exhaustive inventory")
    return {"full": sorted(inventory), "0": buckets[0], "1": buckets[1]}


def phase_signature(ident, records):
    require(isinstance(records, list) and len(records) in (2, 3), "missing or repeated pytest phase")
    path = PHASES if records[0][1] == "passed" else ("setup", "teardown")
    require(tuple(row[0] for row in records) == path, "missing or out-of-order pytest phase")
    for row in records:
        phase, outcome, duration, detail = row
        require(outcome in OUTCOMES and type(duration) is int and 0 <= duration <= MAX_PHASE_US,
                "invalid pytest phase observation")
        require(outcome != "failed", "failing pytest phase")
        if outcome == "skipped":
            require(isinstance(detail, list) and len(detail) == 2 and detail[0] == "pytest.skip"
                    and (ident, phase, detail[1]) in NATIVE_RUNTIME_SKIPS, "unapproved runtime item/phase skip")
        else:
            require(detail is None, "unexpected xfail/xpass or inconsistent passing evidence")
        require(phase in PHASES, "unknown pytest phase")
    return [[phase, outcome, detail] for phase, outcome, _, detail in records]


def validate_run(manifest, receipt, arm):
    expected = validate_plan(manifest)[arm]
    exact_keys(receipt, RECEIPT_KEYS, "unexpected receipt fields")
    validate_identity(receipt["identity"])
    validate_origin(receipt["identity"]["scope"], receipt["origin"])
    report = receipt["report"]
    require(receipt["schema"] == SCHEMA and receipt["arm"] == arm
            and receipt["identity"] == manifest["identity"]
            and receipt["plan_sha256"] == hashlib.sha256(encoded(manifest).encode()).hexdigest(),
            "different scope, tested identity, environment or arm")
    return validate_execution(manifest, report, expected)


def validate_execution(manifest, report, expected):
    """Check the assigned worker inventory and every executed phase."""
    exact_keys(report, REPORT_KEYS, "unexpected pytest observer fields")
    require(report["exit"] == 0 and report["errors"] == 0, "pytest process or worker did not pass")
    require(report["collection_skips"] == manifest["collection_skips"], "collection skips differ")
    workers = report["worker_collections"]
    require(isinstance(workers, list) and 1 <= len(workers) <= 4
            and all(Counter(ids) == Counter(expected) for ids in workers), "missing or mismatched worker collection")
    require(Counter(list(report["phases"])) == Counter(expected), "missing, duplicate or extra executed test")
    outcomes = {ident: phase_signature(ident, records) for ident, records in report["phases"].items()}
    require(any(["call", "passed", None] in phases for phases in outcomes.values()), "no passing test call")
    if NATIVE_SENTINEL in expected:
        require(outcomes[NATIVE_SENTINEL] == [[phase, "passed", None] for phase in PHASES],
                "native isolation sentinel did not fully pass")
    return outcomes


def origin(scope):
    if scope != HOSTED_CLAIM:
        return dict.fromkeys(ORIGIN_KEYS)
    result = {name: os.getenv(key) for name, key in {
        "run": "GITHUB_RUN_ID", "attempt": "GITHUB_RUN_ATTEMPT", "job": "GITHUB_JOB",
        "round": "CI_ISOLATION_ROUND",
    }.items()}
    validate_origin(scope, result)
    return result


def run(plan, arm, output, engine_fixture):
    context = identity(engine_fixture)
    manifest = read(plan)
    expected = validate_plan(manifest)[arm]
    require(manifest["identity"] == context, "different source or runtime from independent collection")
    if output.exists():
        raise ValueError("output already exists")
    report, elapsed_us = probe(RUN, assignment=None if arm == "full" else expected)
    ci.verify_checkout(context["tested"], after=True)
    receipt = {
        "schema": SCHEMA, "identity": context, "origin": origin(context["scope"]), "arm": arm,
        "plan_sha256": hashlib.sha256(encoded(manifest).encode()).hexdigest(),
        "execution_us": elapsed_us, "report": report,
    }
    # Failed processes may leave a forensic receipt, but both the command and
    # its later aggregate must remain red. No carry-over from a previous attempt.
    write(output, receipt)
    validate_run(manifest, receipt, arm)


def compare(plan, receipts, output, expected_origin, *, require_hosted):
    require(not require_hosted, "external GitHub job, artifact and runner witness required for hosted certification")
    manifest = read(plan)
    full, first, second = (read(path) for path in receipts)
    by_arm = [validate_run(manifest, item, arm) for item, arm in zip((full, first, second), ARMS, strict=True)]
    if manifest["identity"]["scope"] == HOSTED_CLAIM:
        origins = [tuple(item["origin"][name] for name in ("run", "attempt", "round"))
                   for item in (full, first, second)]
        jobs = [item["origin"]["job"] for item in (full, first, second)]
        require(all(all(part is not None and part.isdecimal() for part in row) for row in origins)
                and all(row == expected_origin for row in origins)
                and all(isinstance(job, str) and job for job in jobs) and len(set(jobs)) == 3,
                "hosted reports must match three jobs from the expected run/attempt/round")
    counts = {len(item["report"]["worker_collections"]) for item in (full, first, second)}
    require(len(counts) == 1, "parallel worker counts differ")
    require(set(by_arm[1]).isdisjoint(by_arm[2]) and by_arm[0] == {**by_arm[1], **by_arm[2]},
            "single versus paired tests or phase outcomes differ")
    weights = {ident: sum(row[2] for row in records)
               for ident, records in full["report"]["phases"].items()}
    slowest = sorted(weights, key=lambda ident: (-weights[ident], ident))[:20]
    require(all(type(item["execution_us"]) is int and 0 < item["execution_us"] <= MAX_PHASE_US
                for item in (full, first, second)), "invalid pytest process timing")
    write(output, {
        "schema": SCHEMA, "scope": manifest["identity"]["scope"], "identity": manifest["identity"],
        "hosted_verified": False,
        "origin": {item["arm"]: item["origin"] for item in (full, first, second)},
        "matched": len(weights), "ids_sha256": ci.digest(list(weights)), "weights_us": weights,
        "execution_us": {item["arm"]: item["execution_us"] for item in (full, first, second)},
        "workers": counts.pop(), "collection_skips": manifest["collection_skips"],
        "slowest": [{"id": ident, "name": manifest["inventory"][ident],
                     "phase_us": {row[0]: row[2] for row in full["report"]["phases"][ident]}}
                    for ident in slowest],
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine-fixture", action="store_true", help="synthetic structural checks only")
    commands = parser.add_subparsers(dest="command", required=True)
    collect_args = commands.add_parser("collect")
    collect_args.add_argument("output", type=Path)
    collect_args.add_argument("--history", type=Path)
    collect_args.add_argument("--history-sha256")
    run_args = commands.add_parser("run")
    run_args.add_argument("plan", type=Path)
    run_args.add_argument("arm", choices=ARMS)
    run_args.add_argument("output", type=Path)
    compare_args = commands.add_parser("compare")
    compare_args.add_argument("plan", type=Path)
    compare_args.add_argument("receipts", type=Path, nargs=3)
    compare_args.add_argument("output", type=Path)
    compare_args.add_argument("--expected-run")
    compare_args.add_argument("--expected-attempt")
    compare_args.add_argument("--expected-round")
    compare_args.add_argument("--require-hosted", action="store_true",
                              help="always fail until verified external hosted provenance is supported")
    args = parser.parse_args()
    try:
        if args.command == "collect":
            collect(args.output, args.history, args.history_sha256, args.engine_fixture)
        elif args.command == "run":
            run(args.plan, args.arm, args.output, args.engine_fixture)
        else:
            compare(args.plan, args.receipts, args.output,
                    (args.expected_run, args.expected_attempt, args.expected_round),
                    require_hosted=args.require_hosted)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"isolation evidence rejected: {error if type(error) is ValueError else type(error).__name__}") from None


if __name__ == "__main__":
    main()
