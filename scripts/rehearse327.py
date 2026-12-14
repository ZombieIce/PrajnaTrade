"""Disposable, no-merge Draft only. Two independent full fallback arms, not performance."""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

SOURCE = "d1d925c2918602631521ca449e8d46e0db583d22"
BASE = "pilot/327-hu-lrjszdqk"
REPO = "ZombieIce/PrajnaTrade"
SCOPES = {
    BASE+"-high": ("src/prajna_core/contracts/data.py", b"\n# #327 isolated contract fallback; do not merge.\n"),
    BASE+"-unknown": ("docs/agents/worktrees.md", b"\n<!-- #327 isolated unmapped fallback; do not merge. -->\n"),
}
# Fail closed. No R3/R6 receipt, inferred skip reason, or self-issued result.
REFERENCE = {"editable": {"environment": {"arch": "X64", "image": "20261129.15.1", "os": "Linux", "packages_sha256": "c0027ceee5b547042956f487c5d3d49e7233921a31d590a45640c09c025a9d20", "python": "3.12.16 (main, Oct 26 2026, 02:48:44) [GCC 15.2.0]"}}, "fast": {"coverage": {"ids": "ee7100f673c75d6d35a5db70f928d090acf53ddfcc803903d1421556a89b918e", "passed": 2296, "skips": [["::tests.test_ml4t_decision_runtime_extra", ["untyped", "missing_ml4t"]], ["::tests.test_ml4t_research_extra", ["untyped", "missing_ml4t"]], ["tests.test_container_executor::test_container_cannot_read_a_host_sentinel_or_open_a_network_socket", ["pytest.skip", "docker_image"]], ["tests.test_container_executor::test_real_container_strategy_runs_discovery_and_records_boundary", ["pytest.skip", "docker_image"]], ["tests.test_container_executor::test_schema_v2_protected_and_shadow_stages_run_frozen_python_in_the_container", ["pytest.skip", "docker_image"]], ["tests.test_container_executor::test_trusted_side_rejects_invalid_container_weights", ["pytest.skip", "docker_image"]], ["tests.test_legacy_etf_artifacts_cli::test_historical_etf_artifacts_continue_on_current_cli[carry-forward-discovery-replay]", ["pytest.skip", "legacy_source"]], ["tests.test_legacy_etf_artifacts_cli::test_historical_etf_artifacts_continue_on_current_cli[carry-forward-formal-and-shadow]", ["pytest.skip", "legacy_source"]], ["tests.test_legacy_etf_artifacts_cli::test_historical_etf_artifacts_continue_on_current_cli[strict-close-discovery-replay]", ["pytest.skip", "legacy_source"]], ["tests.test_legacy_etf_artifacts_cli::test_historical_etf_artifacts_continue_on_current_cli[strict-close-formal-and-shadow]", ["pytest.skip", "legacy_source"]], ["tests.test_v2_python_factor::test_wrong_dependency_closure_and_changed_payload_cannot_start_worker", ["pytest.skip", "macos_discovery"]], ["tests.test_v2_strategy_registry::test_sandbox_install_failure_never_imports_package", ["pytest.skip", "macos_bootstrap"]]]}, "environment": {"arch": "X64", "image": "20261129.15.1", "os": "Linux", "packages_sha256": "eb64ab9bc4b753b17ddf1d95ff2736962c4e9fdeb133907c54f8cdcc808b03dc", "python": "3.12.16 (main, Oct 26 2026, 02:48:44) [GCC 15.2.0]"}}, "lint": {"environment": {"arch": "X64", "image": "20261129.15.1", "os": "Linux", "packages_sha256": "c4cfe8dda86ba465caf0b310a51b40eebe3a334af17b5633876f7f3c78cc5089", "python": "3.12.16 (main, Oct 26 2026, 02:48:44) [GCC 15.2.0]"}}, "mac": {"coverage": {"ids": "f444a1791a523d023a94bc00d9506c37627fd098e71d342c367e669f7ee2707e", "passed": 298, "skips": [["::tests.test_ml4t_decision_runtime_extra", ["untyped", "missing_ml4t"]], ["::tests.test_ml4t_research_extra", ["untyped", "missing_ml4t"]]]}, "environment": {"arch": "ARM64", "image": "20261207.0551.1", "os": "macOS", "packages_sha256": "fa6562771bf0f49490866781e3000072823c9f4f9a25c9d7c104ee1a3476b485", "python": "3.12.10 (v3.12.10:0cc81280367, Apr  8 2025, 08:46:59) [Clang 13.0.0 (clang-1300.0.29.30)]"}}, "ml4t": {"coverage": {"ids": "8781cf3dde0645010c16b41b11b77cadab6f50fd9b910d68ba67c619642af2bb", "passed": 2301, "skips": [["tests.test_container_executor::test_container_cannot_read_a_host_sentinel_or_open_a_network_socket", ["pytest.skip", "docker_image"]], ["tests.test_container_executor::test_real_container_strategy_runs_discovery_and_records_boundary", ["pytest.skip", "docker_image"]], ["tests.test_container_executor::test_schema_v2_protected_and_shadow_stages_run_frozen_python_in_the_container", ["pytest.skip", "docker_image"]], ["tests.test_container_executor::test_trusted_side_rejects_invalid_container_weights", ["pytest.skip", "docker_image"]], ["tests.test_legacy_etf_artifacts_cli::test_historical_etf_artifacts_continue_on_current_cli[carry-forward-discovery-replay]", ["pytest.skip", "legacy_source"]], ["tests.test_legacy_etf_artifacts_cli::test_historical_etf_artifacts_continue_on_current_cli[carry-forward-formal-and-shadow]", ["pytest.skip", "legacy_source"]], ["tests.test_legacy_etf_artifacts_cli::test_historical_etf_artifacts_continue_on_current_cli[strict-close-discovery-replay]", ["pytest.skip", "legacy_source"]], ["tests.test_legacy_etf_artifacts_cli::test_historical_etf_artifacts_continue_on_current_cli[strict-close-formal-and-shadow]", ["pytest.skip", "legacy_source"]], ["tests.test_v2_python_factor::test_wrong_dependency_closure_and_changed_payload_cannot_start_worker", ["pytest.skip", "macos_discovery"]], ["tests.test_v2_strategy_registry::test_sandbox_install_failure_never_imports_package", ["pytest.skip", "macos_bootstrap"]]]}, "environment": {"arch": "X64", "image": "20261129.15.1", "os": "Linux", "packages_sha256": "73a532d1232c251c86dd2cc068af2d9053c5400451858a66cd1bc7d438f09733", "python": "3.12.16 (main, Oct 26 2026, 02:48:44) [GCC 15.2.0]"}}, "wheel": {"environment": {"arch": "X64", "image": "20261129.15.1", "os": "Linux", "packages_sha256": "d52a060d64fe4a1ed4b44759bac205cbef21017647289fb41ea10b755223d5a0", "python": "3.12.16 (main, Oct 26 2026, 02:48:44) [GCC 15.2.0]"}}}


