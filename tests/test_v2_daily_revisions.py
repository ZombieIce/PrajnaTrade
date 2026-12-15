"""Offline ETF revision -> authorized fixed cycle, not a review-handoff upgrade."""

import hashlib
import json

import pytest
from cli_helpers import data_report, repo_root

from prajna_core.contracts.schema import digest

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

DAYS = ("2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01")
EXAMPLES = repo_root() / "examples" / "init-packs"


def _catalog(root, payload):
    raw = json.dumps(payload).encode()
    (root / "etf.json").write_bytes(raw)
    plan = json.loads((EXAMPLES / "synthetic.json").read_text())
    plan["packs"] = {"etf": plan["packs"]["etf"]}
    shard, = plan["packs"]["etf"]
    shard["scope_sha256"] = digest({k: payload[k] for k in ("schema", "data_kind", "units", "calendar", "securities")})
    shard["sources"][0].update(sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))
    (root / "plan.json").write_text(json.dumps(plan))
    return ("--catalog", root / "plan.json", "--pack", "etf")


@pytest.fixture
def history(tmp_path, capsys, request):
    def run(*args, code=0):
        return data_report(tmp_path, capsys, *args, code=code)

    payload = json.loads((EXAMPLES / "etf.json").read_text())
    payload.update(collected_at=DAYS[-1] + "T19:00:00+08:00")
    payload["calendar"].update({"2026-11-29": [], DAYS[3]: ["SSE", "SZSE"], DAYS[4]: ["SSE", "SZSE"]})
    payload["daily"] = [
        dict(payload["daily"][0], date=d, available_at=d + "T15:31:00+08:00",
             high="2", low="1", close="1") for d in DAYS
    ]
    payload["status"] = [
        dict(payload["status"][0], date=d, available_at=d + "T09:00:00+08:00") for d in DAYS
    ]
    original = payload
    if hasattr(request, "param"):
        original = {**payload, "daily": [r for r in payload["daily"] if r["date"] != request.param]}
    base = run("init-packs", *_catalog(tmp_path, original))["packs"]["etf"][0]["version_id"]
    build = run("build-daily", "--version", base, "--symbols", "513300", "--fields", "etf_volume", "etf_close",
                "--start", DAYS[0], "--end", DAYS[-1], "--as-of", payload["collected_at"])["build_id"]
    cycle = run("cycle-daily", "--name", "pilot", "--build", build, "--fields", "etf_close")
    run("cycle-daily", "--name", "volume", "--build", build, "--fields", "etf_volume")

    def update(version, *indices, close="2", received="2026-12-02T16:00:00+08:00"):
        payload["collected_at"] = received
        for i in indices:
            payload["daily"][i].update(close=close, available_at=received)
        return run("update-packs", "--base", version, *_catalog(tmp_path, payload),
                   "--as-of", received, "--recheck", DAYS[0], DAYS[-1])

    return run, base, build, cycle, update


def test_field_edges_bind_partitions_to_actual_selected_versions_and_results(history):
    run, base, build, cycle, update = history
    patch = update(base, 1, 4)
    before = run("storage", "space")
    impact = run("revision-impact", "--receipt", patch["receipt_id"])
    assert impact["schema"] == "daily-revision-impact-v2"
    assert impact["base"] == base and impact["version_id"] == patch["version_id"]
    assert impact["build_versions"] == {build: base}
    assert [p["date"] for p in impact["partitions"]] == [DAYS[1], DAYS[4]]
    versions = before["version_inputs"]
    for part in impact["partitions"]:
        assert part["before"] in versions[base]["partitions"]
        assert part["after"] in versions[patch["version_id"]]["partitions"]
    assert impact["dependencies"] == [
        {"table": "daily", "date": day, "symbol": "513300", "field": "etf_close", "build_ids": [build],
         "cycle_ids": [cycle["cycle_id"]], "result_ids": results, "comparison_ids": []}
        for day, results in [(DAYS[1], [cycle["dev_snapshot_id"]]), (DAYS[4], [])]
    ]
    assert run("storage", "space")["snapshot_sha256"] == before["snapshot_sha256"]


