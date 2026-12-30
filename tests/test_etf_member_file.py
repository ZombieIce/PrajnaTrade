import pyarrow.parquet as pq
import pytest
from test_v2_etf_history import END, START, history, legacy_daily
from test_v2_etf_history import transfers as transfers

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_member_extension(tmp_path, capsys, transfers, monkeypatch, request):
    def publish(end, *members):
        return history(tmp_path, capsys, "--execute", "--personal-research", "--symbols", *members, end=end)
    root = tmp_path / "PrajnaData"
    publish(START, "511260", "518880")
    old = {p: p.stat() for p in root.rglob("*.parquet") if "etf_members" in p.parts}
    updated = publish(END, "511260")
    assert len(old) == 2
    assert all(p.stat().st_mtime_ns == stat.st_mtime_ns for p, stat in old.items())
    new, = set(p for p in root.rglob("*.parquet") if "etf_members" in p.parts) - old.keys()
    assert pq.read_table(new)["session"].to_pylist() == [START, END]
    assert updated["requests"] > 0
    from prajna_core.data import etf_members
    from prajna_core.data.market_versions import read_pack_receipt
    report = read_pack_receipt(root, updated["etf_handoff_version"])
    import json
    import os

    from cli_helpers import data_report
    lake = root / "market_data"
    backup = tmp_path / "copy"
    data_report(tmp_path, capsys, "storage", "backup", "--to", backup)
    assert len(list(backup.rglob("*.parquet"))) == 3
    assert len(report["shards"]) == 2 and set(report["member_indexes"]) == {"511260"}
    request.node.user_properties.append(("old_member_bytes", sum(st.st_size for st in old.values())))
    request.node.user_properties.append(("new_member_bytes", new.stat().st_size))
    pin = report["member_indexes"]["511260"]
    request.node.user_properties.append(("new_index_bytes", (lake / "etf_indexes" / pin[:2] / pin).stat().st_size))
    index = json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes())
    start, stop, _ = index["locations"][END]["close"]
    with new.open("r+b") as stream:
        stream.seek(start)
        stream.write(b"X")
    reads = []
    original = os.pread
    def trace(fd, size, offset):
        reads.append((offset, offset + size))
        return original(fd, size, offset)
    monkeypatch.setattr(os, "pread", trace)
    result = etf_members._read_member(root, report, "511260", {START: ["close", "suspended"]}, lambda: None)
    assert set(reads) == {(index["footer"], index["size"]), *[
        tuple(index["locations"][START][key][:2]) for key in ("close", "suspended")]}
    reads.clear()
    etf_members._read_member(root, report, "511260", {START: ["close", "open", "high", "low"]}, lambda: None)
    cols = index["locations"][START]
    # Only adjacent approved bytes can share a physical read. The new writer
    # places the second date between fields of the first on native targets.
    from prajna_core.data.etf_layout_component import supported_target

    price_spans = ([tuple(cols[k][:2]) for k in ("open", "high", "low", "close")] if supported_target()
                   else [(cols["open"][0], cols["close"][1])])
    assert reads == [(index["footer"], index["size"]), *price_spans]
    with pytest.raises(ValueError, match="Damaged"):
        etf_members._read_member(root, report, "511260", {END: ["close"]}, lambda: None)
    assert result == {START: {"close": "9", "suspended": False}}


