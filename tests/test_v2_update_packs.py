"""Operator update contract: invented sessions, no live source or Validation."""

import json
from datetime import date, timedelta
from hashlib import sha256

import pytest
from cli_helpers import repo_root

from prajna_core.contracts.schema import digest
from prajna_core.data.cli import main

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


def _run(root, capsys, command, *args, code=0):
    status = main([command, "--workspace", str(root), *args])
    result = capsys.readouterr()
    assert status == code, result.out or result.err
    return json.loads(result.out)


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
