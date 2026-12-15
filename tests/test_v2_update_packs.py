"""Operator update contract: invented sessions, no live source or Validation."""

import json
import sys
from datetime import date, timedelta
from hashlib import sha256

import pytest
from cli_helpers import data_report as _run
from cli_helpers import repo_root
from universe_helpers import universe_cli

from prajna_core.contracts.schema import digest

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

EXAMPLES = repo_root() / "examples/init-packs"
START = date(2026, 7, 1)
CALENDAR = {
    day.isoformat(): ["SZSE"] if day.weekday() < 5 and day.day != 10 else []
    for day in (START + timedelta(days=n) for n in range(140))
}
SESSIONS = [day for day, opened in CALENDAR.items() if opened]


def _snapshot(start, end):
    payload = json.loads((EXAMPLES / "daily.json").read_text())
    payload["securities"]["000066"]["listing"] = SESSIONS[0]
    payload["calendar"] = {
        k: v for k, v in CALENDAR.items() if SESSIONS[start] <= k <= SESSIONS[end]
    }
    payload["collected_at"] = SESSIONS[end] + "T19:00:00+08:00"
    for name in ("daily", "status"):
        template = payload[name][0]
        payload[name] = [
            {**template, "date": day, "available_at": day + template["available_at"][10:]}
            for day in SESSIONS[start : end + 1]
        ]
    return payload


def _catalog(root, payload):
    raw = json.dumps(payload).encode()
    (root / "data.json").write_bytes(raw)
    scope = {
        key: payload[key] for key in ("schema", "data_kind", "units", "calendar", "securities")
    }
    source = {
        "source": payload["source"],
        "sha256": sha256(raw).hexdigest(),
        "bytes": len(raw),
        "file": "data.json",
    }
    shard = {"scope_sha256": digest(scope), "sources": [source]}
    name = payload.get("pack", "daily")
    plan = {"schema": "pack-plan-v1", "data_kind": "synthetic", "packs": {name: [shard]}}
    path = root / "plan.json"
    path.write_text(json.dumps(plan))
    return ["--catalog", str(path), "--pack", name]


def _base(root, capsys, payload):
    report = _run(root, capsys, "init-packs", *_catalog(root, payload))
    return report["packs"][payload.get("pack", "daily")][0]["version_id"]


def _update(root, capsys, base, payload, *options, code=0, as_of=None):
    return _run(
        root,
        capsys,
        "update-packs",
        "--base",
        base,
        "--as-of",
        as_of or payload["collected_at"],
        *_catalog(root, payload),
        *options,
        code=code,
    )


@pytest.mark.parametrize("missed", [1, 3, 5, 50])
def test_catches_every_settled_session_and_replays_without_duplicate_rows(tmp_path, capsys, missed):
    base = _base(tmp_path, capsys, _snapshot(0, 9))
    patch = _snapshot(0 if missed == 50 else 5, 9 + missed)
    report = _update(tmp_path, capsys, base, patch)
    assert report["scope"] == "pack_update" and report["data_kind"] == "synthetic"
    assert report["catch_up"] == SESSIONS[10 : 10 + missed]
    assert report["latest_settled"] == report["available_through"] == SESSIONS[9 + missed]
    assert report["audit_sessions"] == SESSIONS[0 if missed == 50 else 5 : 10]
    updated = report["version_id"]
    assert updated != base
    assert _run(tmp_path, capsys, "version", "--version", base)["counts"]["daily"] == 10
    verified = _run(tmp_path, capsys, "version", "--version", updated)
    assert verified["counts"]["daily"] == verified["counts"]["status"] == 10 + missed
    rerun = _update(tmp_path, capsys, updated, patch)
    assert rerun["version_id"] == updated and rerun["catch_up"] == []
    assert rerun["reused"] is True


def test_calendar_and_missing_rows_cannot_turn_stale_evidence_into_an_update(tmp_path, capsys):
    initial = _snapshot(0, 9)
    base = _base(tmp_path, capsys, initial)
    current_time = SESSIONS[12] + "T19:00:00+08:00"
    stale = _update(tmp_path, capsys, base, initial, as_of=current_time, code=3)
    assert stale["reason"] == "calendar_incomplete" and stale["latest_settled"] is None
    assert stale["available_through"] == SESSIONS[9]
    patch = _snapshot(5, 12)
    del patch["daily"][-1]
    del patch["status"][-2]
    missing = _update(tmp_path, capsys, base, patch, code=3)
    assert missing["reason"] == "missing_sessions"
    assert (
        missing["latest_settled"] == SESSIONS[12] and missing["available_through"] == SESSIONS[11]
    )
    assert missing["missing"] == [
        {"date": SESSIONS[11], "symbol": "000066", "table": "status"},
        {"date": SESSIONS[12], "symbol": "000066", "table": "daily"},
    ]
    assert "version_id" not in stale and "version_id" not in missing
    repaired = _update(tmp_path, capsys, base, _snapshot(5, 12))
    assert repaired["catch_up"] == SESSIONS[10:13]