def test_failure_before_commit_reuses_staged_member(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data import etf_handoff
    args = ("--execute", "--personal-research", "--symbols", "511260")
    def interrupt(*args, **kwargs):
        raise OSError("interrupted")
    with monkeypatch.context() as patch:
        patch.setattr(etf_handoff, "archive_pack_receipt", interrupt)
        history(tmp_path, capsys, *args, code=2)
    member, = tmp_path.rglob("*.parquet")
    stamp = member.stat().st_mtime_ns
    count = len(transfers)
    report = history(tmp_path, capsys, *args)
    assert report["requests"] == 0 and len(transfers) == count
    assert member.stat().st_mtime_ns == stamp
    assert report["etf_handoff_version"]


def test_offline_legacy_layout(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data import acquisition, etf_handoff, etf_members
    from prajna_core.data.market_versions import read_pack_receipt

    args = ("--personal-research", "--symbols", "511260", "518880")
    archive = etf_handoff.archive_pack_receipt

    def old_receipt(root, report):
        report.pop("member_indexes", None)
        return archive(root, report)

    with monkeypatch.context() as old:
        legacy_daily(old)
        old.setattr(etf_members, "publish", lambda *a, **kw: {})
        old.setattr(etf_handoff, "archive_pack_receipt", old_receipt)
        first = history(tmp_path, capsys, "--execute", *args)
    version = first["etf_handoff_version"]
    data = tmp_path / "PrajnaData"
    lake = data / "market_data"
    before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in lake.rglob("*") if p.is_file()}
    monkeypatch.setattr(acquisition, "collect_sdk", lambda *_: pytest.fail("offline conversion fetched"))
    replay = history(tmp_path, capsys, "--offline", "--version", version, *args)
    assert not list(lake.rglob("*.parquet"))
    original = etf_members._archive
    def interrupt(lake, key, raw):
        if key.startswith("etf_layout_links/"):
            raise OSError("interrupted before commit")
        original(lake, key, raw)
    with monkeypatch.context() as fault:
        fault.setattr(etf_members, "_archive", interrupt)
        history(tmp_path, capsys, "--execute", *args, code=2)
    assert etf_members.layout(data, version) is None
    members = {p: p.stat().st_mtime_ns for p in lake.rglob("*.parquet")}
    assert len(members) == 2
    assert history(tmp_path, capsys, "--execute", *args) == replay
    assert replay["requests"] == 0 and replay["etf_handoff_version"] == version
    assert all((p.stat().st_mtime_ns, p.read_bytes()) == state for p, state in before.items())
    assert members == {p: p.stat().st_mtime_ns for p in lake.rglob("*.parquet")}
    assert "member_indexes" not in read_pack_receipt(data, version)
    from cli_helpers import data_report
    backup, restored = tmp_path / "backup", tmp_path / "restored"
    snapshot = data_report(tmp_path, capsys, "storage", "backup", "--to", backup)
    data_report(tmp_path, capsys, "storage", "restore", "--from", backup, "--data-root", restored,
                "--sha256", snapshot["snapshot_sha256"])
    pins = etf_members.layout(data, version)
    assert pins and etf_members.layout(restored, version) == pins
    assert history(tmp_path, capsys, "--offline", "--version", version, "--data-root", restored, *args) == replay
    with monkeypatch.context() as replay_only:
        replay_only.setattr(etf_members, "_encode", lambda *_: pytest.fail("re-encoded an existing layout"))
        assert history(tmp_path, capsys, "--execute", *args) == replay
    missing = next(iter(members))
    saved = missing.rename(tmp_path / "saved")
    history(tmp_path, capsys, "--execute", *args, code=2)
    assert not missing.exists()
    saved.rename(missing)
    missing.write_bytes(b"damaged")
    history(tmp_path, capsys, "--execute", *args, code=2)


def test_wider_basket_reuses_only_the_unchanged_verified_member(tmp_path, capsys, transfers, monkeypatch):
    from prajna_core.data import etf_members
    from prajna_core.data.market_versions import read_pack_receipt

    data = tmp_path / "PrajnaData"
    one = ("--execute", "--personal-research", "--symbols", "511260")
    prior = history(tmp_path, capsys, *one)
    pin = read_pack_receipt(data, prior["etf_handoff_version"])["member_indexes"]["511260"]
    before = {p: p.stat().st_mtime_ns for p in data.rglob("*.parquet")}
    encoded = []
    original = etf_members._encode

    def track(symbol, *args, **options):
        encoded.append(symbol)
        return original(symbol, *args, **options)

    monkeypatch.setattr(etf_members, "_encode", track)
    mixed = history(tmp_path, capsys, *one, "518880")
    assert encoded == ["518880"]
    assert len(transfers) == 2
    assert all(p.stat().st_mtime_ns == stamp for p, stamp in before.items())
    assert read_pack_receipt(data, mixed["etf_handoff_version"])["member_indexes"]["511260"] == pin
    assert history(tmp_path, capsys, "--offline", "--personal-research", "--symbols", "511260",
                   "--version", prior["etf_handoff_version"])["requests"] == 0


@pytest.mark.parametrize("damage", ["index", "member"])
def test_expansion_refuses_damage_instead_of_republishing_same_member(tmp_path, capsys, transfers, damage):
    import json

    from prajna_core.data.market_versions import read_pack_receipt

    data = tmp_path / "PrajnaData"
    args = ("--execute", "--personal-research", "--symbols", "511260")
    old = history(tmp_path, capsys, *args)
    plan = read_pack_receipt(data, old["etf_handoff_version"])
    pin = plan["member_indexes"]["511260"]
    lake = data / "market_data"
    target = lake / "etf_indexes" / pin[:2] / pin
    if damage == "member":
        content = json.loads(target.read_bytes())["file"]
        target = lake / "etf_members" / content[:2] / (content + ".parquet")
    target.write_bytes(b"damaged")
    result = history(tmp_path, capsys, *args, "518880", code=2)
    assert "etf_handoff_version" not in result and target.read_bytes() == b"damaged"
    receipts = [json.loads(p.read_bytes()) for p in (lake / "pack_receipts").glob("*/*")]
    assert [r for r in receipts if r.get("scope") == plan["scope"]] == [plan]


def test_member_replacement_after_footer_stops_before_price(tmp_path, monkeypatch):
    import os

    from prajna_core.data import etf_members as members

    lake = members.market_lake(tmp_path, create=True)
    days = {START: {"status": {"suspended": False, "available_at": START},
                    "daily": {"close": "9", "available_at": START}}}
    pins = members.publish(tmp_path, {"511260": days})
    report = {"member_indexes": pins, "coverage_status": "complete"}
    path, = (lake / "etf_members").rglob("*.parquet")
    replacement = tmp_path / "other"
    replacement.write_bytes(path.read_bytes())
    reads = []
    original = os.pread

    def swap(fd, size, offset):
        raw = original(fd, size, offset)
        reads.append(offset)
        if len(reads) == 1:
            replacement.replace(path)
        return raw

    monkeypatch.setattr(os, "pread", swap)
    with pytest.raises(ValueError, match="Replaced ETF member"):
        members._read_member(tmp_path, report, "511260", {START: ["close"]}, lambda: None)
    assert len(reads) == 1
