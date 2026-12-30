"""Default personal history writer. Real CLI, invented SDK, no customer archives."""

import json

import pytest
from cli_helpers import data_report
from test_v2_etf_history import END, START, history, legacy_daily
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import platform as platform

from prajna_core.data import etf_layout_component, market_versions
from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
ARGS = ("--personal-research", "--symbols", "511260", "518880")


def assert_independent(root, version):
    release = read_pack_receipt(root, version)
    assert set(release["member_indexes"]) == {"511260", "518880"}
    if etf_layout_component.supported_target():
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
    report = history(tmp_path, capsys, "--execute", *ARGS)
    version = report["etf_handoff_version"]
    root = tmp_path / "PrajnaData"
    assert_independent(root, version)
    legacy_daily(monkeypatch)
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
    with monkeypatch.context() as old_writer:
        legacy_daily(old_writer)
        first = history(tmp_path, capsys, "--execute", *ARGS, end=START)
    old = first["etf_handoff_version"]
    original = read_pack_receipt(data, old)
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in data.rglob("*") if p.is_file()}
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
    root = tmp_path / "PrajnaData"
    report = history(tmp_path, capsys, "--execute", *ARGS)
    original = read_pack_receipt(root, report["etf_handoff_version"])
    original["member_indexes"].pop("518880")
    invalid = market_versions.archive_pack_receipt(root, original)
    history(tmp_path, capsys, "--offline", "--version", invalid, *ARGS, code=2)
    data_report(tmp_path, capsys, "storage", "backup", "--to", tmp_path / "incomplete", code=2)
    assert not (tmp_path / "incomplete").exists()


@pytest.fixture
def frozen_archive(tmp_path, capsys, transfers, platform):
    from datetime import date, timedelta

    from test_workspace_setup import initialize

    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path / "isolated"
    assert initialize(ws, platform).returncode == 0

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
    return ws, roots, request, first, version


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_independent_frozen_view_without_daily_payloads(frozen_archive, capsys, transfers, monkeypatch):
    from test_v2_etf_builds import no_payload

    from prajna_core.data.etf_personal_dataset import open_personal_discovery

    ws, roots, request, first, version = frozen_archive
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
    version = history(tmp_path, capsys, "--execute", *ARGS)["etf_handoff_version"]
    data = tmp_path / "PrajnaData"
    lake = data / "market_data"
    group = {"source": "daily_sources", "index": "etf_indexes", "member": "etf_members"}[damage]
    path = next((lake / group).glob("*/*"))
    path.rename(tmp_path / "withheld")
    history(tmp_path, capsys, "--offline", "--version", version, *ARGS, code=2)
    data_report(tmp_path, capsys, "storage", "backup", "--to", tmp_path / "blocked", code=2)
    assert not path.exists() and not (tmp_path / "blocked").exists()


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_validation_reads_only_original_members(frozen_archive, monkeypatch):
    # Data seam only. The installed test independently reserves the actual authorization.
    from copy import deepcopy

    from prajna_core.data import etf_members, etf_personal_dataset
    from prajna_core.governance import named_authority_reader

    _, roots, _, first, version = frozen_archive
    with etf_personal_dataset.open_personal_validation_reference(roots, "compact", version_id=version) as (ref, _):
        reference = deepcopy(ref)
    binding = {
        "reference": reference, "warmup": reference["development"][-2:], "validation": reference["validation"],
        "candidate_digest": "1" * 64, "authorization_id": "fixture-use", "operator": "invented",
        "mode": "personal_validation", "data_kind": reference["data_kind"],
    }
    monkeypatch.setattr(named_authority_reader, "reserved_named_binding", lambda *_: deepcopy(binding))
    original = read_pack_receipt(roots.data, first["etf_handoff_version"])["member_indexes"]
    reads = []
    read = etf_members._read_member
    days = binding["warmup"] + binding["validation"]

    def observe(data, report, symbol, requested, check):
        assert report["read_layout"] == "member_file"
        assert report["member_indexes"][symbol] == original[symbol]
        assert sorted(requested) == days
        reads.append(symbol)
        return read(data, report, symbol, requested, check)

    monkeypatch.setattr(etf_members, "_read_member", observe)
    with etf_personal_dataset.read_personal_validation_projection(roots, object()) as (result, check):
        check()
        assert len(result["observations"]) == 2 * len(days) * 3
        assert result["dev_calendar"] == binding["validation"]
    assert sorted(reads) == ["511260", "518880"]
    reads.clear()
    binding["warmup"] = reference["development"][:2]
    with pytest.raises(ValueError, match="adjacent warmup"), \
            etf_personal_dataset.read_personal_validation_projection(roots, object()):
        pytest.fail("wrong warmup")
    assert not reads


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_named_factor_price_and_signed_volume(frozen_archive, capsys, monkeypatch, transfers):
    from prajna_core.data import etf_members
    from prajna_core.factor.cli import main

    ws, roots, _, first, frozen = frozen_archive
    reads = []
    read = etf_members._read_member

    def observe(data, report, symbol, requested, check):
        assert symbol == "511260" and "2024-04-26" not in requested
        reads.append({name for columns in requested.values() for name in columns})
        return read(data, report, symbol, requested, check)

    monkeypatch.setattr(etf_members, "_read_member", observe)

    def study(name, expect=0):
        result = main(["research-etf-multi", "--workspace", str(ws), "--factor", name, "--personal-research",
                       "--parameters-list", '[{"days":2}]', "--symbols", "511260", "--dataset", "compact",
                       "--score-start", "2024-04-18", "--execute"])
        out = capsys.readouterr().out
        assert result == expect, out
        return json.loads(out)

    for family in ("etf_momentum", "etf_price_volume"):
        report, = study(family)["reports"]
        assert report["dataset_id"] == frozen and report["version_id"] == first["etf_handoff_version"]
    fields = {"close", "available_at", "suspended", "status_available_at"}
    assert reads == [fields, fields | {"volume"}]
    data_report(ws, capsys, "etf-dataset", "--name", "compact", "--withdraw-source")
    study("etf_price_volume", 2)
    assert len(transfers) == len(reads) == 2


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_volume_controls_and_detached_read(frozen_archive, tmp_path):
    from prajna_core.data import etf_personal_dataset as data

    _, roots, _, _, version = frozen_archive
    with pytest.raises(data.DecisionStopped, match="control binding"), \
            data.open_price_portfolio(roots, "compact", preview=False, version_id=version) as original:
        view = original.factor_volume_view()
        assert not view.can_scope_decisions()
        first = view.portfolio_projection()
        first["observations"][0]["system"]["received_at"] = "mutated"
        assert view.portfolio_projection()["observations"][0]["system"]["received_at"] != "mutated"
        source = view._source
        path = data._source_path(source.request, source.key)
        replacement = tmp_path / "replacement"
        replacement.write_bytes(path.read_bytes())
        replacement.chmod(0o600)
        replacement.replace(path)
        view.checkpoint()
