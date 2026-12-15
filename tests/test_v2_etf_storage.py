"""#232: composite ETF lists restored as evidence only, not workspace grants."""

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import authority, build_request, no_payload
from test_v2_etf_handoff import FIRST, FUNDS, LAST, acquire, publish

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.fixture
def pinned(tmp_path, capsys):
    left = acquire(tmp_path, capsys, FIRST, FIRST)
    right = acquire(tmp_path, capsys, LAST, LAST)
    receipt = publish(tmp_path, capsys, left, right)
    build = data_report(tmp_path, capsys, *build_request(receipt, *FUNDS), *authority(receipt))
    return receipt, build["build_id"]


@pytest.mark.parametrize("change", ["wrong_receipt", "different_calendar", "decision_ready"])
def test_migration_rejects_rehashed_build_inconsistent_with_its_pin(tmp_path, capsys, pinned, change):
    from prajna_core.data.market_versions import archive_build, archive_pack_receipt, load_build

    receipt, build = pinned
    data = tmp_path / "PrajnaData"
    altered = load_build(data, build)
    if change == "wrong_receipt":
        altered["version_id"] = archive_pack_receipt(data, {"scope": "other", "data_kind": "synthetic"})
    elif change == "different_calendar":
        altered["calendar_id"] = "0" * 64
    else:
        altered["decision_ready"] = True
    archive_build(data, altered)
    target = tmp_path / "moved"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", target, code=2)
    assert not target.exists()
    data_report(tmp_path, capsys, "read-build", "--build", build, *authority(receipt))


@pytest.mark.parametrize("change", ["substitute", "missing_tail", "wrong_license", "wrong_package"])
def test_backup_rejects_rehashed_handoff_with_broken_links(tmp_path, capsys, pinned, change):
    from prajna_core.contracts.schema import digest
    from prajna_core.data.market_versions import archive_pack_receipt, read_pack_receipt

    receipt, _ = pinned
    data = tmp_path / "PrajnaData"
    stored = read_pack_receipt(data, receipt["etf_handoff_version"])
    first, last = stored["shards"]
    if change == "substitute":
        last["version_id"] = first["version_id"]
    elif change == "missing_tail":
        stored["shards"].pop()
        stored["plan"]["versions"] = [first["version_id"]]
    elif change == "wrong_license":
        stored["plan"]["archive_reference"] = "different-fixture"
    else:
        last["package_sha256"] = first["package_sha256"]
    stored["plan_id"] = digest(stored["plan"])
    archive_pack_receipt(data, stored)
    target = tmp_path / "backup"
    data_report(tmp_path, capsys, "storage", "backup", "--to", target, code=2)
    assert not target.exists()


def test_external_copies_preserve_both_pins_but_never_transfer_authority(tmp_path, capsys, pinned, monkeypatch):
    receipt, build = pinned
    version = receipt["etf_handoff_version"]
    read = ("read-build", "--build", build)
    original = data_report(tmp_path, capsys, *read, *authority(receipt))
    assert {row["date"] for row in original["rows"]["daily"]} == {FIRST, LAST}
    assert original["decision_ready"] is original["formal_validation_eligible"] is False

    # A second, single-shard publication spans the same window. No latest-wins fallback.
    later = publish(tmp_path, capsys, acquire(tmp_path, capsys, FIRST, LAST))
    other = data_report(tmp_path, capsys, *build_request(later, *FUNDS), *authority(later))
    before = data_report(tmp_path, capsys, "storage", "space")
    assert before["build_versions"] == {build: version, other["build_id"]: later["etf_handoff_version"]}
    assert before["receipt_versions"][version] == receipt["plan"]["versions"]
    for shard in receipt["shards"]:
        inputs = before["version_inputs"][shard["version_id"]]
        assert inputs["source"] == shard["package_sha256"]
        assert len(inputs["sources"]) == 2 and len(inputs["partitions"]) == 4
    assert data_report(tmp_path, capsys, "storage", "cleanup")["reclaimed_bytes"] == 0

    backup, moved = tmp_path / "backup", tmp_path / "external"
    for action, path in [("backup", backup), ("migrate", moved)]:
        result = data_report(tmp_path, capsys, "storage", action, "--to", path)
        assert result["source_retained"] and not result["workspace_changed"]
        assert result["snapshot_sha256"] == before["snapshot_sha256"]
    data_report(tmp_path, capsys, "storage", "migrate", "--to", moved, code=2)
    assert data_report(tmp_path, capsys, "storage", "space") == before
    assert data_report(tmp_path, capsys, *read, *authority(receipt)) == original

    (tmp_path / "PrajnaData").rename(tmp_path / "disconnected")
    destination = tmp_path / "new-workspace"
    destination.mkdir()
    restored = tmp_path / "restored"
    bad = data_report(destination, capsys, "storage", "restore", "--data-root", restored,
                      "--from", backup, "--sha256", "0" * 64, code=2)
    assert bad["error"] == "Backup snapshot SHA-256 mismatch" and not restored.exists()
    data_report(destination, capsys, "storage", "restore", "--data-root", restored,
                "--from", backup, "--sha256", before["snapshot_sha256"])
    for path in (moved, restored):
        root = ("--data-root", path)
        assert data_report(destination, capsys, "storage", "space", *root) == before
        with no_payload(monkeypatch):
            for denied in ((), authority(receipt, grant="other"), authority(later), authority(receipt, purpose="decision")):
                report = data_report(destination, capsys, *read, *root, *denied, code=2)
                assert "rows" not in report
        assert data_report(destination, capsys, *read, *root, *authority(receipt)) == original


