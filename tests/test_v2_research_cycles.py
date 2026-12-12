"""Public operator contracts for frozen, synthetic observed research cycles."""

import json

import pytest
from cli_helpers import module_cli
from test_v2_auto_history_cli import COLLECTED, DATA, DEFINE, SESSIONS, LoopbackProvider, Market
from test_v2_observed_discovery import DAYS, MACOS
from test_v2_observed_discovery import observed_discovery as observed_fixture

observed_discovery = observed_fixture


def sync(workspace, provider, end, *flags, strategy="single"):
    result = module_cli(
        DATA, "sync", "--strategy", strategy, "--start", DAYS[0], "--end", end,
        "--collected-at", COLLECTED, *flags, cwd=workspace, env=provider.env(),
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def test_incremental_sync_keeps_the_first_research_cut(observed_discovery):
    workspace, provider = observed_discovery
    first = sync(workspace, provider, DAYS[16])
    assert first["development"] == {"start": DAYS[0], "end": DAYS[10], "sessions": 11}
    updated = sync(workspace, provider, DAYS[-1])
    assert updated["common_interval"]["end"] == DAYS[-1]
    assert updated["build_id"] == first["build_id"]
    assert updated["snapshot_receipt_id"] == first["snapshot_receipt_id"]
    assert updated["dev_snapshot_id"] == first["dev_snapshot_id"]
    assert updated["cycle_id"] == first["cycle_id"]
    assert updated["research_interval"]["end"] == DAYS[16]
    assert updated["development"] == first["development"]


def test_new_cycle_discloses_exact_validation_overlap_and_keeps_strategy_boundaries(observed_discovery):
    workspace, provider = observed_discovery
    first = sync(workspace, provider, DAYS[16])
    other = sync(workspace, provider, DAYS[16], strategy="monthly")
    assert other["cycle_id"] != first["cycle_id"]
    assert other["build_id"] == first["build_id"]
    changed = sync(workspace, provider, DAYS[-1], "--new-cycle")
    assert changed["previous_cycle_id"] == first["cycle_id"] != changed["cycle_id"]
    assert changed["development"] == {"start": DAYS[0], "end": DAYS[13], "sessions": 14}
    assert changed["validation_overlap"] == [{
        "cycle_id": first["cycle_id"], "dates": DAYS[14:17], "now_in_discovery": DAYS[11:14],
    }]
    assert sync(workspace, provider, DAYS[-1], strategy="monthly")["cycle_id"] == other["cycle_id"]
    result = module_cli(DATA, "cycles", "--strategy", "single", cwd=workspace)
    assert result.returncode == 0, result.stderr
    old, new = json.loads(result.stdout)["cycles"]
    assert old["snapshot_receipt_id"] == first["snapshot_receipt_id"]
    assert new["cycle_id"] == changed["cycle_id"]
    assert new["validation_overlap"] == changed["validation_overlap"]


@pytest.mark.isolation
@MACOS
def test_variant_names_are_not_identities_and_old_runs_are_selectable(observed_discovery):
    workspace, provider = observed_discovery
    first = sync(workspace, provider, DAYS[16])
    second = sync(workspace, provider, DAYS[-1], "--new-cycle")
    named = ("--strategy", "single", "--variant", "pct5_rebalance")
    for run, snapshot in (("old", first), ("new", second)):
        result = module_cli(DATA, "discover", *named, "--cycle", snapshot["cycle_id"], "--run", run, cwd=workspace)
        assert result.returncode == 0, (result.stdout, result.stderr)
        receipt = json.loads(result.stdout)
        assert receipt["dev_snapshot_id"] == snapshot["dev_snapshot_id"]
        assert receipt["cycle_id"] == snapshot["cycle_id"]
        assert receipt["variant"] == "pct5_rebalance"
        assert "validation_overlap" not in receipt and "build_id" not in receipt
        if run == "old":
            identity = receipt["research_identity"]
    result = module_cli(DATA, "runs", *named, cwd=workspace)
    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout)
    assert found["selection_required"] and {r["research_run"] for r in found["runs"]} == {"old", "new"}
    assert all(r["completed_at"] and r["cycle_id"] for r in found["runs"])
    result = module_cli(DATA, "runs", *named, "--cycle", first["cycle_id"], "--run", "old", cwd=workspace)
    exact = json.loads(result.stdout)
    assert not exact["selection_required"] and len(exact["runs"]) == 1
    assert exact["runs"][0]["research_identity"] == identity
    mismatch = module_cli(DATA, "discover", *named, "--cycle", second["cycle_id"], "--run", "wrong",
                          "--dev-snapshot", first["dev_snapshot_id"], cwd=workspace)
    assert mismatch.returncode == 2 and "cycle" in json.loads(mismatch.stdout)["error"]
    receipt = workspace / "PrajnaData/research_receipts/old.json"
    original = json.loads(receipt.read_bytes())
    assert original["environment_lock"] == exact["runs"][0]["environment_lock"]
    receipt.write_text(json.dumps({**original, "environment_lock": "0" * 64}))
    altered = module_cli(DATA, "runs", *named, "--run", "old", cwd=workspace)
    assert altered.returncode == 2 and "receipt" in json.loads(altered.stdout)["error"]
    receipt.write_text(json.dumps({**original, "research_identity": "a" * 64}))
    altered = module_cli(DATA, "runs", *named, "--run", "old", cwd=workspace)
    assert altered.returncode == 2 and "receipt" in json.loads(altered.stdout)["error"]


