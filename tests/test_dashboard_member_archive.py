"""Ordinary sample only. Invented SDK prices and marks under a real-shaped Data freeze."""
import json
import os
from collections import Counter

import pytest
from cli_helpers import data_report
from test_v2_etf_basket_continuity import invented_basket_history
from test_v2_etf_history import history
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core.adapters import legacy_v1
from prajna_core.data import dashboard_quotes, etf_members, market_objects, market_versions
from prajna_core.factor import cli as factor
from prajna_core.shadow import cli, dashboard
from prajna_core.shadow.dashboard_replay import observation_allocations


def publish_old(publish, end, monkeypatch):
    from test_v2_etf_history import legacy_daily

    from prajna_core.data import etf_handoff

    archive = etf_handoff.archive_pack_receipt

    def old_receipt(root, row):
        row.pop("member_indexes", None)
        return archive(root, row)

    with monkeypatch.context() as old:
        legacy_daily(old)
        old.setattr(etf_members, "publish", lambda *a, **kw: {})
        old.setattr(etf_handoff, "archive_pack_receipt", old_receipt)
        return publish(end)


@pytest.mark.usefixtures("isolated_market_roots")
@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.parametrize("migrated", [False, True], ids=["new", "converted"])
def test_sample_reads_only_signed_closes_and_continues(tmp_path, capsys, transfers, platform, monkeypatch, request, migrated):
    ws, journal = tmp_path / "managed", tmp_path / "sample"
    journal.mkdir(mode=0o700)
    assert initialize(ws, platform).returncode == 0
    symbols = observation_allocations()[0]["symbols"]
    start = "2026-11-20"
    invented_basket_history(transfers, listed=start)

    def publish(end):
        return history(ws, capsys, "--execute", "--dataset", "watch", "--personal-research",
                       "--symbols", *symbols, start=start, end=end)

    first = publish_old(publish, "2026-11-27", monkeypatch) if migrated else publish("2026-11-27")
    version = first["etf_handoff_version"]
    opts = ("etf-dataset", "--name", "watch", "--warmup", "2", "--explore")
    preview = data_report(ws, capsys, *opts)
    frozen = data_report(ws, capsys, *opts, "--confirm", preview["preview_id"])
    assert frozen["source_version_id"] == version
    if migrated:
        result = history(ws, capsys, "--offline", "--organize-source", "--version", version,
                         "--dataset", "watch", "--personal-research", "--symbols", *symbols,
                         start=start, end="2026-11-27")
        assert result["etf_handoff_version"] == version and result["requests"] == 0
    calls, opens, seen = [], [], []
    read = etf_members._read_member

    stats, summary = Counter(), {}
    checked, pinned = legacy_v1.checked_bytes, market_objects.read_pinned_market_object

    def count_bytes(path, pin, group):
        body = checked(path, pin, group)
        stats[group] += 1
        stats[group + "_bytes"] += len(body)
        return body

    def count_pin(lake, group, key, pin):
        body = pinned(lake, group, key, pin)
        stats[group] += 1
        stats[group + "_bytes"] += len(body)
        return body

    def finish(stage):
        summary[stage] = dict(stats)
        stats.clear()

    def observe(data, report, symbol, requested, check, *, bindings=None):
        opens.append((symbol, sorted(requested), set.union(*requested.values())))
        lake = market_objects.market_lake(data)
        idx = json.loads(checked(market_objects.market_object(
            lake, market_objects.market_key("etf_indexes", report["member_indexes"][symbol])),
            report["member_indexes"][symbol], "etf_indexes"))
        pending = {(a, b) for day, fields in requested.items()
                   for name in fields for a, b, _ in [idx["locations"][day][name]]}
        original = os.pread

        def trace(fd, size, offset):
            if not reads:
                assert offset == idx["footer"] and size == idx["size"] - offset
                stats["footer_bytes"] += size
                stats["member_opens"] += 1
            else:
                cursor = offset
                while cursor < offset + size:
                    span, = [p for p in pending if p[0] == cursor]
                    pending.remove(span)
                    cursor = span[1]
                assert cursor == offset + size
                stats["body_ranges"] += 1
                stats["body_bytes"] += size
            reads.append(size)
            return original(fd, size, offset)

        reads = []
        with monkeypatch.context() as local:
            local.setattr(os, "pread", trace)
            rows = read(data, report, symbol, requested, check, bindings=bindings)
        assert not pending
        return rows

    monkeypatch.setattr(legacy_v1, "checked_bytes", count_bytes)
    monkeypatch.setattr(market_objects, "read_pinned_market_object", count_pin)
    monkeypatch.setattr(etf_members, "read_pinned_market_object", count_pin)
    monkeypatch.setattr(etf_members, "_read_member", observe)
    monkeypatch.setattr(market_versions, "_partition_rows", lambda *a, **kw: pytest.fail("daily read"))
    for family in ("etf_momentum", "etf_price_volume"):
        result = factor.main(["research-etf-multi", "--workspace", str(ws), "--factor", family,
                              "--parameters-list", '[{"days":1},{"days":2}]', "--symbols", *symbols[:2],
                              "--personal-research", "--dataset", "watch", "--score-start", "2026-11-25",
                              "--compare", "--execute"])
        out = capsys.readouterr().out
        if migrated and family == "etf_price_volume":
            assert result == 2 and not opens
            continue
        assert result == 0, out
        comparison = json.loads(out)
        assert comparison["comparison"]["version_id"] == version and len(comparison["reports"]) == 2
        assert len(opens) == 2 and all(("volume" in fields) == (family == "etf_price_volume") for _, _, fields in opens)
        finish(family)
        opens.clear()

    def quotes(self, ids):
        calls.append(sorted(ids))
        return {s: {"at": "2026-11-30T10:00:00+08:00", "price": 9.1, "status": "ok"} for s in ids}

    monkeypatch.setattr(dashboard_quotes.QuoteBook, "refresh", quotes)
    monkeypatch.setattr(dashboard, "_serve", lambda rows, book, **kw: seen.append(book))

    def launch():
        code = cli.main(["dashboard", "--tracking", "--serve", "--workspace", str(ws), "--follow-published",
                         "--price-sample", str(journal), "--dataset", "watch"])
        log = capsys.readouterr()
        assert code == 0, log.err + log.out
        return seen[-1]

    def check_days(days):
        assert sorted(s for s, _, _ in opens) == sorted(symbols)
        assert all(d == days and fields == {"close", "suspended", "available_at", "status_available_at"}
                   for _, d, fields in opens)
        opens.clear()

    account = launch()
    before = account.refresh(symbols)
    days = ["2026-11-20", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"]
    check_days(days)
    assert len(before["pair"]["curve"]) == 6 and not before["pair"]["blocked"]
    finish("first")
    assert account.refresh(symbols) == before and not opens
    assert not stats["etf_indexes"]
    finish("repeat")
    def weekend_only(packet):
        packet.clear()
        packet["calendar"] = {"error_code": "0", "fields": ["calendar_date", "is_trading_day"],
                              "rows": [["2026-11-28", "0"], ["2026-11-29", "0"]]}

    transfers.amend = weekend_only
    weekend = publish("2026-11-29")
    invented_basket_history(transfers, listed=start)
    assert weekend["etf_handoff_version"] != version
    finish("publish_closed")
    assert account.refresh(symbols) == before and not opens
    finish("closed")
    count = len(transfers)
    updated = publish("2026-12-01")
    assert updated["etf_handoff_version"] != version
    assert all((a, b) == ("2026-11-30", "2026-12-01") for a, b, _ in transfers[count:])
    finish("publish")
    resumed = account.refresh(symbols)
    check_days(["2026-11-30"])
    assert [point["date"] for point in resumed["pair"]["curve"]] == [*days, "2026-11-30"]
    assert not resumed["pair"]["trades"] and not resumed["pair"]["backtest_trades"]
    assert all(p["tracking"] == p["backtest"] for p in resumed["pair"]["curve"])
    head = account.head
    finish("append")
    restarted = launch()
    assert restarted.refresh(symbols) == resumed
    check_days(["2026-11-30"])
    finish("restart")
    assert restarted.head == head and restarted.refresh(symbols) == resumed and not opens
    assert not stats["etf_indexes"]
    finish("repeat_after_restart")
    request.node.user_properties.append(("read_counts", json.dumps(summary, sort_keys=True)))
    assert calls == [sorted(symbols)] * 6
    withdrawn = []

    def withdraw_while_waiting(book, ids):
        data_report(ws, capsys, "etf-dataset", "--name", "watch", "--source-version", version, "--withdraw-source")
        withdrawn.append(version)
        return quotes(book, ids)

    monkeypatch.setattr(dashboard_quotes.QuoteBook, "refresh", withdraw_while_waiting)
    with pytest.raises(ValueError):
        restarted.refresh(symbols)
    assert withdrawn == [version] and restarted.ledger.days()[1] == head and not opens
    with pytest.raises(ValueError):
        restarted.refresh(symbols)
    assert withdrawn == [version] and restarted.head == head and not opens


@pytest.mark.usefixtures("isolated_market_roots")
@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.parametrize("old_append", [True, False])
def test_sample_append_keeps_prelisting_calendar_outside_the_price_window(
    tmp_path, capsys, transfers, platform, monkeypatch, old_append,
):
    from prajna_core.data.etf_personal_dataset import open_sample_history
    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    symbols = ["511260", "518880"]
    invented_basket_history(transfers, listed="2026-11-20")

    def publish(end):
        return history(ws, capsys, "--execute", "--dataset", "listed", "--personal-research",
                       "--symbols", *symbols, start="2026-11-19", end=end)

    if old_append:
        initial = publish_old(publish, "2026-11-27", monkeypatch)
    else:
        publish("2026-11-27")
    opts = ("etf-dataset", "--name", "listed", "--warmup", "2", "--explore")
    preview = data_report(ws, capsys, *opts)
    assert preview["warmup"]["start"] == "2026-11-20"
    frozen = data_report(ws, capsys, *opts, "--confirm", preview["preview_id"])
    if old_append:
        extension = publish_old(publish, "2026-12-01", monkeypatch)
        from dataclasses import replace

        from prajna_core.data import etf_personal_dataset as personal

        count = len(transfers)
        load_source = personal._load_source

        def changed(*args, **kw):
            source = load_source(*args, **kw)
            if source.body["source_version_id"] == extension["etf_handoff_version"]:
                plan = {**source.stored["plan"], "field_references": []}
                return replace(source, stored={**source.stored, "plan": plan})
            return source

        with monkeypatch.context() as altered:
            altered.setattr(personal, "_load_source", changed)
            history(ws, capsys, "--offline", "--personal-research", "--organize-source",
                    "--dataset", "listed", "--symbols", *symbols, "--version", extension["etf_handoff_version"],
                    start="2026-11-19", end="2026-12-01", code=2)
            assert not list((ws / "PrajnaData/market_data/etf_layout_links").glob("*/*"))
        for packet, end in [(initial, "2026-11-27"), (extension, "2026-12-01")]:
            result = history(ws, capsys, "--offline", "--personal-research", "--organize-source",
                             "--dataset", "listed", "--symbols", *symbols, "--version", packet["etf_handoff_version"],
                             start="2026-11-19", end=end)
            assert result["requests"] == 0 and result["etf_handoff_version"] == packet["etf_handoff_version"]
        assert len(transfers) == count
        assert result["sample_origin_dataset_id"] == frozen["dataset_id"] and "dataset_id" not in result
        monkeypatch.setattr(market_versions, "_partition_rows", lambda *a, **kw: pytest.fail("daily read"))
    else:
        publish("2026-12-01")
    with open_sample_history(resolve_workspace(ws), "listed", symbols) as (_, _, ranges, check, read):
        (first, days), (second, extension) = ranges
        assert days[0] == "2026-11-20" and extension == ("2026-11-30",)
        for item, forbidden in [(first, "2026-11-19"), (second, "2026-12-01")]:
            with pytest.raises(ValueError, match="Unapproved ETF sample session"):
                read(item, [forbidden], check)
        assert len(read(second, extension, check)) == 2 * len(symbols)