def test_monthly_sample_and_explicit_recheck_are_bounded_and_leave_old_build_unchanged(
    tmp_path, capsys
):
    initial = _snapshot(0, 30)
    base = _base(tmp_path, capsys, initial)
    patch = _snapshot(26, 31)
    short = _update(tmp_path, capsys, base, patch, "--monthly", code=3)
    assert short["audit_sessions"] == SESSIONS[11:31]
    assert short["reason"] == "insufficient_range"
    monthly = _update(tmp_path, capsys, base, _snapshot(11, 31), "--monthly")
    assert monthly["catch_up"] == [SESSIONS[31]]
    day = SESSIONS[2]
    old = _run(
        tmp_path,
        capsys,
        "build-daily",
        "--version",
        base,
        "--start",
        day,
        "--end",
        day,
        "--fields",
        "close",
        "--symbols",
        "000066",
        "--as-of",
        initial["collected_at"],
    )
    revision = _snapshot(2, 3)
    revision["collected_at"] = SESSIONS[32] + "T18:00:00+08:00"
    changed = revision["daily"][0]
    changed["close"] = "12.00"
    opts = ["--recheck", day, SESSIONS[3]]
    unsafe = _update(tmp_path, capsys, base, revision, *opts, code=3)
    assert unsafe["reason"] == "revision_clock"
    changed["available_at"] = revision["collected_at"]
    audit = _update(tmp_path, capsys, base, revision, *opts)
    assert audit["audit_sessions"] == SESSIONS[2:4]
    assert audit["catch_up"] == [] and audit["mode"] == "recheck"
    assert audit["changes"][0]["date"] == day and audit["changes"][0]["change"] == "revision"
    assert audit["changes"][0]["available_at"] == revision["collected_at"]
    assert (
        _run(tmp_path, capsys, "version", "--version", audit["version_id"])["counts"]["daily"] == 31
    )
    old_row = _run(tmp_path, capsys, "read-build", "--build", old["build_id"])["rows"]["daily"][0]
    assert old_row["close"] == "11.99"
    new = _run(
        tmp_path,
        capsys,
        "build-daily",
        "--version",
        audit["version_id"],
        "--start",
        day,
        "--end",
        SESSIONS[30],
        "--fields",
        "close",
        "--symbols",
        "000066",
        "--as-of",
        revision["collected_at"],
    )
    assert (
        _run(tmp_path, capsys, "read-build", "--build", new["build_id"])["rows"]["daily"][0][
            "close"
        ]
        == "12.00"
    )
    assert not _run(
        tmp_path,
        capsys,
        "read-build",
        "--build",
        new["build_id"],
        "--end",
        day,
        "--as-of",
        initial["collected_at"],
    )["rows"]["daily"]


def test_sparse_audit_looks_both_ways_between_released_and_effective_dates(tmp_path, capsys):
    events = json.loads((EXAMPLES / "actions.json").read_text())
    events.update({k: _snapshot(0, 9)[k] for k in ("calendar", "securities", "collected_at")})

    def event(effective, announced):
        return {
            **events["observations"][0],
            "date": SESSIONS[effective],
            "available_at": SESSIONS[announced] + "T16:00:00+08:00",
        }

    events["observations"] = [event(0, 0)]
    base = _base(tmp_path, capsys, events)
    patch = {**events, **{k: _snapshot(0, 12)[k] for k in ("calendar", "collected_at")}}
    patch["observations"] = [event(0, 0), event(2, 11), event(10, 1), event(12, 12)]
    update = _update(tmp_path, capsys, base, patch)
    assert update["mode"] == "daily"
    assert [(r["date"], r["matched_by"]) for r in update["events"]] == [
        (SESSIONS[2], ["available_at"]),
        (SESSIONS[10], ["effective"]),
        (SESSIONS[12], ["effective", "available_at"]),
    ]
    assert update["changes"][0]["date"] == SESSIONS[2]
    assert update["changes"][0]["change"] == "backfill"
    assert update["coverage"] == "reported_events_only"
    assert (
        _run(tmp_path, capsys, "version", "--version", update["version_id"])["counts"][
            "observations"
        ]
        == 4
    )
    assert _update(tmp_path, capsys, update["version_id"], patch)["reused"]
    patch["observations"].pop()
    assert (
        _update(tmp_path, capsys, update["version_id"], patch, code=3)["reason"]
        == "would_drop_evidence"
    )


def test_clocks_prevent_open_day_leakage_and_limit_rechecks_to_requested_dates(tmp_path, capsys):
    initial = _snapshot(0, 9)
    base = _base(tmp_path, capsys, initial)
    patch = _snapshot(5, 10)
    patch["collected_at"] = SESSIONS[10] + "T15:30:00+08:00"
    patch["daily"][-1]["available_at"] = patch["collected_at"]
    early = _update(tmp_path, capsys, base, patch)
    assert early["catch_up"] == [] and early["latest_settled"] == SESSIONS[9]
    assert (
        _run(tmp_path, capsys, "version", "--version", early["version_id"])["counts"]["daily"] == 10
    )
    settled = _update(
        tmp_path, capsys, early["version_id"], patch, as_of=SESSIONS[10] + "T07:31:00Z", code=3
    )
    assert settled["latest_settled"] == SESSIONS[10] and settled["reason"] == "insufficient_range"
    short = _update(tmp_path, capsys, base, initial, "--recheck", SESSIONS[2], SESSIONS[3])
    assert short["available_through"] == SESSIONS[3] and short["reused"]
    assert short["audit_sessions"] == SESSIONS[2:4]


def test_identical_request_reuses_receipt_offline_without_a_second_input(tmp_path, capsys):
    base = _base(tmp_path, capsys, _snapshot(0, 9))
    patch = _snapshot(5, 12)
    request = [
        "update-packs",
        "--base",
        base,
        "--as-of",
        patch["collected_at"],
        *_catalog(tmp_path, patch),
    ]
    first = _run(tmp_path, capsys, *request)
    (tmp_path / "data.json").unlink()
    second = _run(tmp_path, capsys, *request)
    assert first["version_id"] == second["version_id"]
    assert first["receipt_id"] == second["receipt_id"]
    assert second["input_reused"] is True


