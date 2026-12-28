"""Development columns survive maintenance but cannot shadow an exact original."""
import json
import os
from collections import Counter
from pathlib import Path

import pytest
from cli_helpers import data_report
from test_etf_independent_history_preview import independent_fixture_days
from test_etf_price_admission import organize_for_reader
from test_v2_etf_basket_continuity import invented_basket_history
from test_v2_etf_builds import no_payload
from test_v2_etf_history import history, legacy_daily
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core.contracts.data import DateRange
from prajna_core.data import etf_handoff, etf_members
from prajna_core.data import etf_personal_dataset as datasets
from prajna_core.workspace.roots import resolve_workspace


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.usefixtures("isolated_market_roots")
def test_migrated_parent_precedes_development_columns(tmp_path, capsys, platform, transfers, monkeypatch):
    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    days = independent_fixture_days()
    six = ("510880", "513500", "511010", "518880", "511260", "513300")
    parent_symbols = (*six, "159985")
    invented_basket_history(transfers, listed=days[0])
    populate = transfers.amend

    def late_listing(packet):
        populate(packet)
        if item := packet["directory"].get("sz.159985"):
            item["rows"][0][2] = days[8]
            bars = packet["bars"]["sz.159985"]["rows"]
            bars[:] = [row for row in bars if row[0] >= days[8]]

    transfers.amend = late_listing

    def intake(symbols, name, *args):
        return history(ws, capsys, "--personal-research", "--symbols", *symbols, "--dataset", name,
                       *args, start=days[0], end=days[-1])

    def freeze(name):
        args = ("etf-dataset", "--name", name, "--warmup", "120", "--discovery-end", days[134])
        plan = data_report(ws, capsys, *args)
        data_report(ws, capsys, *args, "--confirm", plan["preview_id"])

    archive = etf_handoff.archive_pack_receipt

    def legacy_receipt(root, report):
        report.pop("member_indexes", None)
        return archive(root, report)

    with monkeypatch.context() as old:
        legacy_daily(old)
        old.setattr(etf_members, "publish", lambda *a, **kw: {})
        old.setattr(etf_handoff, "archive_pack_receipt", legacy_receipt)
        parent = intake(parent_symbols, "orchard", "--execute")["etf_handoff_version"]
    freeze("orchard")
    args = ("--independent-history", "--version", parent)
    plan = intake(six, "plum", "--preview", *args)
    intake(six, "plum", "--offline", *args, "--confirm-independent-history", plan["preview_id"])
    freeze("plum")
    organize_for_reader(roots, parent_symbols, monkeypatch, "orchard", days[0], days[-1])
    with datasets.open_price_portfolio(roots, "plum", preview=False) as view:
        short = view.for_scoring(days[128], days[134])
        assert short.portfolio_layout() == "frozen_columns"
        assert view.portfolio_layout() == "daily_partitions+frozen_columns"
        expected = [window.portfolio_projection() for window in (view, short)]
    intake(parent_symbols, "orchard", "--offline", "--organize-source", "--version", parent)
    lake = roots.data / "market_data"
    pins = etf_members.layout(roots.data, parent)
    indexes = {s: json.loads((lake / "etf_indexes" / p[:2] / p).read_bytes()) for s, p in pins.items()}
    # Explicit offline maintenance must not repoint an older Development commitment.
    link, = (lake / "etf_frozen_links").glob("*/*")
    saved = link.read_bytes()
    datasets.organize_named_history(roots, "orchard", parent_symbols, DateRange(days[0], days[-1]))
    assert link.read_bytes() == saved
    paths = {lake / "etf_members" / i["file"][:2] / (i["file"] + ".parquet"): i
             for s, i in indexes.items() if s in six}
    assert len(paths) == 6
    real_open, real_pread = os.open, os.pread
    seen, spans = Counter(), {}
    checked = []
    read_headers = etf_handoff._read_recorded_headers

    def headers(*args, **kwargs):
        checked.append(args[1]["plan_id"])
        return read_headers(*args, **kwargs)

    def guard(path, flags, *args, **kw):
        target = Path(path)
        assert target.parent.parent.name not in {"daily_parquet", "daily_sources", "daily_clocks"}
        if target.parent.parent.name == "etf_members":
            assert target in paths, "opened a superseded or unselected member"
            seen[target] += 1
        return real_open(path, flags, *args, **kw)

    def bounded(fd, size, offset):
        info = os.fstat(fd)
        remaining = spans[info.st_dev, info.st_ino]
        stop = offset + size
        while offset < stop:
            offset = remaining.pop(offset)
        assert offset == stop
        return real_pread(fd, size, stop - size)

    monkeypatch.setattr(os, "open", guard)
    monkeypatch.setattr(os, "pread", bounded)
    monkeypatch.setattr(etf_handoff, "_read_recorded_headers", headers)
    with datasets.open_price_portfolio(roots, "orchard", preview=True) as direct:
        assert direct.portfolio_layout() == "member_file"
    assert not seen
    for first, baseline in zip((0, 8), expected, strict=True):
        seen.clear()
        checked.clear()
        for path, index in paths.items():
            info = path.stat()
            allowed = {index["footer"]: index["size"]}
            for day in days[first:135]:
                for field in ("open", "close", "suspended", "available_at", "status_available_at"):
                    left, right, _ = index["locations"][day][field]
                    allowed[left] = right
            spans[info.st_dev, info.st_ino] = allowed
        with no_payload(monkeypatch), datasets.open_price_portfolio(roots, "plum", preview=False) as view:
            window = view.for_scoring(days[first + 120], days[134])
            assert window.portfolio_layout() == "member_file"
            assert not seen
            assert window.portfolio_projection(expected_layout="member_file") == baseline
            assert seen == Counter(paths.keys())
            assert all(not pending for pending in spans.values())
            assert len(checked) == 1
            with pytest.raises(ValueError):
                window.portfolio_projection(end=days[135])
    seen.clear()
    with no_payload(monkeypatch), datasets.open_price_portfolio(roots, "plum", preview=False) as view:
        assert view.portfolio_layout() == "member_file"
        read = datasets.read_build_manifest
        shared = datasets.shared_native_cycle_records

        def changed(lake):
            return [dict(r, coverage={}) if r.get("version_id") == parent else r for r in shared(lake)]

        with monkeypatch.context() as altered:
            altered.setattr(datasets, "shared_native_cycle_records", changed)
            with pytest.raises(ValueError, match="parent freeze"):
                view.portfolio_projection()
        with monkeypatch.context() as altered:
            altered.setattr(datasets, "read_build_manifest", lambda *a: dict(read(*a), source_id="f" * 64))
            with pytest.raises(ValueError, match="Build"):
                view.portfolio_projection()
        with pytest.raises(ValueError, match="layout changed"):
            view.portfolio_projection(expected_layout="frozen_columns")
        with pytest.raises(ValueError):
            view.portfolio_projection(symbols=["159985"])
        ref = view._source.original_parent.stored["plan"]["field_references"][0]
        version, receipt = ref["version_id"], ref["receipt_id"]
        for target in (lake / "daily_versions" / version[:2] / version,
                       lake / "pack_receipts" / receipt[:2] / receipt,
                       lake / "pack_receipts" / parent[:2] / parent,
                       lake / "etf_layout_links" / parent[:2] / parent,
                       lake / "etf_indexes" / pins[six[0]][:2] / pins[six[0]]):
            raw = target.read_bytes()
            try:
                target.write_bytes(b"x" * len(raw))
                with pytest.raises((ValueError, OSError)):
                    view.portfolio_layout()
            finally:
                target.write_bytes(raw)
        assert not seen
    data_report(ws, capsys, "etf-dataset", "--name", "orchard", "--withdraw-source")
    with pytest.raises(ValueError), datasets.open_price_portfolio(roots, "plum", preview=False):
        pytest.fail("opened a revoked original")
    assert not seen
    assert len(transfers) == 7
