"""Same packet for stocks, funds and benchmarks. No Quark delivery required."""

import json
from datetime import UTC, date, datetime, timedelta

import pytest
from test_etf_sync_cli import build_tdx_zip

pytest.importorskip("duckdb")

from prajna_core.data.daily_lake import DailyLake, file_digest
from prajna_core.data.stock_month import read_stocks
from prajna_core.data.tdx_daily import TDX, decode, publish_day
from prajna_core.discovery import main
from prajna_core.market.stock_discovery import bind_stocks
from prajna_core.workspace.roots import resolve_workspace

DAY = date(2026, 1, 5)
AT = datetime(2026, 1, 5, 9, tzinfo=UTC)
A, B, C, D = "601398.XSHG", "000001.XSHE", "688001.XSHG", "920000.XBSE"
ETF, INDEX = "510880.XSHG", "INDEX:000001.XSHG"


def packet(day=DAY, price=10):
    def row(code):
        return dict(
            code=code, open=10, low=9, high=11, close=price, volume=1009, amount=10090, prev_close=9
        )

    return dict(
        sh=[row(c) for c in ("601398", "688001", "510880", "000001", "999999")],
        sz=[row("000001")],
        bj=[row("920000")],
    )


def test_structural_errors():
    def check(rows):
        return decode(build_tdx_zip(str(DAY), rows), DAY, [A, B, C, D], [ETF], [INDEX])

    rows = packet()
    with pytest.raises(ValueError, match="missing"):
        check({k: v for k, v in rows.items() if k != "bj"})
    with pytest.raises(ValueError, match="duplicate"):
        check(dict(rows, sh=rows["sh"] * 2))
    rows["sh"][-1]["close"] = 9
    with pytest.raises(ValueError, match="alias"):
        check(rows)
    rows = packet()
    rows["bj"][0]["amount"] *= 100
    rows["sz"][0].update(open=0, high=0, low=0, close=0, volume=0, amount=0)
    rows["sh"].pop(1)
    bars, facts = check(rows)
    assert set(bars) == {A, ETF, INDEX}
    assert [facts[s][0] for s in (B, C, D)] == ["zero_block", "missing", "invalid_price_or_unit"]


def test_packet_replay_revision_and_named_price(tmp_path, capsys):
    roots = resolve_workspace(tmp_path)
    roots.state_path.parent.mkdir(mode=0o700)
    roots.strategies.mkdir(mode=0o700)

    def scope(src, s, d, f):
        return src == TDX and d == DAY and s in {A, B, C, D, ETF, INDEX}

    def permit(src, part, sha):
        return src == TDX

    lake = DailyLake.create(roots.data, scope)
    path = tmp_path / "packet.zip"

    def put(price=10, replaces=None, allow=permit):
        path.write_bytes(build_tdx_zip(str(DAY), packet(price=price)))
        stamp = AT + timedelta(minutes=price)
        return publish_day(
            lake,
            path,
            DAY,
            file_digest(path),
            stamp,
            stamp,
            previous_session=DAY - timedelta(days=3),
            stocks=[A, B, C, D],
            funds=[ETF],
            indices=[INDEX],
            exact=[A, B],
            permit=allow,
            evidence="a" * 64,
            replaces=replaces,
        )

    with pytest.raises(PermissionError):
        put(allow=lambda *_: False)
    first = put()
    lake = DailyLake(roots.data, scope)
    digest = file_digest(path)
    assert first == put()
    now = datetime.now(UTC)
    assert len(lake.read_pool({ETF: (DAY,), INDEX: (DAY,)}, ("close_e4",), as_of=now)) == 2
    control = bind_stocks(
        roots,
        "today",
        [B, A],
        (),
        [DAY],
        None,
        "b" * 64,
        permit=permit,
        check=lambda: True,
        tdx={DAY: digest},
    )

    def read():
        return main(
            [
                "stock",
                "--workspace",
                str(tmp_path),
                "prices",
                "--dataset",
                "today",
                "--session",
                str(DAY),
                "--symbols",
                A,
            ]
        )

    assert read() == 0
    row = json.loads(capsys.readouterr().out)["rows"][0]
    assert row["volume"] == 1009 and row["origin"] == digest
    with pytest.raises(ValueError, match="later"):
        put(11)
    newer = put(11, digest)
    assert newer == first + 1
    assert read() == 0 and json.loads(capsys.readouterr().out)["rows"][0] == row
    control.write_text(json.dumps(dict(json.loads(control.read_bytes()), active=False)))
    assert read() == 2
    lake.backup(tmp_path / "copy", annual_permit=permit)
    restored = DailyLake.restore(tmp_path / "copy", tmp_path / "alt", scope, annual_permit=permit)
    for v, expected in [(first, 100000), (newer, 110000)]:
        for pool in ([A], [A, B, C, D]):
            result = read_stocks(
                restored, dict.fromkeys(pool, (DAY,)), ("close_e4",), as_of=now, version=v
            )
            assert result["close_e4"].to_pylist() == [expected] * len(pool)