def test_calendar_already_ahead_of_bars_does_not_hide_long_outage(tmp_path, capsys):
    incomplete = _snapshot(0, 59)
    incomplete["daily"] = incomplete["daily"][:10]
    base = _base(tmp_path, capsys, incomplete)
    short = _update(tmp_path, capsys, base, _snapshot(55, 59), code=3)
    assert short["previous_settled"] == SESSIONS[59]
    assert short["catch_up"] == SESSIONS[10:60]
    assert short["reason"] == "insufficient_range"
    repaired = _update(tmp_path, capsys, base, _snapshot(0, 59))
    assert repaired["change_count"] == 50 and repaired["mode"] == "monthly"
    assert (
        _run(tmp_path, capsys, "version", "--version", repaired["version_id"])["counts"]["daily"]
        == 60
    )


def test_composed_version_keeps_source_and_receipt_references_after_backup_restore(
    tmp_path, capsys
):
    base = _base(tmp_path, capsys, _snapshot(0, 9))
    report = _update(tmp_path, capsys, base, _snapshot(5, 12))
    version = report["version_id"]
    archive = str(tmp_path / "backup")
    backup = _run(tmp_path, capsys, "storage", "backup", "--to", archive)
    assert len(backup["version_inputs"][version]["sources"]) == 2
    assert set(backup["receipt_versions"][report["receipt_id"]]) == {
        base,
        report["patch_version"],
        version,
    }
    restored = tmp_path / "restored"
    restored.mkdir()
    _run(
        restored,
        capsys,
        "storage",
        "restore",
        "--from",
        archive,
        "--sha256",
        backup["snapshot_sha256"],
    )
    assert _run(restored, capsys, "version", "--version", version)["counts"]["daily"] == 13


def test_manual_and_on_demand_share_one_audit_but_not_cancellation(tmp_path, capsys):
    base = _base(tmp_path, capsys, _snapshot(0, 9))
    patch = _snapshot(5, 12)
    args = ["--base", base, *_catalog(tmp_path, patch), "--enqueue"]
    first = _run(
        tmp_path,
        capsys,
        "update-packs",
        *args,
        "--as-of",
        patch["collected_at"],
        "--trigger",
        "manual",
    )
    second = _run(tmp_path, capsys, "update-packs", *args, "--as-of", SESSIONS[12] + "T11:00:00Z")
    assert first["job_id"] == second["job_id"] and second["subscribers"] == 2
    assert first["subscription"] != second["subscription"]
    assert second["trigger"] == "on-demand" and second["state"] == "queued"
    canceled = _run(
        tmp_path, capsys, "update-jobs", "cancel", "--subscription", first["subscription"]
    )
    assert canceled["state"] == "cancelled" and canceled["subscribers"] == 1
    wake = _run(tmp_path, capsys, "update-jobs", "wake")
    assert wake["processed"] == 1
    result = _run(
        tmp_path, capsys, "update-jobs", "status", "--subscription", second["subscription"]
    )
    assert result["state"] == "completed" and result["catch_up"] == SESSIONS[10:13]
    assert result["data_kind"] == "synthetic" and result["attempt"] == 1
    skip = _run(tmp_path, capsys, "update-jobs", "status", "--subscription", first["subscription"])
    assert skip["state"] == "cancelled" and "version_id" not in skip
    assert not _run(tmp_path, capsys, "update-jobs", "wake")["processed"]


def test_wake_recovers_sleep_but_never_forces_future_or_cancelled_requests(tmp_path, capsys):
    base = _base(tmp_path, capsys, _snapshot(0, 9))
    patch = _snapshot(0, 59)
    args = ["--base", base, *_catalog(tmp_path, patch), "--as-of", patch["collected_at"]]
    future = _run(tmp_path, capsys, "update-packs", *args, "--schedule-at", "2099-01-01T10:00:00Z")
    earlier = _run(tmp_path, capsys, "update-packs", *args, "--enqueue")
    assert earlier["job_id"] == future["job_id"]
    _run(tmp_path, capsys, "update-jobs", "cancel", "--subscription", earlier["subscription"])
    assert not _run(tmp_path, capsys, "update-jobs", "wake")["processed"]
    _run(tmp_path, capsys, "update-jobs", "cancel", "--subscription", future["subscription"])
    past = _run(tmp_path, capsys, "update-packs", *args, "--schedule-at", "2000-01-01T10:00:00Z")
    assert past["trigger"] == "scheduled" and past["state"] == "queued"
    broken = _run(
        tmp_path,
        capsys,
        "update-packs",
        *args,
        "--enqueue",
        "--recheck",
        SESSIONS[10],
        SESSIONS[12],
    )
    assert broken["job_id"] != past["job_id"]
    wake = _run(tmp_path, capsys, "update-jobs", "wake", code=3)
    assert [job["state"] for job in wake["jobs"]] == ["completed", "error"]
    report = _run(tmp_path, capsys, "update-jobs", "status", "--subscription", past["subscription"])
    assert report["catch_up"] == SESSIONS[10:60]
    _run(tmp_path, capsys, "update-packs", *args, "--schedule-at", "2000-01-01T10:00:00", code=2)
    _run(tmp_path, capsys, "update-jobs", "wake", "--limit", "0", code=2)
    _run(tmp_path, capsys, "update-jobs", "cancel", "--subscription", "unknown", code=2)


