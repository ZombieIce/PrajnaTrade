"""Opt-in isolation experiment CLI; not a deployed CI check."""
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
from pathlib import Path

if not __package__:
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import ci  # noqa: E402

SCHEMA = 1
MAX_BYTES = 16 * 1024 * 1024
COLLECT = ("-m", "isolation", "--collect-only", "-q")
RUN = ("-m", "isolation", "-n", "auto", "--maxprocesses=4", "--dist", "worksteal", "-q", "--durations=25")
HEX = re.compile("[0-9a-f]{64}")
PUBLIC_ITEM = re.compile(r"tests/(?:[a-z_0-9]+/)*test_[a-z_0-9]+\.py(?:::[A-Za-z_][A-Za-z_0-9]*)+")
COLLECTION_SKIP_FILES = {"tests/test_ml4t_research_extra.py", "tests/test_ml4t_decision_runtime_extra.py"}
HOSTED_INSTALL = "pip-no-cache-v1"
PHASES = ("setup", "call", "teardown")
OUTCOMES = {"passed", "failed", "skipped"}
ARMS = ("full", "0", "1")
MAX_PHASE_US = 60 * 60 * 1_000_000


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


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


def identity():
    root = Path.cwd().resolve()
    require(Path(__file__).resolve() == root / "scripts/ci_isolation.py", "unexpected test root")
    for name in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "PYTHONHOME", "PYTHONPATH",
                 "PYTHONPYCACHEPREFIX", "PYTEST_DISABLE_PLUGIN_AUTOLOAD"):
        require(not os.getenv(name), "overridden pytest inputs")
    tested = ci.git("rev-parse", "HEAD").strip()
    hosted = os.getenv("GITHUB_ACTIONS") == "true"
    if hosted:
        require(sys.platform == "darwin" and tested == os.getenv("GITHUB_SHA")
                and all(os.getenv(key) for key in ("RUNNER_OS", "RUNNER_ARCH", "ImageOS", "ImageVersion",
                                                  "GITHUB_WORKFLOW_SHA", "GITHUB_RUN_ID",
                                                  "GITHUB_RUN_ATTEMPT", "GITHUB_JOB")),
                "incomplete hosted macOS identity")
        require(os.getenv("CI_ISOLATION_INSTALL_PROFILE") == HOSTED_INSTALL,
                "missing comparable cold install profile")
    exact = ci.evidence("mac")
    ci.verify_checkout(tested)
    return {
        "scope": "hosted-macos" if hosted else ("local-macos" if sys.platform == "darwin" else "local-engine"),
        "tested": tested, "tree": ci.git("rev-parse", "HEAD^{tree}").strip(),
        "platform": sys.platform, "machine": platform.machine(),
        "os_release": platform.release(), "cpu_count": os.cpu_count(),
        "mac_build": subprocess.check_output(["/usr/bin/sw_vers", "-buildVersion"], text=True).strip()
        if sys.platform == "darwin" else None,
        "install_profile": os.getenv("CI_ISOLATION_INSTALL_PROFILE"),
        "python": exact["python"], "packages": exact["packages_sha256"],
        "workflow_files": exact["workflow_files"], "workflow": exact["workflow"],
        "runner_os": exact["os"], "runner_arch": exact["arch"],
        "image": exact["image"], "image_os": os.getenv("ImageOS"),
        "command": list(RUN),
        "instrumentation": ci.digest([hashlib.sha256(path.read_bytes()).hexdigest() for path in (
            root / "scripts/ci.py", root / "scripts/ci_isolation.py", root / "scripts/ci_isolation_probe.py",
        )]),
    }


def validate_collection(report):
    skips = report["collection_skips"]
    require(report["exit"] == 0 and report["errors"] == 0, "pytest collection or worker error")
    require(set(skips) <= COLLECTION_SKIP_FILES
            and set(skips.values()) <= {"missing_ml4t"}, "unknown collection skip")
    require(type(report["inventory"]) is list, "invalid collected inventory")
    inventory = unique_map(report["inventory"])
    validate_inventory(inventory)
    return inventory


def probe(args, *, assignment=None):
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "observed.json"
        command = [sys.executable, "-m", "pytest", "-p", "scripts.ci_isolation_probe",
                   "--isolation-observer", str(report), *args]
        if assignment is not None:
            selection = Path(directory) / "assignment.json"
            write(selection, sorted(assignment))
            command += ["--isolation-assignment", str(selection)]
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        start = time.monotonic()
        outcome = subprocess.run(command, env=env, check=False)
        elapsed_us = round((time.monotonic() - start) * 1_000_000)
        require(report.is_file(), "missing pytest process receipt")
        result = read(report)
        require(result["exit"] == outcome.returncode, "pytest process and report disagree")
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
    weights = record["weights_us"]
    require(record["schema"] == SCHEMA and record["scope"] in {"local-macos", "hosted-macos"}
            and len(weights) == record["matched"] > 0 and all(
                HEX.fullmatch(ident) and type(us) is int and 0 <= us <= 3 * MAX_PHASE_US
                for ident, us in weights.items()
            ), "invalid attributed history weights")
    return {ident: max(1, us) for ident, us in weights.items()}


