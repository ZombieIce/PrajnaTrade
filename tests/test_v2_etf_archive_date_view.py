"""A logical research window reuses physical custody, never a clipped copy."""

import pytest
from test_v2_etf_history import END, FUNDS, START, history, legacy_daily
from test_v2_etf_history import transfers as transfers

from prajna_core.data.market_versions import read_pack_receipt

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_prajnadata_reuses_full_archive_for_narrower_dates(tmp_path, capsys, transfers):
    original = history(tmp_path, capsys, "--execute", "--personal-research")
    lake = tmp_path / "PrajnaData"
    physical = read_pack_receipt(lake, original["etf_handoff_version"])
    native = lake / "market_data"
    objects = {group: sorted((native / group).glob("*/*")) for group in ("daily_versions", "daily_sources", "daily_parquet")}
    assert all(objects.values())
    narrow = history(tmp_path, capsys, "--execute", "--personal-research", end=START)
    assert narrow["requests"] == 0 and len(transfers) == 3
    assert narrow["exchange_sessions"] == [START]
    assert all(narrow["securities"][s]["last_quote"] == START for s in FUNDS)
    view = read_pack_receipt(lake, narrow["etf_handoff_version"])
    assert view["plan"]["versions"] == physical["plan"]["versions"]
    assert view["plan"]["field_references"] == physical["plan"]["field_references"]
    assert view["plan"]["interval"] == {"start": START, "end": START}
    assert all(shard["interval"] == {"start": START, "end": END} for shard in view["shards"])
    assert {group: sorted((native / group).glob("*/*")) for group in objects} == objects
    assert history(tmp_path, capsys, "--offline", "--personal-research", end=START) == narrow


@pytest.mark.parametrize("member", [False, True], ids=("daily", "member"))
def test_discovery_on_crossing_shard_opens_only_scoped_development_objects(tmp_path, capsys, transfers, monkeypatch, member):
    from cli_helpers import data_report
    from test_v2_factor_fixed import record_workspace

    from prajna_core.data import etf_handoff, etf_members, etf_research_builds

    def add_later_session(packet):
        packet["calendar"]["rows"].append(["2024-05-01", "1"])
        for table in packet["bars"].values():
            table["rows"].append(["2024-05-01", *table["rows"][-1][1:]])

    record_workspace(tmp_path)
    transfers.amend = add_later_session
    with monkeypatch.context() as writer:
        if not member:
            legacy_daily(writer)
        history(tmp_path, capsys, "--execute", "--personal-research", end="2024-05-01")
        logical = history(tmp_path, capsys, "--execute", "--personal-research")
    raw_dates = []
    native_read = etf_research_builds.read_native_etf_partition
    member_read = etf_members._read_member
    opened = []

    def bounded_member(data, report, symbol, requested, check):
        assert member and set(requested) == {START}
        assert requested[START] == {"open", "close", "suspended", "available_at", "status_available_at"}
        opened.append(symbol)
        raw_dates.extend(requested)
        return member_read(data, report, symbol, requested, check)

    monkeypatch.setattr(etf_members, "_read_member", bounded_member)

    def bounded_read(root, version, day, *args, **kwargs):
        assert not member and day == START, "Validation or outside logical bounds"
        raw_dates.append(day)
        return native_read(root, version, day, *args, **kwargs)

    monkeypatch.setattr(etf_research_builds, "read_native_etf_partition", bounded_read)
    monkeypatch.setattr(etf_handoff, "_verified_rows", lambda *a: pytest.fail("Research opened whole native pack"))
    scope = ("--symbols", *FUNDS, "--fields", "etf_close", "etf_open", "suspended",
             "--start", START, "--end", END, "--as-of", END + "T15:31:00+08:00")
    grant = data_report(tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", logical["etf_handoff_version"],
                        "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                        "--expires-at", "2099-01-01T00:00:00+08:00")["grant_id"]
    permission = ("--research-grant", grant)
    build = data_report(tmp_path, capsys, "build-daily", "--cycle-reference", *permission, *scope)
    cycle = data_report(tmp_path, capsys, "cycle-daily", "--name", "funds", "--build", build["build_id"], *permission)
    assert raw_dates == []
    view = data_report(tmp_path, capsys, "project-daily", "--name", "funds", "--cycle", cycle["cycle_id"], *permission)
    assert view["dev_calendar"] == [START] and set(raw_dates) == {START}
    assert sorted(opened) == (sorted(FUNDS) if member else [])
    assert len(transfers) == 3


def test_bad_native_object_outside_view_is_not_ignored_or_fetched(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data.market_versions import read_daily_version_header

    with monkeypatch.context() as writer:
        legacy_daily(writer)
        original = history(tmp_path, capsys, "--execute", "--personal-research")
    lake = tmp_path / "PrajnaData"
    shard = read_pack_receipt(lake, original["etf_handoff_version"])["shards"][0]
    version = shard["version_id"]
    manifest = read_daily_version_header(lake, version)
    daily = next(p for p in manifest["partitions"] if p["date"] == END and p["table"] == "daily")
    key = daily["sha256"]
    (lake / "market_data" / "daily_parquet" / key[:2] / key).write_bytes(b"corrupted test fixture")
    result = history(tmp_path, capsys, "--execute", "--personal-research", end=START, code=2)
    assert all(s in result["error"] for s in (next(iter(shard["securities"])), version, START, END))
    assert len(transfers) == 3