def test_explicit_replay_reprices_both_edges_but_not_the_original_or_protected_dates(history):
    run, base, build, cycle, update = history
    grant = ("--name", "pilot", "--cycle", cycle["cycle_id"])
    frozen = run("project-daily", *grant)
    patch = update(base, 1, 4)
    before = run("storage", "space")
    args = ("recalculate-daily", "--receipt", patch["receipt_id"], *grant)
    result = run(*args)
    assert result["schema"] == "daily-revision-comparison-v2"
    assert result["build_id"] == build and result["original_version"] == base
    assert result["version_id"] == patch["version_id"] and result["original_result_id"] == cycle["dev_snapshot_id"]
    assert result["result_id"] != cycle["dev_snapshot_id"] and result["data_kind"] == "synthetic"
    assert not result["formal_validation_eligible"]
    assert all(d not in json.dumps(result) for d in DAYS[3:])
    assert result["partitions"] == run("revision-impact", "--receipt", patch["receipt_id"])["partitions"][:1]
    changed, = result["changes"]
    assert changed["table"] == "daily" and changed["field"] == "etf_close"
    assert changed["collected_at"] == patch["collected_at"]
    assert changed["decision_cutoff"] == DAYS[1] + "T15:31:00+08:00"
    assert not changed["applied_at_decision"]
    assert result["recalculation"] == {
        "metric": "unadjusted_close_return_v1", "unit": "ratio", "status": "computed",
        "windows": [
            {"symbol": "513300", "field": "etf_close", "start": DAYS[i], "end": DAYS[i+1],
             "original": "0", "point_in_time": "0", "retrospective_only": value}
            for i, value in enumerate(("1", "-0.5"))
        ],
    }
    assert run(*args) == result and run("project-daily", *grant) == frozen
    after = run("storage", "space")
    assert before["version_inputs"] == after["version_inputs"]
    assert set(after["receipt_versions"]) - set(before["receipt_versions"]) == {result["result_id"]}


def test_an_absent_historical_update_is_not_evidence_of_no_dependencies(history, tmp_path):
    run, base, _, cycle, update = history
    first = update(base, 1)
    build = run("build-daily", "--version", first["version_id"], "--symbols", "513300", "--fields", "etf_close",
                "--start", DAYS[0], "--end", DAYS[-1], "--as-of", first["collected_at"])["build_id"]
    direct = run("cycle-daily", "--name", "direct", "--build", build)
    second = update(first["version_id"], 2, received="2026-12-03T16:00:00+08:00")
    args = ("--receipt", second["receipt_id"])

    def grant(record):
        return ("--name", record["name"], "--cycle", record["cycle_id"])

    assert direct["cycle_id"] != cycle["cycle_id"]
    assert direct["dev_snapshot_id"] != cycle["dev_snapshot_id"]
    data = tmp_path / "PrajnaData"
    saved, = data.rglob(first["receipt_id"])
    content = saved.read_bytes()
    saved.unlink()
    before = {p: p.read_bytes() for p in data.rglob("*") if p.is_file()}
    failed = run("revision-impact", *args, code=2)
    assert "dependencies" not in failed and "lineage" in failed["error"]
    for record in (cycle, direct):
        denied = run("recalculate-daily", *args, *grant(record), code=2)
        assert "result_id" not in denied and "lineage" in denied["error"]
    assert {p: p.read_bytes() for p in data.rglob("*") if p.is_file()} == before

    saved.write_bytes(content)
    saved.chmod(0o600)
    for record, version in ((cycle, base), (direct, first["version_id"])):
        result = run("recalculate-daily", *args, *grant(record))
        assert result["original_result_id"] == record["dev_snapshot_id"]
        assert result["original_version"] == version


@pytest.mark.parametrize("history", [DAYS[1]], indirect=True)
def test_missing_original_quote_never_bridges_the_gap_or_backdates_a_late_backfill(history):
    run, base, _, cycle, update = history
    patch = update(base)  # Old publication, but arrived after the grant cutoff.
    result = run("recalculate-daily", "--name", "pilot", "--cycle", cycle["cycle_id"], "--receipt", patch["receipt_id"])
    changed, = result["changes"]
    assert changed["available_at"] == changed["decision_cutoff"] and not changed["applied_at_decision"]
    assert changed["collected_at"] == patch["collected_at"]
    replay = result["recalculation"]
    assert replay["status"] == "incomplete" and len(replay["windows"]) == 2
    for window in replay["windows"]:
        assert window["original"] is None and window["point_in_time"] is None
        assert window["retrospective_only"] == "0"