def collect(output, history, history_sha256):
    context = identity()
    weights = history_weights(history, history_sha256)
    report, _ = probe(COLLECT)
    inventory = validate_collection(report)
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


def validate_plan(manifest):
    require(manifest["schema"] == SCHEMA, "unknown experiment schema")
    inventory = manifest["inventory"]
    validate_inventory(inventory)
    require(set(manifest["collection_skips"]) <= COLLECTION_SKIP_FILES
            and set(manifest["collection_skips"].values()) <= {"missing_ml4t"}, "invalid collection skip evidence")
    buckets = manifest["shards"]
    require(isinstance(buckets, list)
            and len(buckets) == 2 and all(isinstance(bucket, list) and bucket for bucket in buckets)
            and Counter([*buckets[0], *buckets[1]]) == Counter(list(inventory)),
            "shard plan is not a disjoint exhaustive inventory")
    return {"full": sorted(inventory), "0": buckets[0], "1": buckets[1]}


def phase_signature(records, *, healthy):
    require(isinstance(records, list) and len(records) in (2, 3), "missing or repeated pytest phase")
    path = PHASES if records[0][1] == "passed" else ("setup", "teardown")
    require(tuple(row[0] for row in records) == path, "missing or out-of-order pytest phase")
    for row in records:
        phase, outcome, duration, detail = row
        require(outcome in OUTCOMES and type(duration) is int and 0 <= duration <= MAX_PHASE_US,
                "invalid pytest phase observation")
        if healthy:
            require(outcome != "failed", "failing pytest phase")
            if outcome == "skipped":
                require(isinstance(detail, list) and len(detail) == 2 and detail[0] == "pytest.skip"
                        and detail[1] in ci.SKIP_REASONS.values(), "unknown or disallowed test skip")
            else:
                require(detail is None, "unexpected xfail/xpass or inconsistent passing evidence")
        require(phase in PHASES, "unknown pytest phase")
    return [[phase, outcome, detail] for phase, outcome, _, detail in records]


def validate_run(manifest, receipt, arm):
    expected = validate_plan(manifest)[arm]
    report = receipt["report"]
    require(receipt["schema"] == SCHEMA and receipt["arm"] == arm
            and receipt["identity"] == manifest["identity"]
            and receipt["plan_sha256"] == hashlib.sha256(encoded(manifest).encode()).hexdigest(),
            "different scope, tested identity, environment or arm")
    require(report["exit"] == 0 and report["errors"] == 0, "pytest process or worker did not pass")
    require(report["collection_skips"] == manifest["collection_skips"], "collection skips differ")
    workers = report["worker_collections"]
    require(isinstance(workers, list) and 1 <= len(workers) <= 4
            and all(Counter(ids) == Counter(expected) for ids in workers), "missing or mismatched worker collection")
    require(Counter(list(report["phases"])) == Counter(expected), "missing, duplicate or extra executed test")
    return {ident: phase_signature(records, healthy=True) for ident, records in report["phases"].items()}


def origin():
    return {name: os.getenv(key) for name, key in {
        "run": "GITHUB_RUN_ID", "attempt": "GITHUB_RUN_ATTEMPT", "job": "GITHUB_JOB",
        "round": "CI_ISOLATION_ROUND",
    }.items()}


def run(plan, arm, output):
    context = identity()
    manifest = read(plan)
    expected = validate_plan(manifest)[arm]
    require(manifest["identity"] == context, "different source or runtime from independent collection")
    if output.exists():
        raise ValueError("output already exists")
    report, elapsed_us = probe(RUN, assignment=None if arm == "full" else expected)
    ci.verify_checkout(context["tested"], after=True)
    receipt = {
        "schema": SCHEMA, "identity": context, "origin": origin(), "arm": arm,
        "plan_sha256": hashlib.sha256(encoded(manifest).encode()).hexdigest(),
        "execution_us": elapsed_us, "report": report,
    }
    # Failed processes may leave a forensic receipt, but both the command and
    # its later aggregate must remain red. No carry-over from a previous attempt.
    write(output, receipt)
    validate_run(manifest, receipt, arm)


def compare(plan, receipts, output, expected_origin):
    manifest = read(plan)
    full, first, second = (read(path) for path in receipts)
    by_arm = [validate_run(manifest, item, arm) for item, arm in zip((full, first, second), ARMS, strict=True)]
    if manifest["identity"]["scope"] == "hosted-macos":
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
    args = parser.parse_args()
    try:
        if args.command == "collect":
            collect(args.output, args.history, args.history_sha256)
        elif args.command == "run":
            run(args.plan, args.arm, args.output)
        else:
            compare(args.plan, args.receipts, args.output,
                    (args.expected_run, args.expected_attempt, args.expected_round))
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"isolation evidence rejected: {error if type(error) is ValueError else type(error).__name__}") from None


if __name__ == "__main__":
    main()
