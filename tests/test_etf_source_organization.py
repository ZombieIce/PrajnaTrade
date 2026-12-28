"""Full-archive maintenance uses only invented inputs. No research grant is added."""

import json
import os
from contextlib import contextmanager
from pathlib import Path

import pyarrow.parquet as pq
import pytest
from cli_helpers import data_report
from test_personal_etf_shared_cut import CUT, END
from test_v2_etf_basket_continuity import START, invented_basket_history
from test_v2_etf_history import history, legacy_daily
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core.data import etf_handoff, etf_members
from prajna_core.data.etf_personal_dataset import open_personal_discovery
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_exact_originals_reuse_complete_members(tmp_path, capsys, transfers, platform, monkeypatch):
    ws = tmp_path / "ws"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    lake = roots.data / "market_data"
    invented_basket_history(transfers)
    generate = transfers.amend

    def with_halt(packet):
        generate(packet)
        if item := packet["bars"].get("sh.511260"):
            item["rows"][5][2:] = ["", "", "", "", "9", "0", "0", "3", "0"]

    transfers.amend = with_halt
    names = {"wide": ["511260", "513300", "518880"], "narrow": ["511260", "518880"]}
    versions, before = {}, {}

    def intake(name, *mode, code=0):
        return history(ws, capsys, *mode, "--dataset", name, "--personal-research", "--symbols",
                       *names[name], start=START, end=END, code=code)

    def legacy_receipt(root, report):
        report.pop("member_indexes", None)
        return archive(root, report)

    archive = etf_handoff.archive_pack_receipt
    with monkeypatch.context() as old:
        legacy_daily(old)
        old.setattr(etf_members, "publish", lambda *a, **kw: {})
        old.setattr(etf_handoff, "archive_pack_receipt", legacy_receipt)
        for name in names:
            versions[name] = intake(name, "--execute")["etf_handoff_version"]

    for name in names:
        args = ("etf-dataset", "--name", name, "--warmup", "2", "--discovery-end", CUT)
        plan = data_report(ws, capsys, *args)
        data_report(ws, capsys, *args, "--confirm", plan["preview_id"])
        with open_personal_discovery(roots, name) as view:
            assert view.portfolio_layout() == "daily_partitions"
            before[name] = view.portfolio_projection()

    def organize(name, *, version=None, code=0):
        return intake(name, "--offline", "--organize-source", "--version", version or versions[name], code=code)

    def backup_and_restore(tag):
        backup, restored = tmp_path / (tag + "-backup"), tmp_path / (tag + "-restored")
        snapshot = data_report(ws, capsys, "storage", "backup", "--to", backup)
        # The isolated recovery root cannot inherit the live workspace's grants.
        recovery = tmp_path / (tag + "-recovery")
        recovery.mkdir()
        info = data_report(recovery, capsys, "storage", "restore", "--from", backup,
                           "--data-root", restored, "--sha256", snapshot["snapshot_sha256"])
        assert info["workspace_changed"] is False and info["snapshot_sha256"] == snapshot["snapshot_sha256"]
        assert not (restored / ".prajna").exists()
        for group in ("daily_cycles", "daily_builds", "pack_receipts", "etf_layout_commits", "etf_layout_links"):
            for path in (lake / group).rglob("*"):
                if path.is_file():
                    assert (restored / "market_data" / path.relative_to(lake)).read_bytes() == path.read_bytes()
        return restored

    old_root = backup_and_restore("old")
    for pattern in ("daily_cycles/native-etf/personal-*.pin", "daily_builds/*/*"):
        original = next(lake.glob(pattern))
        lost = original.rename(tmp_path / "unavailable")
        data_report(ws, capsys, "storage", "space", code=2)
        lost.rename(original)
    assert not list((lake / "etf_members").glob("*/*"))
    archive_object = etf_members._archive

    def interrupt(root, key, raw):
        if key.startswith("etf_layout_links/"):
            raise OSError("interrupted before switch")
        archive_object(root, key, raw)

    with monkeypatch.context() as failed:
        failed.setattr(etf_members, "_archive", interrupt)
        organize("wide", code=2)
    assert etf_members.layout(roots.data, versions["wide"]) is None
    staged = {p: p.stat().st_mtime_ns for p in (lake / "etf_members").glob("*/*")}
    assert len(staged) == 3
    rename = Path.rename

    def interrupt_commit(path, target):
        if path.name.endswith(".pending") and path.parent.parent.name == "etf_layout_links":
            raise OSError("interrupted before activating link")
        return rename(path, target)

    with monkeypatch.context() as failed:
        failed.setattr(Path, "rename", interrupt_commit)
        organize("wide", code=2)
    assert etf_members.layout(roots.data, versions["wide"]) is None
    assert not (lake / "etf_layout_links" / versions["wide"][:2] / versions["wide"]).exists()
    with open_personal_discovery(roots, "wide") as view:
        assert view.portfolio_projection() == before["wide"]
    result = organize("wide")
    assert all(p.stat().st_mtime_ns == recorded for p, recorded in staged.items())
    assert result["requests"] == 0 and result["etf_handoff_version"] == versions["wide"]
    pins = etf_members.layout(roots.data, versions["wide"])
    assert set(pins) == set(names["wide"])
    for pin in pins.values():
        index = json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes())
        assert max(index["locations"]) == END
    verify_rows(lake, pins)
    stamps = {p: p.stat().st_mtime_ns for group in ("etf_members", "etf_indexes")
              for p in (lake / group).glob("*/*")}
    monkeypatch.setattr(etf_members, "_encode", lambda *_a, **_kw: pytest.fail("duplicate encoding"))
    assert organize("narrow", version=versions["wide"], code=2)["status"] == "error"
    assert etf_members.layout(roots.data, versions["narrow"]) is None
    for name in names:
        assert organize(name)["etf_handoff_version"] == versions[name]
        assert etf_members.layout(roots.data, versions[name]) == {s: pins[s] for s in names[name]}
        with open_personal_discovery(roots, name) as view:
            assert view.portfolio_layout() == "member_file"
            assert view.portfolio_projection() == before[name]
    assert stamps == {p: p.stat().st_mtime_ns for group in ("etf_members", "etf_indexes")
                      for p in (lake / group).glob("*/*")}
    assert len(transfers) == 3
    from prajna_core.data import market_versions

    def no_partition(*args, **kw):
        pytest.fail("legacy body read after archive migration")

    key = versions["wide"]
    link = lake / "etf_layout_links" / key[:2] / key
    with monkeypatch.context() as scoped:
        scoped.setattr(market_versions, "_partition_rows", no_partition)
        with open_personal_discovery(roots, "wide") as view:
            assert view.observations() == before["wide"]
        from prajna_core.data.etf_personal_dataset import (
            open_personal_validation_reference,
            read_personal_validation_projection,
        )
        from prajna_core.governance import named_authority_reader

        with open_personal_validation_reference(roots, "wide", version_id=result["dataset_id"]) as (ref, check):
            check()
        binding = dict(reference=ref, warmup=ref["development"][-2:], validation=ref["validation"],
                       candidate_digest="1" * 64, authorization_id="sample", operator="example",
                       mode="personal_validation", data_kind=ref["data_kind"])
        scoped.setattr(named_authority_reader, "reserved_named_binding", lambda *args: binding)
        with read_personal_validation_projection(roots, object()) as (projection, check):
            check()
            assert projection["dev_calendar"] == ref["validation"]
            assert {r["session"] for r in projection["observations"]} == set(binding["warmup"] + ref["validation"])
        pread, reads = os.pread, []

        def lose_link(fd, size, offset):
            reads.append((offset, size))
            part = pread(fd, size, offset)
            if len(reads) == 1:
                assert size + offset == os.fstat(fd).st_size
                link.rename(tmp_path / "during-read")
            return part

        scoped.setattr(os, "pread", lose_link)
        with pytest.raises(ValueError, match="committed|source layout"):
            with read_personal_validation_projection(roots, object()):
                pytest.fail("missing link after footer allowed publication")
        assert len(reads) == 1
        (tmp_path / "during-read").rename(link)
    restored = backup_and_restore("new")
    assert etf_members.layout(restored, versions["wide"]) == pins
    assert etf_members.layout(old_root, versions["wide"]) is None
    commit = lake / "etf_layout_commits" / key[:2] / key
    actual = commit.rename(tmp_path / "lost-commit")
    with monkeypatch.context() as lost:
        lost.setattr(market_versions, "_partition_rows", no_partition)
        lost.setattr(named_authority_reader, "reserved_named_binding", lambda *args: binding)
        with pytest.raises(ValueError, match="commit"):
            with open_personal_discovery(roots, "wide") as view:
                view.observations()
        with pytest.raises(ValueError, match="commit"):
            with read_personal_validation_projection(roots, object()):
                pytest.fail("missing migration commitment")
    assert organize("wide") == result and commit.read_bytes() == actual.read_bytes()
    target = link.read_bytes()
    active = json.loads((lake / "etf_layouts" / target.decode()[:2] / target.decode()).read_bytes())
    assert active["schema"] == "etf_member_layout_v1" and active["commit_required"] is True
    link.rename(tmp_path / "lost-link")
    with pytest.raises(ValueError, match="committed"):
        with open_personal_discovery(roots, "wide") as view:
            view.portfolio_projection()
    assert organize("wide") == result and link.read_bytes() == target
    link.write_bytes(b"0" * 64)
    data_report(ws, capsys, "storage", "space", code=2)
    organize("wide", code=2)
    assert link.read_bytes() == b"0" * 64


