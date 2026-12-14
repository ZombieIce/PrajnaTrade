"""Disposable, no-merge Draft only. Original full checks, then a warm assertion."""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

SOURCE = "a635ea828f3ba7ef61be975533fe4c1dbef77ab1"
BASE = "pilot/327-econ-eepppa"
REPO = "ZombieIce/PrajnaTrade"
SUFFIX = b"\n<!-- #327 disposable README-only dry run; do not merge -->\n"


def require(condition, message):
    if not condition:
        raise SystemExit(f"Not a valid #327 disposable trial: {message}")


# External manifest also pins all four unmodified blobs and both complete trees.
PIN = "8d554c4403f87f7e5118214aa5942d8e30a9b11c8192f6b4fb4f517c30343d38"
FILES = (".github/workflows/ml4t-research.yml", ".github/workflows/package-imports.yml",
         ".github/workflows/tests.yml", "scripts/rehearse327.py")


def verify_overlay(base):
    def raw(*args):
        return subprocess.check_output(["git", *args])

    changed = raw("diff", "--no-renames", "--ignore-submodules=none", "--no-ext-diff",
                  "--name-only", "-z", SOURCE, base, "--").decode().split("\0")
    require(sorted(changed) == ["", *FILES], "unapproved changed paths")
    blobs = {}
    for path in FILES:
        info = raw("ls-tree", base, "--", path)
        require(info.startswith(b"100644 blob "), "unexpected git mode")
        data = raw("show", f"{base}:{path}")
        require(data == Path(path).read_bytes(), "dirty staging overlay")
        if path == "scripts/rehearse327.py":
            # Normalize only the in-band digest's bytes to avoid self-reference.
            require(data.count(PIN.encode()) == 1, "pin shape")
            data = data.replace(PIN.encode(), b"0" * 64)
        blobs[path] = hashlib.sha256(data).hexdigest()
    digest = hashlib.sha256(json.dumps(blobs, sort_keys=True).encode()).hexdigest()
    require(digest == PIN, "unexpected staging overlay bytes")


def capture(call):
    trace = io.StringIO()
    try:
        with contextlib.redirect_stdout(trace):
            call()
    finally:
        print(trace.getvalue(), flush=True)
    return [json.loads(line) for line in trace.getvalue().splitlines()]


def verify_full(ci, lane, actual):
    """Reconcile all IDs, not just mapped consumers; check skips externally too."""
    env = dict(os.environ)
    env.pop("PYTEST_ADDOPTS", None)
    if lane == "ml4t":
        env.update(PYTHONPATH="src", PYTHONDONTWRITEBYTECODE="1")
    marker = "isolation" if lane == "mac" else "not isolation"
    text = subprocess.check_output(
        [sys.executable, "-m", "pytest", "--collect-only", "--color=no", "-q", "-m", marker],
        env=env, text=True,
    )
    ids = []
    for line in text.splitlines():
        path, sep, case = line.partition("::")
        if sep and path.startswith("tests/") and path.endswith(".py"):
            ids.append(path[:-3].replace("/", ".") + "::" + case)
    count = {"fast": 2245, "ml4t": 2250, "mac": 298}[lane]
    require(len(ids) == len(set(ids)) == count, "unreviewed full collection")
    exemptions = {s for s in actual["skipped"] if not s.startswith("::")}
    require(exemptions <= set(ids), "uncollected skipped test")
    passed = set(ids) - exemptions
    require(actual["passed"] == len(passed) and actual["passed_ids_sha256"] == ci.digest(passed),
            "clipped or inconsistent full execution evidence")


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ci

    env = os.environ
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text())
    require(event["action"] == "opened" and env["GITHUB_RUN_ATTEMPT"] == "1", "not the opening run")
    pr = event["pull_request"]
    require(env["GITHUB_EVENT_NAME"] == "pull_request"
            and env["GITHUB_REPOSITORY"] == REPO
            and pr["base"]["repo"]["full_name"] == pr["head"]["repo"]["full_name"] == REPO
            and env["GITHUB_BASE_REF"] == pr["base"]["ref"] == BASE
            and env["GITHUB_HEAD_REF"] == pr["head"]["ref"] == BASE + "-readme"
            and pr["draft"] is True and pr["number"] != 317, "event scope")
    b, h, m = env["CI_BASE"], env["CI_HEAD"], env["GITHUB_SHA"]
    require([b, h] == [pr["base"]["sha"], pr["head"]["sha"]]
            and ci.git("rev-list", "--parents", "-1", "HEAD").split() == [m, b, h]
            and ci.git("rev-list", "--parents", "-1", h).split() == [h, b]
            and ci.git("rev-list", "--parents", "-1", b).split() == [b, SOURCE], "ancestry")
    verify_overlay(b)
    require(not ci.ENABLE_L1 and ci.INTEGRATION == "codex/issue-218-v2", "policy")
    ci.INTEGRATION = BASE  # In this process only; no env spoofing, no policy switch.
    decision = ci.plan()
    require(decision["execute"] == "full" and decision["eligible"]
            and decision["changes"] == {"README.md": "docs"}
            and len(decision["selected"]) == 11
            and Path("README.md").read_bytes() == ci.git("show", f"{b}:README.md").encode() + SUFFIX,
            "fixture, mapping or SHA")
    lane, arm = sys.argv[1:]
    require(arm in {"full", "warm"}, "invalid arm")
    print(f"NON-GATING PILOT ONLY {BASE} / {arm} / {lane}", flush=True)
    identity = ci.evidence(lane)
    if arm == "full":
        sys.argv = sys.argv[:2]
        records = capture(ci.main)
        if lane not in {"fast", "mac", "ml4t"}:
            return
    else:
        require(lane in {"fast", "mac", "ml4t"}, "invalid warm lane")
        print(json.dumps({**identity, **decision, "probe": "warm-subset"}), flush=True)
        records = capture(lambda: ci.run_tests(lane, dict(decision, execute="selected")))
    mapped, actual = records[-2:]
    require(mapped["mapped"] > 0 and actual["passed"] > 0, "missing tests")
    if arm == "full":
        verify_full(ci, lane, actual)
    else:
        require(actual["passed"] == mapped["mapped"]
                and actual["passed_ids_sha256"] == mapped["mapped_ids_sha256"],
                "incomplete warm execution")
    modules = {path[:-3].replace("/", ".") for path in decision["selected"]}
    skipped = sorted(x for x in actual["skipped"] if x.partition("::")[0] in modules or x[2:] in modules)
    payload = {"identity": identity, "plan": decision, "count": mapped["mapped"],
               "ids": mapped["mapped_ids_sha256"], "skipped": skipped}
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    print(json.dumps({"comparison": fingerprint, "arm": arm, "mapped_skips": skipped}))
    if arm == "full":
        with open(env["GITHUB_OUTPUT"], "a") as out:
            out.write(f"reference={fingerprint}\n")
    else:
        require(env.get("PILOT_REFERENCE") == fingerprint, "full/subset evidence mismatch")


if __name__ == "__main__":
    main()