def test_explicit_source_transition_and_trading_limits(tmp_path, capsys):
    from test_stock_year import annual_sample

    from prajna_core.data.stock_month import refresh_year

    roots = resolve_workspace(tmp_path)
    roots.state_path.parent.mkdir(mode=0o700)
    roots.strategies.mkdir(mode=0o700)
    args = annual_sample(tmp_path, more=True)

    def permit(*_):
        return True

    refresh_year(*args, permit=permit)
    d0, d1, d2 = date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6)
    args[0].root.rename(roots.data)
    lake = DailyLake(roots.data, permit)

    def add(day, prev):
        z = tmp_path / "daily.zip"
        z.write_bytes(build_tdx_zip(str(day), packet()))
        publish_day(
            lake,
            z,
            day,
            file_digest(z),
            AT,
            AT,
            stocks=[B, A],
            previous_session=prev,
            exact=[B],
            evidence="c" * 64,
            permit=permit,
        )
        return file_digest(z)

    with pytest.raises(ValueError, match="another daily source"):
        add(d1, d0)
    sha = add(d2, d1)
    with lake.connect() as c:
        before = c.execute("select max(snapshot_id) from dl.snapshots()").fetchone()[0]
    assert refresh_year(lake, *args[1:], permit=permit) == before

    def bind(warmup):
        return bind_stocks(
            roots,
            "mixed",
            [B],
            warmup,
            [d2],
            {(B, d): (9, 11) for d in warmup + [d2]},
            "b" * 64,
            permit=permit,
            check=permit,
            tdx={d2: sha},
        )

    with pytest.raises(ValueError, match="Incomplete packet session"):
        bind([d0])
    bind([d0, d1])
    assert (
        main(
            [
                "stock",
                "--workspace",
                str(tmp_path),
                "run",
                "--dataset",
                "mixed",
                "--run",
                "alpha",
                "--strategy",
                "momentum",
                "--parameters",
                '{"lookback":2}',
            ]
        )
        == 0
    )
    doc = json.loads(capsys.readouterr().out)
    assert doc["sources"][str(d2)]["origin"] == sha
    assert doc["sources"]["2025"]["origin"] != sha
    assert doc["warmup"] == [str(d0), str(d1)]
    calls = []
    with pytest.raises(PermissionError):
        read_stocks(
            DailyLake(roots.data, lambda src, *_: src != TDX),
            {B: (d0, d1, d2)},
            ("volume",),
            as_of=datetime.now(UTC),
            before_read=calls.append,
        )
    assert not calls


def test_missing_then_repaired_and_revoked(tmp_path):
    import pyarrow as pa

    from prajna_core.data.daily_lake import Shard
    from prajna_core.data.daily_parquet import SCHEMA
    from prajna_core.data.market_daily import write_projection
    from prajna_core.data.tdx_daily import select_packet

    def ok(*_):
        return True

    lake = DailyLake.create(tmp_path / "lake", ok)
    z = tmp_path / "day.zip"

    def deliver(i, prior=None, missing=True):
        rows = packet(price=9 + i % 3)
        if missing:
            rows["sz"][0].update(open=0, high=0, low=0, close=0, volume=0, amount=0)
        z.write_bytes(build_tdx_zip(str(DAY), rows))
        now = AT + timedelta(minutes=i)
        v = publish_day(
            lake,
            z,
            DAY,
            file_digest(z),
            now,
            now,
            stocks=[A, B, C],
            exact=[A, B],
            permit=ok,
            previous_session=DAY - timedelta(days=3),
            evidence="a" * 64,
            replaces=prior,
        )
        return v, file_digest(z)

    first, h = deliver(0)
    with pytest.raises(PermissionError):
        DailyLake(lake.root, lambda src, s, d, f: s != B).backup(
            tmp_path / "unapproved", annual_permit=ok
        )
    forged = tmp_path / "unapproved.parquet"
    fake = pa.Table.from_pylist(
        [
            dict(
                symbol=B,
                session=DAY,
                open_e4=100000,
                high_e4=110000,
                low_e4=90000,
                close_e4=100000,
                volume=1009,
                amount_e4=100900000,
            )
        ],
        schema=SCHEMA,
    )
    sha = write_projection(fake, forged)
    with pytest.raises(ValueError, match="Unbound"):
        lake.publish_batch(
            [
                (
                    Shard(
                        TDX, f"{DAY}/{B}", B, (DAY,), forged.stat().st_size, sha, None, AT, AT, h
                    ),
                    forged,
                )
            ],
            permit=ok,
        )
    for symbol in (B, C):
        quote = fake.to_pylist()[0]
        quote.update(symbol=symbol, volume=1000, amount_e4=100000000)
        sha = write_projection(pa.Table.from_pylist([quote], schema=SCHEMA), forged)
        part = Shard(
            "quark-stock-1d",
            f"test/{symbol}",
            symbol,
            (DAY,),
            forged.stat().st_size,
            sha,
            AT,
            AT,
            AT,
        )
        with pytest.raises(ValueError, match="reserved by TDX"):
            lake.publish(part, forged)
    select_packet(lake, DAY, h, [C], permit=ok)
    assert deliver(0)[0] == first + 1
    _, h = deliver(1, h)
    good, h = deliver(2, h, False)
    last, h = deliver(3, h)
    for v in [first, last]:
        with pytest.raises(ValueError, match="coverage"):
            read_stocks(lake, {B: (DAY,)}, ("volume",), version=v, as_of=datetime.now(UTC))
    for s, v in [(B, good), (C, last)]:
        assert read_stocks(lake, {s: (DAY,)}, ("volume",), version=v, as_of=datetime.now(UTC))[
            "volume"
        ].to_pylist() == [1009]
