"""#226 trusted operator reads, from synthetic Minimal acquisitions only."""

from contextlib import contextmanager
from pathlib import Path

import pytest
from cli_helpers import data_report
from test_v2_etf_handoff import FIRST, FUNDS, LAST, acquire, publish

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def authority(receipt, fields=("etf_close", "suspended"), *, purpose="review", grant="fixture-v1", cutoff=None):
    return ("--etf-handoff-version", receipt["etf_handoff_version"], "--purpose", purpose,
            "--archive-reference", grant, "--expect-data-kind", "synthetic",
            "--grant-symbols", *FUNDS, "--grant-start", FIRST, "--grant-end", LAST,
            "--grant-fields", *fields, "--grant-as-of", cutoff or latest(receipt))


def latest(receipt):
    return max(shard["collected_at"] for shard in receipt["shards"])


def build_request(receipt, *symbols, fields=("etf_close", "suspended"), cutoff=None):
    return ("build-daily", "--symbols", *symbols, "--fields", *fields,
            "--start", FIRST, "--end", LAST, "--as-of", cutoff or latest(receipt))


@pytest.fixture
def two_shards(tmp_path, capsys):
    return publish(tmp_path, capsys, acquire(tmp_path, capsys, FIRST, FIRST),
                   acquire(tmp_path, capsys, LAST, LAST))


def test_shared_etf_builds_are_read_lists_not_new_price_archives(tmp_path, capsys, two_shards):
    receipt = two_shards
    grant = authority(receipt)
    lake = tmp_path / "PrajnaData" / "market_data"
    before = set(p for p in lake.rglob("*") if p.is_file())
    both = data_report(tmp_path, capsys, *build_request(receipt, FUNDS[1], FUNDS[0]), *grant)
    again = data_report(tmp_path, capsys, *build_request(receipt, *FUNDS[:2], fields=("suspended", "etf_close")), *grant)
    one = data_report(tmp_path, capsys, *build_request(receipt, FUNDS[1], fields=("etf_close",)), *grant)
    assert both == again and both["build_id"] != one["build_id"]
    assert one["version_id"] == both["version_id"] == receipt["etf_handoff_version"]
    assert not both["formal_validation_eligible"] and not both["decision_ready"]
    assert both["data_kind"] == "synthetic" and both["purpose"] == "review"
    assert {p.name for p in lake.rglob("*") if p.is_file() and p not in before} == {both["build_id"], one["build_id"]}
    use = ("read-build", "--build", both["build_id"], "--fields", "etf_close", "--symbols", FUNDS[1])
    report = data_report(tmp_path, capsys, *use, *authority(receipt, ("etf_close",)))
    assert report["rows"]["daily"] == [
        {"date": day, "symbol": "513300", "etf_close": "9", "available_at": shard["collected_at"]}
        for day, shard in zip((FIRST, LAST), receipt["shards"], strict=True)
    ]
    assert not report["rows"]["status"] and "version_id" not in report
    assert report["units"] == {"etf_close": "CNY/unit"} and not report["decision_ready"]
    assert data_report(tmp_path, capsys, "read-build", "--build", one["build_id"], *grant) == report
    assert data_report(tmp_path, capsys, "storage", "space")["build_versions"][one["build_id"]] == one["version_id"]


@contextmanager
def no_payload(monkeypatch):
    original = Path.open

    def guarded(path, *args, **kwargs):
        if path.parent.parent.name in {"daily_sources", "daily_parquet", "daily_clocks"}:
            pytest.fail("A denied Build request opened market payload")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", guarded)
        yield


