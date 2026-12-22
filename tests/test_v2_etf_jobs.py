"""Offline operator queue for synthetic, immutable ETF update references."""

import pytest
from cli_helpers import data_report
from test_v2_etf_increment import END, baseline, invented, replay, update

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
UNTIL = ("--etf-job-until", "2099-04-04T16:00:00Z")


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    from prajna_core.data import acquisition

    def deny(*args, **kwargs):
        pytest.fail("ETF job attempted transport")

    monkeypatch.setattr(acquisition, "collect_sdk", deny)


def job(root, capsys, operation, task=None, *args, code=0):
    options = ("--subscription", task["subscription"]) if task else ()
    return data_report(root, capsys, "update-jobs", operation, *options, *args, code=code)


def test_etf_manual_and_automatic_callers_share_a_job_not_cancellation(tmp_path, capsys):
    old = baseline(tmp_path, capsys)
    args = (tmp_path, capsys, old, END)
    plain = update(*args, "--preview")
    queued = update(*args, *UNTIL, "--preview")
    assert queued["plan_id"] != plain["plan_id"]
    assert queued["plan"]["job_until"] == UNTIL[1].replace("Z", "+00:00")
    update(*args, *UNTIL, "--execute", "--confirm-private-archive", plain["plan_id"], code=2)
    execute = (*args, *UNTIL, "--execute", "--confirm-private-archive", queued["plan_id"])
    a = update(*execute, "--trigger", "manual", "--enqueue")
    b = update(*execute, "--enqueue")
    assert a["job_id"] == b["job_id"] and a["subscription"] != b["subscription"]
    assert b["trigger"] == "on-demand" and b["subscribers"] == 2
    assert job(tmp_path, capsys, "cancel", a)["subscribers"] == 1
    c = update(*execute)
    assert c["job_id"] == b["job_id"] and c["state"] == "completed" and c["attempt"] == 1
    assert c["etf_handoff_version"] == old["etf_handoff_version"] and c["requests"] == 0
    assert job(tmp_path, capsys, "status", b)["receipt_id"] == c["receipt_id"]
    stopped = job(tmp_path, capsys, "status", a)
    assert stopped["state"] == "cancelled" and "etf_handoff_version" not in stopped
    assert not job(tmp_path, capsys, "wake")["processed"]


