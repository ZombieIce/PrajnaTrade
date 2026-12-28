"""Offline fault injection at the SDK boundary. Not evidence of real transfers or rights."""

import json
from contextlib import nullcontext
from io import BytesIO, StringIO
from types import SimpleNamespace

import pytest
from cli_helpers import data_report, repo_root
from test_v2_etf_research_bridge import operator as operator
from test_workspace_setup import platform  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
START, END = "2024-04-29", "2024-04-30"
FUNDS = ["511260", "513300", "518880"]


def history(root, capsys, *args, start=START, end=END, code=0):
    return data_report(root, capsys, "etf-history", "--start", start, "--end", end, *args, code=code)


def test_preview_and_offline_cold_start_are_read_only(tmp_path, capsys):
    plan = history(tmp_path, capsys, "--preview")
    assert plan["status"] == "planned" and plan["requests"] == 0
    assert plan["symbols"] == FUNDS and plan["source"] == "baostock-public-daily"
    assert plan["price_basis"] == "unadjusted"
    assert plan["missing_intervals"] == [{"start": START, "end": END, "symbols": [s]} for s in FUNDS]
    miss = history(tmp_path, capsys, "--offline", "--personal-research", code=3)
    assert miss["reason"] == "missing_history" and miss["requests"] == 0
    history(tmp_path, capsys, "--execute", code=2)
    assert not list(tmp_path.iterdir())


@pytest.fixture
def transfers(monkeypatch):
    # Only this test double supplies invented rows. No live SDK or market data.
    from prajna_core.data import acquisition

    class Transfers(list):
        amend = None

    calls = Transfers()

    def local_sdk(roots, report):
        plan = report["plan"]
        start, end = plan["interval"].values()
        calls.append((start, end, plan["codes"]))
        packet = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
        for key in ("directory", "bars"):
            packet[key] = {k: v for k, v in packet[key].items() if k in plan["codes"]}
        for table in (packet["calendar"], *packet["bars"].values()):
            table["rows"] = [r for r in table["rows"] if start <= r[0] <= end]
        if calls.amend:
            calls.amend(packet)
        reused = report.get("_verified_components", {})
        if reused:
            for role, item in reused.items():
                if role == "calendar":
                    assert packet[role] == item["table"]
                else:
                    code, = plan["codes"]
                    assert packet[role][code] == item["table"]
            packet["reused_components"] = {role: item["ref"] for role, item in reused.items()}
        report.update(requests=(1 if set(packet) == {"calendar"} else 1 + len(plan["codes"]) * 2) - len(reused),
                      attempts=1)
        return json.dumps(packet).encode(), report["requests"], None

    monkeypatch.setattr(acquisition, "collect_sdk", local_sdk)
    return calls


def test_local_sdk_double_records_one_exploratory_version(tmp_path, capsys, transfers):
    from prajna_core.data.market_versions import read_pack_receipt

    first = history(tmp_path, capsys, "--execute", "--personal-research")
    assert first["requests"] == 9 and len(transfers) == 3
    assert first["securities"]["511260"]["first_quote"] == START
    assert first["securities"]["518880"]["last_quote"] == END
    assert first["securities"]["513300"]["missing_dates"] == []
    assert first["units"]["etf_volume"] == "units"
    lake = tmp_path / "PrajnaData"
    release = read_pack_receipt(lake, first["etf_handoff_version"])
    ref = release["plan"]["field_references"][0]
    evidence = read_pack_receipt(lake, ref["receipt_id"])
    assert evidence["requests"] == 3
    field = next(x for x in evidence["field_evidence"]["cells"] if x["field"] == "etf_open")
    assert field["release"]["upper"] is None and field["historical"]["grade"] == "L3"
    assert field["effective_at"].endswith("T09:30:00+08:00")
    assert evidence["collected_at"] > field["cutoff"]
    assert first["formal_validation_eligible"] is False and first["shadow_eligible"] is False


@pytest.mark.parametrize(("reason", "roles", "sdk_role", "code", "expected"), [
    ("source_rejected", [], "login", "10004001", ("login", "10004001", "not_automatic", False, 3)),
    ("source_rejected", ["calendar"], "calendar", "10004001",
     ("calendar", "10004001", "not_automatic", False, 4)),
    ("source_rejected", ["calendar", "security_directory"], "security_directory", "10004001",
     ("directory", "10004001", "not_automatic", False, 5)),
    ("rate_limit", ["calendar", "security_directory", "selected_etf_daily"], "selected_etf_daily", "429",
     ("quote", "429", "wait_for_operator", True, 6)),
    ("source_rejected", ["calendar", "security_directory"], "selected_etf_daily", "10004001",
     ("unknown", None, "not_automatic", False, None)),
    ("source_rejected", ["calendar", "security_directory"], "security_directory", "private-message-10004001",
     ("unknown", None, "not_automatic", False, None)),
    ("source_rejected", ["calendar", "security_directory"], "security_directory", "429",
     ("directory", None, "not_automatic", False, 5)),
    ("source_rejected", ["calendar", "security_directory"], "legacy", None,
     ("unknown", None, "not_automatic", False, None)),
    ("source_rejected", ["calendar"], "duplicate", "10004001",
     ("unknown", None, "not_automatic", False, None)),
    ("source_rejected", ["calendar"], "contradictory_error", "10004001",
     ("unknown", None, "not_automatic", False, None)),
    ("source_rejected", ["calendar"], "malformed", None,
     ("unknown", None, "not_automatic", False, None)),
    ("invalid_calendar", [], "no_sdk", None,
     ("unknown", None, "not_automatic", False, None)),
    ("no_open_session", ["calendar", "security_directory"], "no_sdk", None,
     ("unknown", None, "not_automatic", False, None)),
    ("invalid_calendar", ["calendar"], "no_sdk", None,
     ("calendar", None, "not_automatic", False, 4)),
    ("source_policy_stop", ["calendar", "security_directory", "selected_etf_daily"], "logout", "10001011",
     ("unknown", None, "wait_for_operator", True, 6)),
])
def test_history_only_discloses_proven_and_sanitized_failure_and_keeps_completed_shard(
    tmp_path, capsys, transfers, monkeypatch, reason, roles, sdk_role, code, expected,
):
    from prajna_core.adapters import baostock_collector as collector
    from prajna_core.data import acquisition

    synthetic_success = acquisition.collect_sdk
    launched = []

    def route(roots, report):
        if report["plan"]["codes"] == ["sh.511260"]:
            return synthetic_success(roots, report)
        return collector.collect_sdk(roots, report)

    def reply(request):
        assert request["etf_diagnostics"] is True
        launched.append(request["plan"]["codes"])
        header = {"error": reason, "requests": len(roles), "sdk_role": sdk_role, "sdk_code": code}
        lines = ["resolve_connect 0 0", "login 0 0"]
        lines.extend(f"{role} 1 {i}" for i, role in enumerate(roles, 1))
        if roles:
            lines.append(f"terminal 0 {len(roles)}")
        encoded = json.dumps(header)
        if sdk_role in {"legacy", "no_sdk"}:
            encoded = json.dumps({k:header[k] for k in ("error", "requests")})
            if sdk_role == "legacy":
                lines = []
        elif sdk_role == "duplicate":
            encoded = '{"requests":3,' + json.dumps({**header, "sdk_role": "calendar"})[1:]
        elif sdk_role == "contradictory_error":
            encoded = '{"error":"rate_limit","requests":1,"error":"disconnected"}'
        elif sdk_role == "malformed":
            encoded = 'not_json_with_private-message'
        return SimpleNamespace(returncode=0, stdout=(encoded + "\n").encode(),
                               stderr="".join(f"prajna-acquire-progress-v1 {line}\n" for line in lines).encode())

    monkeypatch.setattr(collector, "_launch", reply)
    monkeypatch.setattr(acquisition, "collect_sdk", route)
    failed = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    stage, sdk_code, retryability, paused, requests = expected
    category = {"malformed": "worker_envelope_invalid", "duplicate": "worker_count_invalid",
                "contradictory_error": "worker_transfer_rejected"}.get(sdk_role, reason)
    assert failed["failure"] == {"stage": stage, "category": category, "sdk_code": sdk_code,
                                 "retryability": retryability}
    assert failed["paused"] is paused and failed["requests"] == requests
    assert failed["completed_intervals"] == [{"start": START, "end": END, "symbols": ["511260"]}]
    assert launched == [["sh.513300"]] and len(transfers) == 1
    assert "private-message" not in json.dumps(failed) and "sdk_role" not in json.dumps(failed)
    preview = history(tmp_path, capsys, "--preview", "--personal-research")
    assert preview["requests"] == 0 and preview["missing_intervals"] == failed["missing_intervals"]
    assert preview["missing_intervals"] == [
        {"start": START, "end": END, "symbols": [symbol]} for symbol in FUNDS[1:]
    ]


def test_legacy_personal_worker_errors_keep_bounded_retry_without_inventing_telemetry(tmp_path, capsys, monkeypatch):
    from prajna_core.adapters import baostock_collector as collector

    called = []

    def reply(request):
        called.append(request["plan"]["codes"])
        reason = "disconnected" if len(called) == 1 else "source_rejected"
        body = (json.dumps({"error": reason, "requests": 0}) + "\n").encode()
        return SimpleNamespace(returncode=0, stdout=body, stderr=b"")

    monkeypatch.setattr(collector, "_launch", reply)
    report = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    assert called == [["sh.511260"], ["sh.511260"]]
    assert report["reason"] == "source_rejected" and report["requests"] is None
    assert report["failure"] == {"stage": "unknown", "category": "source_rejected",
                                 "sdk_code": None, "retryability": "not_automatic"}


@pytest.mark.parametrize(("stage", "category"), [
    ("parse", "normalization_rejected"), ("archive", "archive_rejected"),
])
def test_history_reports_local_failure_without_claiming_the_shard(tmp_path, capsys, transfers, monkeypatch, stage, category):
    from prajna_core.data import acquisition

    def fail(*args, **kwargs):
        if stage == "archive":
            raise OSError("private path that must not reach the CLI")
        raise ValueError("private payload that must not reach the CLI")

    monkeypatch.setattr(acquisition, "normalize_sdk" if stage == "parse" else "archive_pack_receipt", fail)
    if stage == "archive":
        # Existing quarantine metadata must not replace the actual archive failure.
        def conflict(packet):
            packet["bars"]["sh.511260"]["rows"][0][8] = "0"
        transfers.amend = conflict
    report = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    assert report["requests"] == 3 and len(transfers) == 1
    assert report["failure"] == {"stage": stage, "category": category, "sdk_code": None,
                                 "retryability": "not_automatic"}
    assert report["completed_intervals"] == [] and len(report["missing_intervals"]) == 3
    assert report["paused"] is False and "etf_handoff_version" not in report
    assert bool(report["quarantined"]) == (stage == "archive")
    assert "private" not in json.dumps(report)


