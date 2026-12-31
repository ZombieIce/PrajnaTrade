"""Synthetic #472 precise projections. No stock intake, reports or operator roots."""
import json
from datetime import date, datetime

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prajna.stock_window import load_window, read_window
from prajna.data.daily_lake import DailyLake, Shard
from prajna.data.daily_parquet import SCHEMA, file_digest


def control(root, **changes):
    path = root / ".prajna/stock-windows/three.json"
    path.parent.parent.mkdir(mode=0o700, exist_ok=True)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    body = json.loads(path.read_text()) if path.exists() else {}
    path.write_text(json.dumps(body | changes))
    path.chmod(0o600)
    return path


@pytest.fixture
def sample(tmp_path, request):
    lake = DailyLake.create(tmp_path / "PrajnaData", lambda *_: True)
    code = "000001.XSHE"
    days = (date(2025, 1, 2), date(2025, 1, 3))
    if getattr(request, "param", None) == "decision":
        days += (date(2025, 1, 6),)
    if getattr(request, "param", None) == "income":
        days += tuple(date(2025, 1, d) for d in (6, 7, 8, 9))
    stamp = datetime.fromisoformat(str(max(days[-1], date(2025, 1, 6))) + "T16:00:00+08:00")
    source = "quark-stock-1d"
    path = tmp_path / "synthetic.parquet"
    rows = [dict(symbol=code, session=d, open_e4=100000, close_e4=100000 + d.day, low_e4=100000,
                 high_e4=100000 + d.day, volume=100, amount_e4=10000000) for d in days]
    pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), path, compression="NONE", write_statistics=False, row_group_size=1)
    sha = file_digest(path)
    shard = Shard(source, "sample", code, days, path.stat().st_size, sha, stamp, stamp, stamp, "a"*64)
    version = lake.publish(shard, path)
    info = dict(origin=shard.origin, received=stamp.isoformat(), approved=stamp.isoformat())
    from rebuild_fixture import STOCK_ACCOUNT
    control(tmp_path, study=dict(account=STOCK_ACCOUNT, period=20, pricing="raw"), name="three", source=source, fields=["open_e4", "close_e4", "volume"],
            scope="development", active=True, approved=stamp.isoformat(), expires=None, symbols=[code],
            warmup=[str(days[0])], development=list(map(str, days[1:])), sources={"2025": info},
            snapshot=version, objects=[sha])
    return load_window(tmp_path, "three")


def test_precise_window_is_read_only(tmp_path, sample):
    def files():
        return {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in tmp_path.rglob("*") if p.is_file()}
    before = files()
    seen = []
    table = read_window(tmp_path, sample, before_read=lambda path: seen.append(path.stem))
    assert seen == sample["objects"]
    assert table["open_e4"].to_pylist() == [100000, 100000]
    assert table.schema.metadata[b"snapshot"] == str(sample["snapshot"]).encode()
    assert files() == before


def test_rejected_before_payload(tmp_path, sample):
    for change in (dict(active=False), dict(scope="validation"), dict(observations_only=True),
                   dict(expires="2025-01-04T00:00:00Z"), dict(source="other"), dict(snapshot=None)):
        control(tmp_path, **(sample | change))
        with pytest.raises((PermissionError, ValueError)):
            load_window(tmp_path, "three")
    for change in (dict(snapshot=9999), dict(objects=["b"*64]),
                   dict(sources={"2025": sample["sources"]["2025"] | {"origin": "b"*64}})):
        control(tmp_path, **(sample | change))
        with pytest.raises((PermissionError, ValueError)):
            read_window(tmp_path, load_window(tmp_path, "three"), before_read=lambda _: pytest.fail("unexpected read"))


def test_revoked_during_read(tmp_path, sample):
    with pytest.raises(PermissionError):
        read_window(tmp_path, sample, before_read=lambda _: control(tmp_path, active=False))


def test_subsets_and_offline_only(tmp_path, sample):
    def read(**scope):
        return read_window(tmp_path, sample, before_read=lambda _: None, **scope)

    one = read(days=sample["development"], symbols=sample["symbols"])
    assert one.num_rows == 1 and str(one["session"][0]) == sample["development"][0]
    for scope in (dict(days=[]), dict(days=["2026-01-01"]), dict(symbols=["000002.XSHE"]),
                  dict(symbols=sample["symbols"] * 2)):
        with pytest.raises(PermissionError):
            read(**scope)
    (tmp_path / "PrajnaData/catalog.sqlite-wal").touch()
    with pytest.raises(PermissionError, match="offline"):
        read()


def test_catalog_changed_during_read_and_scratch_removed(tmp_path, sample, monkeypatch, tmp_path_factory):
    scratch = tmp_path_factory.mktemp("scratch")
    monkeypatch.setattr("prajna.stock_window.gettempdir", lambda: str(scratch))

    def change(_):
        files = list(scratch.glob("*/catalog.sqlite"))
        assert len(files) == 1 and files[0].stat().st_mode & 0o077 == 0
        (tmp_path / "PrajnaData/catalog.sqlite").touch()

    with pytest.raises(PermissionError, match="catalog changed"):
        read_window(tmp_path, sample, before_read=change)
    assert not list(scratch.iterdir())


def test_public_stock_run_then_read_only_show(tmp_path, sample, monkeypatch):
    from contextlib import nullcontext

    from prajna import app, worker

    control(tmp_path, data_kind="synthetic")
    output = tmp_path.parent / (tmp_path.name + "-result")
    monkeypatch.setattr(worker, "session", lambda: nullcontext(None))
    report = app.execute(output, "three", period=1, workspace=tmp_path)
    assert report["data_kind"] == "synthetic"
    assert report["rows"][-1]["scores"] == {}
    assert report["rows"][-1]["benchmark"]["nav"] == "100000"
    assert app.execute(output, "three", period=1, workspace=tmp_path, show=True) == report
    control(tmp_path, active=False)
    with pytest.raises(PermissionError):
        app.execute(output, "three", period=1, workspace=tmp_path, show=True)


def test_declaration_read_once_and_modified_selection_rejected(tmp_path, sample, monkeypatch):
    monkeypatch.setattr(json, "load", lambda *_: pytest.fail("window reread"))
    assert read_window(tmp_path, sample, before_read=lambda _: True).num_rows == 2
    sample["symbols"].append("000002.XSHE")
    with pytest.raises(PermissionError):
        read_window(tmp_path, sample, before_read=lambda _: pytest.fail("unexpected payload"))
