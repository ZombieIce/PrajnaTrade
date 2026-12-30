"""Operator-only synthetic Minimal ETF extensions, never research or network input."""

from datetime import date, timedelta

import pytest
from cli_helpers import assert_hex, data_report
from test_v2_etf_handoff import FIRST, FUNDS, GRANT, LAST, acquire, publish

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.fixture(autouse=True)
def no_transport(monkeypatch):
    from prajna_core.data import acquisition

    def denied(*args, **kwargs):
        pytest.fail("Offline update reached a provider")

    monkeypatch.setattr(acquisition, "collect_sdk", denied)


def scope(start, end, funds=FUNDS):
    return ("--start", start, "--end", end, "--expect-data-kind", "synthetic", *GRANT, "--etf-symbols", *funds)


def update(root, capsys, old, through, *options, clock=None, code=0):
    plan = old["plan"]
    clock = clock or max(shard["collected_at"] for shard in old["shards"])
    args = ("update-packs", "--pack", "etf", "--etf-handoff", "--base", old["etf_handoff_version"],
            *scope(**plan["interval"]), "--through", through, "--as-of", clock, *options)
    return data_report(root, capsys, *args, code=code)


def test_verified_exact_hit_without_transfer_or_republication(tmp_path, capsys):
    old = publish(tmp_path, capsys, acquire(tmp_path, capsys, FIRST, LAST))
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    preview = update(tmp_path, capsys, old, LAST, "--preview")
    assert preview["requests"] == 0 and preview["reused"] and preview["catch_up"] == []
    assert preview["audit_sessions"] == [FIRST, LAST] and preview["status"] == "planned"
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
    execute = ("--execute", "--confirm-private-archive", preview["plan_id"])
    hit = update(tmp_path, capsys, old, LAST, *execute)
    assert hit["etf_handoff_version"] == old["etf_handoff_version"] and hit["reused"]
    assert_hex(hit["receipt_id"])
    assert update(tmp_path, capsys, old, LAST, *execute) == hit


# Non-market fixture: a synthetic Wednesday closure between Tuesday and Thursday.
DAYS = [(date(2024, 3, 1) + timedelta(days=i)).isoformat() for i in range(120)]
OPEN = [d for d in DAYS if date.fromisoformat(d).weekday() < 5 and d != "2024-04-03"]
END = "2024-04-02"


def invented(root, capsys, start, end, funds=FUNDS, change=None):
    def generate(packet):
        packet["calendar"]["rows"] = [[day, str(int(day in OPEN))] for day in DAYS if start <= day <= end]
        for key, table in packet["bars"].items():
            table["rows"] = [
                [day, key, "10", "11", "8", "9", "9", "100", "950", "3", "1"]
                for day in OPEN if start <= day <= end
            ]
        if change:
            change(packet)

    return acquire(root, capsys, start, end, funds, generate)