@pytest.mark.parametrize(("fault", "stage", "category"), [
    ("parse", "parse", "normalization_rejected"),
    ("write", "archive", "archive_rejected"),
    ("readback", "archive", "archive_rejected"),
])
def test_closed_calendar_failures_preserve_verified_requests_and_previous_window(
    tmp_path, capsys, transfers, monkeypatch, fault, stage, category,
):
    from prajna_core.data import acquisition, etf_history

    existing = acquisition.collect_sdk
    archive = acquisition.archive_pack_receipt
    seen = []

    def closed_or_open(roots, report):
        codes = report["plan"]["codes"]
        seen.extend(codes)
        if codes == ["sh.511260"]:
            return existing(roots, report)
        calendar = {"error_code": "0", "fields": ["calendar_date", "is_trading_day"],
                    "rows": [[START, "0"], [END, "0"]]}
        report.update(requests=1, attempts=1)
        return json.dumps({"calendar": calendar}).encode(), 1, None

    def broken(*args, **kwargs):
        raise ValueError("private fixture failure")

    def write(roots, receipt):
        return broken() if receipt["scope"] == "etf_calendar_closed_v1" else archive(roots, receipt)

    monkeypatch.setattr(acquisition, "collect_sdk", closed_or_open)
    if fault == "parse":
        monkeypatch.setattr(acquisition, "confirmed_closure", broken)
    elif fault == "write":
        monkeypatch.setattr(acquisition, "archive_pack_receipt", write)
    else:
        monkeypatch.setattr(etf_history, "verified_closed_interval", broken)
    report = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    assert report["requests"] == 4 and seen == ["sh.511260", "sh.513300"]
    assert report["failure"] == {"stage": stage, "category": category, "sdk_code": None,
                                 "retryability": "not_automatic"}
    assert report["completed_intervals"] == [{"start": START, "end": END, "symbols": ["511260"]}]
    assert len(report["missing_intervals"]) == 2 and report["paused"] is False
    assert "etf_handoff_version" not in report and "private fixture" not in json.dumps(report)


@pytest.mark.parametrize(("numeric", "exposed"), [
    ("10004001", "10004001"), ("100040015123", None), ("path-private-token", None),
])
def test_personal_worker_pipe_sanitizes_sdk_failure_before_operator_receives_it(monkeypatch, numeric, exposed):
    from prajna_core.adapters import baostock_worker as worker

    wire, progress = BytesIO(), BytesIO()
    request = {"plan": {"asset": "etf"}, "etf_diagnostics": True}
    sdk = SimpleNamespace(login=lambda: SimpleNamespace(error_code=numeric, error_msg="secret-provider-text"))
    monkeypatch.setattr(worker.sys, "stdin", StringIO(json.dumps(request)))
    monkeypatch.setattr(worker, "_bootstrap", lambda: None)
    monkeypatch.setattr(worker, "_open_public", lambda _: nullcontext(None))
    monkeypatch.setattr(worker, "_restrict", lambda *args: None)
    monkeypatch.setattr(worker, "_provider", lambda *args: sdk)
    worker._main(wire, worker._Progress(progress))
    out = json.loads(wire.getvalue())
    expected = {"error": "source_rejected", "requests": 0, "sdk_role": "login"}
    assert out == (expected if exposed is None else {**expected, "sdk_code": exposed})
    assert b"secret-provider-text" not in wire.getvalue() + progress.getvalue()


def test_repeat_and_pin_are_zero_transfer_extension_only_fetches_difference(tmp_path, capsys, transfers):
    first = history(tmp_path, capsys, "--execute", "--personal-research", end=START)
    old = first["etf_handoff_version"]
    size = len(transfers)
    hit = history(tmp_path, capsys, "--execute", "--personal-research", end=START)
    assert len(transfers) == size and hit["requests"] == 0 and hit["etf_handoff_version"] == old
    plan = history(tmp_path, capsys, "--preview", "--personal-research")
    assert all(i["start"] == END and i["end"] == END for i in plan["missing_intervals"])
    updated = history(tmp_path, capsys, "--execute", "--personal-research")
    assert updated["etf_handoff_version"] != old
    assert [q[:2] for q in transfers[size:]] == [(END, END)] * 3
    replay = history(tmp_path, capsys, "--offline", "--personal-research", "--version", old, end=START)
    assert replay == {**first, "requests": 0, "transfers": []}
    history(tmp_path, capsys, "--offline", "--personal-research", "--version", old, code=2)
    current = history(tmp_path, capsys, "--offline", "--personal-research")
    assert current["etf_handoff_version"] == updated["etf_handoff_version"]


def test_known_zero_volume_placeholder_is_not_a_price(tmp_path, capsys, transfers):
    from prajna_core.data.market_versions import read_pack_receipt

    def zero(packet):
        if item := packet["bars"].get("sh.511260"):
            item["rows"][0][7:9] = ["0", "0"]

    transfers.amend = zero
    history_result = history(tmp_path, capsys, "--execute", "--personal-research")
    root = tmp_path / "PrajnaData"
    release = read_pack_receipt(root, history_result["etf_handoff_version"])
    assert release["exchange_sessions"] == [START, END]
    facts = [f for ref in release["plan"]["field_references"]
             for f in read_pack_receipt(root, ref["receipt_id"])["field_evidence"]["cells"]
             if f["symbol"] == "511260" and f["session"] == START and f["field"] != "suspended"]
    assert sorted(f["field"] for f in facts) == ["etf_close", "etf_open", "etf_volume"]
    assert all(f["presence"] == "untraded_placeholder" and f["historical"]["grade"] is None for f in facts)


def test_shards_before_listing_are_not_downloaded_or_counted_as_missing(tmp_path, capsys, transfers):
    from datetime import date, timedelta

    def amend(packet):
        code, = packet["bars"]
        listing = "2022-12-29" if code == "sh.518880" else START
        packet["directory"][code]["rows"][0][2] = listing
        first, last = (date.fromisoformat(day) for day in transfers[-1][:2])
        calendar, rows = [], []
        for i in range((last - first).days + 1):
            day = (first + timedelta(days=i)).isoformat()
            opened = day in ("2022-12-29", START, END)
            calendar.append([day, str(int(opened))])
            if opened and day >= listing:
                rows.append([day, code, "10", "11", "8", "9", "9", "100", "950", "3", "1"])
        packet["calendar"]["rows"] = calendar
        packet["bars"][code]["rows"] = rows

    transfers.amend = amend
    first = history(tmp_path, capsys, "--execute", "--personal-research", start="2022-12-29")
    assert len(transfers) == 4 and first["requests"] == 12
    assert first["securities"]["511260"]["first_quote"] == START
    assert first["securities"]["518880"]["first_quote"] == "2022-12-29"
    assert not first["gaps"]
    again = history(tmp_path, capsys, "--offline", "--personal-research", start="2022-12-29")
    assert again["etf_handoff_version"] == first["etf_handoff_version"]
    assert again["requests"] == 0


def test_native_owner_build_reaches_only_discovery_and_revocation_stops_it(tmp_path, capsys, transfers):
    from test_v2_factor_fixed import record_workspace

    record_workspace(tmp_path)
    first = history(tmp_path, capsys, "--execute", "--personal-research")
    scope = ("--symbols", *FUNDS, "--fields", "etf_close", "etf_open", "suspended",
             "--start", START, "--end", END, "--as-of", END + "T15:31:00+08:00")
    grant = data_report(tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", first["etf_handoff_version"],
                        "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                        "--expires-at", "2099-01-01T00:00:00+08:00")["grant_id"]
    permission = ("--research-grant", grant)
    build = data_report(tmp_path, capsys, "build-daily", "--cycle-reference", *permission, *scope)
    assert build["version_id"] == first["etf_handoff_version"]
    cycle = data_report(tmp_path, capsys, "cycle-daily", "--name", "etfs", "--build", build["build_id"], *permission)
    assert cycle["validation_boundary"] == {"start": END, "end": END, "sessions": 1}
    select = ("project-daily", "--name", "etfs", "--cycle", cycle["cycle_id"], *permission)
    project = data_report(tmp_path, capsys, *select)
    assert project["exploration_only"] and project["dev_calendar"] == [START]
    assert len(project["observations"]) == 9
    assert all(row["session"] == START and row["grade"] == "L3" for row in project["observations"])
    data_report(tmp_path, capsys, *select, "--end", END, code=2)
    data_report(tmp_path, capsys, "revoke-etf-research", *permission)
    data_report(tmp_path, capsys, *select, code=2)


def test_explicit_personal_reuse_until_revoked_requires_source_confirmation(tmp_path, capsys, transfers):
    from test_v2_factor_fixed import record_workspace

    record_workspace(tmp_path)
    first = history(tmp_path, capsys, "--execute", "--personal-research")
    scope = ("--symbols", *FUNDS, "--fields", "etf_close", "etf_open", "suspended",
             "--start", START, "--end", END, "--as-of", END + "T15:31:00+08:00")
    issue = ("authorize-etf-research", "--etf-handoff-version", first["etf_handoff_version"],
             "--research-purpose", "historical_discovery", "--allow-l3", *scope)
    short = data_report(tmp_path, capsys, *issue, "--expires-at", "2099-01-01T00:00:00+08:00")
    old = tmp_path / ".prajna/etf-research" / short["grant_id"]
    before = old.read_bytes()
    long = data_report(tmp_path, capsys, *issue, "--confirm-source-until-revoked")
    assert long["expires_at"] is None and long["grant_id"] != short["grant_id"]
    assert old.read_bytes() == before
    permission = ("--research-grant", long["grant_id"])
    build = data_report(tmp_path, capsys, "build-daily", "--cycle-reference", *permission, *scope)
    cycle = data_report(tmp_path, capsys, "cycle-daily", "--name", "local", "--build", build["build_id"], *permission)
    select = ("project-daily", "--name", "local", "--cycle", cycle["cycle_id"], *permission)
    assert data_report(tmp_path, capsys, *select)["dev_calendar"] == [START]
    data_report(tmp_path, capsys, "revoke-etf-research", *permission)
    data_report(tmp_path, capsys, *select, code=2)
    assert old.read_bytes() == before and len(transfers) == 3


def test_lost_capture_prevents_transfer_on_date_extension(tmp_path, capsys, transfers):
    history(tmp_path, capsys, "--execute", "--personal-research", end=START)
    files = tmp_path / "PrajnaData" / "market_data" / "daily_sources"
    next(files.glob("*/*")).unlink()
    history(tmp_path, capsys, "--execute", "--personal-research", code=2)
    assert len(transfers) == 3


def test_private_move_and_restore_preserve_immutable_publication(tmp_path, capsys, transfers):
    source = history(tmp_path, capsys, "--execute", "--personal-research")
    backup, restored, copy = (tmp_path / key for key in ("backup", "restored", "new_workspace"))
    backup_report = data_report(tmp_path, capsys, "storage", "backup", "--to", backup)
    copy.mkdir()
    data_report(copy, capsys, "storage", "restore", "--data-root", restored, "--from", backup,
                "--sha256", backup_report["snapshot_sha256"])
    offline = history(copy, capsys, "--offline", "--personal-research", "--data-root", restored)
    assert offline == {**source, "requests": 0, "transfers": []}
    assert len(transfers) == 3


def test_cancel_mid_sync_keeps_verified_shards_and_resumes_only_missing(tmp_path, capsys, transfers):
    def interrupt(_packet):
        if len(transfers) == 2:
            raise KeyboardInterrupt

    transfers.amend = interrupt
    with pytest.raises(KeyboardInterrupt):
        history(tmp_path, capsys, "--execute", "--personal-research")
    cold = history(tmp_path, capsys, "--offline", "--personal-research", code=3)
    assert cold["requests"] == 0 and len(cold["missing_intervals"]) == 2
    transfers.amend = None
    resumed = history(tmp_path, capsys, "--execute", "--personal-research")
    assert resumed["requests"] == 6 and len(transfers) == 4
    assert resumed["exchange_sessions"] == [START, END]
    assert sum(r["source_requests"] for r in resumed["receipts"]) == 9


def test_concurrent_sync_from_distinct_workspaces_does_not_download_twice(tmp_path, transfers):
    from argparse import Namespace
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from prajna_core.data.etf_history import history as sync
    from prajna_core.workspace.roots import resolve_workspace

    barrier = Barrier(2)

    def run(workspace):
        outer = tmp_path / workspace
        outer.mkdir()
        roots = resolve_workspace(outer, data_root=tmp_path / "shared")
        barrier.wait(timeout=10)
        return sync(roots, Namespace(mode="execute", version=None, start=START, end=END, personal_research=True))

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(run, ("first", "second")))
    assert sorted(x["requests"] for x in results) == [0, 9]
    assert len({x["etf_handoff_version"] for x in results}) == 1
    assert len(transfers) == 3


