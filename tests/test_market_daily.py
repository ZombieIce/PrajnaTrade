"""Small invented provider deliveries, no calls to a live data root."""

from datetime import UTC, date, datetime
from hashlib import sha256

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

pytest.importorskip("duckdb")
from prajna_core.data.daily_lake import DailyLake  # noqa: E402
from prajna_core.data.market_daily import Listing, ingest_bars, trading_days  # noqa: E402

A, B, INDEX = "000001.XSHE", "600001.XSHG", "INDEX:000001.XSHG"
D = tuple(date(2025, 1, d) for d in (6, 7, 8))
NOW = datetime(2025, 1, 9, tzinfo=UTC)
FIELDS = ("close_e4",)


def delivery(tmp_path, keys, *, price=1.125, index=False, shares=200.0):
    rows = []
    for symbol, d in keys:
        key = (
            {"date": d}
            if index
            else {"symbol": symbol, "ts": (d - date(1970, 1, 1)).days * 86400000}
        )
        rows.append(
            dict(
                key,
                open=price,
                high=price,
                low=price,
                close=price,
                volume=shares,
                amount=333.0 if index else price * shares,
            )
        )
    path = tmp_path / "raw.parquet"
    pq.write_table(pa.Table.from_pylist(rows), path)
    return path, sha256(path.read_bytes()).hexdigest()


def ingest(lake, file, expected, **kw):
    return ingest_bars(
        lake,
        *file,
        expected,
        public=NOW,
        received=NOW,
        approved=NOW,
        **{"source": "quark-stock-1d", "part": "2025", "permit": lambda *_: True, **kw},
    )


def test_calendar_and_membership():
    days = trading_days(D, {A: Listing(D[0], D[1]), B: Listing(D[1])}, {(A, D[0])})
    assert days == {A: (D[1],), B: D[1:]}
    with pytest.raises(ValueError):
        trading_days(D, {A: Listing(D[1])}, {(A, D[0])})
    with pytest.raises(ValueError):
        trading_days(D[::-1], {A: Listing(D[1])}, set())


def test_batch_coverage_correction_and_lineage(tmp_path, monkeypatch):
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    plan = {A: D[:2], B: (D[1],)}
    keys = [(A, D[1]), (B, D[1]), (A, D[0])]
    file = delivery(tmp_path, keys)
    v = ingest(lake, file, plan)
    assert ingest(lake, file, plan) == v
    got = lake.read_pool(plan, FIELDS, as_of=NOW)
    assert got["symbol"].to_pylist() == [A, A, B]
    assert got["origin"].to_pylist() == [file[1]] * 3
    assert got["close_e4"].to_pylist() == [11250] * 3
    move = delivery(tmp_path, keys, price=1.2)
    with pytest.raises(ValueError):
        ingest(lake, move, plan)
    v2 = ingest(lake, move, plan, replaces=file[1])
    assert v2 == v + 1
    assert lake.read_pool(plan, FIELDS, as_of=NOW, version=v)["close_e4"].to_pylist() == [11250] * 3
    assert lake.read_pool({B: (D[1],)}, FIELDS, as_of=NOW)["close_e4"].to_pylist() == [12000]
    monkeypatch.setattr(
        "prajna_core.data.daily_lake.read_groups", lambda *_: pytest.fail("premature IO")
    )
    with pytest.raises(ValueError, match="coverage"):
        lake.read_pool({**plan, B: D}, FIELDS, as_of=NOW)
    lake.scope = lambda s, x, *_: x == A
    with pytest.raises(PermissionError):
        lake.read_pool(plan, FIELDS, as_of=NOW)


def test_no_partial_publish_or_unverified_raw(tmp_path):
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    plan = {A: (D[0],), B: (D[0],)}
    file = delivery(tmp_path, [(A, D[0])])
    with pytest.raises(PermissionError):
        ingest(lake, file, plan, permit=lambda *_: False)
    with pytest.raises(ValueError, match="digest"):
        ingest(lake, (file[0], "0" * 64), plan)
    for keys in [[(A, D[0])], [(A, D[0]), (A, D[0])], [(A, D[0]), (B, D[1])]]:
        with pytest.raises(ValueError):
            ingest(lake, delivery(tmp_path, keys), plan)
    with pytest.raises(ValueError):
        lake.read(A, (D[0],), FIELDS, as_of=NOW)
    with pytest.raises(ValueError):
        ingest(lake, delivery(tmp_path, [(A, D[0]), (B, D[0])], price=1.12345), plan)
    assert not list(lake.root.rglob("*.parquet"))