def require(condition, message):
    if not condition:
        raise SystemExit(f"Not a valid #327 disposable trial: {message}")


# External manifest also pins all four unmodified blobs and both complete trees.
PIN = "7469e83fac394ec79582954481229af9161f7be59490e2ec1e555f9f1e23f6bb"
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
    require(len(ids) == len(set(ids)) > 0, "empty or repeated collection")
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
            and env["GITHUB_HEAD_REF"] == pr["head"]["ref"] in SCOPES
            and env["GITHUB_ACTOR"] == pr["user"]["login"] == "ZombieIce"
            and not pr["labels"] and env["CI_FORCE_FULL"] == "false"
            and pr["base"]["repo"]["id"] == pr["head"]["repo"]["id"] == 1463832247
            and pr["base"]["repo"]["private"] is False and pr.get("auto_merge") is None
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
    path, suffix = SCOPES[env["GITHUB_HEAD_REF"]]
    require(decision["eligible"] is False and decision["execute"] == "full"
            and decision["selected"] == ["all"] and not decision["omitted"]
            and decision["changes"] == {path:"full"}
            and decision["reason"] == "structural, high-risk or unknown change", "not true fallback")
    require(ci.git("diff","--name-status","--no-renames",b,h).strip() == "M\t"+path
            and all(ci.git("ls-tree",oid,"--",path).startswith("100644 blob ") for oid in (b,h))
            and Path(path).read_bytes() == ci.git("show", f"{b}:{path}").encode()+suffix
            and ci.git("show", f"{h}:{path}").encode() == Path(path).read_bytes(), "fixture")
    require(REFERENCE is not None, "fresh reviewed reference not installed")
    print("HISTORICAL #327 R7 FALLBACK ONLY: never a current business check or activation.")
    lane = sys.argv[1]
    records = capture(ci.main)
    identity = records[0]
    require(identity["tested"] == identity["workflow"] == m, "workflow SHA")
    workflow = {"ml4t":"ml4t-research","editable":"package-imports","wheel":"package-imports"}.get(lane,"tests")
    require(identity["workflow_ref"] == REPO+"/.github/workflows/"+workflow+".yml@refs/pull/"+str(pr["number"])+"/merge", "workflow ref")
    require(identity["head"]==h and identity["base"]==b and identity["lane"]==lane and
            identity["attempt"]=="1" and identity["run"]==env["GITHUB_RUN_ID"], "job identity")
    expected = REFERENCE[lane]
    observed = {k:identity[k] for k in ("os","arch","image","python","packages_sha256")}
    require(all(observed.values()) and observed == expected["environment"], "environment drift")
    if lane in ("fast","mac","ml4t"):
        require(len(records)==2,"missing full receipt")
        actual=records[1]
        verify_full(ci,lane,actual)
        pairs=sorted(zip(actual["skipped"],actual["skip_details"],strict=True))
        require(len(pairs)==len(set(actual["skipped"])) and
                all("unknown" not in detail and "pytest.xfail" not in detail for _,detail in pairs),
                "duplicate, unknown or xfail")
        require({"passed":actual["passed"],"ids":actual["passed_ids_sha256"],
                 "skips":[list(pair) for pair in pairs]} == expected["coverage"], "mismatched coverage")
    print("Disposable only; full fallback evidence observed, no business approval.")


if __name__=="__main__":
    main()