def test_three_etfs_require_timely_inputs_before_freezing_the_calendar(tmp_path):
    pool = ("511260", "513300", "518880")
    root = tmp_path / "PrajnaStrategies"
    root.mkdir()
    defined = module_cli(DEFINE, "--strategies-root", root, "--pool", *pool, "--frequency", "1d",
                         "--strategy-id", "etf_daily", "--confirm", cwd=tmp_path)
    assert defined.returncode == 0, defined.stdout
    manifest = root / "etf_daily/manifest.yaml"
    original = manifest.read_text()
    manifest.write_text(original.replace("schedule_policy: {}", "schedule_policy: {signal_cutoff: '15:30'}"))
    provider = LoopbackProvider(Market(pool))
    try:
        args = (DATA, "sync", "--strategy", "etf_daily", "--start", SESSIONS[0], "--end", SESSIONS[-1],
                "--collected-at", COLLECTED)
        blocked = module_cli(*args, cwd=tmp_path, env=provider.env())
        report = json.loads(blocked.stdout)
        assert report["discovery_reason"] == "no_point_in_time_nav_anchor"
        assert "cycle_id" not in report
        manifest.write_text(original)
        ready = module_cli(*args, cwd=tmp_path, env=provider.env())
        assert ready.returncode == 0, ready.stdout
        cycle = json.loads(ready.stdout)
        assert cycle["cycle_action"] == "created"
        assert cycle["research_interval"] == {"start": SESSIONS[3], "end": SESSIONS[19], "sessions": 17}
        assert cycle["development"] == {"start": SESSIONS[3], "end": SESSIONS[13], "sessions": 11}
    finally:
        provider.close()


def test_resume_reuses_a_single_explicit_cycle_request(observed_discovery):
    workspace, provider = observed_discovery
    first = sync(workspace, provider, DAYS[16])
    args = (DATA, "sync", "--strategy", "single", "--collected-at", COLLECTED)
    kwargs = {"cwd": workspace, "env": provider.env()}
    provider.failing.add("513300")
    failed = module_cli(*args, "--start", DAYS[0], "--end", DAYS[-1], "--new-cycle", **kwargs)
    assert failed.returncode == 3, failed.stdout
    task = json.loads(failed.stdout)["task_id"]
    provider.failing.clear()
    created = module_cli(*args, "--resume", task, **kwargs)
    assert created.returncode == 0, created.stdout
    second = json.loads(created.stdout)
    assert second["previous_cycle_id"] == first["cycle_id"]
    progress = module_cli(DATA, "progress", "--task", second["task_id"], **kwargs)
    assert json.loads(progress.stdout)["cycle_id"] == second["cycle_id"]
    retry = module_cli(*args, "--resume", task, **kwargs)
    assert retry.returncode == 0 and json.loads(retry.stdout)["cycle_id"] == second["cycle_id"]
    listing = module_cli(DATA, "cycles", "--strategy", "single", cwd=workspace)
    assert len(json.loads(listing.stdout)["cycles"]) == 2


