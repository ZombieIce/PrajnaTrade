from datetime import date, timedelta
from hashlib import sha256

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

pytest.importorskip("duckdb")
from prajna_core.data.daily_lake import DailyLake, MinuteLake
from prajna_core.data.minute_intake import ingest_minutes
from prajna_core.data.pool_minutes import closes

CODE = "601398.XSHG"
DAY = date(2025, 1, 6)
TIMES = closes(DAY, 1)
NOW = TIMES[-1] + timedelta(minutes=30)


def test_minute_shares_catalog_and_physical_scope(tmp_path):
    root = tmp_path / "lake"
    daily = DailyLake.create(root, lambda *_: True)
    lake = MinuteLake(root, lambda *_: True)
    path = tmp_path / "raw.parquet"
    rows = [
        dict(
            ts=int(t.timestamp() * 1000),
            symbol=s,
            open=2.0,
            high=2.0,
            low=2.0,
            close=2.0,
            volume=0.0 if i == 0 else 100.0,
            amount=0.0 if i == 0 else 200.0,
        )
        for i, t in enumerate(TIMES)
        for s in (CODE, "600001.XSHG")
    ]
    pq.write_table(pa.Table.from_pylist(rows), path)
    digest = sha256(path.read_bytes()).hexdigest()

    def put(permit):
        return ingest_minutes(
            lake, path, digest, {CODE: (DAY,)}, part="a", received=NOW, permit=permit
        )

    with pytest.raises(PermissionError):
        put(lambda *_: False)
    v = put(lambda *_: True)
    assert put(lambda *_: True) == v
    few = (TIMES[0], TIMES[1], TIMES[-1])

    def check(reader):
        got = reader.read(CODE, few, ("volume",), as_of=NOW, version=v)
        assert got["volume"].to_pylist() == [0, 100, 100]
        assert tuple(got["session"].to_pylist()) == few

    check(lake)
    with pytest.raises(ValueError):
        daily.read(CODE, (DAY,), ("volume",), as_of=NOW)
    with pytest.raises(ValueError):
        lake.read(CODE, few, ("volume",), as_of=TIMES[1])
    with pytest.raises(ValueError):
        lake.read("600001.XSHG", few, ("volume",), as_of=NOW)
    daily.backup(tmp_path / "copy")
    check(MinuteLake(tmp_path / "copy", lambda s, c, t, f: t in few))


def test_same_original_second_day_on_demand(tmp_path):
    root = tmp_path / "new"
    lake = MinuteLake.create(root, lambda *_: True)
    second = DAY + timedelta(days=1)
    received = NOW + timedelta(days=1)
    path = tmp_path / "two_days.parquet"
    rows = [
        dict(
            ts=int(t.timestamp() * 1000),
            symbol=CODE,
            open=1.0,
            high=1.0,
            low=1.0,
            close=1.0,
            volume=100.0,
            amount=100.0,
        )
        for day in (DAY, second)
        for t in closes(day, 1)
    ]
    pq.write_table(pa.Table.from_pylist(rows), path)
    digest = sha256(path.read_bytes()).hexdigest()

    def put(day):
        return ingest_minutes(
            lake,
            path,
            digest,
            {CODE: (day,)},
            part="two",
            received=received,
            permit=lambda s, p, h: p == "two" and h == digest,
        )

    v = put(DAY)
    assert put(second) == v + 1
    assert put(DAY) == v + 1
    wanted = (TIMES[1], closes(second, 1)[-1])
    assert len(lake.read(CODE, wanted, ("close_e4",), as_of=received)) == 2