@pytest.mark.parametrize("group", ["daily_versions", "daily_sources", "daily_parquet", "pack_receipts"])
def test_missing_second_shard_evidence_blocks_restore_without_replacing_old_data(tmp_path, capsys, pinned, group):
    receipt, build = pinned
    backup = tmp_path / "backup"
    report = data_report(tmp_path, capsys, "storage", "backup", "--to", backup)
    first, second = receipt["shards"]
    refs = report["version_inputs"]
    partition = min(set(refs[second["version_id"]]["partitions"]) - set(refs[first["version_id"]]["partitions"]))
    fingerprint = {"daily_versions": second["version_id"], "daily_sources": second["package_sha256"],
                   "daily_parquet": partition, "pack_receipts": receipt["etf_handoff_version"]}[group]
    (backup / "market_data" / group / fingerprint[:2] / fingerprint).unlink()
    target = tmp_path / "restored"
    data_report(tmp_path, capsys, "storage", "restore", "--from", backup,
                "--data-root", target, "--sha256", report["snapshot_sha256"], code=2)
    assert not target.exists()
    data_report(tmp_path, capsys, "storage", "space", "--data-root", backup, code=2)
    data_report(tmp_path, capsys, "read-build", "--build", build, *authority(receipt))


def test_migration_rejects_selected_late_shard_before_opening_payload(tmp_path, capsys, pinned, monkeypatch):
    from prajna_core.data.market_versions import archive_build, load_build

    receipt, valid = pinned
    data = tmp_path / "PrajnaData"
    earlier, later = sorted(shard["collected_at"] for shard in receipt["shards"])
    assert earlier < later
    late = archive_build(data, {**load_build(data, valid), "as_of": earlier})
    target = tmp_path / "late"
    with no_payload(monkeypatch):
        build = data_report(tmp_path, capsys, *build_request(receipt, *FUNDS, cutoff=earlier),
                            *authority(receipt), code=2)
        read = data_report(tmp_path, capsys, "read-build", "--build", late, *authority(receipt), code=2)
        migrate = data_report(tmp_path, capsys, "storage", "migrate", "--to", target, code=2)
    assert build["error"] == read["error"] == "Invalid ETF Build scope, grant, cutoff or evidence"
    assert migrate["error"] == "Inconsistent or late ETF evidence"
    assert not target.exists()
    data_report(tmp_path, capsys, "read-build", "--build", valid, *authority(receipt))


@pytest.mark.parametrize("separation", ["dates", "symbols"])
def test_migration_accepts_later_shard_outside_selected_window_or_symbols(tmp_path, capsys, separation):
    if separation == "dates":
        a = acquire(tmp_path, capsys, FIRST, FIRST)
        b = acquire(tmp_path, capsys, LAST, LAST)
    else:
        a = acquire(tmp_path, capsys, FIRST, LAST, symbols=FUNDS[:1])
        b = acquire(tmp_path, capsys, FIRST, LAST, symbols=FUNDS[1:])
    receipt = publish(tmp_path, capsys, a, b)
    times = {shard["version_id"]: shard["collected_at"] for shard in receipt["shards"]}
    assert times[a] < times[b]
    selected_end = FIRST if separation == "dates" else LAST
    build = data_report(tmp_path, capsys, "build-daily", "--symbols", FUNDS[0], "--fields", "etf_close",
                        "--start", FIRST, "--end", selected_end, "--as-of", times[a], *authority(receipt))
    read = ("read-build", "--build", build["build_id"], *authority(receipt))
    before = data_report(tmp_path, capsys, *read)
    target = tmp_path / "moved"
    data_report(tmp_path, capsys, "storage", "migrate", "--to", target)
    assert data_report(tmp_path, capsys, *read, "--data-root", target) == before