def test_overlapping_extensions_only_load_distinct_audit_shards(tmp_path, capsys, monkeypatch):
    from prajna_core.data import market_versions

    old = baseline(tmp_path, capsys)
    left = invented(tmp_path, capsys, "2024-04-03", "2024-04-05")
    right = invented(tmp_path, capsys, "2024-04-06", "2024-04-09")
    clock = data_report(tmp_path, capsys, "version", "--version", right)["collected_at"]
    requests = []
    for end, extra in [("2024-04-05", [left]), ("2024-04-09", [left, right])]:
        args = (tmp_path, capsys, old, end, *UNTIL, "--add-versions", *extra)
        preview = update(*args, "--preview", clock=clock)
        requests.append(update(*args, "--execute", "--confirm-private-archive", preview["plan_id"],
                               "--enqueue", clock=clock))

    calls = []
    read = market_versions.read_market_version

    def calendar(root, version, **kwargs):
        if kwargs.get("columns") == {"calendar": None}:
            calls.append(version)
        return read(root, version, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(market_versions, "read_market_version", calendar)
        assert job(tmp_path, capsys, "wake")["processed"] == 2
    assert calls == [old["shards"][0]["version_id"], left, right]
    first, second = [job(tmp_path, capsys, "status", task) for task in requests]
    assert first["job_id"] != second["job_id"] and first["requests"] == second["requests"] == 0
    assert first["catch_up"] == ["2024-04-04", "2024-04-05"]
    assert second["catch_up"] == [*first["catch_up"], "2024-04-08", "2024-04-09"]
    assert second["audit_shards_reused"] == 2 and second["audit_shards_loaded"] == 1
    for result, end in ((first, "2024-04-05"), (second, "2024-04-09")):
        assert replay(tmp_path, capsys, result["etf_handoff_version"], end)["plan"]["interval"]["end"] == end
    assert replay(tmp_path, capsys, old["etf_handoff_version"], END) == old


@pytest.fixture
def wall_clock(monkeypatch):
    from datetime import datetime

    from prajna_core.data import etf_increment, update_jobs

    class Clock(datetime):
        instant = datetime.fromisoformat("2099-04-04T12:00:00Z")

        @classmethod
        def now(cls, tz):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(update_jobs, "datetime", Clock)
    monkeypatch.setattr(etf_increment, "datetime", Clock)
    return Clock


def test_explicit_schedule_survives_sleep_and_a_cancelled_manual_subscription(tmp_path, capsys, wall_clock):
    old = baseline(tmp_path, capsys)
    args = (tmp_path, capsys, old, END, *UNTIL)
    preview = update(*args, "--preview")
    execute = (*args, "--execute", "--confirm-private-archive", preview["plan_id"])
    update(*execute, "--schedule-at", UNTIL[1], code=2)
    scheduled = update(*execute, "--schedule-at", "2099-04-04T21:20:00+08:00")
    assert scheduled["trigger"] == "scheduled"
    other = update(*execute, "--enqueue", "--trigger", "manual")
    assert scheduled["job_id"] == other["job_id"]
    job(tmp_path, capsys, "cancel", other)
    assert job(tmp_path, capsys, "wake")["processed"] == 0
    wall_clock.instant = wall_clock.instant.replace(hour=14)
    assert job(tmp_path, capsys, "wake")["processed"] == 1
    assert not job(tmp_path, capsys, "wake")["processed"]
    result = job(tmp_path, capsys, "status", scheduled)
    assert result["attempt"] == 1 and result["state"] == "completed"
    assert result["as_of"] == preview["plan"]["as_of"]


def test_deadline_is_bound_and_checked_again_before_payload_or_resume(tmp_path, capsys, wall_clock, monkeypatch):
    from prajna_core.data import acquisition, capture_validation, etf_handoff

    old = baseline(tmp_path, capsys)
    args = (tmp_path, capsys, old, END)
    preview = update(*args, *UNTIL, "--preview")
    confirm = ("--execute", "--confirm-private-archive", preview["plan_id"], "--enqueue")
    update(*args, "--etf-job-until", "2099-04-04T17:00:00Z", *confirm, code=2)
    queued = update(*args, *UNTIL, *confirm)
    wall_clock.instant = wall_clock.instant.replace(hour=16)

    def deny(*args, **kwargs):
        pytest.fail("Expired worker read a payload")

    monkeypatch.setattr(acquisition, "archived_pack", deny)
    monkeypatch.setattr(capture_validation, "archived_pack", deny)
    monkeypatch.setattr(etf_handoff, "archived_pack", deny)
    assert job(tmp_path, capsys, "wake", code=3)["jobs"][0]["state"] == "error"
    report = job(tmp_path, capsys, "status", queued, code=2)
    assert "expired" in report["error"] and "etf_handoff_version" not in report
    job(tmp_path, capsys, "resume", queued, code=2)
    update(*args, *UNTIL, *confirm, code=2)
    assert not job(tmp_path, capsys, "wake")["processed"]


def test_conflicting_binding_blocks_one_job_without_stopping_its_neighbor(tmp_path, capsys):
    old = baseline(tmp_path, capsys)
    through = "2024-04-05"
    extra = invented(tmp_path, capsys, "2024-04-03", through)
    clock = data_report(tmp_path, capsys, "version", "--version", extra)["collected_at"]
    args = (tmp_path, capsys, old, through, *UNTIL, "--add-versions", extra)
    preview = update(*args, "--preview", clock=clock)
    failed = update(*args, "--execute", "--confirm-private-archive", preview["plan_id"], "--enqueue", clock=clock)
    intact = (tmp_path, capsys, old, END, *UNTIL)
    other = update(*intact, "--preview")
    ok = update(*intact, "--execute", "--confirm-private-archive", other["plan_id"], "--enqueue")
    lake = tmp_path / "PrajnaData" / "market_data"
    binding, = [p for p in (lake / "daily_acquisitions").glob("*/*") if p.read_text() == extra]
    binding.write_text(old["shards"][0]["version_id"])
    wake = job(tmp_path, capsys, "wake", code=3)
    assert [row["state"] for row in wake["jobs"]] == ["error", "completed"]
    reason = job(tmp_path, capsys, "status", failed, code=2)
    assert "etf_handoff_version" not in reason and str(tmp_path) not in str(reason)
    assert job(tmp_path, capsys, "status", ok)["etf_handoff_version"] == old["etf_handoff_version"]
    assert replay(tmp_path, capsys, old["etf_handoff_version"], END) == old


def test_simulated_grant_denial_after_admission_precedes_worker_reads(tmp_path, capsys, monkeypatch):
    from prajna_core.data import acquisition, capture_validation, etf_handoff

    old = baseline(tmp_path, capsys)
    args = (tmp_path, capsys, old, END, *UNTIL)
    preview = update(*args, "--preview")
    queued = update(*args, "--execute", "--confirm-private-archive", preview["plan_id"], "--enqueue")

    def revoke(*args, **kwargs):
        raise ValueError(f"Simulated permission denial: {tmp_path}")

    def deny(*args, **kwargs):
        pytest.fail("Denied ETF job opened a payload")

    with monkeypatch.context() as patch:
        patch.setattr(etf_handoff, "plan_archive_permission", revoke)
        patch.setattr(acquisition, "archived_pack", deny)
        patch.setattr(capture_validation, "archived_pack", deny)
        patch.setattr(etf_handoff, "archived_pack", deny)
        assert job(tmp_path, capsys, "wake", code=3)["jobs"][0]["state"] == "error"
        refused = job(tmp_path, capsys, "status", queued, code=2)
        assert "etf_handoff_version" not in refused and str(tmp_path) not in str(refused)
        assert str(tmp_path) not in str(job(tmp_path, capsys, "resume", queued, code=2))
    resumed = job(tmp_path, capsys, "resume", queued)
    assert resumed["subscription"] != queued["subscription"]
    assert job(tmp_path, capsys, "wake")["processed"] == 1
    assert job(tmp_path, capsys, "status", resumed)["state"] == "completed"


def test_interrupted_publication_releases_worker_and_preserves_pinned_reader(tmp_path, capsys):
    import subprocess
    import sys
    import time

    from cli_helpers import cli_env

    from prajna_core.adapters import legacy_v1

    old = baseline(tmp_path, capsys)
    through = "2024-04-05"
    extra = invented(tmp_path, capsys, "2024-04-03", through)
    clock = data_report(tmp_path, capsys, "version", "--version", extra)["collected_at"]
    args = (tmp_path, capsys, old, through, *UNTIL, "--add-versions", extra)
    preview = update(*args, "--preview", clock=clock)
    execute = (*args, "--execute", "--confirm-private-archive", preview["plan_id"])
    queued = update(*execute, "--enqueue", clock=clock)
    lake = tmp_path / "PrajnaData" / "market_data"
    with legacy_v1.writer_lock(lake):
        with subprocess.Popen([sys.executable, "-m", "prajna_core.data", "update-jobs", "wake",
                               "--workspace", tmp_path], cwd=tmp_path, env=cli_env(), stdout=subprocess.PIPE) as worker:
            try:
                stop = time.monotonic() + 30
                while job(tmp_path, capsys, "status", queued)["state"] != "publishing":
                    assert worker.poll() is None and time.monotonic() < stop
                    time.sleep(0.05)
                other = update(*execute, "--trigger", "manual", clock=clock)
                assert other["job_id"] == queued["job_id"] and other["state"] == "publishing"
                assert job(tmp_path, capsys, "wake")["busy"]
                job(tmp_path, capsys, "cancel", queued)
                job(tmp_path, capsys, "cancel", other, code=2)
                assert replay(tmp_path, capsys, old["etf_handoff_version"], END) == old
            finally:
                worker.kill()
                worker.wait(timeout=5)
    stopped = job(tmp_path, capsys, "status", other)
    assert stopped["state"] == "interrupted" and "etf_handoff_version" not in stopped
    assert job(tmp_path, capsys, "wake")["processed"] == 1
    assert not job(tmp_path, capsys, "wake")["processed"]
    done = job(tmp_path, capsys, "status", other)
    assert done["state"] == "completed" and done["attempt"] == 2
    replay(tmp_path, capsys, done["etf_handoff_version"], through)
    assert replay(tmp_path, capsys, old["etf_handoff_version"], END) == old
    assert "etf_handoff_version" not in job(tmp_path, capsys, "status", queued)


def test_job_opt_in_does_not_expand_permission_or_relax_direct_modes(tmp_path, capsys):
    from test_v2_etf_increment import DAYS, scope

    old = baseline(tmp_path, capsys)
    args = (tmp_path, capsys, old, END)
    plain = update(*args, "--preview")
    direct = ("--execute", "--confirm-private-archive", plain["plan_id"])
    update(*args, *direct, "--enqueue", code=2)
    update(*args, *UNTIL, "--preview", "--trigger", "manual", code=2)
    update(*args, *UNTIL, "--preview", "--timeout", "1", code=2)
    update(*args, "--etf-job-until", "2099-04-04T16:00:00", "--preview", code=2)
    request = ("update-packs", "--pack", "etf", "--base", old["etf_handoff_version"], "--as-of", plain["plan"]["as_of"])
    data_report(tmp_path, capsys, *request, "--catalog", "unused", *UNTIL, code=2)
    symbols = scope(DAYS[0], END)
    for kind, ref in [("real", "fixture-v1"), ("real", "licensed"), ("synthetic", "unknown")]:
        options = (*symbols[:5], kind, "--archive-reference", ref, *symbols[8:])
        data_report(tmp_path, capsys, *request, "--etf-handoff", "--through", END, *options,
                    *UNTIL, *direct, "--enqueue", code=2)
    assert job(tmp_path, capsys, "list")["subscriptions"] == []
    assert update(*args, *direct)["etf_handoff_version"] == old["etf_handoff_version"]


def test_sleep_during_audit_cannot_publish_after_deadline(tmp_path, capsys, monkeypatch, wall_clock):
    from prajna_core.data import market_versions

    old = baseline(tmp_path, capsys)
    args = (tmp_path, capsys, old, END, *UNTIL)
    preview = update(*args, "--preview")
    queued = update(*args, "--execute", "--confirm-private-archive", preview["plan_id"], "--enqueue")
    original = market_versions.read_market_version

    def sleep(*args, **kwargs):
        result = original(*args, **kwargs)
        wall_clock.instant = wall_clock.instant.replace(hour=17)
        return result

    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    monkeypatch.setattr(market_versions, "read_market_version", sleep)
    assert job(tmp_path, capsys, "wake", code=3)["jobs"][0]["state"] == "error"
    assert "receipt_id" not in job(tmp_path, capsys, "status", queued, code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before


@pytest.mark.parametrize("operation", ["preview", "wake"])
@pytest.mark.parametrize(
    "expiry_edge", ["header", "capture", "partition", "extension-capture", "calendar-source", "final-audit"],
)
def test_timed_etf_stops_at_next_protected_operation(
    tmp_path, capsys, wall_clock, monkeypatch, operation, expiry_edge,
):
    from prajna_core.data import acquisition, capture_validation, etf_handoff, market_versions

    old = baseline(tmp_path, capsys)
    through = "2024-04-05"
    extra = invented(tmp_path, capsys, "2024-04-03", through)
    clock = data_report(tmp_path, capsys, "version", "--version", extra)["collected_at"]
    args = (tmp_path, capsys, old, through, *UNTIL, "--add-versions", extra)
    report = update(*args, "--preview", clock=clock)
    if operation == "wake":
        queued = update(*args, "--execute", "--confirm-private-archive", report["plan_id"], "--enqueue", clock=clock)
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    reads = []
    expired = False
    calendar_depth = 0
    # The second composition must independently stop at its newly added pin.
    data = tmp_path / "PrajnaData"
    extra_capture = market_versions.read_daily_version_header(data, extra)["acquisition"]["capture_sha256"]

    def expire():
        nonlocal expired
        expired = True
        wall_clock.instant = wall_clock.instant.replace(hour=16)

    def track(label, original):
        def read(*values, **kwargs):
            assert not expired, f"Protected {label} read after expiry"
            reads.append(label)
            result = original(*values, **kwargs)
            if label == expiry_edge:
                expire()
            return result

        return read

    def capture(root, fingerprint):
        label = "extension-capture" if fingerprint == extra_capture else "capture"
        return track(label, original_capture)(root, fingerprint)

    def wrap_header(original):
        def header(*values, **kwargs):
            result = original(*values, **kwargs)
            # Admit the two exact pins for the maintenance plan, then expire
            # just after the narrower base handoff does its own header check.
            if header.calls == 2 and expiry_edge == "header":
                expire()
            header.calls += 1
            return result

        header.calls = 0
        return header

    count = 0
    calendar = market_versions.read_market_version

    def final_audit(*values, **kwargs):
        nonlocal count, calendar_depth
        is_calendar = kwargs.get("columns") == {"calendar": None}
        calendar_depth += is_calendar
        try:
            result = calendar(*values, **kwargs)
        finally:
            calendar_depth -= is_calendar
        if is_calendar:
            count += 1
            # Base and extension calendar projections are both verified now.
            if count == 2 and expiry_edge == "final-audit":
                expire()
        return result

    checked = market_versions._checked
    verify = market_versions._verify
    original_capture = acquisition.archived_pack

    def source(lake, group, fingerprint):
        if calendar_depth and group == "daily_sources":
            return track("calendar-source", verify)(lake, group, fingerprint)
        return verify(lake, group, fingerprint)

    def partition(*values, **kwargs):
        if values[1] == "daily_parquet":
            return track("partition", checked)(*values, **kwargs)
        return checked(*values, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(etf_handoff, "read_daily_version_header", wrap_header(etf_handoff.read_daily_version_header))
        patch.setattr(acquisition, "archived_pack", capture)
        patch.setattr(capture_validation, "archived_pack", capture)
        patch.setattr(etf_handoff, "archived_pack", track("normalized", etf_handoff.archived_pack))
        patch.setattr(market_versions, "_checked", partition)
        patch.setattr(market_versions, "_verify", source)
        patch.setattr(market_versions, "read_market_version", final_audit)
        if operation == "preview":
            result = update(*args, "--preview", clock=clock, code=2)
            assert "plan_id" not in result
        else:
            assert job(tmp_path, capsys, "wake", code=3)["jobs"][0]["state"] == "error"
            result = job(tmp_path, capsys, "status", queued, code=2)
            assert "receipt_id" not in result and "etf_handoff_version" not in result
    assert expired
    if expiry_edge == "header":
        assert reads == []
    elif expiry_edge == "capture":
        assert reads == ["capture"]
    elif expiry_edge == "partition":
        assert reads == ["capture", "normalized", "partition"]
    elif expiry_edge in {"extension-capture", "calendar-source"}:
        assert reads[-1] == expiry_edge
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
    assert replay(tmp_path, capsys, old["etf_handoff_version"], END) == old


@pytest.mark.parametrize("cancel_after", ["capture", "partition"])
def test_final_cancellation_stops_before_next_protected_read(tmp_path, capsys, monkeypatch, cancel_after):
    from prajna_core.data import acquisition, capture_validation, etf_handoff, market_versions

    old = baseline(tmp_path, capsys)
    args = (tmp_path, capsys, old, END, *UNTIL)
    preview = update(*args, "--preview")
    queued = update(*args, "--execute", "--confirm-private-archive", preview["plan_id"], "--enqueue")
    before = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    read = acquisition.archived_pack
    checked = market_versions._checked
    cancelled = False

    def cancel():
        nonlocal cancelled
        assert not cancelled
        assert job(tmp_path, capsys, "cancel", queued)["state"] == "cancelled"
        cancelled = True

    def capture(*values, **kwargs):
        result = read(*values, **kwargs)
        cancel()
        return result

    def partition(lake, group, fingerprint):
        if group == "daily_parquet":
            assert not cancelled, "Cancelled job opened another partition"
            result = checked(lake, group, fingerprint)
            cancel()
            return result
        return checked(lake, group, fingerprint)

    def deny(*values, **kwargs):
        pytest.fail("Cancelled job opened another protected payload")

    with monkeypatch.context() as patch:
        if cancel_after == "capture":
            patch.setattr(acquisition, "archived_pack", capture)
            patch.setattr(capture_validation, "archived_pack", capture)
            patch.setattr(etf_handoff, "archived_pack", deny)
        else:
            patch.setattr(market_versions, "_checked", partition)
        assert job(tmp_path, capsys, "wake", code=3)["jobs"][0]["state"] == "cancelled"
    assert cancelled
    assert "etf_handoff_version" not in job(tmp_path, capsys, "status", queued)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == before
    assert replay(tmp_path, capsys, old["etf_handoff_version"], END) == old