def test_index_points_and_etf_do_not_conflict(tmp_path):
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    ingest(
        lake,
        delivery(tmp_path, [(INDEX, D[0])], index=True, price=3333.5, shares=149.0),
        {INDEX: D[:1]},
        source="quark-index-1d",
    )
    etf = "510300.XSHG"
    ingest(lake, delivery(tmp_path, [(etf, D[0])], shares=151.0), {etf: D[:1]}, source="etf-raw-1d")
    assert lake.read_pool({INDEX: D[:1], etf: D[:1]}, ("volume",), as_of=NOW)[
        "volume"
    ].to_pylist() == [149, 151]
    assert lake.read_pool({INDEX: D[:1], etf: D[:1]}, FIELDS, as_of=NOW)[
        "close_e4"
    ].to_pylist() == [
        33335000,
        11250,
    ]


def test_no_reencode_on_retry_or_unchanged_symbol(tmp_path, monkeypatch):
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    plan = {A: D[:1], B: D[:1]}
    original = delivery(tmp_path, [(A, D[0]), (B, D[0])])
    v = ingest(lake, original, plan)
    changed = delivery(tmp_path, [(A, D[0]), (B, D[0])])
    rows = pq.read_table(changed[0]).to_pylist()
    rows[0].update(open=2.0, high=2.0, low=2.0, close=2.0, amount=400.0)
    pq.write_table(pa.Table.from_pylist(rows), changed[0])
    new = (changed[0], sha256(changed[0].read_bytes()).hexdigest())
    actual = pq.write_table
    written = []

    def spy(table, *args, **kw):
        written.append(table["symbol"][0].as_py())
        return actual(table, *args, **kw)

    monkeypatch.setattr(pq, "write_table", spy)
    old = delivery_path = tmp_path / "original.parquet"
    actual(pa.Table.from_pylist([rows[1] | {"symbol": A}, rows[1]]), delivery_path)
    assert ingest(lake, (old, original[1]), plan) == v
    assert written == []
    assert ingest(lake, new, plan, replaces=original[1]) == v + 1
    assert written == [A]
    assert lake.read_pool(plan, FIELDS, as_of=NOW)["close_e4"].to_pylist() == [20000, 11250]
    assert (
        lake.read_pool(plan, FIELDS, as_of=NOW, version=v)["origin"].to_pylist()
        == [original[1]] * 2
    )
    lake.backup(tmp_path / "copy")


def test_gap_only_update_never_falls_back_or_reopens_hidden_data(tmp_path):
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    plan = {A: D[:2], B: D[:1]}
    first = ingest(lake, delivery(tmp_path, [(A, D[0])]), {A: D[:1]})
    state = lake.inspect(plan, FIELDS, as_of=NOW)
    assert state.version == first
    assert state.missing == {A: D[1:2], B: D[:1]}
    assert state.origins.keys() == {(A, D[0])}
    calls = []

    def supply(gaps):
        calls.append(gaps)
        return ingest(lake, delivery(tmp_path, [(A, D[1]), (B, D[0])]), gaps, part="increment")

    for _ in range(2):
        data = lake.read_pool(plan, FIELDS, as_of=NOW, update=supply)
        assert len(data) == 3
    assert calls == [state.missing]
    with pytest.raises(ValueError):
        lake.read_pool(plan, FIELDS, as_of=NOW, version=first, update=supply)
    with pytest.raises(ValueError):
        lake.read_pool(plan, FIELDS, as_of=NOW.replace(day=8), update=supply)
    lake.scope = lambda *_: False
    with pytest.raises(PermissionError):
        lake.inspect(plan, FIELDS, as_of=NOW)
    assert calls == [state.missing]


def test_tencent_etf_receipt_no_amount(tmp_path):
    import json

    from prajna_core.data.market_daily import ingest_etf

    days = D
    receipt = NOW.replace(hour=13)
    path = tmp_path / "etf.json"
    rows = [[str(day), "2.00", "2.01", "2.02", "1.98", "123.00"] for day in days]
    path.write_text(json.dumps({"code": 0, "msg": "", "data": {"sh510300": {"day": rows}}}))
    record = {"sha256": sha256(path.read_bytes()).hexdigest()}
    code = "510300.XSHG"
    lake = DailyLake.create(
        tmp_path / "lake",
        lambda s, c, d, f: (
            s == "tencent-etf-1d" and c == code and d in days and "amount_e4" not in f
        ),
    )

    def put():
        return ingest_etf(
            lake,
            path,
            record["sha256"],
            code,
            days,
            part="sample",
            received=receipt,
            approved=receipt,
            permit=lambda s, p, h: h == record["sha256"],
        )

    version = put()
    assert put() == version
    got = lake.read(code, days, ("close_e4", "volume"), as_of=receipt)
    assert got["close_e4"].to_pylist() == [20100] * len(days)
    assert got["volume"][0].as_py() == 12300
    with pytest.raises(ValueError):
        lake.read(code, days, FIELDS, as_of=receipt.replace(hour=12))
    with pytest.raises(ValueError, match="field"):
        DailyLake(lake.root, lambda *_: True).read(code, days, ("amount_e4",), as_of=receipt)


