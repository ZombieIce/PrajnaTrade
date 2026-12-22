"""Candidate writer under test only. Real CLI, invented SDK, no customer archives."""

import json
import os

import pytest
from cli_helpers import data_report
from test_v2_etf_history import END, START, history
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import platform as platform

from prajna_core.data import market_versions
from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
ARGS = ("--personal-research", "--symbols", "511260", "518880")


def independent(monkeypatch):
    monkeypatch.setattr(market_versions, "WRITE_MEMBER_ONLY", True)
    monkeypatch.setattr(market_versions, "WRITE_CONTIGUOUS_MEMBERS", os.getenv("PRAJNA_TEST_LAYOUT430") == "1")


def assert_independent(root, version):
    release = read_pack_receipt(root, version)
    assert set(release["member_indexes"]) == {"511260", "518880"}
    if market_versions.WRITE_CONTIGUOUS_MEMBERS:
        for pin in release["member_indexes"].values():
            loc = json.loads((root / "market_data/etf_indexes" / pin[:2] / pin).read_bytes())["locations"]
            dates = sorted(loc)
            assert len(dates) > 1
            for left, right in zip(dates, dates[1:], strict=False):
                assert all(loc[left][field][1] == loc[right][field][0] for field in loc[left])
    metadata = set()
    for key in release["plan"]["versions"]:
        meta = read_daily_version_header(root, key)
        assert market_versions.member_source(meta)
        for part in meta["partitions"]:
            sha = part["sha256"]
            path = root / "market_data/daily_parquet" / sha[:2] / sha
            if part["table"] in ("daily", "status"):
                assert not path.exists()
            else:
                metadata.add(path)
    assert set((root / "market_data/daily_parquet").glob("*/*")) == metadata
    assert len(list((root / "market_data/etf_members").glob("*/*"))) == 2


def test_independent_roundtrip(tmp_path, capsys, transfers, monkeypatch):
    independent(monkeypatch)
    report = history(tmp_path, capsys, "--execute", *ARGS)
    version = report["etf_handoff_version"]
    root = tmp_path / "PrajnaData"
    assert_independent(root, version)
    monkeypatch.setattr(market_versions, "WRITE_MEMBER_ONLY", False)
    replay = ("--offline", "--version", version, *ARGS)
    expected = {**report, "requests": 0, "transfers": []}
    assert history(tmp_path, capsys, *replay) == expected
    backup, restored = tmp_path / "backup", tmp_path / "restored"
    snap = data_report(tmp_path, capsys, "storage", "backup", "--to", backup)
    data_report(tmp_path, capsys, "storage", "restore", "--from", backup, "--data-root", restored,
                "--sha256", snap["snapshot_sha256"])
    assert_independent(restored, version)
    assert history(tmp_path, capsys, *replay, "--data-root", restored) == expected
    member = next(restored.rglob("*.parquet"))
    member.write_bytes(b"bad")
    history(tmp_path, capsys, *replay, "--data-root", restored, code=2)


def test_mixed_append_without_rewriting_old_or_unchanged(tmp_path, capsys, transfers, monkeypatch):
    data = tmp_path / "PrajnaData"
    first = history(tmp_path, capsys, "--execute", *ARGS, end=START)
    old = first["etf_handoff_version"]
    original = read_pack_receipt(data, old)
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in data.rglob("*") if p.is_file()}
    independent(monkeypatch)
    one = ("--personal-research", "--symbols", "511260")
    updated = history(tmp_path, capsys, "--execute", *one)
    version = updated["etf_handoff_version"]
    assert transfers[-1][:2] == (END, END) and len(transfers) == 3
    pins = read_pack_receipt(data, version)
    headers = [read_daily_version_header(data, v) for v in pins["plan"]["versions"]]
    assert sorted("etf_storage" in h for h in headers) == [False, True]
    assert len(list(data.rglob("*.parquet"))) == 3
    assert pins["member_indexes"]["511260"] != original["member_indexes"]["511260"]
    assert all((p.stat().st_mtime_ns, p.read_bytes()) == state for p, state in before.items())
    assert history(tmp_path, capsys, "--offline", "--version", old, *ARGS, end=START)["requests"] == 0
    assert history(tmp_path, capsys, "--offline", "--version", version, *one)["requests"] == 0
    backup = tmp_path / "combined"
    data_report(tmp_path, capsys, "storage", "backup", "--to", backup)
    assert history(tmp_path, capsys, "--offline", "--version", version, *one, "--data-root", backup)["requests"] == 0
    legacy = next(h for h in headers if "etf_storage" not in h)
    fingerprint = next(part["sha256"] for part in legacy["partitions"] if part["table"] == "daily")
    (data / "market_data/daily_parquet" / fingerprint[:2] / fingerprint).rename(tmp_path / "withheld")
    history(tmp_path, capsys, "--offline", "--version", version, *one, code=2)
    data_report(tmp_path, capsys, "storage", "backup", "--to", tmp_path / "blocked", code=2)