def test_refuse_before_payload_and_fence_legacy_cycle(tmp_path, capsys, two_shards, monkeypatch):
    receipt = two_shards
    ask = build_request(receipt, FUNDS[0], fields=("etf_close",))
    grant = authority(receipt)
    build = data_report(tmp_path, capsys, *ask, *grant)
    read = ("read-build", "--build", build["build_id"])
    bad_grants = [
        authority(receipt, purpose="decision"), authority(receipt, grant="quarantined"),
        authority(receipt, ("suspended",)), authority(receipt, ("etf_close", "st")),
        authority(receipt, cutoff="2024-04-30T15:31:00+08:00"),
        tuple("real" if flag == "synthetic" else flag for flag in grant),
        tuple("159612" if flag == FUNDS[0] else flag for flag in grant),
        tuple(LAST if flag == FIRST else flag for flag in grant),
        grant[:-2],
    ]
    snapshot = data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"]
    with no_payload(monkeypatch):
        for authority_args in bad_grants:
            for operation in (ask, read):
                rejected = data_report(tmp_path, capsys, *operation, *authority_args, code=2)
                assert "build_id" not in rejected and "rows" not in rejected
        for name, forbidden in [
            ("--symbols", FUNDS[1]), ("--fields", "suspended"), ("--start", "2024-04-28"),
            ("--end", "2024-05-06"), ("--as-of", "2099-01-01T12:00:00+08:00"),
        ]:
            data_report(tmp_path, capsys, *read, *grant, name, forbidden, code=2)
        data_report(tmp_path, capsys, *read, *grant[2:], code=2)
        data_report(tmp_path, capsys, *read, code=2)
        data_report(tmp_path, capsys, "cycle-daily", "--name", "review", "--build", build["build_id"], code=2)
        data_report(tmp_path, capsys, *read, *grant, "--as-of", "2024-04-30T15:31:00+08:00", code=2)
    assert data_report(tmp_path, capsys, "storage", "space")["snapshot_sha256"] == snapshot


def test_wrong_receipt_type_or_invalid_workspace_is_private(tmp_path, capsys, two_shards):
    from prajna_core.data.market_versions import archive_pack_receipt

    pin = archive_pack_receipt(tmp_path / "PrajnaData", {"scope": "other", "data_kind": "synthetic"})
    wrong = {**two_shards, "etf_handoff_version": pin}
    ask = build_request(two_shards, *FUNDS)
    data_report(tmp_path, capsys, *ask, *authority(wrong), code=2)
    report = data_report(tmp_path, capsys, *ask, *authority(two_shards),
                         "--data-root", tmp_path / "PrajnaStrategies", code=2)
    assert str(tmp_path) not in str(report)


def test_new_shard_never_retargets_old_build_or_masks_lost_evidence(tmp_path, capsys, two_shards):
    from prajna_core.data.market_versions import read_daily_version_header

    def changed(packet):
        packet["bars"]["sh.511260"]["rows"][0][5] = "10"

    def pin(receipt):
        build = data_report(tmp_path, capsys, *build_request(receipt, FUNDS[0]), *authority(receipt))
        return "read-build", "--build", build["build_id"], *authority(receipt)

    first, last = (s["version_id"] for s in two_shards["shards"])
    old = pin(two_shards)
    previous = data_report(tmp_path, capsys, *old)
    assert [row["etf_close"] for row in previous["rows"]["daily"]] == ["9", "9"]
    replacement = acquire(tmp_path, capsys, LAST, LAST, change=changed)
    fresh = publish(tmp_path, capsys, replacement, first)
    assert fresh["shards"][0] == two_shards["shards"][0]
    new = pin(fresh)
    current = data_report(tmp_path, capsys, *new)
    assert [row["etf_close"] for row in current["rows"]["daily"]] == ["9", "10"]
    data_report(tmp_path, capsys, *old[:3], *authority(fresh), code=2)
    assert data_report(tmp_path, capsys, *old) == previous

    data = tmp_path / "PrajnaData"
    header = read_daily_version_header(data, last)
    bar = next(p["sha256"] for p in header["partitions"] if p["table"] == "daily")
    for group, key in (("daily_builds", old[2]), ("pack_receipts", two_shards["etf_handoff_version"]),
                       ("daily_versions", last), ("daily_sources", header["acquisition"]["capture_sha256"]),
                       ("daily_parquet", bar)):
        obj = data / "market_data" / group / key[:2] / key
        original = obj.read_bytes()
        obj.unlink()
        assert "rows" not in data_report(tmp_path, capsys, *old, code=2)
        obj.write_bytes(original + b"damaged")
        denied = data_report(tmp_path, capsys, *old, code=2)
        assert "rows" not in denied and str(tmp_path) not in str(denied)
        assert data_report(tmp_path, capsys, *new) == current
        obj.write_bytes(original)
        assert data_report(tmp_path, capsys, *old) == previous