def test_listing_revision_is_not_spliced_into_published_history(tmp_path, capsys, transfers):
    first = history(tmp_path, capsys, "--execute", "--personal-research", end=START)

    def revised(packet):
        if table := packet["directory"].get("sh.511260"):
            table["rows"][0][2] = "2008-01-01"

    transfers.amend = revised
    history(tmp_path, capsys, "--execute", "--personal-research", code=2)
    pinned = history(tmp_path, capsys, "--offline", "--personal-research",
                     "--version", first["etf_handoff_version"], end=START)
    assert pinned == {**first, "requests": 0, "transfers": []}
    assert len(transfers) == 4


def test_personal_history_reports_closed_daily_quality_failure_and_transfer_counts(tmp_path, capsys, transfers):
    def conflict(packet):
        if bar := packet["bars"].get("sh.513300"):
            bar["rows"][0][9] = "1"

    transfers.amend = conflict
    rejected = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    assert rejected["reason"] == "daily_basis_invalid"
    assert rejected["requests"] == 6 and len(transfers) == 2
    assert rejected["missing_intervals"][0]["symbols"] == ["513300"]
    assert "etf_handoff_version" not in rejected


def test_extension_requires_every_overlapping_publication_input_before_transport(tmp_path, capsys, transfers):
    from prajna_core.data.market_versions import read_pack_receipt

    first = history(tmp_path, capsys, "--execute", "--personal-research", end=START)
    root = tmp_path / "PrajnaData"
    stored = read_pack_receipt(root, first["etf_handoff_version"])
    directory = root / "market_data" / "pack_receipts"
    victim = stored["plan"]["field_references"][0]["receipt_id"]
    source = directory / victim[:2] / victim
    receipt = source.read_bytes()
    source.unlink()
    existing = set(directory.glob("*/*"))
    history(tmp_path, capsys, "--execute", "--personal-research", code=2)
    assert len(transfers) == 3 and existing == set(directory.glob("*/*"))
    source.write_bytes(receipt)
    recovered = history(tmp_path, capsys, "--execute", "--personal-research")
    assert len(transfers) == 6 and recovered["requests"] == 9
    assert all(start == END for start, _, _ in transfers[3:])


@pytest.mark.parametrize("mode", ["--execute", "--offline"])
def test_empty_version_fails_closed_before_transfer_or_fallback(tmp_path, capsys, transfers, mode):
    if mode == "--offline":
        history(tmp_path, capsys, "--execute", "--personal-research")
    before = len(transfers)
    history(tmp_path, capsys, mode, "--personal-research", "--version", "", code=2)
    assert len(transfers) == before


def test_unverified_prelisting_extension_is_not_a_closed_exchange_calendar(tmp_path, capsys, transfers):
    def recent_listing(packet):
        for entry in packet["directory"].values():
            entry["rows"][0][2] = START

    transfers.amend = recent_listing
    first = history(tmp_path, capsys, "--execute", "--personal-research")
    before = len(transfers)
    refused = history(tmp_path, capsys, "--execute", "--personal-research", start="2024-04-26", code=3)
    assert refused["reason"] == "unverified_prelisting_calendar" and refused["missing_intervals"]
    assert len(transfers) == before and not refused.get("etf_handoff_version")
    assert history(tmp_path, capsys, "--offline", "--personal-research")["etf_handoff_version"] == first["etf_handoff_version"]


@pytest.mark.parametrize("day", [START, END])
def test_missing_open_session_is_planned_and_recovered_by_exact_date(tmp_path, capsys, transfers, day):
    def omit(packet):
        if table := packet["bars"].get("sh.511260"):
            table["rows"] = [r for r in table["rows"] if r[0] != day]

    transfers.amend = omit
    first = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    assert not first.get("etf_handoff_version") and first["securities"]["511260"]["missing_dates"] == [day]
    expected = [{"start": day, "end": day, "symbols": ["511260"]}]
    assert first["missing_intervals"] == expected
    plan = history(tmp_path, capsys, "--preview", "--personal-research")
    assert plan["missing_intervals"] == expected
    assert len(transfers) == 3
    transfers.amend = None
    repaired = history(tmp_path, capsys, "--execute", "--personal-research")
    assert len(transfers) == 4 and transfers[-1] == (day, day, ["sh.511260"])
    assert repaired["securities"]["511260"]["first_quote"] == START
    assert repaired["securities"]["511260"]["last_quote"] == END
    assert repaired["securities"]["511260"]["missing_dates"] == []
    offline = history(tmp_path, capsys, "--offline", "--personal-research")
    assert offline["requests"] == 0 and offline["etf_handoff_version"] == repaired["etf_handoff_version"]


def test_amount_conflict_is_quarantined_not_traded_or_silently_corrected(tmp_path, capsys, transfers):
    from prajna_core.data.market_versions import read_pack_receipt

    def conflict(packet):
        if bar := packet["bars"].get("sh.511260"):
            bar["rows"][0][8] = "0"

    transfers.amend = conflict
    result = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    assert result["coverage_status"] == "partial" and result["reason"] == "amount_volume_inconsistent"
    assert result["quarantined"] == [{"symbol": "511260", "session": START,
                                     "fields": ["amount", "volume", "low", "high"],
                                     "reason": "amount_volume_inconsistent"}]
    assert result["securities"]["511260"]["missing_dates"] == [START]
    root = tmp_path / "PrajnaData"
    stored = read_pack_receipt(root, result["etf_handoff_version"])
    assert stored["quarantined"] == result["quarantined"] and stored["coverage_status"] == "partial"
    affected = [cell for ref in stored["plan"]["field_references"]
                for cell in read_pack_receipt(root, ref["receipt_id"])["field_evidence"]["cells"]
                if cell["symbol"] == "511260" and cell["session"] == START and cell["field"] != "suspended"]
    assert sorted(cell["field"] for cell in affected) == ["etf_close", "etf_open", "etf_volume"]
    assert all(cell["historical"]["grade"] is None for cell in affected)
    assert all(cell["historical"]["reason"] == "amount_volume_inconsistent" for cell in affected)
    replay = history(tmp_path, capsys, "--offline", "--personal-research", code=3)
    assert replay == {**result, "requests": 0, "transfers": []} and len(transfers) == 3


def test_short_cross_year_interval_does_not_strand_a_closed_shard(tmp_path, capsys):
    result = history(tmp_path, capsys, "--preview", start="2022-12-31", end="2023-01-03")
    assert result["missing_intervals"] == [{"symbols": [fund], "start": "2022-12-31", "end": "2023-01-03"}
                                           for fund in FUNDS]