def baseline(root, capsys):
    shard = invented(root, capsys, DAYS[0], END)
    args = ("init-packs", "--publish-etf", shard, *scope(DAYS[0], END))
    plan = data_report(root, capsys, *args, "--preview")
    return data_report(root, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"])


def replay(root, capsys, version, end):
    return data_report(root, capsys, "init-packs", "--etf-handoff-version", version, *scope(DAYS[0], end), "--offline")


@pytest.mark.parametrize("missed", [1, 3, 5, 50])
def test_only_missing_windows_become_new_consumable_pins(tmp_path, capsys, missed):
    old = baseline(tmp_path, capsys)
    i = OPEN.index(END) + 1
    through = OPEN[i + missed - 1]
    gap = update(tmp_path, capsys, old, through, "--preview", code=3)
    assert gap["requests"] == 0 and "plan_id" not in gap and "etf_handoff_version" not in gap
    assert gap["gaps"] == [
        {"code": "uncovered_interval", "symbol": s, "start": "2024-04-03", "end": through} for s in FUNDS
    ]
    new = invented(tmp_path, capsys, "2024-04-03", through)
    clock = data_report(tmp_path, capsys, "version", "--version", new)["collected_at"]
    args = ("--add-versions", new)
    plan = update(tmp_path, capsys, old, through, *args, "--preview", clock=clock)
    assert plan["catch_up"] == OPEN[i:i + missed]
    assert plan["audit_sessions"] == OPEN[i - (20 if missed == 50 else 5):i]
    assert not plan["reused"] and plan["requests"] == 0
    execute = (*args, "--execute", "--confirm-private-archive", plan["plan_id"])
    result = update(tmp_path, capsys, old, through, *execute, clock=clock)
    assert result["status"] == "completed" and result["requests"] == 0
    assert result["data_kind"] == "synthetic" and not result["decision_ready"]
    assert result["plan"]["fields"] == [
        "amount", "close", "high", "low", "open", "previous_close", "suspended", "volume",
    ]
    assert not result["formal_validation_eligible"] and not result["historical_coverage_verified"]
    assert result["etf_handoff_version"] != old["etf_handoff_version"]
    assert update(tmp_path, capsys, old, through, *execute, clock=clock) == result
    latest = replay(tmp_path, capsys, result["etf_handoff_version"], through)
    assert [s["version_id"] for s in latest["shards"]] == [old["shards"][0]["version_id"], new]
    assert replay(tmp_path, capsys, old["etf_handoff_version"], END) == old


def test_monthly_and_explicit_windows_revalidate_frozen_local_fields_only(tmp_path, capsys):
    old = baseline(tmp_path, capsys)
    args = (tmp_path, capsys, old, END)
    monthly = update(*args, "--monthly", "--preview")
    assert monthly["mode"] == "monthly" and monthly["audit_sessions"] == OPEN[3:23]
    check = ("--recheck", "2024-03-15", "2024-03-18")
    audit = update(*args, *check, "--preview")
    assert audit["audit_sessions"] == ["2024-03-15", "2024-03-18"] and audit["catch_up"] == []
    assert audit["checked_through"] == "2024-03-18" and audit["revision_scan"] == "not_supported"
    update(*args, *check, "--execute", "--confirm-private-archive", monthly["plan_id"], code=2)
    update(*args, "--recheck", "2024-03-16", "2024-03-17", "--preview", code=2)
    update(*args, "--recheck", "2024-02-29", END, "--preview", code=2)
    update(tmp_path, capsys, old, "2024-04-04", *check, "--preview", code=2)


def test_one_incomplete_shard_never_advances_the_handoff(tmp_path, capsys):
    old = baseline(tmp_path, capsys)
    dates = ("2024-04-03", "2024-04-05")
    left = invented(tmp_path, capsys, *dates, FUNDS[:1])
    right = invented(tmp_path, capsys, *dates, FUNDS[1:],
                     lambda packet: packet["bars"]["sh.518880"]["rows"].pop())
    clock = data_report(tmp_path, capsys, "version", "--version", right)["collected_at"]
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    args = (tmp_path, capsys, old, dates[-1], "--preview", "--add-versions", left)
    partial = update(*args, clock=clock, code=3)
    assert [gap["symbol"] for gap in partial["gaps"]] == list(FUNDS[1:])
    missing = update(*args, right, clock=clock, code=3)
    assert "plan_id" not in missing
    assert missing["missing_quotes"] == [{"version_id": right, "symbol": "518880", "dates": ["2024-04-05"]}]
    assert missing["gaps"] == [{"code": "missing_daily_fields", "version_id": right,
                                "fields": {"suspended": 1, "daily": 1}}]
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
    assert replay(tmp_path, capsys, old["etf_handoff_version"], END) == old


def test_wrong_authority_stale_clock_and_correction_stop_before_payload(tmp_path, capsys, monkeypatch):
    from prajna_core.data import acquisition, capture_validation, etf_handoff

    old = baseline(tmp_path, capsys)
    overlap = invented(tmp_path, capsys, END, "2024-04-04")
    extra = invented(tmp_path, capsys, "2024-04-03", "2024-04-05")
    clock = data_report(tmp_path, capsys, "version", "--version", extra)["collected_at"]

    def denied(*args, **kwargs):
        pytest.fail("Unauthorized update opened a payload")

    monkeypatch.setattr(acquisition, "archived_pack", denied)
    monkeypatch.setattr(capture_validation, "archived_pack", denied)
    monkeypatch.setattr(etf_handoff, "archived_pack", denied)
    request = ("update-packs", "--base", old["etf_handoff_version"], "--pack", "etf", "--etf-handoff",
               "--as-of", clock, "--through", "2024-04-05", "--preview")
    valid = scope(DAYS[0], END)
    for wrong in (valid[:-1], ("--start", DAYS[1], *valid[2:]), (*valid[:5], "real", *valid[6:]),
                  (*valid[:7], "quarantined", *valid[8:])):
        data_report(tmp_path, capsys, *request, *wrong, code=2)
    update(tmp_path, capsys, old, "2024-04-05", "--add-versions", extra, "--preview", code=2)
    update(tmp_path, capsys, old, "2024-04-04", "--add-versions", extra, "--preview", clock=clock, code=2)
    refused = update(tmp_path, capsys, old, "2024-04-04", "--add-versions", overlap, "--preview",
                     clock=clock, code=2)
    assert "corrections" in refused["error"]
    update(tmp_path, capsys, old, END, "--execute", "--confirm-private-archive", "0" * 64, code=2)


def test_catalog_and_operator_only_options_cannot_cross_modes(tmp_path, capsys, monkeypatch):
    from prajna_core.data import cli

    def denied(*args, **kwargs):
        pytest.fail("Unrelated option opened a workspace")

    monkeypatch.setattr(cli, "resolve_workspace", denied)
    args = ("update-packs", "--base", "a" * 64, "--as-of", "2024-05-01T10:00:00Z", "--pack", "etf")
    for options in (("--enqueue",), ("--trigger", "manual"), ("--collector-port", "1"), ("--timeout", "1"),
                    ("--schedule-at", "2024-05-01T12:35:00Z")):
        data_report(tmp_path, capsys, *args, "--etf-handoff", *scope(FIRST, LAST),
                    "--through", LAST, "--preview", *options, code=2)
    for options in (("--preview",), ("--add-versions", "b" * 64), ("--archive-reference", "fixture-v1")):
        data_report(tmp_path, capsys, *args, "--catalog", "unused", *options, code=2)
    with pytest.raises(SystemExit) as exc:
        cli.main([*args, "--catalog", "unused", "--etf-handoff"])
    assert exc.value.code == 2


def test_backup_and_recovery_require_both_handoffs(tmp_path, capsys):
    old = baseline(tmp_path, capsys)
    through = "2024-04-05"
    extra = invented(tmp_path, capsys, "2024-04-03", through)
    clock = data_report(tmp_path, capsys, "version", "--version", extra)["collected_at"]
    args = (tmp_path, capsys, old, through, "--add-versions", extra)
    preview = update(*args, "--preview", clock=clock)
    execute = (*args, "--execute", "--confirm-private-archive", preview["plan_id"])
    report = update(*execute, clock=clock)
    backup = tmp_path / "backup"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", backup)
    assert update(*execute, "--data-root", backup, clock=clock) == report
    for item in (old, report):
        key = item["etf_handoff_version"]
        path = tmp_path / "PrajnaData" / "market_data" / "pack_receipts" / key[:2] / key
        saved = path.read_bytes()
        path.unlink()
        data_report(tmp_path, capsys, "storage", "space", code=2)
        assert not path.exists()
        path.write_bytes(saved)
    assert update(*execute, clock=clock) == report


def test_rehashed_receipt_claims_rejected_before_any_market_read(tmp_path, capsys, monkeypatch):
    from copy import deepcopy

    from prajna_core.contracts.schema import digest
    from prajna_core.data import acquisition, capture_validation, etf_handoff, market_versions
    from prajna_core.workspace.roots import resolve_workspace

    # Two distinct shards; a separately hashed receipt is not proof of either.
    old = publish(tmp_path, capsys, acquire(tmp_path, capsys, FIRST, FIRST), acquire(tmp_path, capsys, LAST, LAST))
    plan = update(tmp_path, capsys, old, LAST, "--preview")["plan"]
    original = old["etf_handoff_version"]
    original_shards = old["shards"]

    def denied(*args, **kwargs):
        pytest.fail("Rehashed ETF receipt reached market data")

    with monkeypatch.context() as patch:
        patch.setattr(acquisition, "archived_pack", denied)
        patch.setattr(capture_validation, "archived_pack", denied)
        patch.setattr(etf_handoff, "archived_pack", denied)
        patch.setattr(market_versions, "read_market_version", denied)
        patch.setattr(etf_handoff, "verify_native_partitions", denied)
        for trail, invalid in [
            (("status",), "partial"), (("requests",), False), (("scope",), "another_family"),
            (("data_kind",), "real"), (("decision_ready",), 0), (("formal_validation_eligible",), True),
            (("historical_coverage_verified",), True), (("gaps",), [{"code": "missing_daily_fields"}]),
            (("calendar_sha256",), "not-a-digest"), (("calendar_sha256",), "f" * 64), (("extra",), True),
            (("shards",), original_shards[::-1]), (("shards",), original_shards[:1]),
            (("shards", 1, "version_id"), original_shards[0]["version_id"]),
            (("shards", 1, "securities"), {}), (("shards", 1, "license", "reference"), "revoked"),
            (("shards", 1, "acquisition_plan_id"), "0" * 64), (("shards", 1, "package_sha256"), "0" * 64),
            (("shards", 1, "clock_basis"), "decision"), (("shards", 1, "collected_at"), "2024-05-01T12:00:00Z"),
            (("shards", 1, "last_evidence_at", "close"), "2024-05-01T00:00:00Z"),
            (("shards", 1, "etf_coverage", "511260", "settled_quotes"), True),
            (("shards", 1, "securities", "511260", "missing_dates"), [LAST]),
        ]:
            wrong = deepcopy(old)
            wrong.pop("etf_handoff_version")
            target = wrong
            for part in trail[:-1]:
                target = target[part]
            target[trail[-1]] = invalid
            version = market_versions.archive_pack_receipt(resolve_workspace(tmp_path).data, wrong)
            request = (tmp_path, capsys, {**old, "etf_handoff_version": version}, LAST)
            update(*request, "--preview", code=2)
            update(*request, "--execute", "--confirm-private-archive", digest({**plan, "base": version}), code=2)
    assert update(tmp_path, capsys, old, LAST, "--preview")["plan"]["base"] == original


def test_valid_status_only_halt_and_reported_zero_survive_update_preflight(tmp_path, capsys):
    def flags(packet):
        packet["bars"]["sh.511260"]["rows"][0][2:] = ["", "", "", "", "9", "0", "0", "3", "0"]
        packet["bars"]["sh.518880"]["rows"][0][7:9] = ["0", "0"]

    original = publish(tmp_path, capsys, acquire(tmp_path, capsys, FIRST, LAST, change=flags))
    audit = update(tmp_path, capsys, original, LAST, "--preview")
    assert audit["audit_sessions"] == [FIRST, LAST]
    executed = update(tmp_path, capsys, original, LAST, "--execute", "--confirm-private-archive", audit["plan_id"])
    assert executed["etf_handoff_version"] == original["etf_handoff_version"]


def test_one_update_audits_each_static_shard_once_and_rechecks_actual_inputs(tmp_path, capsys, monkeypatch):
    from prajna_core.data import etf_handoff as handoff

    old = baseline(tmp_path, capsys)
    new = invented(tmp_path, capsys, "2024-04-03", "2024-04-04")
    clock = data_report(tmp_path, capsys, "version", "--version", new)["collected_at"]
    options = ("--add-versions", new)
    plan = update(tmp_path, capsys, old, "2024-04-04", *options, "--preview", clock=clock)
    execute = (*options, "--execute", "--confirm-private-archive", plan["plan_id"])
    audits, captures = [], []
    original, verify = handoff.audit_daily_rows, handoff.verify_minimal_capture

    def audit(meta, rows, version, *args):
        audits.append(version)
        return original(meta, rows, version, *args)

    def capture(data, meta):
        captures.append(meta["package_sha256"])
        return verify(data, meta)

    monkeypatch.setattr(handoff, "audit_daily_rows", audit)
    monkeypatch.setattr(handoff, "verify_minimal_capture", capture)
    result = update(tmp_path, capsys, old, "2024-04-04", *execute, clock=clock)
    assert len(captures) == 5  # Original, then two shards at preview and final publication.
    assert audits == [*old["plan"]["versions"], new]
    audits.clear()
    checked = replay(tmp_path, capsys, result["etf_handoff_version"], "2024-04-04")
    assert audits == [*old["plan"]["versions"], new]
    assert checked["shards"][0] == old["shards"][0]


@pytest.mark.parametrize("damage", ["daily_sources", "daily_parquet"])
def test_changed_shard_after_audit_blocks_increment_commit(tmp_path, capsys, monkeypatch, damage):
    from prajna_core.data import etf_increment
    from prajna_core.data.market_versions import market_lake, read_daily_version_header

    old = baseline(tmp_path, capsys)
    new = invented(tmp_path, capsys, "2024-04-03", "2024-04-04")
    data = tmp_path / "PrajnaData"
    meta = read_daily_version_header(data, old["plan"]["versions"][0])
    digest = meta["package_sha256"] if damage == "daily_sources" else meta["partitions"][-1]["sha256"]
    lake = market_lake(data)
    path = lake / damage / digest[:2] / digest
    clock = data_report(tmp_path, capsys, "version", "--version", new)["collected_at"]
    options = ("--add-versions", new)
    plan = update(tmp_path, capsys, old, "2024-04-04", *options, "--preview", clock=clock)
    before = set((lake / "pack_receipts").rglob("*"))
    original = etf_increment._verified_sessions
    changed = []

    def switch(*args):
        sessions = original(*args)
        path.write_bytes(b"changed after preview")
        changed.append(True)
        return sessions

    monkeypatch.setattr(etf_increment, "_verified_sessions", switch)
    update(tmp_path, capsys, old, "2024-04-04", *options, "--execute",
           "--confirm-private-archive", plan["plan_id"], clock=clock, code=2)
    assert changed == [True]
    assert set((lake / "pack_receipts").rglob("*")) == before