def test_disjoint_shards_one_calendar_and_status_only_halt(tmp_path, capsys):
    def halt(packet):
        packet["bars"]["sh.518880"]["rows"][0][2:] = ["", "", "", "", "9", "0", "0", "3", "0"]

    left = acquire(tmp_path, capsys, FIRST, LAST, FUNDS[:1])
    right = acquire(tmp_path, capsys, FIRST, LAST, FUNDS[1:], halt)
    receipt = publish(tmp_path, capsys, left, right)
    build = data_report(tmp_path, capsys, *build_request(receipt, *FUNDS), *authority(receipt))
    read = ("read-build", "--build", build["build_id"], *authority(receipt), "--end", FIRST)
    rows = data_report(tmp_path, capsys, *read)["rows"]
    assert [r["date"] for r in rows["calendar"]] == [FIRST]
    assert [r["symbol"] for r in rows["securities"]] == list(FUNDS)
    assert [r["symbol"] for r in rows["daily"]] == list(FUNDS[:2])
    assert [r["suspended"] for r in rows["status"]] == [False, False, True]
    reduced = data_report(tmp_path, capsys, *read, "--symbols", FUNDS[2], "--fields", "suspended")
    assert not reduced["rows"]["daily"] and reduced["rows"]["status"] == [rows["status"][-1]]


def test_legacy_single_version_preserves_authorized_pins_but_rejects_lost_binding(
    tmp_path, capsys, two_shards, monkeypatch,
):
    import json

    from prajna_core.data.market_versions import ACQUISITION_BINDINGS, read_daily_version_header

    version = two_shards["shards"][0]["version_id"]
    ask = ("build-daily", "--symbols", FUNDS[0], "--fields", "etf_close", "--start", FIRST, "--end", FIRST,
           "--as-of", latest(two_shards), "--version", version)
    legacy = data_report(tmp_path, capsys, *ask)
    read = ("read-build", "--build", legacy["build_id"])
    previous = data_report(tmp_path, capsys, *read)
    assert previous["rows"]["daily"][0]["etf_close"] == "9"

    data = tmp_path / "PrajnaData"
    lake = data / "market_data"
    request = read_daily_version_header(data, version)["acquisition"]["request_id"]
    lookup = lake / "daily_acquisitions" / request[:2] / request
    lookup.write_text(two_shards["shards"][1]["version_id"])
    with no_payload(monkeypatch):
        data_report(tmp_path, capsys, *read, code=2)
        data_report(tmp_path, capsys, *ask, code=2)
    lookup.write_text(version)
    for group in ACQUISITION_BINDINGS:
        (lake / group / request[:2] / request).unlink()
    # Prior product versions could have only an immutable acquisition receipt.
    assert data_report(tmp_path, capsys, *read) == previous
    for obj in (lake / "pack_receipts").glob("*/*"):
        if json.loads(obj.read_bytes()).get("request_id") == request:
            obj.unlink()
    with no_payload(monkeypatch):
        data_report(tmp_path, capsys, *read, code=2)
        data_report(tmp_path, capsys, *ask, code=2)


def test_mismatched_grant_or_handoff_kind_stops_before_native_versions(tmp_path, capsys, two_shards, monkeypatch):
    from prajna_core.data.market_versions import archive_pack_receipt

    original = Path.open
    receipt = dict(two_shards)
    receipt.pop("etf_handoff_version")
    altered = archive_pack_receipt(tmp_path / "PrajnaData", {**receipt, "data_kind": "real"})

    def guarded(path, *args, **kwargs):
        if path.parent.parent.name == "daily_versions":
            pytest.fail("Wrong scope reached a native input version")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    for grant in (authority(two_shards, grant="quarantined"),
                  authority({**receipt, "etf_handoff_version": altered})):
        data_report(tmp_path, capsys, *build_request(two_shards, FUNDS[0]), *grant, code=2)