def test_independent_interrupted_members_resume(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data import acquisition, etf_members

    independent(monkeypatch)
    original = etf_members._archive

    def fail_index(lake, key, raw):
        if key.startswith("etf_indexes/"):
            raise OSError("interrupted before index")
        original(lake, key, raw)

    with monkeypatch.context() as failure:
        failure.setattr(etf_members, "_archive", fail_index)
        history(tmp_path, capsys, "--execute", *ARGS, code=2)
    data = tmp_path / "PrajnaData"
    member, = data.rglob("*.parquet")
    stamp = member.stat().st_mtime_ns
    assert len(transfers) == 2
    monkeypatch.setattr(acquisition, "collect_sdk", lambda *_: pytest.fail("unexpected retry"))
    result = history(tmp_path, capsys, "--execute", *ARGS)
    assert result["requests"] == 0
    assert_independent(data, result["etf_handoff_version"])
    assert member.stat().st_mtime_ns == stamp


def test_rehashed_incomplete_member_handoff_cannot_be_backed_up(tmp_path, capsys, transfers, monkeypatch):
    independent(monkeypatch)
    root = tmp_path / "PrajnaData"
    report = history(tmp_path, capsys, "--execute", *ARGS)
    original = read_pack_receipt(root, report["etf_handoff_version"])
    original["member_indexes"].pop("518880")
    invalid = market_versions.archive_pack_receipt(root, original)
    history(tmp_path, capsys, "--offline", "--version", invalid, *ARGS, code=2)
    data_report(tmp_path, capsys, "storage", "backup", "--to", tmp_path / "incomplete", code=2)
    assert not (tmp_path / "incomplete").exists()


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_independent_frozen_view_without_daily_payloads(tmp_path, capsys, transfers, monkeypatch, platform):
    from datetime import date, timedelta

    from test_v2_etf_builds import no_payload
    from test_workspace_setup import initialize

    from prajna_core.data.etf_personal_dataset import open_personal_discovery
    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path / "isolated"
    assert initialize(ws, platform).returncode == 0
    independent(monkeypatch)

    def populate(packet):
        _, _, (code,) = transfers[-1]
        days = [date(2024, 4, 15) + timedelta(days=i) for i in range(12)]
        packet["calendar"]["rows"] = [[str(d), str(int(d.weekday() < 5))] for d in days]
        packet["bars"][code]["rows"] = [
            [str(d), code, "10", "11", "8", "9", "9", "100", "950", "3", "1"] for d in days if d.weekday() < 5
        ]

    transfers.amend = populate
    request = ("--execute", "--dataset", "compact", *ARGS)
    first = history(ws, capsys, *request, start="2024-04-15", end="2024-04-26")
    roots = resolve_workspace(ws)
    assert_independent(roots.data, first["etf_handoff_version"])
    cut = ("etf-dataset", "--name", "compact", "--warmup", "2", "--discovery-percent", "60")
    planned = data_report(ws, capsys, *cut)
    frozen = data_report(ws, capsys, *cut, "--confirm", planned["preview_id"])
    version = frozen["dataset_id"]
    with no_payload(monkeypatch), open_personal_discovery(roots, "compact", version_id=version) as view:
        days = view.metadata["dev_calendar"]
        narrow = view.for_scoring(days[-2], days[-1])
        cells = narrow.member_observations(symbols=["511260"], fields=["etf_close"])
        assert len(cells) == 4 and all(c["value"] == "9" and c["symbol"] == "511260" for c in cells)
        with pytest.raises(ValueError):
            narrow.member_observations(end="2024-04-26")
    repeat = history(ws, capsys, *request, start="2024-04-15", end="2024-04-26")
    assert repeat["requests"] == 0 and repeat["dataset_source"] == first["dataset_source"]
    assert len(transfers) == 2
    with open_personal_discovery(roots, "compact", version_id=version) as reopened:
        assert reopened.metadata["dev_calendar"] == days
    data_report(ws, capsys, "etf-dataset", "--name", "compact", "--withdraw-source")
    with pytest.raises(ValueError), open_personal_discovery(roots, "compact", version_id=version):
        pytest.fail("withdrawn source reopened")


@pytest.mark.parametrize("damage", ["source", "index", "member"])
def test_independent_missing_evidence_stops_replay_and_backup(tmp_path, capsys, transfers, monkeypatch, damage):
    independent(monkeypatch)
    version = history(tmp_path, capsys, "--execute", *ARGS)["etf_handoff_version"]
    data = tmp_path / "PrajnaData"
    lake = data / "market_data"
    group = {"source": "daily_sources", "index": "etf_indexes", "member": "etf_members"}[damage]
    path = next((lake / group).glob("*/*"))
    path.rename(tmp_path / "withheld")
    history(tmp_path, capsys, "--offline", "--version", version, *ARGS, code=2)
    data_report(tmp_path, capsys, "storage", "backup", "--to", tmp_path / "blocked", code=2)
    assert not path.exists() and not (tmp_path / "blocked").exists()


@pytest.mark.skipif(os.getenv("PRAJNA_TEST_LAYOUT430") != "1", reason="optional native wheel")
def test_layout_recovery_without_second_transfer(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data import etf_layout_component

    independent(monkeypatch)

    def missing():
        raise ValueError("missing layout wheel")

    with monkeypatch.context() as absent:
        absent.setattr(etf_layout_component, "verified_component", missing)
        history(tmp_path, capsys, "--execute", *ARGS, code=2)
    assert len(transfers) == 2
    assert not list(tmp_path.rglob("*.parquet"))
    report = history(tmp_path, capsys, "--execute", *ARGS)
    assert report["requests"] == 0 and len(transfers) == 2
    version = report["etf_handoff_version"]
    assert_independent(tmp_path / "PrajnaData", version)
    monkeypatch.setattr(etf_layout_component, "verified_component", missing)
    assert history(tmp_path, capsys, "--offline", "--version", version, *ARGS)["requests"] == 0