def test_second_update_retains_ancestor_version_and_field_clocks_without_duplicate_windows(history):
    run, base, build, cycle, update = history
    args = ("recalculate-daily", "--name", "pilot", "--cycle", cycle["cycle_id"], "--receipt")
    first = update(base, 1)
    old = run(*args, first["receipt_id"])
    second = update(first["version_id"], 2, received="2026-12-03T16:00:00+08:00")
    impact = run("revision-impact", "--receipt", second["receipt_id"])
    assert impact["build_versions"] == {build: base} and impact["base"] == first["version_id"]
    edge, = impact["dependencies"]
    assert edge["date"] == DAYS[2] and edge["comparison_ids"] == [old["result_id"]]
    new = run(*args, second["receipt_id"])
    assert new["result_id"] != old["result_id"] and new["original_version"] == base
    assert [p["date"] for p in new["partitions"]] == [DAYS[1], DAYS[2]]
    assert [c["collected_at"] for c in new["changes"]] == [first["collected_at"], second["collected_at"]]
    assert [w["retrospective_only"] for w in new["recalculation"]["windows"]] == ["1", "0"]
    assert run(*args, first["receipt_id"]) == old


def test_warmup_can_seed_the_first_return_but_never_produces_a_warmup_result(history):
    run, base, build, _, update = history
    cycle = run("cycle-daily", "--name", "seed", "--build", build, "--warmup", "1")
    patch = update(base, 0)
    result = run("recalculate-daily", "--name", "seed", "--cycle", cycle["cycle_id"], "--receipt", patch["receipt_id"])
    window, = result["recalculation"]["windows"]
    assert window["start"] == DAYS[0] and window["end"] == DAYS[1] and window["retrospective_only"] == "-0.5"


def test_handoff_coverage_does_not_imply_a_revision_or_grant(tmp_path, capsys):
    from test_v2_etf_handoff import FIRST, LAST, acquire, publish
    from test_v2_etf_increment import update

    handoff = publish(tmp_path, capsys, acquire(tmp_path, capsys, FIRST, LAST))
    preview = update(tmp_path, capsys, handoff, LAST, "--preview")
    audited = update(tmp_path, capsys, handoff, LAST, "--execute", "--confirm-private-archive", preview["plan_id"])
    assert audited["revision_scan"] == "not_supported" and not audited["decision_ready"]
    refused = data_report(tmp_path, capsys, "revision-impact", "--receipt", audited["receipt_id"], code=2)
    assert "dependencies" not in refused and "result_id" not in refused


def test_field_checksums_are_not_reported_as_returns_without_close_access(history):
    run, base, build, _, update = history
    volume = run("cycle-daily", "--name", "volume", "--build", build, "--fields", "etf_volume")
    patch = update(base, 1, close="1")  # clock-only revision
    result = run("recalculate-daily", "--name", "volume", "--cycle", volume["cycle_id"], "--receipt", patch["receipt_id"])
    assert result["recalculation"]["status"] == "no_affected_window"
    assert not result["recalculation"]["windows"] and "etf_close" not in json.dumps(result)


def test_operator_actions_preserve_read_only_store_sentinels_and_all_prior_bytes(history, tmp_path):
    run, base, _, cycle, update = history
    data = tmp_path / "PrajnaData"
    # Opaque sentinels, NOT a Validation run or admission, not functional ledger evidence.
    for path in (data / "trusted_store/observed-validation.sqlite3",
                 data / "shadow_ledgers/pilot/synthetic/replay/shadow.sqlite"):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_bytes(b"synthetic immutable sentinel")
        path.chmod(0o400)
    originals = {p: p.read_bytes() for p in data.rglob("*") if p.is_file()}
    patch = update(base, 1)
    run("revision-impact", "--receipt", patch["receipt_id"])
    run("recalculate-daily", "--name", "pilot", "--cycle", cycle["cycle_id"], "--receipt", patch["receipt_id"])
    assert all(path.read_bytes() == expected for path, expected in originals.items())