@pytest.mark.parametrize("stop", ["kill", "cancel", "none"])
def test_shared_update_survives_concurrent_consumers_and_worker_exit(tmp_path, capsys, stop):
    import subprocess
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from cli_helpers import cli_env

    base = _base(tmp_path, capsys, _snapshot(0, 9))
    patch = _snapshot(5, 12)
    request = ["--base", base, *_catalog(tmp_path, patch), "--as-of", patch["collected_at"]]
    path = tmp_path / "plan.json"
    catalog = json.loads(path.read_bytes())
    catalog["packs"]["daily"][0]["sources"][0]["file"] = None
    path.write_text(json.dumps(catalog))
    data = (tmp_path / "data.json").read_bytes()
    entered, release, calls = threading.Event(), threading.Event(), []

    class Collector(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append(self.path)
            attempt = len(calls)
            entered.set()
            if not release.wait(20) or (stop == "kill" and attempt == 1):
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Collector) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        request += ["--collector-port", str(server.server_port), "--timeout", "30"]
        first = _run(tmp_path, capsys, "update-packs", *request, "--enqueue")
        command = [
            sys.executable,
            "-m",
            "prajna_core.data",
            "update-jobs",
            "wake",
            "--workspace",
            tmp_path,
        ]
        worker = subprocess.Popen(
            command, cwd=tmp_path, env=cli_env(), stdout=subprocess.PIPE, text=True
        )
        try:
            assert entered.wait(15)
            second = _run(tmp_path, capsys, "update-packs", *request, "--trigger", "manual")
            assert second["job_id"] == first["job_id"] and second["state"] == "running"
            assert _run(tmp_path, capsys, "update-jobs", "wake")["busy"]
            assert _run(tmp_path, capsys, "version", "--version", base)["counts"]["daily"] == 10
            _run(tmp_path, capsys, "update-jobs", "cancel", "--subscription", first["subscription"])
            sub = ["--subscription", second["subscription"]]
            if stop == "kill":
                worker.kill()
                worker.wait(timeout=5)
                assert (
                    _run(tmp_path, capsys, "update-jobs", "status", *sub)["state"] == "interrupted"
                )
            elif stop == "cancel":
                _run(tmp_path, capsys, "update-jobs", "cancel", *sub)
            release.set()
            out, _ = worker.communicate(timeout=15)
            if stop == "cancel":
                assert json.loads(out)["jobs"][0]["state"] == "cancelled"
                assert not _run(tmp_path, capsys, "update-jobs", "wake")["processed"]
                assert "version_id" not in _run(tmp_path, capsys, "update-jobs", "status", *sub)
                resumed = _run(tmp_path, capsys, "update-jobs", "resume", *sub)
                sub = ["--subscription", resumed["subscription"]]
            if stop != "none":
                assert _run(tmp_path, capsys, "update-jobs", "wake")["processed"] == 1
            result = _run(tmp_path, capsys, "update-jobs", "status", *sub)
            assert result["state"] == "completed"
            assert len(calls) == (1 if stop == "none" else 2)
            assert result["attempt"] == (2 if stop == "kill" else 1)
            assert (
                _run(tmp_path, capsys, "version", "--version", result["version_id"])["counts"][
                    "daily"
                ]
                == 13
            )
        finally:
            release.set()
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=5)
            server.shutdown()


def test_queued_catalog_is_pinned_recovery_reuses_same_input_and_limit(tmp_path, capsys):
    base = _base(tmp_path, capsys, _snapshot(0, 9))
    patch = _snapshot(0, 12)
    request = [
        "--base",
        base,
        *_catalog(tmp_path, patch),
        "--as-of",
        patch["collected_at"],
        "--enqueue",
    ]
    first = _run(tmp_path, capsys, "update-packs", *request)
    second = _run(tmp_path, capsys, "update-packs", *request, "--monthly")
    assert first["job_id"] != second["job_id"]
    tasks = _run(tmp_path, capsys, "update-jobs", "list")
    assert {s["subscription"] for s in tasks["subscriptions"]} == {
        first["subscription"],
        second["subscription"],
    }
    path = tmp_path / "plan.json"
    original = path.read_bytes()
    _catalog(tmp_path, _snapshot(0, 11))
    wake = _run(tmp_path, capsys, "update-jobs", "wake", "--limit", "1", code=3)
    assert wake["processed"] == 1 and wake["remaining"] == 1
    sub = ["--subscription", first["subscription"]]
    error = _run(tmp_path, capsys, "update-jobs", "status", *sub, code=2)
    assert "Catalog changed" in error["error"] and "version_id" not in error
    _catalog(tmp_path, patch)
    assert path.read_bytes() == original
    again = _run(tmp_path, capsys, "update-jobs", "resume", *sub)
    assert again["job_id"] != first["job_id"]
    wake = _run(tmp_path, capsys, "update-jobs", "wake")
    assert wake["processed"] == 2 and wake["remaining"] == 0
    result = _run(
        tmp_path, capsys, "update-jobs", "status", "--subscription", again["subscription"]
    )
    assert result["catalog_sha256"] == sha256(original).hexdigest() and result["input_reused"]


def _frozen(root, capsys, initial, fields=("close", "volume"), name="pilot", warmup=0):
    base = _base(root, capsys, initial)
    build = _run(
        root, capsys, "build-daily", "--version", base, "--fields", *fields,
        "--symbols", "000066", "--start", min(initial["calendar"]), "--end", max(initial["calendar"]),
        "--as-of", initial["collected_at"],
    )["build_id"]
    cycle = _run(
        root, capsys, "cycle-daily", "--name", name, "--build", build, "--warmup", str(warmup)
    )
    return base, build, cycle


def _correct(root, capsys, base, *indices):
    patch = _snapshot(0, 9)
    patch["collected_at"] = SESSIONS[11] + "T19:00:00+08:00"
    for i in indices:
        patch["daily"][i].update(close="12.00", available_at=patch["collected_at"])
    return _update(root, capsys, base, patch, "--recheck", SESSIONS[0], SESSIONS[9])