def verify_rows(lake, pins):
    old, seen = {}, set()
    for path in (lake / "daily_versions").glob("*/*"):
        version = json.loads(path.read_bytes())
        units = version["units"]
        for field in ("open", "high", "low", "close", "previous_close"):
            assert units["etf_" + field] == "CNY/unit"
        assert units["etf_amount"] == "CNY" and units["etf_volume"] == "units"
        for part in version["partitions"]:
            if part["table"] in ("daily", "status"):
                key = part["sha256"]
                for row in pq.ParquetFile(lake / "daily_parquet" / key[:2] / key).read().to_pylist():
                    old.setdefault((row["symbol"], row["date"]), {})[part["table"]] = row
    fields = ("open", "high", "low", "close", "previous_close", "volume", "amount", "available_at")
    halts = 0
    for symbol, pin in pins.items():
        key = json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes())["file"]
        for row in pq.ParquetFile(lake / "etf_members" / key[:2] / (key + ".parquet")).read().to_pylist():
            identity = symbol, row["session"]
            assert identity not in seen and row["symbol"] == symbol
            seen.add(identity)
            pair = old[identity]
            assert row["suspended"] == pair["status"]["suspended"]
            assert row["status_available_at"] == pair["status"]["available_at"]
            for field in fields:
                expected = pair.get("daily", {}).get(field)
                assert type(row[field]) is type(expected) and row[field] == expected
            if row["suspended"]:
                halts += 1
                assert all(row[field] is None for field in fields)
            else:
                assert all(row[field] is not None for field in fields)
    assert seen == old.keys() and halts == 1


def test_legacy_organize_checks_before_writer(tmp_path, monkeypatch):
    from prajna_core.adapters import legacy_v1

    (tmp_path / "market_data").mkdir(mode=0o700)
    held = False

    @contextmanager
    def writer(lake):
        nonlocal held
        assert not held, "recursive exclusive lock"
        held = True
        try:
            yield
        finally:
            held = False

    def checkpoint():
        with writer(tmp_path):
            raise ValueError("authorization withdrawn")

    monkeypatch.setattr(legacy_v1, "writer_lock", writer)
    with pytest.raises(ValueError, match="authorization withdrawn"):
        etf_members.organize(tmp_path, "a" * 64, {}, checkpoint)
