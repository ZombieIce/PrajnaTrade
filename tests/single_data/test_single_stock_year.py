"""Offline sealed annual intake and bounded re-materialization."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prajna.data import stock_year
from prajna.data.daily_lake import DailyLake, Shard
from prajna.data.daily_parquet import SCHEMA
from prajna.data.stock_year import archive_year, select_stock


def annual_sample(
    tmp_path,
    conflict=None,
    outliers=False,
    more=False,
    odd=False,
    zero=None,
    partial=False,
    gaps=False,
):
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    d = date(2025, 1, 2)
    rows = [
        dict(
            ts=1735776000000,
            symbol=s,
            open=10.0,
            high=11.0,
            low=9.0,
            close=10.0,
            volume=100.0,
            amount=1000.0,
        )
        for s in ("000001.XSHE", "601398.XSHG")
    ]
    rows[0].update(volume=150.0, amount=1500.0)
    if conflict in ("prelisting", "wrong-exchange"):
        rows[0].update(symbol="920067.XBSE")
    rows[1].update(volume=200.0, amount=2800.0)
    extra = d + timedelta(days=1)
    b_share = "200016.XSHE"
    rows.append(dict(rows[0], symbol=b_share))
    bars = rows.copy()
    if conflict == "one-price":
        bars[0] = dict(
            rows[0],
            open=6.03,
            high=6.03,
            low=6.03,
            close=6.03,
            volume=208631900.0,
            amount=1258050976.0,
        )
    if zero is not None:
        bars[0] = dict(rows[0], volume=0.0, amount=zero, high=10.0, low=10.0)
    if odd:
        bars[0] = dict(rows[0], volume=149.0, amount=1300.0)
    if conflict == "precision":
        bars[0] = dict(rows[0], amount=1500.90625)
    if more:
        bars.append(dict(rows[0], ts=1735862400000, volume=500.0, amount=5000.0))
    if outliers:
        bars[0] = dict(rows[0], volume=2000.0, amount=16000.0)
        bars.append(
            dict(
                rows[0],
                ts=1735862400000,
                volume=200.0,
                high=110.0,
                amount=32999.99999999999 if outliers == "tail" else 33000.0,
            )
        )
    if gaps:
        new = dict(rows[0], symbol="000002.XSHE", ts=1735862400000, volume=100.0, amount=1000.0)
        rows.append(new)
        bars.append(new)
    dates = (d, extra) if partial or more or outliers or gaps else (d,)
    files = []
    for path, records in [
        ("stock/1d/2025.parquet", bars),
        ("reference/trade_calendar.parquet", [dict(date=x, is_open=True) for x in dates]),
        (
            "reference/securities_master.parquet",
            [
                dict(
                    symbol=r["symbol"],
                    board="b_share" if r["symbol"] == b_share or conflict == "board" else "main",
                    list_date=extra if r["symbol"] == "000002.XSHE" else d,
                    bse_list_date=extra if r["symbol"].endswith(".XBSE") else None,
                    delist_date=d
                    if conflict == "delisting"
                    else extra
                    if r["symbol"] == "601398.XSHG"
                    else date(2027, 1, 2),
                    delist_date_basis="exchange_record",
                    list_date_is_first_bar=False,
                )
                for r in rows
            ],
        ),
    ]:
        if "securities_master" in path and conflict == "prelisting":
            records[0]["board"] = "bse"
        p = tmp_path / path.split("/")[-1]
        pq.write_table(pa.Table.from_pylist(records), p)
        files.append(
            dict(
                path=path,
                state="sealed",
                size=p.stat().st_size,
                sha256=sha256(p.read_bytes()).hexdigest(),
                rows=len(records),
            )
        )
    m = tmp_path / "manifest.json"
    m.write_text(
        json.dumps(dict(manifest_version="test", built_at="2026-01-02T00:00:00+00:00", files=files))
    )
    now = datetime(2026, 1, 3, tzinfo=UTC)
    return (lake, tmp_path, 2025, sha256(m.read_bytes()).hexdigest(), now, now)


@pytest.mark.parametrize("conflict", [None, "board", "delisting", "wrong-exchange"])
def test_archive_is_not_a_strategy_table(tmp_path, conflict):
    args = annual_sample(tmp_path, conflict, gaps=not conflict)
    lake, _, _, _, _, now = args
    m = tmp_path / "manifest.json"
    b_share = "200016.XSHE"
    d = date(2025, 1, 2)
    extra = d + timedelta(days=1)
    with pytest.raises(PermissionError):
        archive_year(*args, permit=lambda *_: False)

    def allow(*_):
        return True

    if conflict:
        with pytest.raises(ValueError):
            archive_year(*args, permit=allow)
        return
    v = archive_year(*args, permit=allow)
    assert archive_year(*args, permit=allow) == v
    code = "000001.XSHE"
    with pytest.raises(PermissionError):
        stock_year.assess_stock_year(lake, 2025, permit=lambda *_: False)
    stats = stock_year.assess_stock_year(lake, 2025, permit=allow)
    assert stats["missing"] == 1 and stats["delisting_days"] == 1
    assert stats["stock_rows"] == 3 and stats["odd_lots"] == 1
    assert stats["within_lot"] == 1 and stats["outside_lot"] == 0
    assert stats["rounding_conflicts"] == 1
    halts = [(code, extra, "exchange-notice")]
    with pytest.raises(PermissionError):
        stock_year.assess_stock_year(
            lake, 2025, suspended=halts, permit=lambda s, y, h: y == "2025"
        )
    with pytest.raises(ValueError):
        stock_year.assess_stock_year(lake, 2025, suspended=[(code, d, "conflict")], permit=allow)
    stats = stock_year.assess_stock_year(lake, 2025, suspended=halts, permit=allow)
    select_stock(lake, 2025, {"601398.XSHG": (d,)}, permit=allow)
    assert (
        lake.read("601398.XSHG", (d,), ("amount_e4",), as_of=now)["amount_e4"][0].as_py()
        == 28000000
    )
    assert stats["missing"] == 0 and stats["suspended"] == 1
    with pytest.raises(ValueError):
        select_stock(lake, 2025, {b_share: (d,)}, permit=allow)
    assert lake.inspect({code: (d,)}, ("close_e4",), as_of=now).missing
    w = select_stock(lake, 2025, {code: (d,)}, permit=allow)
    assert lake.read(code, (d,), ("volume",), as_of=now)["volume"].to_pylist() == [200]
    assert w > v and lake.read(code, (d,), ("close_e4",), as_of=now)["close_e4"].to_pylist() == [
        100000
    ]
    with pytest.raises(PermissionError):
        lake.backup(tmp_path / "bad")
    lake.backup(tmp_path / "safe", annual_permit=allow)
    with pytest.raises(PermissionError):
        select_stock(lake, 2025, {code: (d,)}, permit=lambda *_: False)
    updated = json.loads(m.read_text())
    updated["manifest_version"] = "another"
    m.write_text(json.dumps(updated))
    with pytest.raises(ValueError, match="Conflicting annual"):
        archive_year(
            lake, tmp_path, 2025, sha256(m.read_bytes()).hexdigest(), now, now, permit=allow
        )


def test_verified_block_stays_in_totals_and_unexplained_day_is_isolated(tmp_path):
    args = annual_sample(tmp_path, outliers=True)
    lake, _, _, _, _, now = args
    code, other = "000001.XSHE", "601398.XSHG"
    day, bad = date(2025, 1, 2), date(2025, 1, 3)
    evidence = [(code, day, 1000, 60000000, "exchange-42")]

    def allow(*_):
        return True

    with pytest.raises(PermissionError):
        archive_year(*args, permit=lambda s, y, h: y == "2025", block_trades=evidence)
    with pytest.raises(ValueError):
        archive_year(*args, permit=allow, block_trades=[(code, day, 1000, 10000, "wrong")])
    with pytest.raises(ValueError, match="Duplicate"):
        archive_year(*args, permit=allow, block_trades=evidence * 2)
    checks = 0

    def expires(source, label, digest):
        nonlocal checks
        if label.endswith("/block-trades"):
            checks += 1
        return checks < 2

    with pytest.raises(PermissionError):
        archive_year(*args, permit=expires, block_trades=evidence)
    first = archive_year(*args, permit=allow, block_trades=evidence)
    assert archive_year(*args, permit=allow, block_trades=evidence) == first
    with pytest.raises(ValueError):
        archive_year(*args, permit=allow, block_trades=[])
    summary = stock_year.assess_stock_year(lake, 2025, permit=allow)
    assert summary["quarantined"] == [[code, str(bad)]]
    plan = {code: (day, bad), other: (day,)}
    with pytest.raises(PermissionError):
        select_stock(lake, 2025, plan, permit=lambda s, y, h: y == "2025")
    with pytest.raises(ValueError, match="quarantined"):
        select_stock(lake, 2025, {code: (bad,)}, permit=allow)
    version = select_stock(lake, 2025, plan, permit=allow)
    assert select_stock(lake, 2025, plan, permit=allow) == version
    fields = ("volume", "amount_e4")
    state = lake.inspect(plan, fields, as_of=now, version=version)
    assert state.missing == {code: (bad,)}
    assert state.block_trades == {(code, day)}
    assert not lake.inspect(plan, ("close_e4",), as_of=now).block_trades
    with pytest.raises(ValueError, match="Incomplete"):
        lake.read_pool(plan, fields, as_of=now)
    got = lake.read(code, (day,), fields, as_of=now)
    assert got["volume"][0].as_py() == 2000 and got["amount_e4"][0].as_py() == 160000000
    assert lake.read(other, (day,), fields, as_of=now)["volume"][0].as_py() == 200
    with pytest.raises(PermissionError):
        lake.backup(tmp_path / "denied", annual_permit=lambda s, y, h: y == "2025")
    lake.backup(tmp_path / "copy", annual_permit=allow)
    restored = DailyLake(tmp_path / "copy", lambda *_: True)
    assert restored.inspect(plan, fields, as_of=now, version=version) == state
    assert restored.read(code, (day,), fields, as_of=now).equals(got)


def test_turnover_boundary_after_cash_normalization(tmp_path):
    args = annual_sample(tmp_path, outliers="tail")

    def allow(*_):
        return True

    archive_year(*args, permit=allow)
    summary = stock_year.assess_stock_year(args[0], 2025, permit=allow)
    assert summary["quarantined"] == [["000001.XSHE", "2025-01-02"], ["000001.XSHE", "2025-01-03"]]


def test_stock_block_cannot_follow_a_new_origin(tmp_path):
    args = annual_sample(tmp_path, outliers=True)
    lake, _, _, _, _, now = args
    code, day = "000001.XSHE", date(2025, 1, 2)

    def allow(*_):
        return True

    archive_year(*args, permit=allow, block_trades=[(code, day, 1000, 60000000, "exchange")])
    select_stock(lake, 2025, {code: (day,)}, permit=allow)
    path = next((lake.data / "main" / "daily").glob("*.parquet"))
    origin = sha256((tmp_path / "2025.parquet").read_bytes()).hexdigest()
    part = Shard(
        "quark-stock-1d",
        "2025/" + code,
        code,
        (day,),
        path.stat().st_size,
        sha256(path.read_bytes()).hexdigest(),
        now,
        now,
        now,
        "b" * 64,
    )
    with pytest.raises(PermissionError, match="annual authority"):
        lake.publish(replace(part, public=None, origin=origin), path)
    with pytest.raises(ValueError):
        lake.publish(part, path, replaces=origin)


@pytest.mark.parametrize("with_proof", [False, True])
def test_direct_batch_cannot_fill_an_exception_with_another_bar(tmp_path, with_proof):
    args = annual_sample(tmp_path, outliers=True)
    lake, _, _, _, _, now = args
    code, day = "000001.XSHE", date(2025, 1, 2)

    def allow(*_):
        return True

    trades = [(code, day, 1000, 60000000, "exchange")] if with_proof else []
    archive_year(*args, permit=allow, block_trades=trades)
    path = tmp_path / "other.parquet"
    row = [code, day, 100000, 110000, 90000, 100000, 2000, 200000000]
    table = pa.Table.from_arrays(
        [pa.array([v], type=f.type) for f, v in zip(SCHEMA, row, strict=True)], schema=SCHEMA
    )
    pq.write_table(
        table,
        path,
        row_group_size=1,
        write_statistics=False,
        use_dictionary=False,
        compression="NONE",
    )
    part = Shard(
        "quark-stock-1d",
        "2025/" + code,
        code,
        (day,),
        path.stat().st_size,
        sha256(path.read_bytes()).hexdigest(),
        None,
        now,
        now,
        sha256((tmp_path / "2025.parquet").read_bytes()).hexdigest(),
    )
    with pytest.raises(ValueError, match="annual exception"):
        lake.publish_batch([(part, path)], permit=allow)
    for origin in (part.origin, "c" * 64):
        with pytest.raises(ValueError, match="sealed annual"):
            lake.publish(replace(part, public=now, origin=origin), path)


def test_month_market_and_prepared_pool_share_one_snapshot(tmp_path):
    from prajna.data.stock_month import publish_month, read_stocks

    args = annual_sample(tmp_path)
    lake, _, _, _, _, now = args
    day = date(2025, 1, 2)
    code, other = "000001.XSHE", "601398.XSHG"
    plan = {other: (day,), code: (day,)}

    def allow(*_):
        return True

    archive_year(*args, permit=allow)
    v = publish_month(lake, (day,), permit=allow)
    assert publish_month(lake, (day,), permit=allow) == v
    fields = ("volume", "amount_e4")
    seen = []
    data = read_stocks(lake, plan, fields, as_of=now, version=v, before_read=seen.append)
    assert data["symbol"].to_pylist() == [code, other]
    assert data["volume"].to_pylist() == [200, 200]
    assert len(seen) == 1 and pq.read_metadata(seen[0]).row_group(0).num_rows == 2
    small = {other: (day,)}
    with pytest.raises(ValueError, match="601398.XSHG.*2025-01-02"):
        read_stocks(lake, small, fields, as_of=now, before_read=seen.append)
    assert len(seen) == 1
    select_stock(lake, 2025, small, permit=allow)
    one = read_stocks(lake, small, fields, as_of=now, before_read=seen.append)
    assert one["symbol"].to_pylist() == [other] and seen[-1] != seen[0]
    assert one["amount_e4"].to_pylist() == [28000000]
    with pytest.raises(PermissionError):
        read_stocks(
            DailyLake(lake.root, lambda *_: False), plan, fields, as_of=now, before_read=seen.append
        )
    assert len(seen) == 2


def test_market_merge_restart_bounds_and_backup(tmp_path):
    from prajna.data.stock_month import publish_month, read_stocks

    args = annual_sample(tmp_path, more=True)
    lake, _, _, _, _, now = args
    code = "000001.XSHE"
    first, second = date(2025, 1, 2), date(2025, 1, 3)

    def allow(*_):
        return True

    archive_year(*args, permit=allow)
    v = publish_month(lake, (first,), permit=allow)
    only = {code: (second,)}

    def read(reader, **kw):
        return read_stocks(reader, only, ("volume",), as_of=now, **kw)["volume"].to_pylist()

    with pytest.raises(ValueError, match="2025-01-03"):
        read(lake, version=v)
    u = publish_month(lake, (second,), permit=allow)
    assert u > v and read(lake, version=u) == [500]
    checks = 0

    def expire(*_):
        nonlocal checks
        checks += 1
        return checks == 1

    with pytest.raises(PermissionError):
        publish_month(lake, (first, second), permit=expire)
    assert publish_month(lake, (second,), permit=allow) == u
    m = publish_month(lake, (first, second), permit=allow)
    assert m > u and publish_month(lake, (second,), permit=allow) == m
    paths = []
    reopened = DailyLake(lake.root, allow)
    assert read(reopened, version=u, before_read=paths.append) == [500]
    assert read(reopened, before_read=paths.append) == [500]
    assert paths[0] != paths[1]
    assert pq.read_metadata(paths[1]).num_row_groups == 2
    with lake.connect() as c:
        assert c.execute(
            "select count(*),count(distinct (session,symbol)) from market"
        ).fetchone() == (3, 3)
        assert c.execute("select count(*) from ducklake_list_files('dl','market')").fetchone() == (
            1,
        )
    revoked = False

    def revoke(_):
        nonlocal revoked
        revoked = True

    with pytest.raises(PermissionError):
        read(DailyLake(lake.root, lambda *_: not revoked), before_read=revoke)
    target = tmp_path / "backup"
    lake.backup(target, annual_permit=allow)
    restored = DailyLake(target, allow)
    assert read(restored) == [500] and read(restored, version=u) == [500]
    with pytest.raises(PermissionError):
        DailyLake(lake.root, lambda *_: False).backup(tmp_path / "forbidden", annual_permit=allow)
    path = paths[1]
    path.chmod(0o600)
    with lake.connect() as c:
        chunks = json.loads(
            c.execute("select chunks from market_days where session=?", [second]).fetchone()[0]
        )
    with path.open("r+b") as f:
        f.seek(chunks["volume"][0])
        f.write(bytes([255]))
    path.chmod(0o400)
    with pytest.raises(ValueError):
        read(lake)
    with pytest.raises(ValueError):
        lake.backup(tmp_path / "damaged", annual_permit=allow)


@pytest.mark.parametrize("case", ["blocked", "mixed", "denied"])
def test_month_scope_before_reading(tmp_path, case, monkeypatch):
    from pathlib import Path

    from prajna.data.stock_month import publish_month, read_stocks

    args = annual_sample(tmp_path, more=True, odd=case == "blocked")
    lake, _, _, _, _, now = args
    first, second = date(2025, 1, 2), date(2025, 1, 3)

    def allow(*_):
        return True

    archive_year(*args, permit=allow)
    publish_month(lake, (first, second), permit=allow)
    if case == "denied":
        opened = []
        orig = Path.open

        def observe(self, *a, **kw):
            if self.parent.name == "market":
                opened.append(self)
            return orig(self, *a, **kw)

        monkeypatch.setattr(Path, "open", observe)
        with pytest.raises(PermissionError):
            DailyLake(lake.root, lambda *_: False).backup(tmp_path / "denied", annual_permit=allow)
        assert not opened
        return
    other = "601398.XSHG"
    if case == "mixed":
        select_stock(lake, 2025, {other: (first,)}, permit=allow)
    request = {other: (first,), "000001.XSHE": (second,)}
    seen = []
    got = read_stocks(lake, request, ("volume",), as_of=now, before_read=seen.append)
    assert got["volume"].to_pylist() == [200, 500]
    assert len(seen) == (2 if case == "mixed" else 1)


def test_stock_cash_rounded_once_in_market_and_precise_reads(tmp_path):
    from prajna.data.stock_month import read_stocks, refresh_year

    args = annual_sample(tmp_path, "precision", more=True)

    def allow(*_):
        return True

    refresh_year(*args, permit=allow)
    quality = stock_year.assess_stock_year(args[0], 2025, permit=allow)
    assert quality["rounded_cash"] == 1 and quality["outside_lot"] == 0
    assert quality["quarantined"] == []
    lake, _, year, _, _, now = args
    plan = {"000001.XSHE": (date(year, 1, 2), date(year, 1, 3))}
    with lake.connect() as c:
        assert c.execute(
            "select amount_e4 from market where symbol='000001.XSHE' order by session"
        ).fetchall() == [(15009100,), (50000000,)]
    select_stock(lake, year, plan, permit=allow)
    assert read_stocks(lake, plan, ("amount_e4",), as_of=now)["amount_e4"].to_pylist() == [
        15009100,
        50000000,
    ]


@pytest.mark.parametrize("zero", [0.0, None])
def test_bse_prelisting_requires_a_zero_print(tmp_path, zero):
    from prajna.data.stock_month import read_stocks, refresh_year

    args = annual_sample(tmp_path, "prelisting", more=True, zero=zero)
    lake, _, year, _, _, now = args

    def allow(*_):
        return True

    if zero is None:
        with pytest.raises(ValueError, match="listing"):
            refresh_year(*args, permit=allow)
        return
    refresh_year(*args, permit=allow)
    stats = stock_year.assess_stock_year(lake, year, permit=allow)
    symbol = "920067.XBSE"
    assert stats["prelisting"] == [[symbol, "2025-01-02"]]
    assert not stats["quarantined"] and not stats["missing"] and not stats["suspended"]
    plan = {symbol: (date(year, 1, 3),)}
    select_stock(lake, year, plan, permit=allow)
    assert read_stocks(lake, plan, ("volume",), as_of=now)["volume"].to_pylist() == [500]
    with pytest.raises(ValueError):
        read_stocks(lake, {symbol: (date(year, 1, 2),)}, ("volume",), as_of=now)


def test_nontrading_placeholder_and_archived_replay(tmp_path):
    from prajna.data.stock_month import read_stocks, refresh_year

    args = annual_sample(tmp_path, more=True, zero=0.0)
    lake, _, year, _, _, now = args

    def allow(*_):
        return True

    v = archive_year(*args, permit=allow)
    quality = stock_year.assess_stock_year(lake, year, permit=allow)
    assert quality["zero_prints"] == quality["quarantined"] == [["000001.XSHE", "2025-01-02"]]
    assert quality["suspended"] == 0
    assert refresh_year(*args, permit=allow) > v

    def read(day):
        return read_stocks(lake, {"000001.XSHE": (date(2025, 1, day),)}, ("volume",), as_of=now)

    assert read(3)["volume"].to_pylist() == [500]
    with pytest.raises(ValueError):
        read(2)


def test_unbalanced_zero_rejected(tmp_path):
    with pytest.raises(ValueError, match="Invalid annual"):
        archive_year(*annual_sample(tmp_path, zero=1.0), permit=lambda *_: True)


def test_previous_cash_rule_only_blocks_affected_projections(tmp_path):
    from prajna.data.market_daily import ingest_bars

    args = annual_sample(tmp_path)
    lake, _, year, _, _, now = args

    def allow(*_):
        return True

    archive_year(*args, permit=allow)
    with lake.connect() as c:
        q = json.loads(c.execute("select assessment from stock_intake").fetchone()[0])
        q.pop("cash_rule", None)
        c.execute("update stock_intake set assessment=?", [json.dumps(q)])
    with pytest.raises(ValueError, match="Refresh annual"):
        select_stock(lake, year, {"000001.XSHE": (date(year, 1, 2),)}, permit=allow)
    path = tmp_path / "standalone.parquet"
    day = date(2024, 1, 2)
    row = pq.read_table(tmp_path / "2025.parquet").slice(0, 1).to_pylist()[0]
    row["ts"] = (day - date(1970, 1, 1)).days * 86400000
    pq.write_table(pa.Table.from_pylist([row]), path)
    ingest_bars(
        lake,
        path,
        sha256(path.read_bytes()).hexdigest(),
        {row["symbol"]: (day,)},
        source="quark-stock-1d",
        part="2024",
        permit=allow,
        public=now,
        received=now,
        approved=now,
    )
    assert lake.read(row["symbol"], (day,), ("amount_e4",), as_of=now)["amount_e4"].to_pylist() == [
        15000000
    ]


def test_reject_premature_seal(tmp_path):
    a = annual_sample(tmp_path)
    path = tmp_path / "manifest.json"
    doc = json.loads(path.read_text())
    doc["built_at"] = "2025-01-02T06:59:59+00:00"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        archive_year(*a[:3], sha256(path.read_bytes()).hexdigest(), *a[4:], permit=lambda *_: True)


def test_partial_month_refill_preserves_receipt_and_backup_rechecks(tmp_path):
    from prajna.data.stock_month import refresh_year

    args = annual_sample(tmp_path, more=True)
    lake, _, year, _, _, now = args
    plan = {"000001.XSHE": (date(2025, 1, 2), date(2025, 1, 3))}
    revoked = False

    def allow(*_):
        return not revoked

    archive_year(*args, permit=allow)
    select_stock(lake, year, plan, permit=allow)
    future = now + timedelta(hours=1)
    v = refresh_year(*args[:4], future, future, permit=allow)
    assert select_stock(lake, year, plan, permit=allow) == v

    def scope(_src, s, *_):
        nonlocal revoked
        if s == "601398.XSHG":
            revoked = True
        return True

    with pytest.raises(PermissionError):
        DailyLake(lake.root, scope).backup(tmp_path / "late", annual_permit=allow)
    assert not (tmp_path / "late").exists()


def revise_delivery(args, *, release, close=None, add=False, cutoff="2025-01-02"):
    lake, root, year, _, received, approved = args
    original = root / "2025.parquet"
    rows = pq.read_table(original).to_pylist()
    if add:
        rows.append(dict(rows[0], ts=1735862400000))
    if close is not None:
        rows[0]["close"] = close
    if add or close is not None:
        pq.write_table(pa.Table.from_pylist(rows), original)
    path = root / "manifest.json"
    doc = json.loads(path.read_bytes())
    doc["manifest_version"] = release
    doc["files"][0].update(
        size=original.stat().st_size,
        sha256=sha256(original.read_bytes()).hexdigest(),
        rows=len(rows),
        state="open",
        min_date="2025-01-02",
        max_date=cutoff,
    )
    path.write_text(json.dumps(doc))
    return lake, root, year, sha256(path.read_bytes()).hexdigest(), received, approved


def test_year_pin_correction_and_recovery(tmp_path):
    from prajna.data.stock_month import read_stocks, refresh_year

    a = revise_delivery(annual_sample(tmp_path, partial=True), release="r1")
    lake, _, year, _, _, now = a
    s, t = "000001.XSHE", "601398.XSHG"
    day, last = date(2025, 1, 2), date(2025, 1, 3)

    def allow(*_):
        return True

    def sync(args, through=day, **kw):
        return refresh_year(*args, through=through, permit=allow, **kw)

    def read(lake, ask, v=None):
        return read_stocks(lake, ask, ("close_e4",), as_of=now, version=v)["close_e4"].to_pylist()

    plan = {s: (day,), t: (day,)}
    small = {s: (day,)}
    with pytest.raises(ValueError):
        sync(a, last)
    v = sync(a)
    assert sync(a) == v
    assert stock_year.assess_stock_year(lake, year, permit=allow)["missing"] == 0
    q = select_stock(lake, year, small, permit=allow)
    b = revise_delivery(a, release="r2")
    later = now + timedelta(minutes=1)
    b = (*b[:4], later, later)
    w = sync(b, replaces=a[3])
    with pytest.raises(ValueError):
        read(lake, plan, w)
    now = later
    assert read(lake, small, w) == [100000]
    assert select_stock(lake, year, small, permit=allow) == w
    c = revise_delivery(b, release="r3", close=10.5, add=True, cutoff=str(last))
    with pytest.raises(ValueError):
        sync(c, last, replaces=a[3])
    assert read(lake, plan) == [100000, 100000]
    # Losing source rights just before commit must leave the entire previous version intact.
    attempts = 0

    def expire(src, yr, key):
        nonlocal attempts
        if key == c[3]:
            attempts += 1
        return attempts < 5

    with pytest.raises(PermissionError):
        refresh_year(*c, through=last, replaces=b[3], permit=expire)
    assert read(DailyLake(lake.root, allow), small) == [100000]
    commits = []
    held = read_stocks(
        lake,
        plan,
        ("close_e4",),
        as_of=now,
        before_read=lambda _: commits.append(sync(c, last, replaces=b[3])),
    )
    assert held["close_e4"].to_pylist() == [100000, 100000]
    (x,) = commits
    assert x > w and sync(c, last, replaces=b[3]) == x
    assert read(lake, plan) == [105000, 100000]
    assert read(lake, small, q) == [100000]
    assert read(lake, small) == [105000]
    assert read(lake, {s: (last,)}) == [100000]
    assert select_stock(lake, year, {s: (day, last)}, permit=allow) == x
    assert read(lake, small) == [105000]
    lake.backup(tmp_path / "backup", annual_permit=allow)
    restored = DailyLake.restore(
        tmp_path / "backup", tmp_path / "other", allow, annual_permit=allow
    )
    assert read(restored, small, q) == [100000] and read(restored, small) == [105000]
    d = revise_delivery(c, release="r4", close=10.75, cutoff=str(last))
    sync((restored, *d[1:]), last, replaces=c[3])
    assert read(restored, plan) == [107500, 100000]
    assert read(lake, plan) == [105000, 100000]
    original = tmp_path / "2025.parquet"
    pq.write_table(pq.read_table(original).slice(0, 3), original)
    e = revise_delivery(c, release="r5")
    with pytest.raises(ValueError, match="withdrawn"):
        sync(e, replaces=c[3])
    sync(e, replaces=c[3], withdrawn=(last,))
    with pytest.raises(ValueError, match="Incomplete"):
        read(lake, {s: (last,)})
    assert read(lake, {s: (last,)}, x) == [100000]
    assert read(lake, small) == [107500]


def test_lot_evidence_requires_exact_source_and_same_price(tmp_path, monkeypatch):
    from prajna.data.stock_month import read_stocks, refresh_year

    a = annual_sample(tmp_path, conflict="one-price")
    lake, _, year, manifest, _, now = a
    day = date(year, 1, 2)
    symbol = "000001.XSHE"
    ref = stock_year.LotCheck(
        symbol, day, (60300,) * 4, 208631999, 12580509540000, "1" * 64, now, now
    )

    def allow(*_):
        return True

    earlier = refresh_year(*a, permit=allow)
    now += timedelta(minutes=1)
    a = (*a[:-1], now)
    with pytest.raises(ValueError, match="independent"):
        refresh_year(
            *a,
            permit=allow,
            lot_checks=[
                replace(ref, digest=sha256((tmp_path / "2025.parquet").read_bytes()).hexdigest())
            ],
            replaces=manifest,
        )
    for bad in (
        replace(ref, source="quark-stock-1d"),
        replace(ref, approved=now + timedelta(days=1)),
    ):
        with pytest.raises(ValueError, match="source or clock"):
            refresh_year(*a, permit=allow, lot_checks=[bad], replaces=manifest)
    with pytest.raises(PermissionError):
        refresh_year(*a, permit=lambda s, k, h: k == str(year), lot_checks=[ref], replaces=manifest)
    with pytest.raises(ValueError, match="Duplicate"):
        refresh_year(*a, permit=allow, lot_checks=[ref, ref], replaces=manifest)
    with pytest.raises(ValueError):
        refresh_year(*a, permit=allow, lot_checks=[ref])
    v = refresh_year(*a, permit=allow, lot_checks=[ref], replaces=manifest)
    assert v > earlier and refresh_year(*a, permit=allow, lot_checks=[ref]) == v
    result = stock_year.assess_stock_year(lake, year, permit=allow)
    assert result["quarantined"] == [] and len(result["lot_rows"]) == 1
    assert not result["block_rows"]
    plan = {symbol: (day,)}
    fields = ("volume", "amount_e4")
    select_stock(lake, year, plan, permit=allow)
    state = lake.inspect(plan, fields, as_of=now)
    assert state.lot_checks == {(symbol, day)} and not state.block_trades
    assert not lake.inspect(plan, ("volume",), as_of=now).lot_checks
    got = read_stocks(lake, plan, fields, as_of=now)
    assert got["volume"][0].as_py() == 208631900 and got["amount_e4"][0].as_py() == 12580509760000
    with pytest.raises(ValueError, match="Incomplete"):
        read_stocks(lake, plan, fields, as_of=now, version=earlier)
    with pytest.raises(PermissionError):
        lake.backup(tmp_path / "copy", annual_permit=lambda s, k, h: k == str(year))
    old = state.version
    other = "601398.XSHG"
    select_stock(lake, year, {other: (day,)}, permit=allow)
    original = DailyLake.stage_batch
    indexed = []

    def collect(db, c, items, **kw):
        indexed.extend(p.symbol for p, _ in items)
        return original(db, c, items, **kw)

    monkeypatch.setattr(DailyLake, "stage_batch", collect)
    current = manifest
    for index, as_block in enumerate([True, False]):
        path = tmp_path / "manifest.json"
        data = json.loads(path.read_text())
        data["manifest_version"] = f"switch-{index}"
        path.write_text(json.dumps(data))
        revision = sha256(path.read_bytes()).hexdigest()
        now += timedelta(minutes=1)
        refresh_year(
            lake,
            tmp_path,
            year,
            revision,
            a[4],
            now,
            permit=allow,
            replaces=current,
            lot_checks=[] if as_block else [ref],
            block_trades=[(symbol, day, 1000000, 60306190000, "exchange")] if as_block else [],
        )
        checked = lake.inspect(plan, fields, as_of=now)
        assert indexed == [symbol] * (index + 1)
        assert bool(checked.block_trades) == as_block and bool(checked.lot_checks) != as_block
        assert lake.inspect(plan, fields, as_of=now, version=old).lot_checks == {(symbol, day)}
        current = revision


def test_lot_limits_do_not_use_implied_volume():
    matches = stock_year.matches_lot_check

    # Comparison quantities are actual shares. All currency values use 1/10000 yuan.
    def check(
        price=60300,
        volume=208631900,
        shares=208631999,
        amount=12580509760000,
        cash=12580509540000,
        prices=(60300,) * 4,
        ref="a" * 64,
    ):
        return matches(price, price, volume, amount, (prices, shares, cash, ref))

    assert check()
    assert check(352800, 51708000, 51708099, 18242617801600, 18242617327200, (352800,) * 4)
    assert not check(shares=208632000, cash=208632000 * 60300)
    assert not check(shares=208631900, cash=208631900 * 60300)
    assert not check(shares=208631899, cash=208631899 * 60300)
    assert check(shares=208631901, cash=208631901 * 60300, amount=208631901 * 60300)
    assert not check(prices=(60300, 60300, 60200, 60300))
    assert not check(ref="")
    assert not check(cash=12580509550000)
    assert not check(cash=12580509540400)
    assert not check(amount=12580510040100)
    assert check(amount=12580510040000)
    assert not check(10000, 1000000, 1000099, 10001000000, 10000990000, (10000,) * 4)
    assert not matches(
        60300, 60400, 208631900, 12580509760000, ((60300,) * 4, 208631999, 12580509540000, "b" * 64)
    )


def test_open_year_closes_once_and_rejects_early_seal(tmp_path):
    from prajna.data.stock_month import refresh_year

    def allowed(*_):
        return True

    def seal(args):
        path = tmp_path / "manifest.json"
        doc = json.loads(path.read_bytes())
        doc["files"][0]["state"] = "sealed"
        doc["manifest_version"] += "-closed"
        path.write_text(json.dumps(doc))
        return *args[:3], sha256(path.read_bytes()).hexdigest(), *args[4:]

    a = revise_delivery(annual_sample(tmp_path, partial=True), release="partial")
    first, last = date(2025, 1, 2), date(2025, 1, 3)
    refresh_year(*a, permit=allowed, through=first)
    with pytest.raises(ValueError, match="final session"):
        refresh_year(*seal(a), replaces=a[3], permit=allowed)
    b = revise_delivery(a, release="final", add=True, cutoff=str(last))
    n = refresh_year(*b, permit=allowed, through=last, replaces=a[3])
    closed = seal(b)
    v = refresh_year(*closed, permit=allowed, replaces=b[3])
    assert v == n + 1 and refresh_year(*closed, permit=allowed) == v
    reopened = revise_delivery(closed, release="again", cutoff=str(last))
    with pytest.raises(ValueError, match="reopen"):
        refresh_year(*reopened, through=last, permit=allowed, replaces=closed[3])
    fixed = seal(revise_delivery(closed, release="fixed", close=10.5, cutoff=str(last)))
    assert refresh_year(*fixed, permit=allowed, replaces=closed[3]) == v + 1


def test_no_implicit_seal_without_manifest_max_date(tmp_path):
    with pytest.raises(ValueError, match="final session"):
        archive_year(*annual_sample(tmp_path, partial=True), permit=lambda *_: True)


def test_status_evidence_atomic_and_scoped(tmp_path):
    from prajna.data.stock_month import refresh_year
    from prajna.data.stock_year import inspect_status

    args = annual_sample(tmp_path, gaps=True)
    lake, _, yr, manifest, _, now = args
    a, b = "000001.XSHE", "000002.XSHE"
    first, last = date(2025, 1, 2), date(2025, 1, 3)
    plan = {a: (first, last), b: (first, last), "601398.XSHG": (last,)}

    def allow(*_):
        return True

    def query(db, version, permit=allow):
        return inspect_status(
            db, yr, plan, version=version, as_of=now + timedelta(days=1), permit=permit
        )

    old = refresh_year(*args, permit=allow)
    before = query(lake, old)
    assert before[a, last]["state"] == "unknown"
    assert before[b, first]["state"] == "before_listing"
    assert before["601398.XSHG", last]["state"] == "delisted"
    assert before[b, last]["state"] == "observed"
    kw = dict(
        replaces=manifest,
        suspended=[(a, last, "notice-halt")],
        resumed=[(a, first, "notice-resume")],
    )
    updated = (*args[:-1], now + timedelta(hours=1))

    def no_status(src, part, token):
        return not part.endswith("full-day-halts")

    with pytest.raises(PermissionError):
        refresh_year(*updated, permit=no_status, **kw)
    assert query(lake, old) == before
    v = refresh_year(*updated, permit=allow, **kw)
    assert v > old and refresh_year(*updated, permit=allow, **kw) == v
    after = query(lake, v)
    assert after[a, last]["state"] == "suspended" and after[a, last]["evidence"] == "notice-halt"
    assert after[a, first]["state"] == "resumed" and after[a, first]["evidence"] == "notice-resume"
    with pytest.raises(PermissionError):
        query(lake, v, no_status)
    with pytest.raises(PermissionError):
        query(DailyLake(lake.root, lambda *_: False), v)
    with pytest.raises(ValueError):
        refresh_year(*updated, permit=allow, **dict(kw, resumed=[(a, last, "invalid")]))
    checks = []

    def count_status(src, part, h):
        if part.endswith("full-day-halts"):
            checks.append(h)
        return True

    copy = tmp_path / "status-backup"
    lake.backup(copy, annual_permit=count_status)
    assert len(checks) >= 4
    final = len(checks)
    checks.clear()

    def revoke_last(*args):
        count_status(*args)
        return len(checks) < final

    with pytest.raises(PermissionError):
        lake.backup(tmp_path / "revoked", annual_permit=revoke_last)
    assert not (tmp_path / "revoked").exists()
    other = DailyLake.restore(copy, tmp_path / "restored", allow, annual_permit=allow)
    assert query(other, v) == after and query(other, old) == before


def test_unchanged_projection_skips_encoding(tmp_path, monkeypatch):
    from prajna.data import stock_month

    args = revise_delivery(annual_sample(tmp_path, partial=True), release="r1")
    lake, _, year, _, _, now = args
    day = date(2025, 1, 2)
    last = date(2025, 1, 3)
    plan = {"000001.XSHE": (day,)}

    def allow(*_):
        return True

    stock_month.refresh_year(*args, through=day, permit=allow)
    select_stock(lake, year, plan, permit=allow, bounded=True)
    encoded = []
    real_writer = pq.ParquetWriter
    real_projection = stock_month.write_projection

    def writer(path, *a, **kw):
        if str(path).endswith("month.parquet"):
            encoded.append("month")
        return real_writer(path, *a, **kw)

    def projection(table, path):
        encoded.append("exact")
        return real_projection(table, path)

    monkeypatch.setattr(stock_month.pq, "ParquetWriter", writer)
    monkeypatch.setattr(stock_month, "write_projection", projection)
    b = revise_delivery(args, release="r2")
    stock_month.refresh_year(*b, through=day, replaces=args[3], permit=allow)
    assert not encoded
    c = revise_delivery(b, release="r3", add=True, cutoff=str(last))
    stock_month.refresh_year(*c, through=last, replaces=b[3], permit=allow)
    assert encoded == ["month"]
    assert stock_month.read_stocks(lake, plan, ("close_e4",), as_of=now)[
        "close_e4"
    ].to_pylist() == [100000]
    encoded.clear()
    d = revise_delivery(c, release="r4", close=10.23, cutoff=str(last))
    stock_month.refresh_year(*d, through=last, replaces=c[3], permit=allow)
    assert sorted(encoded) == ["exact", "month"]


def test_one_bounded_year_read_for_different_symbol_intervals(tmp_path, monkeypatch):
    from pathlib import Path

    args = annual_sample(tmp_path, more=True, gaps=True)
    lake, _, year, _, _, stamp = args
    first, last = date(year, 1, 2), date(year, 1, 3)
    plan = {"000001.XSHE": (first, last), "000002.XSHE": (last,)}
    archive_year(*args, permit=lake.scope)
    original = stock_year.annual_paths(lake)[0]
    reads = []
    read_bytes = Path.read_bytes

    def observe(path):
        if path.parent == original:
            reads.append(path)
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", observe)
    lake.scope = lambda source, symbol, day, fields: day in plan[symbol] and symbol != "000002.XSHE"
    with pytest.raises(PermissionError):
        select_stock(lake, year, plan, permit=lambda *_: True, bounded=True)
    assert not reads
    lake.scope = lambda source, symbol, day, fields: day in plan[symbol]
    stage = lake.stage_batch

    def interrupt(*args, **kwargs):
        stage(*args, **kwargs)
        raise RuntimeError("interrupted before commit")

    with monkeypatch.context() as patch:
        patch.setattr(lake, "stage_batch", interrupt)
        with pytest.raises(RuntimeError, match="interrupted"):
            select_stock(lake, year, plan, permit=lambda *_: True, bounded=True)
    with lake.connect() as c:
        assert c.execute("select count(*) from coverage").fetchone() == (0,)
    assert len(reads) == 1
    reads.clear()
    snap = select_stock(lake, year, plan, permit=lambda *_: True, bounded=True)
    assert len(reads) == 1
    with lake.connect() as c:
        rows = c.execute("select part,symbol,session from coverage order by symbol,session").fetchall()
    assert rows == [(f"{year}@{ds[0]}/{s}", s, d) for s, ds in plan.items() for d in ds]
    assert not any(lake.inspect(plan, ("open_e4",), version=snap, as_of=stamp).missing.values())