def test_revision_impact_matches_only_changed_inputs_and_separates_protected_dates(tmp_path, capsys):
    initial = _snapshot(0, 9)
    base, build, cycle = _frozen(tmp_path, capsys, initial, warmup=1)
    _frozen(tmp_path, capsys, initial, ("volume",), "unchanged")
    _run(tmp_path, capsys, "cycle-daily", "--name", "other", "--build", build, "--fields", "volume")
    update = _correct(tmp_path, capsys, base, 0, 2, 9)
    before = _run(tmp_path, capsys, "storage", "space")
    impact = _run(tmp_path, capsys, "revision-impact", "--receipt", update["receipt_id"])
    assert impact["data_kind"] == "synthetic"
    assert impact["build_ids"] == [build]
    assert impact["cycles"] == [{
        "name": "pilot", "cycle_id": cycle["cycle_id"], "build_id": build,
        "warmup": [SESSIONS[0]], "development": [SESSIONS[2]], "validation": [SESSIONS[9]],
        "result_id": cycle["dev_snapshot_id"],
    }]
    assert [(p["table"], p["date"]) for p in impact["partitions"]] == [
        ("daily", SESSIONS[i]) for i in (0, 2, 9)
    ]
    versions = before["version_inputs"]
    assert len(set(versions[update["version_id"]]["partitions"]) - set(versions[base]["partitions"])) == 3
    assert _run(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before["snapshot_sha256"]


def test_explicit_recalculation_compares_corrections_without_moving_frozen_evidence(tmp_path, capsys):
    initial = _snapshot(0, 9)
    base, build, cycle = _frozen(tmp_path, capsys, initial)
    read = ["--name", "pilot", "--cycle", cycle["cycle_id"]]
    original = _run(tmp_path, capsys, "project-daily", *read)
    update = _correct(tmp_path, capsys, base, 2, 9)
    before = _run(tmp_path, capsys, "storage", "space")
    args = ["recalculate-daily", "--receipt", update["receipt_id"], *read]
    result = _run(tmp_path, capsys, *args)
    assert result["result_id"] != cycle["dev_snapshot_id"] == result["original_result_id"]
    assert result["data_kind"] == "synthetic" and not result["formal_validation_eligible"]
    assert result["comparison"] == [{
        "symbol": "000066", "field": "close", "unit": "CNY/share",
        "original": {"count": 7, "total": "83.93"},
        "point_in_time": {"count": 7, "total": "83.93"},
        "retrospective_only": {"count": 7, "total": "83.94"},
    }]
    assert len(result["changes"]) == 1
    assert result["changes"][0]["date"] == SESSIONS[2]
    assert result["changes"][0]["applied_at_decision"] is False
    assert SESSIONS[9] not in json.dumps(result)
    assert _run(tmp_path, capsys, *args) == result
    after = _run(tmp_path, capsys, "storage", "space")
    assert after["version_inputs"] == before["version_inputs"]
    assert set(after["receipt_versions"]) - set(before["receipt_versions"]) == {result["result_id"]}
    assert _run(tmp_path, capsys, "project-daily", *read) == original
    assert _run(tmp_path, capsys, "cycle-daily", "--build", build, "--name", "pilot") == cycle


def test_later_revision_locates_prior_result_and_replays_against_original_split(tmp_path, capsys):
    base, build, cycle = _frozen(tmp_path, capsys, _snapshot(0, 9))
    first = _correct(tmp_path, capsys, base, 2)
    args = ["recalculate-daily", "--name", "pilot", "--cycle", cycle["cycle_id"], "--receipt"]
    original = _run(tmp_path, capsys, *args, first["receipt_id"])
    patch = _snapshot(0, 9)
    patch["collected_at"] = SESSIONS[12] + "T19:00:00+08:00"
    patch["daily"][2].update(close="11.98", available_at=patch["collected_at"])
    later = _update(
        tmp_path, capsys, first["version_id"], patch, "--recheck", SESSIONS[0], SESSIONS[9]
    )
    impact = _run(tmp_path, capsys, "revision-impact", "--receipt", later["receipt_id"])
    assert impact["build_ids"] == [build]
    assert impact["comparison_ids"] == [original["result_id"]]
    result = _run(tmp_path, capsys, *args, later["receipt_id"])
    assert result["comparison"][0]["retrospective_only"]["total"] == "83.92"
    assert result["comparison"][0]["point_in_time"]["total"] == "83.93"
    assert result["result_id"] != original["result_id"]
    assert _run(tmp_path, capsys, *args, first["receipt_id"]) == original


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS isolation required")
def test_daily_recalculation_leaves_synthetic_validation_and_shadow_ledger_intact(tmp_path, capsys):
    from test_v2_shadow_account import DAYS, approve, observed_feed, operator, research, shadow

    # Use a private operator root for both the existing synthetic account and the new pack.
    (tmp_path / "PrajnaData" / "market_data").mkdir(mode=0o700, parents=True)
    (tmp_path / "PrajnaData").chmod(0o700)
    research(tmp_path)
    release = approve(tmp_path)
    build = observed_feed(tmp_path, [*DAYS, "2026-11-26", "2026-11-27"])
    target = ("--release", release["release_id"], "--mode", "replay")
    shadow(tmp_path, "step", *target, "--build", build)
    original = shadow(tmp_path, "report", *target)
    report = ("report", "--receipt", release["validation_receipt_id"])
    frozen = operator(tmp_path, *report)
    base, _, cycle = _frozen(tmp_path, capsys, _snapshot(0, 9))
    update = _correct(tmp_path, capsys, base, 2)
    _run(
        tmp_path, capsys, "recalculate-daily", "--receipt", update["receipt_id"],
        "--cycle", cycle["cycle_id"], "--name", "pilot",
    )
    assert shadow(tmp_path, "report", *target) == original
    assert operator(tmp_path, *report) == frozen


@pytest.mark.parametrize("case", ["partial", "wrong_cycle", "unrelated", "unchanged", "protected", "new_days"])
def test_recalculation_refuses_unrelated_or_protected_data_without_result(tmp_path, capsys, case):
    initial = _snapshot(0, 9)
    base, _, cycle = _frozen(tmp_path, capsys, initial)
    if case == "partial":
        update = _update(tmp_path, capsys, base, _snapshot(7, 10), code=3)
    elif case == "unrelated":
        other = _snapshot(0, 9)
        other["source"] = "different"
        unrelated = _base(tmp_path, capsys, other)
        other["collected_at"] = SESSIONS[12] + "T19:00:00+08:00"
        other["daily"][1].update(close="12.00", available_at=other["collected_at"])
        update = _update(tmp_path, capsys, unrelated, other, "--recheck", SESSIONS[0], SESSIONS[9])
    elif case == "new_days":
        update = _update(tmp_path, capsys, base, _snapshot(5, 12))
    elif case == "unchanged":
        update = _update(tmp_path, capsys, base, initial)
    else:
        update = _correct(tmp_path, capsys, base, 9 if case == "protected" else 2)
    before = _run(tmp_path, capsys, "storage", "space")
    receipt = ["--receipt", update["receipt_id"]]
    if case != "partial":
        impact = _run(tmp_path, capsys, "revision-impact", *receipt)
        if case == "protected":
            assert impact["cycles"][0]["result_id"] is None
        if case in ("unchanged", "new_days"):
            assert not impact["partitions"] and not impact["cycles"]
    denied = _run(
        tmp_path, capsys, "recalculate-daily", *receipt, "--cycle", cycle["cycle_id"],
        "--name", "bogus" if case == "wrong_cycle" else "pilot", code=2,
    )
    assert "result_id" not in denied and "changes" not in denied
    assert _run(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before["snapshot_sha256"]


def test_later_backfill_with_old_publication_time_never_rewrites_decision(tmp_path, capsys):
    initial = _snapshot(0, 9)
    del initial["daily"][4]
    base, _, cycle = _frozen(tmp_path, capsys, initial, ("close",))
    update = _correct(tmp_path, capsys, base)
    result = _run(
        tmp_path, capsys, "recalculate-daily", "--receipt", update["receipt_id"],
        "--cycle", cycle["cycle_id"], "--name", "pilot",
    )
    assert result["changes"][0]["original"] is None
    assert result["comparison"][0]["point_in_time"]["count"] == 6
    assert result["comparison"][0]["retrospective_only"]["count"] == 7


def test_comparison_references_survive_operator_backup_restore(tmp_path, capsys):
    base, build, cycle = _frozen(tmp_path, capsys, _snapshot(0, 9))
    update = _correct(tmp_path, capsys, base, 2)
    args = ["recalculate-daily", "--receipt", update["receipt_id"], "--name", "pilot", "--cycle", cycle["cycle_id"]]
    result = _run(tmp_path, capsys, *args)
    backup = str(tmp_path / "copy")
    saved = _run(tmp_path, capsys, "storage", "backup", "--to", backup)
    assert saved["comparison_inputs"][result["result_id"]] == {
        "update": update["receipt_id"], "cycle": cycle["cycle_id"], "build": build,
        "projection": cycle["dev_snapshot_id"],
    }
    restored = tmp_path / "clean"
    restored.mkdir()
    _run(restored, capsys, "storage", "restore", "--from", backup, "--sha256", saved["snapshot_sha256"])
    assert _run(restored, capsys, *args) == result


def test_impact_does_not_depend_on_the_first_hundred_change_examples(tmp_path, capsys):
    initial = _snapshot(0, 59)
    base, _, cycle = _frozen(tmp_path, capsys, initial, ("st",))
    patch = _snapshot(0, 59)
    patch["collected_at"] = SESSIONS[61] + "T19:00:00+08:00"
    for daily, status in zip(patch["daily"], patch["status"], strict=True):
        daily.update(close="12.00", available_at=patch["collected_at"])
        status.update(st=True, available_at=patch["collected_at"])
    update = _update(tmp_path, capsys, base, patch, "--recheck", SESSIONS[0], SESSIONS[59])
    assert len(update["changes"]) == 100 < update["change_count"]
    impact = _run(tmp_path, capsys, "revision-impact", "--receipt", update["receipt_id"])
    assert len(impact["partitions"]) == 120
    assert impact["cycles"][0]["development"] == SESSIONS[:42]
    result = _run(
        tmp_path, capsys, "recalculate-daily", "--receipt", update["receipt_id"],
        "--cycle", cycle["cycle_id"], "--name", "pilot",
    )
    assert result["comparison"][0]["point_in_time"]["total"] == "0"
    assert result["comparison"][0]["retrospective_only"]["total"] == "42"


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_append_cannot_repair_an_overlapping_broken_base(tmp_path, capsys, damage):
    from prajna_core.data.market_versions import read_version_manifest

    base = _base(tmp_path, capsys, _snapshot(0, 9))
    data = tmp_path / "PrajnaData"
    manifest = read_version_manifest(data, base)
    key = next(p["sha256"] for p in manifest["partitions"]
               if p["date"] == SESSIONS[6] and p["table"] == "daily")
    target = next(p for p in data.rglob("*") if p.is_file() and sha256(p.read_bytes()).hexdigest() == key)
    if damage == "missing":
        target.unlink()
    else:
        target.write_bytes(b"corrupt")

    def publications():
        return {p: p.read_bytes() for p in data.rglob("*") if p.is_file() and len(p.name) == 64}

    before = publications()
    _run(tmp_path, capsys, "version", "--version", base, code=2)
    failed = _update(tmp_path, capsys, base, _snapshot(5, 12), code=2)
    assert "version_id" not in failed and publications() == before
    _run(tmp_path, capsys, "version", "--version", base, code=2)


def test_revision_clock_tracks_only_the_rechecked_partition(tmp_path, capsys):
    base = _base(tmp_path, capsys, _snapshot(0, 9))  # July 15, 19:00
    narrow = _snapshot(8, 9)
    narrow["collected_at"] = "2026-07-16T19:00:00+08:00"
    narrow["daily"][0].update(close="12.00", available_at="2026-07-16T17:00:00+08:00")
    first = _update(tmp_path, capsys, base, narrow, "--recheck", SESSIONS[8], SESSIONS[9])
    assert first["version_id"] != base
    wider = _snapshot(0, 9)
    wider["collected_at"] = "2026-07-17T19:00:00+08:00"
    wider["daily"][8] = narrow["daily"][0]
    wider["daily"][2].update(close="11.98", available_at="2026-07-16T16:00:00+08:00")
    opts = ["--recheck", SESSIONS[0], SESSIONS[9]]
    second = _update(tmp_path, capsys, first["version_id"], wider, *opts)
    assert second["change_count"] == 1 and second["changes"][0]["date"] == "2026-07-03"
    assert _update(tmp_path, capsys, second["version_id"], wider, *opts)["reused"]
    for index, stamp in [(2, "2026-07-15T19:00:00+08:00"), (8, "2026-07-16T18:00:00+08:00")]:
        prior = wider["daily"][index]
        wider["daily"][index] = {**prior, "close": "11.97", "available_at": stamp}
        blocked = _update(tmp_path, capsys, first["version_id"], wider, *opts, code=3)
        assert blocked["reason"] == "revision_clock" and "version_id" not in blocked
        wider["daily"][index] = prior


def test_late_close_preserves_unchanged_volume_clock_across_reads_and_cycles(tmp_path, capsys):
    initial = _snapshot(0, 9)
    base, _, volume = _frozen(tmp_path, capsys, initial, ("volume",), "volume")
    original = _run(tmp_path, capsys, "project-daily", "--name", "volume", "--cycle", volume["cycle_id"])
    update = _correct(tmp_path, capsys, base, 2)
    impact = _run(tmp_path, capsys, "revision-impact", "--receipt", update["receipt_id"])
    assert impact["cycles"] == [] and impact["build_ids"] == []
    _run(tmp_path, capsys, "recalculate-daily", "--receipt", update["receipt_id"],
         "--name", "volume", "--cycle", volume["cycle_id"], code=2)

    def freeze(version, name):
        build = _run(tmp_path, capsys, "build-daily", "--version", version,
                     "--fields", "volume", "close", "--symbols", "000066", "--start", SESSIONS[0],
                     "--end", SESSIONS[9], "--as-of", "2026-07-21T19:00:00+08:00")["build_id"]
        bound = _run(tmp_path, capsys, "read-build", "--build", build, "--as-of", initial["collected_at"])
        assert bound["rows"]["daily"][2] == original["rows"]["daily"][2]
        current = _run(tmp_path, capsys, "read-build", "--build", build)["rows"]["daily"][2]
        assert current["close"] == "12.00" and current["volume"] == 100
        for subset in (["--fields", "volume"], []):
            label = name if subset else name + "-both"
            grant = _run(tmp_path, capsys, "cycle-daily", "--build", build, "--name", label, *subset)
            got = _run(tmp_path, capsys, "project-daily", "--name", label, "--cycle", grant["cycle_id"])
            assert len(got["rows"]["daily"]) == 7
            assert got["rows"]["daily"][2] == original["rows"]["daily"][2]
            if subset:
                assert got == original and grant["dev_snapshot_id"] == volume["dev_snapshot_id"]

    freeze(update["version_id"], "revised")
    append = _snapshot(0, 12)
    append["daily"][2].update(close="12.00", available_at=update["collected_at"])
    wider = _update(tmp_path, capsys, update["version_id"], append, "--monthly")
    freeze(wider["version_id"], "appended")


def test_field_clocks_survive_mixed_revisions_and_are_required_on_restore(tmp_path, capsys):
    base, _, cycle = _frozen(tmp_path, capsys, _snapshot(0, 9))
    first = _correct(tmp_path, capsys, base, 2)
    patch = _snapshot(0, 9)
    patch["collected_at"] = "2026-07-20T19:00:00+08:00"
    patch["daily"][2].update(close="12.00", volume=101, available_at="2026-07-20T16:00:00+08:00")
    second = _update(tmp_path, capsys, first["version_id"], patch, "--recheck", SESSIONS[0], SESSIONS[9])
    args = ["recalculate-daily", "--receipt", second["receipt_id"], "--name", "pilot", "--cycle", cycle["cycle_id"]]
    result = _run(tmp_path, capsys, *args)
    assert [(r["field"], r["available_at"], r["applied_at_decision"]) for r in result["changes"]] == [
        ("close", first["collected_at"], False), ("volume", "2026-07-20T16:00:00+08:00", False),
    ]
    copy = tmp_path / "archive"
    saved = _run(tmp_path, capsys, "storage", "backup", "--to", copy)
    clock, = saved["version_inputs"][second["version_id"]]["field_clocks"]
    assert _run(tmp_path, capsys, *args, "--data-root", copy) == result
    pin = next(p for p in copy.rglob("*") if p.is_file() and sha256(p.read_bytes()).hexdigest() == clock)
    pin.unlink()
    _run(tmp_path, capsys, "version", "--version", second["version_id"], "--data-root", copy, code=2)
    target = tmp_path / "restored"
    _run(tmp_path, capsys, "storage", "restore", "--from", copy, "--sha256", saved["snapshot_sha256"],
         "--data-root", target, code=2)
    assert not target.exists()


def test_impact_traces_plan_and_distribution_inputs_without_granting_raw_fields(tmp_path, capsys):
    invoke = universe_cli(capsys)
    initial = _snapshot(0, 9)
    initial["directory_basis"] = "historical_intervals"
    initial["securities"]["000066"].update(
        listing_announced_at="2026-06-30", first_trade=SESSIONS[0], last_trade=None,
    )
    initial["units"]["delisting_period"] = "flag"
    for row in initial["status"]:
        row["delisting_period"] = False
    base = _base(tmp_path, capsys, initial)
    build = _run(
        tmp_path, capsys, "build-daily", "--version", base, "--fields", "close", "st",
        "--symbols", "000066", "--start", SESSIONS[0], "--end", SESSIONS[9],
        "--as-of", initial["collected_at"],
    )["build_id"]
    pool = invoke(tmp_path, "create", "--universe", "base", "--selection", '{"market":"cn_main_board"}')
    bind = ["bind", "--universe", "base", "--version", pool["version"], "--build", build]
    plan = invoke(tmp_path, *bind, "--name", "plan", "--plan-policy", '{"amount":100,"risk":{"event":"st"}}')
    packet = json.loads((EXAMPLES.parent / "capital-synthetic.json").read_text())
    event = dict(packet["events"][0], symbol="000066", listing=SESSIONS[0], effective=SESSIONS[0],
                 published="2026-06-30")
    packet.update(events=[event], collected_at=initial["collected_at"])
    src = tmp_path / "capital.json"
    src.write_text(json.dumps(packet))
    bands = invoke(tmp_path, *bind, "--name", "bands", "--cap-bands", "120000",
                   "--capital", src, "--capital-sha256", sha256(src.read_bytes()).hexdigest())
    invoke(tmp_path, *bind, "--name", "membership")
    plan_args = ["plan", "--name", "plan", "--cycle", plan["cycle_id"], "--date", SESSIONS[1]]
    cap_args = ["analyze", "--name", "bands", "--cycle", bands["cycle_id"], "--dates", SESSIONS[2]]
    before = invoke(tmp_path, *plan_args), invoke(tmp_path, *cap_args)
    assert before[0]["due"]["risk"] is False
    assert before[1]["days"][0]["total_market_cap"]["counts"] == [1, 0]

    initial["collected_at"] = SESSIONS[11] + "T19:00:00+08:00"
    initial["status"][1].update(st=True, available_at=initial["collected_at"])
    initial["daily"][2].update(close="12.00", available_at=initial["collected_at"])
    initial["status"][3].update(available_at=initial["collected_at"])  # timing-only correction
    update = _update(tmp_path, capsys, base, initial, "--recheck", SESSIONS[0], SESSIONS[9])
    receipt = ["--receipt", update["receipt_id"]]
    impact = _run(tmp_path, capsys, "revision-impact", *receipt)
    hits = {row["name"]: row for row in impact["cycles"]}
    assert hits.keys() == {"plan", "bands"}
    assert hits["plan"]["development"] == [SESSIONS[1], SESSIONS[3]]
    assert hits["bands"]["development"] == [SESSIONS[2]]
    for cycle in (plan, bands):
        row = hits[cycle["name"]]
        assert row["cycle_id"] == cycle["cycle_id"] and row["result_id"] == cycle["dev_snapshot_id"]
        assert cycle["authorization"]["selection"]["fields"] == []
        _run(tmp_path, capsys, "recalculate-daily", *receipt, "--name", row["name"],
             "--cycle", row["cycle_id"], code=2)
    assert before == (invoke(tmp_path, *plan_args), invoke(tmp_path, *cap_args))


def test_diagnose_uses_cell_receipt_clocks_without_backdating_or_retiming_neighbors(tmp_path, capsys):
    initial = _snapshot(0, 9)
    del initial["daily"][4]
    base = _base(tmp_path, capsys, initial)
    update = _correct(tmp_path, capsys, base, 2)
    args = ("diagnose", "--symbols", "000066", "--fields", "volume", "close",
            "--start", SESSIONS[2], "--end", SESSIONS[4], "--version")
    new = _run(tmp_path, capsys, *args, update["version_id"])
    assert new["publication"]["parent_version"] == base
    stock = new["symbols"]["000066"]
    assert stock["close"]["affected_dates"] == [SESSIONS[2], SESSIONS[4]]
    assert stock["volume"]["affected_dates"] == [SESSIONS[4]]
    delayed = stock["close"]["by_date"][SESSIONS[4]]
    assert delayed["available_at"] == SESSIONS[4] + "T15:31:00+08:00"
    assert delayed["correction_received_at"] == update["collected_at"]
    assert delayed["checks"]["time_leakage"] == "BLOCKED"
    old = _run(tmp_path, capsys, *args, base)["symbols"]["000066"]["close"]
    assert old["missing_dates"] == [SESSIONS[4]] and not old["rejected_dates"]
    review = _run(tmp_path, capsys, *args, update["version_id"], "--purpose", "review")
    assert review["symbols"]["000066"]["close"]["quality"] == "PASS"


def test_partially_overlapping_rechecks_share_one_pinned_input_across_wakes(tmp_path, capsys):
    base = _base(tmp_path, capsys, _snapshot(0, 9))
    patch = _snapshot(1, 9)
    args = ("update-packs", "--base", base, *_catalog(tmp_path, patch),
            "--as-of", patch["collected_at"], "--enqueue", "--recheck")
    first = _run(tmp_path, capsys, *args, SESSIONS[1], SESSIONS[5])
    second = _run(tmp_path, capsys, *args, SESSIONS[4], SESSIONS[8])
    assert first["job_id"] != second["job_id"]
    assert _run(tmp_path, capsys, "update-jobs", "wake", "--limit", "1")["remaining"] == 1
    (tmp_path / "data.json").unlink()  # A second transfer is impossible.
    assert _run(tmp_path, capsys, "update-jobs", "wake")["processed"] == 1
    status = ("update-jobs", "status", "--subscription")
    a = _run(tmp_path, capsys, *status, first["subscription"])
    b = _run(tmp_path, capsys, *status, second["subscription"])
    assert not a["input_reused"] and b["input_reused"] and a["patch_version"] == b["patch_version"]
    assert a["audit_sessions"] == SESSIONS[1:6] and b["audit_sessions"] == SESSIONS[4:9]