@pytest.mark.parametrize("fault", ["gap", "quarantine", "zero_repair"])
def test_authorized_cycle_repaired_and_quarantined_inputs_and_same_owner_overlap(tmp_path, capsys, transfers, fault, monkeypatch):
    from test_v2_factor_fixed import record_workspace

    def populate(packet):
        sessions = [f"2024-04-{day}" for day in range(22, 31)]
        packet["calendar"]["rows"] = [[day, "0" if day in sessions[5:7] else "1"] for day in sessions]
        for code, table in packet["bars"].items():
            rows = [[day, *table["rows"][0][1:]] for day in sessions if day not in sessions[5:7]]
            if code == "sh.511260":
                if fault != "quarantine":
                    rows.pop(1)
                else:
                    rows[1][8] = "0"
            table["rows"] = rows

    record_workspace(tmp_path)
    transfers.amend = populate
    start = "2024-04-22"
    source = history(tmp_path, capsys, "--execute", "--personal-research", start=start, code=3)
    if fault != "quarantine":
        def restore(packet):
            packet["calendar"]["rows"] = [["2024-04-23", "1"]]
            packet["bars"]["sh.511260"]["rows"] = [["2024-04-23", "sh.511260", "10", "11", "8", "9", "9", "100", "950", "3", "1"]]
            if fault == "zero_repair":
                packet["bars"]["sh.511260"]["rows"][0][7:9] = ["0", "0"]
        transfers.amend = restore
        source = history(tmp_path, capsys, "--execute", "--personal-research", start=start)
    if fault == "quarantine":
        from prajna_core.data import etf_members, market_versions

        root = tmp_path / "PrajnaData"
        stored = market_versions.read_pack_receipt(root, source["etf_handoff_version"])
        assert stored["coverage_status"] == "partial" and not stored["gaps"]
        version, = [item["version_id"] for item in stored["shards"] if "511260" in item["securities"]]
        objects = {(version, "2024-04-23", "daily"): {"511260": {"close": {}}}}
        with monkeypatch.context() as guard:
            guard.setattr(etf_members.os, "pread", lambda *_: pytest.fail("read a quarantined price"))
            with pytest.raises(ValueError, match="quarantined"):
                etf_members.materialize_research(root, stored, objects, lambda: None)
            for changes in ({"quarantined": []}, {"gaps": [{}]}, {"coverage_status": None}):
                with pytest.raises(ValueError, match="No verified"):
                    etf_members.materialize_research(root, stored | changes, objects, lambda: None)
            with pytest.raises(ValueError, match="No verified"):
                etf_members._read_member(root, stored, "511260", {"2024-04-22": ["close"]}, lambda: None)
    for i, (name, fields) in enumerate([("all", ["etf_close", "etf_open", "suspended"]), ("close", ["etf_close"])]):
        scope = ("--symbols", *FUNDS, "--fields", *fields, "--start", start, "--end", END,
                 "--as-of", END + "T15:31:00+08:00")
        grant = data_report(tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", source["etf_handoff_version"],
                            "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                            "--expires-at", "2099-01-01T00:00:00+08:00")["grant_id"]
        permission = ("--research-grant", grant)
        build = data_report(tmp_path, capsys, "build-daily", "--cycle-reference", *permission, *scope)
        cycle = data_report(tmp_path, capsys, "cycle-daily", "--name", name, "--build", build["build_id"], *permission)
        assert cycle["validation_overlap_count"] == i
        assert cycle["validation_boundary"] == {"start": "2024-04-26", "end": END, "sessions": 3}
        project = data_report(tmp_path, capsys, "project-daily", "--name", name, "--cycle", cycle["cycle_id"], *permission)
        marked = [row for row in project["observations"] if row["symbol"] == "511260"
                  and row["session"] == "2024-04-23" and row["field"] == "etf_close"]
        assert len(marked) == int(fault == "gap")
        assert len(project["gaps"]) == (0 if fault == "gap" else (2 if i == 0 else 1))
        if fault == "zero_repair":
            assert {gap["reason"] for gap in project["gaps"]} == {"untraded_placeholder"}


def test_interrupted_receipt_with_durable_witness_never_redownloads_original_dates(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data import acquisition

    def lost_receipt(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as broken:
        broken.setattr(acquisition, "archive_pack_receipt", lost_receipt)
        with pytest.raises(KeyboardInterrupt):
            history(tmp_path, capsys, "--execute", "--personal-research", end=START)
    assert len(transfers) == 1
    continued = history(tmp_path, capsys, "--execute", "--personal-research")
    assert continued["status"] == "recorded" and continued["requests"] == 9
    assert any(r["reused"] and r["source_requests"] == 0 for r in continued["receipts"])
    assert [(start, end) for start, end, codes in transfers if codes == ["sh.511260"]] == [(START, START), (END, END)]


def test_missing_release_and_input_receipts_do_not_erase_source_history(tmp_path, capsys, transfers):
    from prajna_core.data.market_versions import read_pack_receipt

    first = history(tmp_path, capsys, "--execute", "--personal-research", end=START)
    root = tmp_path / "PrajnaData"
    key = first["etf_handoff_version"]
    release = read_pack_receipt(root, key)
    ref = release["plan"]["field_references"][0]["receipt_id"]
    for item in (key, ref):
        (root / "market_data" / "pack_receipts" / item[:2] / item).unlink()
    later = history(tmp_path, capsys, "--execute", "--personal-research")
    assert later["status"] == "recorded" and later["requests"] == 9
    assert [start for start, _, _ in transfers[3:]] == [END] * 3
    assert all(x["first_quote"] == START for x in later["securities"].values())


def test_supplemental_untraded_status_replaces_the_original_gap(tmp_path, capsys, transfers):
    from test_v2_factor_fixed import record_workspace

    def absent(packet):
        if item := packet["bars"].get("sh.511260"):
            item["rows"].pop()

    record_workspace(tmp_path)
    transfers.amend = absent
    history(tmp_path, capsys, "--execute", "--personal-research", code=3)

    def zero(packet):
        packet["bars"]["sh.511260"]["rows"][0][7:9] = ["0", "0"]

    transfers.amend = zero
    repaired = history(tmp_path, capsys, "--execute", "--personal-research")
    assert repaired["securities"]["511260"]["missing_dates"] == []
    assert repaired["securities"]["511260"]["zero_volume_dates"] == [END]


def test_authenticated_closed_delta_replays_without_another_calendar_or_bar_query(tmp_path, capsys, transfers):
    from test_v2_factor_fixed import record_workspace

    record_workspace(tmp_path)
    original = history(tmp_path, capsys, "--execute", "--personal-research")

    def closed(packet):
        packet.clear()
        packet["calendar"] = {"error_code": "0", "fields": ["calendar_date", "is_trading_day"],
                              "rows": [["2024-05-01", "0"], ["2024-05-02", "0"]]}

    transfers.amend = closed
    update = history(tmp_path, capsys, "--execute", "--personal-research", end="2024-05-02")
    assert update["exchange_sessions"] == original["exchange_sessions"]
    assert update["etf_handoff_version"] != original["etf_handoff_version"]
    assert len(transfers) == 4 and update["requests"] == 1 and update["transfers"][0]["rows"] == 0
    for mode in ("--execute", "--offline"):
        hit = history(tmp_path, capsys, mode, "--personal-research", end="2024-05-02")
        assert len(transfers) == 4 and hit == {**update, "transfers": [], "requests": 0}
    scope = ("--symbols", *FUNDS, "--fields", "etf_close", "--start", START, "--end", "2024-05-02",
             "--as-of", "2024-05-02T15:31:00+08:00")
    for index, source in enumerate([original, update]):
        selected = list(scope)
        selected[selected.index("--end") + 1] = END
        key = data_report(tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", source["etf_handoff_version"],
                          "--research-purpose", "historical_discovery", "--allow-l3", *selected,
                          "--expires-at", "2099-01-01T00:00:00+08:00")["grant_id"]
        permission = ("--research-grant", key)
        build = data_report(tmp_path, capsys, "build-daily", "--cycle-reference", *permission, *selected)
        cycle = data_report(tmp_path, capsys, "cycle-daily", "--name", f"study{index}", "--build", build["build_id"], *permission)
        assert cycle["validation_overlap_count"] == index


@pytest.mark.parametrize("flags", [["0"], ["0", "1"], ["0", "2"]])
def test_incomplete_or_nonclosed_calendar_cannot_fill_missing_sessions(tmp_path, capsys, transfers, flags):
    def invalid(packet):
        packet.clear()
        packet["calendar"] = {"error_code": "0", "fields": ["calendar_date", "is_trading_day"],
                              "rows": [[day, flag] for day, flag in zip((START, END), flags, strict=False)]}

    transfers.amend = invalid
    refused = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    assert refused["reason"] == "normalization_rejected" and len(transfers) == 1
    assert not list((tmp_path / "PrajnaData" / "market_data" / "pack_receipts").glob("*/*"))


def test_verified_closed_prefix_before_every_listing_is_part_of_the_calendar(tmp_path, capsys, transfers):
    def prepare(packet):
        if transfers[-1][1] == "2024-04-28":
            packet.clear()
            packet["calendar"] = {"error_code": "0", "fields": ["calendar_date", "is_trading_day"],
                                  "rows": [["2024-04-27", "0"], ["2024-04-28", "0"]]}
        else:
            for directory in packet["directory"].values():
                directory["rows"][0][2] = START

    transfers.amend = prepare
    closed = history(tmp_path, capsys, "--execute", "--personal-research", start="2024-04-27", end="2024-04-28", code=3)
    assert closed["reason"] == "no_open_session" and closed["requests"] == 1
    source = history(tmp_path, capsys, "--execute", "--personal-research")
    combined = history(tmp_path, capsys, "--execute", "--personal-research", start="2024-04-27")
    assert combined["requests"] == 0 and len(transfers) == 4
    assert combined["exchange_sessions"] == [START, END] and combined["coverage_status"] == "complete"
    assert combined["etf_handoff_version"] != source["etf_handoff_version"]
    partial = history(tmp_path, capsys, "--execute", "--personal-research", start="2024-04-26", code=3)
    assert partial["missing_intervals"] == [{"start": "2024-04-26", "end": "2024-04-26", "symbols": []}]
    assert partial["requests"] == 0 and len(transfers) == 4


@pytest.mark.parametrize(('amount', 'admitted'), [
    ('1000.00', False),  # ordinary large mismatch retains quarantine
    ('2000.10', False),  # noninteger amount isn't whole-yuan rounding
    ('1999', False),     # 0.501 yuan below lower bound
    ('2000', True),      # exactly 0.50 yuan below lower bound
    ('2001', True),      # exactly 0.50 yuan above upper bound
    ('2002', False),     # 0.501 yuan above upper bound
])
def test_whole_yuan_precision_is_bounded_in_each_direction(tmp_path, capsys, transfers, amount, admitted):
    from prajna_core.data import etf_members
    from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt

    def precision(packet):
        if table := packet['bars'].get('sh.511260'):
            row = table['rows'][0]
            # An artificial flat OHLC puts turnover at 2000.50 for both admit cases.
            p = {'1999': '1.999501', '2002': '2.001499'}.get(amount, '2.0005')
            row[2:6] = [p] * 4
            row[7:9] = ['1000', amount]

    transfers.amend = precision
    result = history(tmp_path, capsys, '--execute', '--personal-research', code=0 if admitted else 3)
    expected = [{'symbol': '511260', 'session': START, 'fields': ['amount', 'volume', 'low', 'high'],
                 'reason': 'baostock_etf_amount_precision_v2'}] if admitted else []
    assert result.get('precision_warnings', []) == expected
    if admitted:
        assert result['coverage_status'] == 'complete' and result['quarantined'] == []
        assert result['securities']['511260']['missing_dates'] == []
        root = tmp_path / 'PrajnaData'
        handoff = read_pack_receipt(root, result['etf_handoff_version'])
        for ref in handoff['plan']['field_references']:
            meta = read_daily_version_header(root, ref['version_id'])
            if meta['acquisition']['plan']['codes'] != ['sh.511260']:
                continue
            fields = ['open', 'low', 'high', 'close', 'volume', 'amount']
            raw = etf_members._read_member(root, handoff, '511260', {START: fields}, lambda: None)[START]
            assert (raw['open'], raw['low'], raw['high'], raw['close'], raw['volume'], raw['amount']) == (
                '2.0005', '2.0005', '2.0005', '2.0005', 1000, amount)
            break
        else:
            pytest.fail('missing source shard')
    else:
        assert result['quarantined'][0]['reason'] == 'amount_volume_inconsistent'


def test_new_etf_precision_offline_replay_and_old_pin(tmp_path, capsys, transfers, monkeypatch):
    """Invented captures; a new ETF and strict pre-upgrade quarantine, no external I/O."""
    from test_v2_factor_fixed import record_workspace

    from prajna_core.data import acquisition, etf_members
    from prajna_core.data.market_versions import read_pack_receipt

    record_workspace(tmp_path)
    scope = ("--personal-research", "--symbols", "515080")

    def amend(packet):
        fixture = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
        for name, column in (("directory", 0), ("bars", 1)):
            item = fixture[name]["sh.511260"]
            for row in item["rows"]:
                row[column] = "sh.515080"
            packet[name] = {"sh.515080": item}
        a, b = packet["bars"]["sh.515080"]["rows"]
        a[2:6], a[7:9] = ["2.00020"] * 4, ["1000", "2000.0000"]
        b[2:6], b[7:9] = ["2", "2.01", "2", "2"], ["1000", "2001.235"]

    transfers.amend = amend
    normalize = acquisition.normalize_sdk
    with monkeypatch.context() as old_engine:
        old_engine.setattr(acquisition, "normalize_sdk", lambda *a, **kw: normalize(*a, **(kw | {"precision": False})))
        old = history(tmp_path, capsys, "--execute", *scope, code=3)
    old_id = old["etf_handoff_version"]
    root = tmp_path / "PrajnaData"
    prior = read_pack_receipt(root, old_id)
    before = len(transfers)
    new = history(tmp_path, capsys, "--offline", *scope, "--replay-precision", old_id)
    new_id = new["etf_handoff_version"]
    assert new_id != old_id and new["requests"] == 0 and new["transfers"] == []
    assert new["quarantined"] == [] and new["coverage_status"] == "complete"
    assert new["precision_warnings"] == [{"symbol": "515080", "session": START,
        "fields": ["amount", "volume", "low", "high"], "reason": "baostock_etf_amount_precision_v2"}]
    new_ref, = read_pack_receipt(root, new_id)["plan"]["field_references"]
    old_ref, = prior["plan"]["field_references"]
    receipt = read_pack_receipt(root, new_ref["receipt_id"])
    assert receipt["precision_parent_receipt"] == old_ref["receipt_id"]
    assert receipt["precision_replay_of"] == old_ref["version_id"]
    assert receipt["capture_sha256"] == read_pack_receipt(root, old_ref["receipt_id"])["capture_sha256"]
    assert receipt["coverage"]["personal_daily"]["development_fields"] == (
        read_pack_receipt(root, old_ref["receipt_id"])["coverage"]["personal_daily"]["development_fields"]
    )
    rows = etf_members._read_member(root, read_pack_receipt(root, new_id), "515080",
                        {d: ["low", "amount"] for d in (START, END)}, lambda: None)
    assert [(rows[d]["low"], rows[d]["amount"]) for d in (START, END)] == [
        ("2.00020", "2000.0000"), ("2", "2001.235")]
    assert history(tmp_path, capsys, "--offline", *scope, "--version", new_id) == new
    assert history(tmp_path, capsys, "--offline", *scope, "--replay-precision", old_id) == new
    assert history(tmp_path, capsys, "--offline", *scope, "--version", old_id, code=3)["quarantined"] == old["quarantined"]
    assert read_pack_receipt(root, old_id) == prior and len(transfers) == before


def test_legacy_precision_receipt_keeps_its_warning_and_identity(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data import acquisition

    def rounding(packet):
        if table := packet["bars"].get("sh.511260"):
            row = table["rows"][0]
            row[2:6], row[7:9] = ["2.00050"] * 4, ["1000", "2000.00"]

    transfers.amend = rounding
    scope = ("--personal-research",)
    normalize = acquisition.normalize_sdk
    legacy = "baostock_etf_whole_yuan_rounding"
    with monkeypatch.context() as previous:
        previous.setattr(acquisition, "normalize_sdk", lambda *a, **kw: normalize(*a, **(kw | {"precision": legacy})))
        original = history(tmp_path, capsys, "--execute", *scope)
    assert original["precision_warnings"][0]["reason"] == legacy
    pin = original["etf_handoff_version"]
    expected = {**original, "requests": 0, "transfers": []}
    assert history(tmp_path, capsys, "--offline", *scope, "--version", pin) == expected
    assert history(tmp_path, capsys, "--offline", *scope, "--replay-precision", pin) == expected
    assert len(transfers) == 3


def legacy_daily(monkeypatch):
    """Reproduce the former dated writer only for explicit compatibility fixtures."""
    from prajna_core.data import acquisition, market_versions

    normalized = acquisition._normalized_input
    cells = acquisition._personal_cells
    monkeypatch.setattr(acquisition, "_normalized_input", lambda *a, **kw: normalized(*a, **(kw | {"volume": False})))
    monkeypatch.setattr(acquisition, "_personal_cells", lambda *a, **kw: cells(*a, **(kw | {"volume": False})))
    publish = market_versions._publish

    def dated(root, lake, raw, manifest, rows, **kwargs):
        manifest.pop("etf_storage", None)
        return publish(root, lake, raw, manifest, rows, **kwargs)

    monkeypatch.setattr(market_versions, "_publish", dated)


@pytest.mark.parametrize(("single", "original_member"), [(False, False), (True, False), (True, True)])
def test_precision_replay_preserves_exact_old_version_and_source(tmp_path, capsys, transfers, monkeypatch,
                                                                single, original_member, request):
    from prajna_core.data import acquisition
    from prajna_core.data.market_versions import read_pack_receipt

    def rounding(packet):
        if table := packet["bars"].get("sh.511260"):
            row = table["rows"][0]
            row[2:6] = ["2.0005"] * 4
            row[7:9] = ["1000", "2000"]

    transfers.amend = rounding
    normalize = acquisition.normalize_sdk

    def strict(plan, raw, collected, **kwargs):
        return normalize(plan, raw, collected, **(kwargs | {"precision": False}))

    with monkeypatch.context() as before:
        before.setattr(acquisition, "normalize_sdk", strict)
        if not original_member:
            legacy_daily(before)
        first = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    old = first["etf_handoff_version"]
    root = tmp_path / "PrajnaData"
    old_release = read_pack_receipt(root, old)

    def physical():
        return {p: (p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ino)
                for group in ("etf_members", "etf_indexes") for p in (root / "market_data" / group).glob("*/*")}

    retained = physical()

    def no_provider(*args, **kwargs):
        pytest.fail("A revision or a pinned read must not call the provider")

    monkeypatch.setattr(acquisition, "collect_sdk", no_provider)
    old_again = history(tmp_path, capsys, "--offline", "--personal-research", "--version", old, code=3)
    assert old_again == {**first, "requests": 0, "transfers": []}
    args = ("--offline", "--personal-research", "--replay-precision", old)
    if not single:
        legacy_daily(monkeypatch)
    from prajna_core.data import etf_members, market_versions

    encoded = []
    original = etf_members._encode

    def track(symbol, *values, **options):
        encoded.append(symbol)
        return original(symbol, *values, **options)

    monkeypatch.setattr(etf_members, "_encode", track)
    new = history(tmp_path, capsys, *args)
    assert encoded == ["511260"]
    new_id = new["etf_handoff_version"]
    assert new_id != old and new["requests"] == 0 and new["transfers"] == []
    assert new["coverage_status"] == "complete" and not new["quarantined"]
    assert len(new["precision_warnings"]) == 1
    assert len(transfers) == 3
    updated = read_pack_receipt(root, new_id)["member_indexes"]
    assert {key for key in FUNDS if updated[key] != old_release["member_indexes"][key]} == {"511260"}
    assert read_pack_receipt(root, old) == old_release
    old_refs = old_release["plan"]["field_references"]
    new_refs = read_pack_receipt(root, new_id)["plan"]["field_references"]
    old_ref, = [ref for ref in old_refs if ref not in new_refs]
    new_ref, = [ref for ref in new_refs if ref not in old_refs]
    old_source = read_pack_receipt(root, old_ref["receipt_id"])
    new_source = read_pack_receipt(root, new_ref["receipt_id"])
    for source in (old_source, new_source):
        fields = {"etf_open", "etf_close", "suspended"}
        if original_member:
            fields.add("etf_volume")
            assert source["coverage"]["personal_daily"]["development_fields"] == sorted(fields)
        else:
            assert "development_fields" not in source["coverage"]["personal_daily"]
        assert {c["field"] for c in source["field_evidence"]["cells"]} == fields
    after = physical()
    assert retained.items() <= after.items()
    for group in ("etf_members", "etf_indexes"):
        changed = [p for p in after.keys() - retained.keys() if group in p.parts]
        assert len(changed) == 1
        request.node.user_properties.append((group + "_new_bytes", after[changed[0]][0]))
        request.node.user_properties.append((group + "_old_bytes", sum(v[0] for p, v in retained.items() if group in p.parts)))
    if single:
        assert market_versions.member_source(market_versions.read_daily_version_header(root, new_ref["version_id"]))
    assert new_source["precision_replay_of"] == old_ref["version_id"]
    assert new_source["precision_parent_receipt"] == old_ref["receipt_id"]
    assert new_source["capture_sha256"] == old_source["capture_sha256"]
    assert new_source["collected_at"] == old_source["collected_at"]
    assert new_source["requests"] == 0 and new_source["reused"] is True
    from prajna_core.workspace.roots import resolve_workspace

    with pytest.raises(ValueError, match="historical Discovery only"):
        acquisition.read_minimal_etf_handoff(resolve_workspace(tmp_path), new_ref["version_id"])
    assert new_source["field_evidence_observation"]["system"]["received_at"] == (
        old_source["field_evidence_observation"]["system"]["received_at"]
    )
    assert history(tmp_path, capsys, *args) == new
    assert history(tmp_path, capsys, "--offline", "--personal-research", "--version", new_id) == new
    assert history(tmp_path, capsys, "--offline", "--personal-research", "--version", old, code=3) == old_again
    assert history(tmp_path, capsys, "--execute", "--personal-research") == new
    history(tmp_path, capsys, "--execute", "--personal-research", "--replay-precision", old, code=2)
    history(tmp_path, capsys, "--offline", "--replay-precision", old, code=2)
    history(tmp_path, capsys, *args, end=START, code=2)


@pytest.mark.parametrize(("fault", "error"), [
    ("manual", "amount, volume and OHLC"),
    ("different_source", "amount, volume and OHLC"),
    ("different_fund", "amount, volume and OHLC"),
    ("wrong_units", "exact catalog units"),
    ("adjusted", "unadjusted daily"),
    ("zero_volume", "amount, volume and OHLC"),
    ("wrong_ohlc", "Inconsistent OHLC"),
])
def test_precision_does_not_widen_source_scope_or_other_validation(tmp_path, capsys, fault, error):
    from prajna_core.adapters.baostock_daily import normalize_sdk
    from prajna_core.data.daily_package import transient_daily_rows

    code = "sh.515080" if fault == "different_fund" else "sh.511260"
    plan = data_report(
        tmp_path, capsys, "acquire-daily", "--asset", "etf", "--profile", "minimal",
        "--symbols", code[3:], "--start", START, "--end", END, "--preview",
    )["plan"]
    packet = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
    for key, column in (("directory", 0), ("bars", 1)):
        table = packet[key]["sh.511260"]
        packet[key] = {code: table}
        for row in table["rows"]:
            row[column] = code
    source_row = packet["bars"][code]["rows"][0]
    source_row[2:6] = ["2.0005"] * 4
    source_row[7:9] = ["1000", "2000"]
    if fault == "different_source":
        plan["source"] = "other-public-daily"
    if fault == "wrong_units":
        plan["units"]["etf_volume"] = "lots"
    if fault == "adjusted":
        source_row[9] = "2"
    if fault == "zero_volume":
        source_row[7:9] = ["0", "1"]
    if fault == "wrong_ohlc":
        source_row[2] = "1.99"
    collected = "2024-05-01T18:30:00+08:00"

    with pytest.raises(ValueError, match=error):
        if fault == "manual":
            # The same allowed native values cannot bypass an ordinary file validator.
            candidate, coverage, _, _ = normalize_sdk(plan, json.dumps(packet).encode(), collected,
                                                      personal=True, precision=True)
            assert len(coverage["precision_warnings"]) == 1
            transient_daily_rows(candidate)
        else:
            normalize_sdk(plan, json.dumps(packet).encode(), collected, personal=False, precision=True)
    if fault == "different_source":
        # Even an internal caller requesting quarantine processing cannot expand the rule.
        _, coverage, _, _ = normalize_sdk(plan, json.dumps(packet).encode(), collected,
                                           personal=True, precision=True)
        assert "precision_warnings" not in coverage and len(coverage["quarantined"]) == 1


@pytest.mark.parametrize("replayed", [False, True])
def test_precision_shards_cannot_bypass_historical_discovery_authority(tmp_path, capsys, transfers, monkeypatch, replayed):
    from prajna_core.contracts.schema import digest
    from prajna_core.data import acquisition, market_versions

    def rounding(packet):
        if table := packet["bars"].get("sh.511260"):
            row = table["rows"][0]
            row[2:6] = ["2.0005"] * 4
            row[7:9] = ["1000", "2000"]

    transfers.amend = rounding
    options = ("--execute", "--personal-research")
    if replayed:
        normalize = acquisition.normalize_sdk
        with monkeypatch.context() as legacy:
            legacy.setattr(acquisition, "normalize_sdk",
                           lambda *a, **kw: normalize(*a, **(kw | {"precision": False})))
            original = history(tmp_path, capsys, *options, code=3)["etf_handoff_version"]
        options = ("--offline", "--personal-research", "--replay-precision", original)
    release = history(tmp_path, capsys, *options)
    assert len(release["precision_warnings"]) == 1
    root = tmp_path / "PrajnaData"
    plan = market_versions.read_pack_receipt(root, release["etf_handoff_version"])["plan"]
    ref, = [r for r in plan["field_references"] if market_versions.read_pack_receipt(
        root, r["receipt_id"])["coverage"].get("precision_warnings")]
    internal_verify = market_versions._verify
    internal_checked = market_versions._checked

    def verify(lake, group, *args, **kwargs):
        assert group not in {"daily_sources", "daily_parquet"}
        return internal_verify(lake, group, *args, **kwargs)

    def checked(lake, group, *args, **kwargs):
        assert group not in {"daily_sources", "daily_parquet"}
        return internal_checked(lake, group, *args, **kwargs)

    monkeypatch.setattr(market_versions, "_verify", verify)
    monkeypatch.setattr(market_versions, "_checked", checked)
    monkeypatch.setattr(acquisition, "collect_sdk", lambda *a, **k: pytest.fail("unexpected provider request"))

    data_report(tmp_path, capsys, "build-daily", "--version", ref["version_id"], "--symbols", "511260",
                "--fields", "etf_close", "--start", START, "--end", END,
                "--as-of", END + "T15:31:00+08:00", code=2)
    daily = ("--start", START, "--end", END, "--archive-reference", "baostock-personal-daily-v1")
    legacy = ("init-packs", "--publish-etf", *plan["versions"], *daily,
              "--etf-symbols", *FUNDS, "--expect-data-kind", "real")
    ordinary_plan = {"scope": "etf_input_handoff_v1", "etf_symbols": FUNDS, "interval": release["interval"],
                     "data_kind": "real", "archive_reference": "baostock-personal-daily-v1",
                     "versions": plan["versions"], "approval_scope": "verified_observation_references_only"}
    for how in (("--preview",), ("--execute", "--confirm-private-archive", digest(ordinary_plan))):
        result = data_report(tmp_path, capsys, *legacy, *how, code=2)
        assert "etf_handoff_version" not in result and result["error"] == "Invalid ETF scope, permission or evidence"
    data_report(tmp_path, capsys, "minimal-etf", "--symbol", "511260", "--version", ref["version_id"], code=2)
    args = ("acquire-daily", "--asset", "etf", "--profile", "minimal", "--symbols", "511260")
    if not replayed:
        receipt = market_versions.read_pack_receipt(root, ref["receipt_id"])
        data_report(tmp_path, capsys, *args, *daily, "--offline", "--confirm-private-archive", receipt["plan_id"], code=2)
    assert not (root / "market_data" / "daily_builds").exists()


@pytest.mark.parametrize("lost", ["receipt", "parent-and-links"])
def test_precision_storage_backup_requires_original_acquisition_lineage(tmp_path, capsys, transfers, monkeypatch, lost):
    from prajna_core.data import acquisition, market_versions

    def rounding(packet):
        if table := packet["bars"].get("sh.511260"):
            row = table["rows"][0]
            row[2:6] = ["2.0005"] * 4
            row[7:9] = ["1000", "2000"]

    transfers.amend = rounding
    normalize = acquisition.normalize_sdk
    with monkeypatch.context() as old:
        old.setattr(acquisition, "normalize_sdk", lambda *a, **kw: normalize(*a, **(kw | {"precision": False})))
        original = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    root = tmp_path / "PrajnaData"
    base = market_versions.read_pack_receipt(root, original["etf_handoff_version"])
    ref, = [r for r in base["plan"]["field_references"] if market_versions.read_pack_receipt(
        root, r["receipt_id"])["coverage"].get("quarantined")]
    parent = market_versions.read_pack_receipt(root, ref["receipt_id"])
    fixed = history(tmp_path, capsys, "--offline", "--personal-research", "--replay-precision",
                    original["etf_handoff_version"])
    healthy = tmp_path / "healthy-backup"
    healthy_receipt = data_report(tmp_path, capsys, "storage", "backup", "--to", healthy)
    workspace = tmp_path / "other-workspace"
    workspace.mkdir()
    restored = tmp_path / "restored"
    healthy_pin = ("--sha256", healthy_receipt["snapshot_sha256"])
    data_report(workspace, capsys, "storage", "restore", "--data-root", restored, "--from", healthy, *healthy_pin)

    def absent(group, key):
        (root / "market_data" / group / key[:2] / key).unlink()

    # Remove the old top-level release so an unrelated old-release check
    # cannot accidentally protect the successor's direct predecessor.
    absent("pack_receipts", original["etf_handoff_version"])
    absent("pack_receipts", ref["receipt_id"])
    if lost == "parent-and-links":
        absent("daily_versions", ref["version_id"])
        for group in market_versions.ACQUISITION_BINDINGS:
            absent(group, parent["request_id"])
    history(tmp_path, capsys, "--offline", "--personal-research", "--version", fixed["etf_handoff_version"], code=2)
    target = tmp_path / "orphan-backup"
    data_report(tmp_path, capsys, "storage", "backup", "--to", target, code=2)
    assert not target.exists()
    refused = data_report(workspace, capsys, "storage", "restore", "--data-root", target,
                          "--from", root, *healthy_pin, code=2)
    assert "Backup snapshot SHA-256 mismatch" not in refused["error"] and not target.exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_plain_handoff_preview_and_execute_agree_on_member_requirements(tmp_path, capsys, transfers, monkeypatch, legacy):
    from prajna_core.contracts.schema import digest
    from prajna_core.data.market_versions import read_pack_receipt

    if legacy:
        legacy_daily(monkeypatch)
    result = history(tmp_path, capsys, "--execute", "--personal-research")
    root = tmp_path / "PrajnaData"
    release = read_pack_receipt(root, result["etf_handoff_version"])
    assert not release.get("precision_warnings") and release["coverage_status"] == "complete"
    versions = release["plan"]["versions"]
    archive = "baostock-personal-daily-v1"
    plan = {"scope": "etf_input_handoff_v1", "etf_symbols": FUNDS, "interval": {"start": START, "end": END},
            "data_kind": "real", "archive_reference": archive, "approval_scope": "verified_observation_references_only",
            "versions": versions}
    args = ("init-packs", "--publish-etf", *versions, "--start", START, "--end", END, "--archive-reference", archive,
            "--etf-symbols", *FUNDS, "--expect-data-kind", "real")
    def inventory():
        return {p.relative_to(root): (p.stat().st_ino, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file()}

    before = inventory()
    preview = data_report(tmp_path, capsys, *args, "--preview", code=0 if legacy else 2)
    assert inventory() == before
    confirmed = data_report(tmp_path, capsys, *args, "--execute", "--confirm-private-archive", digest(plan),
                            code=0 if legacy else 2)
    if legacy:
        assert preview["plan"] == confirmed["plan"] == plan
        assert confirmed["status"] == "recorded" and "member_indexes" not in confirmed
    else:
        assert preview["error"] == confirmed["error"]
        assert inventory() == before


def test_precision_replay_cannot_substitute_a_different_receipt_for_same_shard(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data import acquisition, market_versions

    def rounding(packet):
        if table := packet["bars"].get("sh.511260"):
            row = table["rows"][0]
            row[2:6] = ["2.0005"] * 4
            row[7:9] = ["1000", "2000"]

    transfers.amend = rounding
    normalize = acquisition.normalize_sdk
    with monkeypatch.context() as old:
        old.setattr(acquisition, "normalize_sdk", lambda *a, **kw: normalize(*a, **(kw | {"precision": False})))
        first = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    root = tmp_path / "PrajnaData"
    old_id = first["etf_handoff_version"]
    plan = market_versions.read_pack_receipt(root, old_id)["plan"]
    ref, = [r for r in plan["field_references"] if market_versions.read_pack_receipt(
        root, r["receipt_id"])["coverage"].get("quarantined")]
    original = market_versions.read_pack_receipt(root, ref["receipt_id"])
    monkeypatch.setattr(acquisition, "collect_sdk", lambda *a, **k: pytest.fail("unexpected provider request"))
    scope = ("--start", START, "--end", END, "--archive-reference", "baostock-personal-daily-v1")
    repro = data_report(tmp_path, capsys, "acquire-daily", "--asset", "etf", "--profile", "minimal",
                        "--symbols", "511260", *scope, "--offline", "--confirm-private-archive", original["plan_id"])
    assert repro["version_id"] == ref["version_id"] and repro["field_evidence_id"] == ref["field_evidence_id"]
    assert repro["receipt_id"] != ref["receipt_id"] and repro["requests"] == 0
    refs = [r if r != ref else repro for r in plan["field_references"]]
    reference_tokens = [":".join(r[k] for k in ("version_id", "receipt_id", "field_evidence_id")) for r in refs]
    handoff = ("init-packs", "--publish-etf", *plan["versions"], *scope, "--etf-symbols", *FUNDS,
               "--expect-data-kind", "real", "--etf-evidence-purpose", "field_evidence_review",
               "--etf-field-references", *reference_tokens)
    preview = data_report(tmp_path, capsys, *handoff, "--preview")
    second = data_report(tmp_path, capsys, *handoff, "--execute", "--confirm-private-archive", preview["plan_id"])
    other_id = second["etf_handoff_version"]
    assert other_id != old_id and second["plan"]["versions"] == plan["versions"]
    assert second["member_indexes"] == market_versions.read_pack_receipt(root, old_id)["member_indexes"]
    assert market_versions.read_pack_receipt(root, other_id)["member_indexes"] == second["member_indexes"]
    exact = ("--offline", "--personal-research")
    a = history(tmp_path, capsys, *exact, "--replay-precision", old_id)
    assert a["etf_handoff_version"] not in (old_id, other_id) and a["requests"] == 0
    def stored_files():
        return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    before = stored_files()
    history(tmp_path, capsys, *exact, "--replay-precision", other_id, code=2)
    assert stored_files() == before
    assert history(tmp_path, capsys, *exact, "--version", old_id, code=3)["etf_handoff_version"] == old_id
    assert history(tmp_path, capsys, *exact, "--version", other_id, code=3)["etf_handoff_version"] == other_id
    assert history(tmp_path, capsys, *exact, "--replay-precision", old_id) == a



@pytest.mark.parametrize("loss", ["receipt", "receipt-and-handoff", "manifest-only", "interrupted"])
def test_committed_precision_without_receipt_fails_closed_instead_of_restamping(
    tmp_path, capsys, transfers, monkeypatch, loss,
):
    from prajna_core.data import acquisition, market_versions

    def rounding(packet):
        if table := packet["bars"].get("sh.511260"):
            row = table["rows"][0]
            row[2:6] = ["2.0005"] * 4
            row[7:9] = ["1000", "2000"]

    transfers.amend = rounding
    normalize = acquisition.normalize_sdk
    with monkeypatch.context() as strict:
        strict.setattr(acquisition, "normalize_sdk", lambda *a, **kw: normalize(*a, **(kw | {"precision": False})))
        original = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    old = original["etf_handoff_version"]
    data = tmp_path / "PrajnaData"
    root = data / "market_data"
    original_pin = market_versions.read_pack_receipt(data, old)
    monkeypatch.setattr(acquisition, "collect_sdk", lambda *a, **k: pytest.fail("unexpected provider request"))
    args = ("--offline", "--personal-research", "--replay-precision", old)

    def remove(group, key):
        (root / group / key[:2] / key).unlink()

    if loss == "interrupted":
        receipts = acquisition.archive_pack_receipt
        attempted = []

        def interrupt(path, receipt):
            if "precision_replay_of" in receipt:
                attempted.append(receipt["version_id"])
                raise ValueError("synthetic interruption after committing precision version")
            return receipts(path, receipt)

        with monkeypatch.context() as interrupted:
            interrupted.setattr(acquisition, "archive_pack_receipt", interrupt)
            history(tmp_path, capsys, *args, code=2)
        committed, = attempted
    else:
        updated = history(tmp_path, capsys, *args)
        new = updated["etf_handoff_version"]
        updated_pin = market_versions.read_pack_receipt(data, new)
        ref, = [ref for ref in updated_pin["plan"]["field_references"]
                if ref["version_id"] not in original_pin["plan"]["versions"]]
        committed = ref["version_id"]
        child = market_versions.read_pack_receipt(data, ref["receipt_id"])
        remove("pack_receipts", ref["receipt_id"])
        if loss != "receipt":
            remove("pack_receipts", new)
        if loss == "manifest-only":
            for group in market_versions.ACQUISITION_BINDINGS:
                remove(group, child["request_id"])
    assert (root / "daily_versions" / committed[:2] / committed).is_file()
    before = {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}
    history(tmp_path, capsys, *args, code=2)
    if loss != "manifest-only":
        history(tmp_path, capsys, "--execute", "--personal-research", code=2)
    assert {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
    assert history(tmp_path, capsys, "--offline", "--personal-research", "--version", old, code=3) == {
        **original, "requests": 0, "transfers": [],
    }


def test_precision_body_preflights_later_receipt_before_writing_any_earlier_shard(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data import acquisition, market_versions
    from prajna_core.workspace.roots import resolve_workspace

    def rounding(packet):
        for table in packet["bars"].values():
            row = table["rows"][0]
            row[2:6] = ["2.0005"] * 4
            row[7:9] = ["1000", "2000"]

    transfers.amend = rounding
    normalize = acquisition.normalize_sdk
    with monkeypatch.context() as strict:
        strict.setattr(acquisition, "normalize_sdk", lambda *a, **kw: normalize(*a, **(kw | {"precision": False})))
        original = history(tmp_path, capsys, "--execute", "--personal-research", code=3)
    data = tmp_path / "PrajnaData"
    plan = market_versions.read_pack_receipt(data, original["etf_handoff_version"])["plan"]
    refs = plan["field_references"]
    assert len(refs) == 3  # The verified native ordering is the real processing order.
    first, last = refs[0], refs[-1]
    upstream = market_versions.read_pack_receipt(data, last["receipt_id"])
    symbol, = [code[3:] for code in upstream["plan"]["codes"]]
    monkeypatch.setattr(acquisition, "collect_sdk", lambda *a, **k: pytest.fail("unexpected provider request"))
    native = ("--start", START, "--end", END, "--archive-reference", "baostock-personal-daily-v1")
    alternate = data_report(tmp_path, capsys, "acquire-daily", "--asset", "etf", "--profile", "minimal",
                            "--symbols", symbol, *native, "--offline", "--confirm-private-archive", upstream["plan_id"])
    assert alternate["version_id"] == last["version_id"] and alternate["receipt_id"] != last["receipt_id"]

    # Establish one verified prior replacement for the last physical shard,
    # equivalent to a previous repair of a narrower history that uses it.
    acquisition.replay_etf_precision(resolve_workspace(tmp_path), last)
    selection = [r if r != last else alternate for r in refs]
    tokens = [":".join(r[k] for k in ("version_id", "receipt_id", "field_evidence_id")) for r in selection]
    options = ("init-packs", "--publish-etf", *plan["versions"], *native, "--etf-symbols", *FUNDS,
               "--expect-data-kind", "real", "--etf-evidence-purpose", "field_evidence_review",
               "--etf-field-references", *tokens)
    preview = data_report(tmp_path, capsys, *options, "--preview")
    competitor = data_report(tmp_path, capsys, *options, "--execute", "--confirm-private-archive", preview["plan_id"])
    assert competitor["plan"]["field_references"][0] == first
    assert competitor["plan"]["field_references"][-1]["receipt_id"] == alternate["receipt_id"]

    def state():
        return {p.relative_to(data): (p.read_bytes() if p.is_file() else None) for p in data.rglob("*")}
    before = state()
    history(tmp_path, capsys, "--offline", "--personal-research", "--replay-precision",
            competitor["etf_handoff_version"], code=2)
    assert state() == before


def test_personal_selection_reuses_only_matching_shards_across_shanghai_and_shenzhen(tmp_path, capsys, transfers):
    """Invented SDK packets, never a real quote, transfer or permission."""
    from test_v2_factor_fixed import record_workspace

    record_workspace(tmp_path)
    original = history(tmp_path, capsys, "--execute", "--personal-research")
    extra = ["159612", "515080"]
    options = ("--personal-research", "--symbols", *extra, *FUNDS)
    plan = history(tmp_path, capsys, "--preview", *options)
    assert plan["symbols"] == sorted(extra + FUNDS)
    assert plan["missing_intervals"] == [{"symbols": [s], "start": START, "end": END} for s in extra]
    assert len(transfers) == 3

    def add_fund(packet):
        code, = transfers[-1][-1]
        for table, column in (("directory", 0), ("bars", 1)):
            rows = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())[table]["sh.511260"]
            for row in rows["rows"]:
                row[column] = code
            packet[table][code] = rows

    transfers.amend = add_fund
    expanded = history(tmp_path, capsys, "--execute", *options)
    assert [q[2] for q in transfers[3:]] == [["sz.159612"], ["sh.515080"]]
    assert expanded["requests"] == 6
    assert sorted(expanded["securities"]) == sorted(extra + FUNDS)
    assert expanded["etf_handoff_version"] != original["etf_handoff_version"]
    replay = history(tmp_path, capsys, "--offline", *options)
    assert replay["etf_handoff_version"] == expanded["etf_handoff_version"]
    assert history(tmp_path, capsys, "--execute", *options)["requests"] == 0
    assert history(tmp_path, capsys, "--offline", "--personal-research")["etf_handoff_version"] == original["etf_handoff_version"]
    history(tmp_path, capsys, "--offline", *options, "--version", original["etf_handoff_version"], code=2)
    assert len(transfers) == 5
    scope = ("--symbols", *expanded["symbols"], "--fields", "etf_close", "etf_open", "suspended",
             "--start", START, "--end", END, "--as-of", END + "T15:31:00+08:00")
    grant = data_report(tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", expanded["etf_handoff_version"],
                        "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                        "--expires-at", "2099-01-01T00:00:00+08:00")["grant_id"]
    permission = ("--research-grant", grant)
    build = data_report(tmp_path, capsys, "build-daily", "--cycle-reference", *permission, *scope)
    cycle = data_report(tmp_path, capsys, "cycle-daily", "--name", "five", "--build", build["build_id"], *permission)
    projection = data_report(tmp_path, capsys, "project-daily", "--name", "five", "--cycle", cycle["cycle_id"], *permission)
    assert projection["dev_calendar"] == [START]
    assert len(projection["observations"]) == 15
    assert {o["symbol"] for o in projection["observations"]} == set(FUNDS + extra)


@pytest.mark.parametrize("symbols", [("159612", "159612"), ("600000",), ("CASH",), ("sh.511260",)])
def test_invalid_personal_basket_is_refused_before_transfer(tmp_path, capsys, transfers, symbols):
    history(tmp_path, capsys, "--execute", "--personal-research", "--symbols", *symbols, code=2)
    assert not transfers


def test_expanded_grant_inherits_only_the_original_boundary_with_later_listing(
        tmp_path, capsys, transfers, monkeypatch, platform, operator):  # noqa: F811
    """Synthetic SDK double: a later IPO consumes days before scoring, never after the old cut."""
    from datetime import UTC, date, datetime, timedelta

    from test_v2_etf_builds import no_payload
    from test_v2_etf_grant_upgrade import upgrade
    from test_v2_factor_fixed import record_workspace
    from test_workspace_setup import initialize, publish_skills

    from prajna_core.data import etf_research_cycles, etf_research_grants, etf_research_reports
    from prajna_core.data.etf_prepare import prepare_etf_discovery, preview_etf_discovery
    from prajna_core.discovery import main as discovery_main
    from prajna_core.workspace.roots import resolve_workspace

    assert initialize(tmp_path, platform).returncode == 0
    roots = resolve_workspace(tmp_path)
    dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(196)]
    sessions = [d.isoformat() for d in dates if d.weekday() < 5]
    first, last = dates[0].isoformat(), dates[-1].isoformat()

    def populate(packet):
        code, = transfers[-1][-1]
        listing = sessions[3] if code == "sz.159612" else sessions[0]
        sample = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
        packet["calendar"]["rows"] = [[d.isoformat(), str(int(d.weekday() < 5))] for d in dates]
        for table in ("directory", "bars"):
            packet[table] = {code: sample[table]["sh.511260"]}
        packet["directory"][code]["rows"] = [[code, "invented", listing, "", "5", "1"]]
        packet["bars"][code]["rows"] = [
            [day, code, "10", "11", "8", "9", "9", "100", "950", "3", "1"] for day in sessions if day >= listing
        ]

    releases = {}

    def grant(symbols, *, workspace=tmp_path, grant_end=last, expires="2099-01-01T00:00:00+08:00"):
        basket = tuple(symbols)
        if basket not in releases:
            release = history(tmp_path, capsys, "--execute", "--personal-research", "--symbols", *symbols,
                              start=first, end=last)
            releases[basket] = release["etf_handoff_version"]
        return data_report(
            workspace, capsys, "authorize-etf-research", "--etf-handoff-version", releases[basket],
            "--data-root", roots.data, "--research-purpose", "historical_discovery", "--allow-l3",
            "--symbols", *symbols, "--fields", "etf_close", "etf_open", "suspended",
            "--start", first, "--end", grant_end, "--as-of", grant_end + "T15:31:00+08:00",
            "--expires-at", expires,
        )["grant_id"]

    transfers.amend = populate
    original_grant = grant(FUNDS, expires="2098-01-01T00:00:00+00:00")
    original = prepare_etf_discovery(roots, name="base", research_grant=original_grant)
    assert original["development"] == sessions[120:134]
    expanded = [*FUNDS, "159612", "515080"]
    key = grant(expanded)
    earlier = grant(expanded, grant_end=sessions[-2])
    other = tmp_path / "other-owner"
    other.mkdir(mode=0o700)
    record_workspace(other, data=roots.data)
    foreign = grant(expanded, workspace=other)
    assert len(transfers) == 5
    request = dict(name="expanded", research_grant=key, inherit_cycle=original["cycle_id"])
    preview = ("etf", "preview", "--strategy", "mix", "--template", "permanent")
    options = {"program": "prajna-discovery", "allowed": set()}
    basket = ("--symbols", *expanded)
    operator(*preview, *basket, **options, code=2)
    operator(*preview, *basket, "--inherit-cycle", original["cycle_id"], **options, code=2)
    with no_payload(monkeypatch):
        # A shorter current grant neither moves the original cut nor grants the missing tail.
        assert preview_etf_discovery(roots, **{**request, "research_grant": earlier})["development"] == sessions[123:134]
        with pytest.raises(ValueError):
            preview_etf_discovery(resolve_workspace(other, data_root=roots.data),
                                  **{**request, "research_grant": foreign})
        with pytest.raises(ValueError):
            prepare_etf_discovery(roots, name="guess", research_grant=key)
        with pytest.raises(ValueError):
            prepare_etf_discovery(roots, **{**request, "inherit_cycle": "a" * 64})
        with pytest.raises(ValueError):
            prepare_etf_discovery(roots, **{**request, "research_grant": original_grant})
        with pytest.raises(ValueError):
            # No expanding Discovery into the original compute-only prefix.
            preview_etf_discovery(roots, **request, warmup=20)
        with monkeypatch.context() as missing_lineage:
            missing_lineage.setattr("prajna_core.data.etf_research_cycles.previous_overlap_owners", lambda _: None)
            # Complete overlap attribution is not authority for the
            # original grant, projection, or frozen inherited cut.
            continued = preview_etf_discovery(roots, **request)
            assert continued["validation_overlap_status"] == "unknown"
            assert continued["validation_overlap_count"] is None
            assert continued["development"] == sessions[123:134]
        short = preview_etf_discovery(roots, **request, warmup=135)
        assert short["status"] == "partial" and "cycle_id" not in short
        plan = preview_etf_discovery(roots, **request)
        assert plan["inherited_cycle_id"] == original["cycle_id"] and plan["boundary_source"] == "inherited"
        assert plan["warmup"] == sessions[3:123] and plan["development"] == sessions[123:134]
        # The independent split would coincidentally also end Discovery on
        # sessions[133]; the lower-level writer must still require provenance.
        build = data_report(
            tmp_path, capsys, "build-daily", "--research-grant", key, "--cycle-reference",
            "--symbols", *expanded, "--fields", "etf_close", "etf_open", "suspended",
            "--start", first, "--end", last, "--as-of", last + "T15:31:00+08:00",
        )
        low_level = ("cycle-daily", "--research-grant", key, "--build", build["build_id"],
                     "--name", "unproven", "--warmup", "120")
        data_report(tmp_path, capsys, *low_level, code=2)
        # Emulate a cycle emitted by the pre-fix lower-level writer. Existing
        # exact legacy read identity still resolves, but cannot be adopted by
        # the portfolio entry as proof of explicit boundary inheritance.
        directory = roots.data / "market_data/daily_cycles/native-etf"
        with monkeypatch.context() as previous:
            previous.setattr(etf_research_cycles, "_require_boundary_source", lambda *_: None)
            legacy = data_report(tmp_path, capsys, *low_level)
        with etf_research_cycles.native_etf_discovery(
                roots, "unproven", legacy["cycle_id"], key, allow_real_prices=True) as view:
            assert view.metadata["dev_calendar"] == sessions[123:134]
        for call in (preview_etf_discovery, prepare_etf_discovery):
            with pytest.raises(ValueError, match="explicit source"):
                call(roots, name="unproven", research_grant=key)
        # Retire this fault-injected artifact in the isolated synthetic test
        # before exercising the product's first valid expanded identity.
        next(directory.glob(f"*-{legacy['cycle_id']}.json")).rename(tmp_path / "old-fixture-cycle.json")
        clock = datetime(2098, 1, 2, tzinfo=UTC)

        class LateClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.astimezone(tz)

        append = etf_research_cycles.append_cycle

        def append_after_source_expiry(*args, **kwargs):
            with monkeypatch.context() as timing:
                timing.setattr(etf_research_grants, "datetime", LateClock)
                return append(*args, **kwargs)

        with monkeypatch.context() as timing:
            timing.setattr(etf_research_cycles, "append_cycle", append_after_source_expiry)
            with pytest.raises(ValueError, match="(?i)expired|revoked"):
                prepare_etf_discovery(roots, **request)
        assert len(list(roots.data.glob("market_data/daily_cycles/native-etf/*.json"))) == 1
        result = prepare_etf_discovery(roots, **request)
        with monkeypatch.context() as missing_lineage:
            missing_lineage.setattr(etf_research_cycles, "previous_overlap_owners", lambda _: None)
            permitted = preview_etf_discovery(roots, **request)
            assert permitted["development"] == result["development"]
            assert permitted["validation_overlap_status"] == "unknown"
            data_report(tmp_path, capsys, "project-daily", "--name", "expanded", "--cycle", result["cycle_id"],
                        "--research-grant", key, code=2)
        assert all(result[k] != original[k] for k in ("cycle_id", "build_id", "frozen_id", "dev_snapshot_id"))
        for window in (20, 60, 120):
            other = prepare_etf_discovery(roots, **request, warmup=window)
            assert other["score_start"] == sessions[123] and other["development"] == result["development"]
            assert other["cycle_id"] == result["cycle_id"]
        assert len(list(roots.data.glob("market_data/daily_cycles/native-etf/*.json"))) == 2
        with etf_research_cycles.native_etf_discovery(
                roots, result["name"], result["cycle_id"], key, allow_real_prices=True) as view:
            with monkeypatch.context() as timing:
                timing.setattr(etf_research_grants, "datetime", LateClock)
                with pytest.raises(ValueError, match="(?i)expired|revoked"):
                    view.checkpoint()
                with pytest.raises(ValueError, match="(?i)expired|revoked"):
                    view.observations()
        with monkeypatch.context() as timing:
            reached = []

            def private_report_after_source_expiry(path, binding, checkpoint):
                checkpoint()
                reached.append(path.name)
                timing.setattr(etf_research_grants, "datetime", LateClock)
                return {"status": "completed", "marker": "private-test-report"}

            timing.setattr(etf_research_reports, "restore", private_report_after_source_expiry)
            assert discovery_main([
                "etf", "--workspace", str(tmp_path), "resume", "--name", result["name"],
                "--cycle", result["cycle_id"], "--research-grant", key, "--run", "closed",
            ]) == 2
            captured = json.loads(capsys.readouterr().out)
            assert reached == ["closed"]
            assert captured["status"] == "blocked" and set(captured) == {"status", "stage", "error"}
    explicit = operator(*preview, "--name", "expanded", "--research-grant", key,
                        "--inherit-cycle", original["cycle_id"], **options)
    assert explicit["boundary_source"] == "inherited" and explicit["development"] == result["development"]
    assert operator(*preview, *basket, **options) == explicit
    assert operator(*preview, "--name", "expanded", **options) == explicit
    assert operator(*preview, *basket, "--inherit-cycle", original["cycle_id"], **options) == explicit
    operator(*preview, *basket, "--inherit-cycle", "a" * 64, **options, code=2)
    assert operator("etf", "resume", *basket, **options)["cycle_id"] == result["cycle_id"]
    assert operator(*preview, "--symbols", *FUNDS, **options)["development"] == original["development"]
    assert len(list(directory.glob("*.json"))) == 2

    projected = data_report(tmp_path, capsys, "project-daily", "--name", "expanded", "--cycle", result["cycle_id"],
                            "--research-grant", key, "--start", sessions[133], "--end", sessions[133])
    assert len(projected["observations"]) == 15 and projected["dev_calendar"] == [sessions[133]]
    with no_payload(monkeypatch):
        data_report(tmp_path, capsys, "project-daily", "--name", "expanded", "--cycle", result["cycle_id"],
                    "--research-grant", key, "--start", sessions[134], code=2)
    # Replay the old upgrader's actual metadata shape. The original private
    # grants, projections and reservations stay untouched.
    old_owner = etf_research_grants.permitted(roots, key)["workspace_ref"]
    upgrade(tmp_path, publish_skills(platform, "prajna-validation", "prajna-shadow"))
    upgraded = resolve_workspace(tmp_path)
    assert upgraded.data == roots.data
    active = upgraded.state_path.read_bytes()
    unbound = json.loads(active)
    del unbound["previous_state_sha256"]
    upgraded.state_path.write_text(json.dumps(unbound))
    assert etf_research_cycles.previous_overlap_owners(upgraded) is None
    assert operator("etf", "resume", *basket, **options)["cycle_id"] == result["cycle_id"]
    recovered = operator(*preview, *basket, **options)
    assert recovered["boundary_source"] == "inherited" and recovered["development"] == result["development"]
    assert recovered["validation_overlap_status"] == "unknown" and recovered["validation_overlap_count"] is None
    assert recovered["score_start"] == sessions[123]
    with no_payload(monkeypatch):
        data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", original_grant)
        with pytest.raises(ValueError, match="revoked"):
            preview_etf_discovery(upgraded, **request)
    operator(*preview, *basket, **options, code=2)
    operator(*preview, "--name", "expanded", **options, code=2)
    operator("etf", "resume", *basket, **options, code=2)
    assert len(list(directory.glob("*.json"))) == 2
    upgraded.state_path.write_bytes(active)
    assert old_owner in etf_research_cycles.previous_overlap_owners(upgraded)
    upgraded_key = grant(expanded)
    assert etf_research_grants.permitted(upgraded, upgraded_key)["workspace_ref"] != old_owner
    with no_payload(monkeypatch):
        new_build = data_report(
            tmp_path, capsys, "build-daily", "--research-grant", upgraded_key, "--cycle-reference",
            "--symbols", *expanded, "--fields", "etf_close", "etf_open", "suspended",
            "--start", first, "--end", last, "--as-of", last + "T15:31:00+08:00",
        )
        data_report(tmp_path, capsys, "cycle-daily", "--research-grant", upgraded_key,
                    "--build", new_build["build_id"], "--name", "upgraded-expanded", "--warmup", "120", code=2)
        with pytest.raises(ValueError, match="explicit source"):
            preview_etf_discovery(upgraded, name="upgraded-expanded", research_grant=upgraded_key)
        assert len(list(directory.glob("*.json"))) == 2

        with pytest.raises(ValueError, match="revoked"):
            preview_etf_discovery(upgraded, name="upgraded-expanded", research_grant=upgraded_key,
                                  inherit_cycle=original["cycle_id"])
        # Revocation of the original is not natural expiry. A coincidental
        # new cut after upgrade cannot substitute for legitimate recovery.
        unchanged_key = grant(FUNDS)
        with pytest.raises(ValueError, match="revoked"):
            prepare_etf_discovery(upgraded, name="upgraded-original", research_grant=unchanged_key)
        assert len(list(directory.glob("*.json"))) == 2
        data_report(tmp_path, capsys, "project-daily", "--name", original["name"], "--cycle", original["cycle_id"],
                    "--research-grant", unchanged_key, code=2)
    independent = tmp_path / "independent-owner"
    independent.mkdir(mode=0o700)
    record_workspace(independent, data=roots.data)
    independent_roots = resolve_workspace(independent)
    separate = {"name": "independent", "research_grant": grant(expanded, workspace=independent)}
    with no_payload(monkeypatch):
        frozen = prepare_etf_discovery(independent_roots, **separate)
        assert frozen["boundary_source"] == "new"
        # The earlier three-basket records are not this study's provenance.
        # Unknown historical attribution cannot block reopening this exact cut.
        with monkeypatch.context() as missing_lineage:
            missing_lineage.setattr(etf_research_cycles, "previous_overlap_owners", lambda _: None)
            reopened = preview_etf_discovery(independent_roots, **separate)
            assert reopened["development"] == frozen["development"]
            assert reopened["validation_overlap_status"] == "unknown"
    assert len(transfers) == 5


def test_original_price_and_supplemental_volume_grants_read_the_same_member(tmp_path, capsys, transfers):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.data.etf_research_cycles import native_etf_discovery
    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    symbol = "511260"
    first = history(tmp_path, capsys, "--execute", "--personal-research", "--symbols", symbol)

    def grant(end, *extra):
        scope = ("--symbols", symbol, "--fields", "etf_close", "suspended", *extra,
                 "--start", START, "--end", end, "--as-of", END + "T15:31:00+08:00")
        issue = ("authorize-etf-research", "--etf-handoff-version", first["etf_handoff_version"],
                 "--research-purpose", "historical_discovery", "--allow-l3", *scope)
        return data_report(tmp_path, capsys, *issue, "--confirm-source-until-revoked")["grant_id"], scope

    price, scope = grant(END)
    permission = ("--research-grant", price)
    build = data_report(tmp_path, capsys, "build-daily", "--cycle-reference", *permission, *scope)
    cycle = data_report(tmp_path, capsys, "cycle-daily", "--name", "price", "--build", build["build_id"], *permission)
    volume, _ = grant(START, "etf_volume")
    with native_etf_discovery(resolve_workspace(tmp_path), "price", cycle["cycle_id"], volume,
                              allow_real_prices=True, allow_volume_extension=True) as view:
        result = view.observations()
        assert all(r["session"] == START for r in result["observations"])
        row, = [r for r in result["observations"] if r["field"] == "etf_volume"]
        assert row["value"] > 0 and row["volume_source"]["session"] == START
    data_report(tmp_path, capsys, "revoke-etf-research", *permission)
    with pytest.raises(ValueError), native_etf_discovery(
            resolve_workspace(tmp_path), "price", cycle["cycle_id"], volume,
            allow_real_prices=True, allow_volume_extension=True):
        pytest.fail("Revoked original grant")
