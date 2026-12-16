"""Offline fault injection at the SDK boundary. Not evidence of real transfers or rights."""

import json

import pytest
from cli_helpers import data_report, repo_root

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
        report.update(requests=1 if set(packet) == {"calendar"} else 1 + len(plan["codes"]) * 2, attempts=1)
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
    assert len(facts) == 2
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
    assert len(affected) == 2 and all(cell["historical"]["grade"] is None for cell in affected)
    assert all(cell["historical"]["reason"] == "amount_volume_inconsistent" for cell in affected)
    replay = history(tmp_path, capsys, "--offline", "--personal-research", code=3)
    assert replay == {**result, "requests": 0, "transfers": []} and len(transfers) == 3


def test_short_cross_year_interval_does_not_strand_a_closed_shard(tmp_path, capsys):
    result = history(tmp_path, capsys, "--preview", start="2022-12-31", end="2023-01-03")
    assert result["missing_intervals"] == [{"symbols": [fund], "start": "2022-12-31", "end": "2023-01-03"}
                                           for fund in FUNDS]


@pytest.mark.parametrize("fault", ["gap", "quarantine", "zero_repair"])
def test_authorized_cycle_repaired_and_quarantined_inputs_and_same_owner_overlap(tmp_path, capsys, transfers, fault):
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
