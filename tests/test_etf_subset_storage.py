"""Short synthetic frozen-parent storage compatibility, no strategy runs."""
import json
import os
from datetime import UTC, datetime

import pytest
from cli_helpers import data_report
from test_personal_etf_shared_cut import CUT, END
from test_v2_etf_basket_continuity import START, invented_basket_history
from test_v2_etf_builds import no_payload
from test_v2_etf_history import history, legacy_daily
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core.data import market_versions as mv
from prajna_core.data.etf_personal_dataset import open_personal_discovery
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.parametrize("storage", ["single", "mixed", "daily"])
def test_frozen_subset_storage(tmp_path, capsys, platform, transfers, monkeypatch, storage):
    ws = tmp_path / "ws"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    invented_basket_history(transfers)
    symbols = ("511260", "513300", "518880")

    def intake(*args, code=0):
        return history(ws, capsys, "--personal-research", *args, start=START, end=END, code=code)

    if storage == "mixed":
        with monkeypatch.context() as old_writer:
            legacy_daily(old_writer)
            intake("--execute", "--dataset", "seed", "--symbols", symbols[0])
    if storage == "daily":
        legacy_daily(monkeypatch)
    parent = intake("--execute", "--dataset", "parent", "--symbols", *symbols)["etf_handoff_version"]
    report = mv.read_pack_receipt(roots.data, parent)
    headers = [mv.read_daily_version_header(roots.data, v) for v in report["plan"]["versions"]]
    assert sum(map(mv.member_source, headers)) == {"single": 3, "mixed": 2, "daily": 0}[storage]

    def freeze(name):
        opts = ("etf-dataset", "--name", name, "--warmup", "2", "--discovery-end", CUT)
        preview = data_report(ws, capsys, *opts)
        return data_report(ws, capsys, *opts, "--confirm", preview["preview_id"])

    original = freeze("parent")
    lake = roots.data / "market_data"

    def objects():
        return {p: (p.stat().st_ino, p.stat().st_mtime_ns) for group in
                ("daily_parquet", "etf_members", "etf_indexes", "daily_sources")
                for p in (lake / group).glob("*/*")}

    before = objects()
    # A bound original (including one with mixed historical shards) is verified in place.
    with monkeypatch.context() as already:
        from prajna_core.data import etf_members

        already.setattr(etf_members, "_encode", lambda *a, **kw: pytest.fail("rewrote an existing member"))
        organized = intake("--offline", "--organize-source", "--dataset", "parent", "--version", parent,
                           "--symbols", *symbols)
        assert organized["etf_handoff_version"] == parent and organized["requests"] == 0
    assert objects() == before

    def subset(name, selected, code=0):
        return intake("--offline", "--dataset", name, "--version", parent, "--symbols", *selected, code=code)

    with no_payload(monkeypatch):
        for name, selected in (("second", symbols[1:2]), ("first", symbols[:1]), ("pair", symbols[:2])):
            child = subset(name, selected)
            assert child["requests"] == 0 and subset(name, selected) == child
            receipt = mv.read_pack_receipt(roots.data, child["etf_handoff_version"])
            assert receipt["plan"]["date_view"]["parents"] == [parent]
            assert "member_indexes" not in receipt
            frozen = freeze(name)
            assert all(frozen[k] == original[k] for k in ("warmup", "development"))
            with open_personal_discovery(roots, name, version_id=frozen["dataset_id"]) as view:
                cells = view.member_observations(fields=["etf_close"])
                assert {row["symbol"] for row in cells} == set(selected)
                assert all(row["value"] == "9" and row["session"] <= CUT for row in cells)
    assert objects() == before and len(transfers) == 3
    assert mv.read_pack_receipt(roots.data, parent) == report

    assert data_report(ws, capsys, "storage", "space")["status"] == "completed"
    if storage != "daily":

        pin = report["member_indexes"][symbols[1]]
        index_path = lake / "etf_indexes" / pin[:2] / pin
        index = json.loads(index_path.read_bytes())
        member = lake / etf_members._file(index)
        for path in (member, index_path):
            saved = tmp_path / "withheld"
            path.rename(saved)
            try:
                missing = subset("absent", symbols[1:2], code=2)
                assert "restore the original archive" in missing["error"]
            finally:
                saved.rename(path)
        offsets = index["locations"]
        allowed = [(a, b) for d, fields in offsets.items() if d <= CUT
                   for field, (a, b, _) in fields.items()
                   if field in {"open", "close", "suspended", "available_at", "status_available_at"}]
        reads = []
        pread = os.pread

        def trace(fd, size, offset):
            assert os.fstat(fd).st_ino == member.stat().st_ino
            reads.append((offset, offset + size))
            return pread(fd, size, offset)

        with monkeypatch.context() as scoped:
            scoped.setattr(os, "pread", trace)
            subset("second", symbols[1:2])
        assert reads.pop(0) == (index["footer"], index["size"])
        assert reads
        remaining = sorted(allowed)
        for start, stop in reads:
            while start < stop:
                a, b = remaining.pop(0)
                assert a == start
                start = b
            assert start == stop
        assert not remaining

        from prajna_core.data import etf_personal_dataset as datasets

        check = datasets.require_current_evidence
        seen = []

        def expire_after_footer(fd, size, offset):
            assert not seen
            seen.append(offset)
            return pread(fd, size, offset)

        def registrations():
            return (set((lake / "pack_receipts").glob("*/*")),
                    set((roots.state_path.parent / "etf-datasets").glob("source-*.json")))

        recorded = registrations()
        with monkeypatch.context() as expired:
            expired.setattr(os, "pread", expire_after_footer)
            expired.setattr(datasets, "require_current_evidence",
                            lambda deadline: check(datetime(2000, 1, 1, tzinfo=UTC) if seen else deadline))
            denied = subset("expired", symbols[1:2], code=2)
        assert denied["status"] == "error"
        assert denied["error"] == "ETF evidence permission revoked or expired"
        assert registrations() == recorded
        assert seen == [index["footer"]]

        if storage == "mixed":
            legacy = next(header for header in headers if not mv.member_source(header))
            key = next(part["sha256"] for part in legacy["partitions"]
                       if part["date"] == CUT and part["table"] == "daily")
            daily = lake / "daily_parquet" / key[:2] / key
            saved = tmp_path / "legacy"
            daily.rename(saved)
            try:
                missing = subset("no-legacy", symbols[:2], code=2)
                assert "restore the original archive" in missing["error"]
                subset("second", symbols[1:2])
            finally:
                saved.rename(daily)

        with member.open("r+b") as stream:
            offset = offsets[CUT]["close"][0]
            stream.seek(offset)
            byte = stream.read(1)
            stream.seek(offset)
            stream.write(bytes([byte[0] ^ 1]))
        damaged = subset("damaged", symbols[1:2], code=2)
        assert "restore the original archive" in damaged["error"]
        assert registrations() == recorded
        subset("second", symbols[1:2], code=2)
        with member.open("r+b") as stream:
            stream.seek(offset)
            stream.write(byte)
        data_report(ws, capsys, "etf-dataset", "--name", "parent", "--withdraw-source")
        subset("revoked", symbols[1:2], code=2)
        assert len(transfers) == 3

def test_unknown_storage_is_not_a_legacy_partition():
    with pytest.raises(ValueError, match="Invalid ETF member storage scope"):
        mv.member_source({"etf_storage": "unknown"})