@pytest.mark.isolation
@MACOS
def test_same_development_different_trailing_preserves_discovery_bytes(observed_discovery):
    workspace, provider = observed_discovery
    first = sync(workspace, provider, DAYS[15])
    second = sync(workspace, provider, DAYS[16], "--new-cycle")
    assert first["development"] == second["development"]
    assert first["research_interval"]["end"] != second["research_interval"]["end"]
    assert first["build_id"] != second["build_id"]
    assert first["cycle_id"] != second["cycle_id"]
    assert first["dev_snapshot_id"] == second["dev_snapshot_id"]
    reports, digests = [], []
    for name, cycle in (("before", first), ("after", second)):
        args = ("--strategy", "single", "--cycle", cycle["cycle_id"], "--run", name)
        result = module_cli(DATA, "discover", *args, cwd=workspace)
        assert result.returncode == 0, result.stdout
        receipt = json.loads(result.stdout)
        assert receipt["cycle_id"] == cycle["cycle_id"]
        digests.append(receipt["comparison_digest"])
        report = workspace / f"PrajnaData/research_runs/{name}/comparison.json"
        reports.append(report.read_bytes())
        lookup = module_cli(DATA, "runs", *args, cwd=workspace)
        assert json.loads(lookup.stdout)["runs"] == [receipt]
    assert reports[0] == reports[1]
    assert digests[0] == digests[1]
    assert first["cycle_id"].encode() not in reports[0]
    assert b"validation_overlap" not in reports[0]

    # Identical projections and comparisons do not make the two operator selections interchangeable.
    path = workspace / "PrajnaData/research_receipts/after.json"
    path.write_text(json.dumps({**receipt, "cycle_id": first["cycle_id"]}))
    changed = module_cli(DATA, "runs", "--strategy", "single", "--run", "after", cwd=workspace)
    assert changed.returncode == 2 and "receipt" in json.loads(changed.stdout)["error"]
    path.write_text(json.dumps({k: v for k, v in receipt.items() if k != "cycle_id"}))
    missing = module_cli(DATA, "runs", "--strategy", "single", "--run", "after", cwd=workspace)
    assert missing.returncode == 2 and "receipt" in json.loads(missing.stdout)["error"]


@pytest.mark.parametrize("observed", [True, False])
def test_pre_cycle_lookup_uses_the_original_comparison_without_inventing_metadata(tmp_path, observed):
    # 6d95dbf wrote the strategy name only to comparison.json, not to its operator receipt.
    data = tmp_path / "PrajnaData"
    receipt = data / "research_receipts/base.json"
    report = data / "research_runs/base/comparison.json"
    receipt.parent.mkdir(parents=True)
    report.parent.mkdir(parents=True)
    shared = {
        "scope": "development", "data_kind": "synthetic",
        "dev_snapshot_id": "a" * 64, "research_identity": "b" * 64,
    }
    if observed:
        shared.update(date_axis="observed_union", formal_validation_eligible=False)
    old = {**shared, "research_run": "base", "status": "completed", "report": "comparison.json"}
    comparison = {**shared, "strategy_id": "etf_daily", "scoring_sessions": DAYS[:11],
                  "candidate": {}, "benchmark": {}}
    receipt.write_text(json.dumps(old))
    report.write_text(json.dumps(comparison))
    # A completed script receipt has no comparison. It cannot claim any strategy.
    script = {k: v for k, v in old.items() if k not in ("report", "research_identity")}
    receipt.with_name("script.json").write_text(json.dumps({**script, "research_run": "script"}))

    def runs(strategy, *args):
        result = module_cli(DATA, "runs", "--strategy", strategy, *args, cwd=tmp_path)
        assert result.returncode == 0, result.stdout
        return json.loads(result.stdout)["runs"]

    found, = runs("etf_daily", "--run", "base")
    assert found["research_identity"] == shared["research_identity"]
    assert found["strategy_id"] == "etf_daily" and found["strategy_id_source"] == "comparison.json"
    assert {"variant", "cycle_id", "completed_at", "comparison_digest", "environment_lock"} <= set(found["not_recorded"])
    assert runs("etf_daily") == [found]
    assert runs("other") == []
    assert runs("etf_daily", "--variant", "default") == []
    assert runs("etf_daily", "--cycle", "a" * 64) == []
    assert receipt.read_text() == json.dumps(old)
    assert report.read_text() == json.dumps(comparison)
    report.write_text(json.dumps({**comparison, "research_identity": "c" * 64}))
    altered = module_cli(DATA, "runs", "--strategy", "etf_daily", "--run", "base", cwd=tmp_path)
    assert altered.returncode == 2 and "receipt" in json.loads(altered.stdout)["error"]
