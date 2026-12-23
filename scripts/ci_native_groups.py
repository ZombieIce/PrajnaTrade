"""A predeclared public native test runs alone; assignment is never based on an observed failure."""
import hashlib
import tempfile
import time
from pathlib import Path

from scripts import ci
from scripts import ci_isolation as engine
from scripts.ci_isolation import require

PUBLIC_HEAVY = ("tests/test_v2_etf_legacy_boundary.py::"
                "test_installed_legacy_owner_keeps_the_exact_frozen_five_to_thirteen_cut[isolated]")
HEAVY = hashlib.sha256(PUBLIC_HEAVY.encode()).hexdigest()
SERIAL = ("-m", "isolation", "-n", "1", "--maxprocesses=1", "--max-worker-restart=0", "--dist", "worksteal", "-q", "--durations=25")


def schedule(plan):
    """Derive all three nonempty groups before execution from the same immutable full plan."""
    assigned = engine.validate_plan(plan)
    require(HEAVY in assigned["full"], "missing declared public heavy case")
    source, peer = ("0", "1") if HEAVY in assigned["0"] else ("1", "0")
    rest = [k for k in assigned[source] if k != HEAVY]
    require(bool(rest), "empty ordinary native group")
    return {"mac_a": [("H", [HEAVY], SERIAL), ("A", rest, engine.RUN)],
            "mac_b": [("B", assigned[peer], engine.RUN)]}


def frozen(plan):
    """JSON form for the ordinary pair artifact and the adaptive pair's pre-test decision."""
    return {role: [{"group": name, "assigned": sorted(ids), "command": list(cmd)} for name, ids, cmd in rows]
            for role, rows in schedule(plan).items()}


def context(plan, binding, identity, role, group, command):
    return hashlib.sha256(engine.encoded([plan, binding, identity, role, group, list(command)]).encode()).hexdigest()


def verify(plan, role, identity, binding, rows):
    expected = schedule(plan)[role]
    require(type(rows) is list and len(rows) == len(expected), "incomplete native group sequence")
    outcomes = {}
    for row, (name, ids, command) in zip(rows, expected, strict=True):
        engine.exact_keys(row, {"group", "context", "command", "report", "junit_ids", "junit_skips"}, "wrong group fields")
        require(row["group"] == name and row["command"] == list(command)
                and row["context"] == context(plan, binding, identity, role, name, command)
                and row["junit_ids"] == sorted(ids)
                and row["junit_skips"] == sorted("::" + f.removesuffix(".py").replace("/", ".")
                                                for f in plan["collection_skips"]), "wrong native group evidence")
        observed = engine.validate_execution(plan, row["report"], ids)
        require(name != "H" or len(row["report"]["worker_collections"]) == 1, "heavy case was not exclusive")
        require(outcomes.keys().isdisjoint(observed), "duplicate native group case")
        outcomes.update(observed)
    return outcomes


def execute(plan, role, identity, binding, junit_ids):
    """Stop at the first unsuccessful group. No reassignment, retry or second arm time budget."""
    groups = schedule(plan)[role]
    rows = []
    deadline = time.monotonic() + ci.RUN_TIMEOUT_SECONDS
    for name, ids, cmd in groups:
        with tempfile.TemporaryDirectory() as root:
            xml = Path(root) / "report.xml"
            report, elapsed = engine.probe((*cmd, f"--junitxml={xml}"), assignment=ids, deadline=deadline)
            _, passed, skipped, details = ci.checked_cases(xml, report["exit"], "mac")
        require(all(d == ("untyped", "missing_ml4t") for d in details), "unknown collection skip")
        matched = junit_ids(passed, ids)
        observed = engine.validate_execution(plan, report, ids)
        require(sorted(matched) == sorted(observed) and sorted(skipped) ==
                sorted("::" + f.removesuffix(".py").replace("/", ".") for f in plan["collection_skips"])
                and (name != "H" or len(report["worker_collections"]) == 1), "invalid producer group")
        rows.append(dict(group=name, command=list(cmd), context=context(plan, binding, identity, role, name, cmd),
                         report=report, junit_ids=matched, junit_skips=sorted(skipped)))
        print(f"native_group={name} passed={len(ids)} elapsed_ms={elapsed//1000}", flush=True)
    verify(plan, role, identity, binding, rows)
    return rows