def test_daily_entries_reject_minute_session_type_before_source_access(tmp_path):
    from prajna_core.data.daily_lake import MinuteLake, PriceLake
    from prajna_core.data.market_daily import ingest_etf

    assert DailyLake.session_type is PriceLake.session_type is date
    assert MinuteLake.session_type is datetime
    minute = MinuteLake(tmp_path, lambda *_: True)
    absent = tmp_path / "not-an-authorized-source"

    def forbidden(*_):
        pytest.fail("daily type validation must precede source permission")

    with pytest.raises(ValueError, match="Expected daily table"):
        ingest(minute, (absent, "0" * 64), {A: D[:1]}, permit=forbidden)
    with pytest.raises(ValueError, match="Expected ETF daily dates"):
        ingest_etf(minute, absent, "0" * 64, "511260.XSHG", D[:1], part="2025",
                   received=NOW, approved=NOW, permit=forbidden)
    assert not absent.exists()


def test_raw_decimal_must_roundtrip_without_epsilon(tmp_path):
    from prajna_core.data.market_daily import normalized_bars

    plan = {INDEX: (D[0],)}
    raw = pq.read_table(delivery(tmp_path, [(INDEX, D[0])], index=True)[0])
    amount = raw.schema.get_field_index("amount")
    precise = raw.set_column(amount, "amount", pa.array([123456789.1234]))
    _, _, normalized = next(normalized_bars(precise, plan, True))
    assert normalized["amount_e4"].to_pylist() == [1234567891234]
    excessive = raw.set_column(amount, "amount", pa.array([10.00000000001]))
    with pytest.raises(ValueError, match="precision"):
        list(normalized_bars(excessive, plan, True))


def test_stock_daily_rounds_shares_once_preserving_cash(tmp_path):
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    path, _ = delivery(tmp_path, [(A, day) for day in D], price=10.0)
    rows = pq.read_table(path).to_pylist()
    for row, shares in zip(rows, [149, 250, 399], strict=True):
        row.update(volume=float(shares), amount=10.0 * shares)
    pq.write_table(pa.Table.from_pylist(rows), path)
    file = (path, sha256(path.read_bytes()).hexdigest())
    version = ingest(lake, file, {A: D})
    assert ingest(lake, file, {A: D}) == version
    got = lake.read(A, D, ("volume", "amount_e4"), as_of=NOW)
    assert got["volume"].to_pylist() == [100, 300, 400]
    assert got["amount_e4"].to_pylist() == [14900000, 25000000, 39900000]
    assert sha256(path.read_bytes()).hexdigest() == file[1]


def test_prequantized_stock_checks_the_lot_boundary_without_inventing_shares(tmp_path):
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    path, _ = delivery(tmp_path, [(A, day) for day in D], price=10.0)
    rows = pq.read_table(path).to_pylist()

    def load():
        pq.write_table(pa.Table.from_pylist(rows), path)
        return ingest(lake, (path, sha256(path.read_bytes()).hexdigest()), {A: D})

    for shares, cash in [
        (0, 10),
        (149, 1300),
        (200, 2990),
        (200, 2500),
        (200, 1490),
        (200, 3000),
        (200, 1000),
        (200, 2999.99999),
    ]:
        rows[0].update(volume=float(shares), amount=float(cash))
        with pytest.raises(ValueError):
            load()
    rows[0].update(volume=49.0, amount=490.0)
    rows[1].update(amount=2490.0)
    rows[2].update(volume=4154100.0, amount=41540604.00000001)
    load()
    result = lake.read(A, D, ("volume", "amount_e4"), as_of=NOW)
    assert result["volume"].to_pylist() == [0, 200, 4154100]
    assert result["amount_e4"].to_pylist() == [4900000, 24900000, 415406040000]


def test_direct_cent_rounding_for_stock_cash(tmp_path):
    lake = DailyLake.create(tmp_path / "lake", lambda *_: True)
    path, _ = delivery(tmp_path, [(A, day) for day in D], price=10.0)
    rows = pq.read_table(path).to_pylist()
    for row, amount in zip(rows, (2000.005, 2000.004975586, 2000.00001), strict=True):
        row.update(volume=200.0, amount=amount)
    pq.write_table(pa.Table.from_pylist(rows), path)
    ingest(lake, (path, sha256(path.read_bytes()).hexdigest()), {A: D})
    result = lake.read(A, D, ("amount_e4",), as_of=NOW)
    assert result["amount_e4"].to_pylist() == [20000100, 20000000, 20000000]
