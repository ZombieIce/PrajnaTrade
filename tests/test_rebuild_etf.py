"""Invented ETF originals. No provider or user workspace."""
import json
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prajna.app import execute, provision
from prajna.clock import cutoff
from prajna.contracts.schema import digest
from prajna.data.column_io import PRICE_FIELDS
from prajna.data.daily_lake import PriceLake, Shard
from prajna.data.daily_parquet import file_digest
from prajna.data.price_columns import PRICE_SCHEMA, decode, encode


def cell(key, day, value):
    result = dict(field=key, session=str(day), symbol="510300", source="invented-etf",
                  reason="observed" if value is not None else "missing_row",
                  system={"queryable_observed_by": cutoff(str(day), "open").isoformat()})
    if value is not None:
        result["value"] = value
    return result


def test_etf_precision_and_gap():
    for value in ("0.0000000001", "1.0000", "123456789012345678.0000000001", None):
        original = cell("etf_open", date(2025, 4, 1), value)
        assert decode(encode(original), "etf_open") == original
    for changes in ({"value": None}, {"_scale": 5}, {"value": "1.00000000001"}):
        with pytest.raises(ValueError):
            encode({**original, **changes})


def _prepare(tmp_path, *, suspended=None):
    days = [date(2025, 3, 31), date(2025, 4, 1), date(2025, 4, 2)]
    if suspended is not None:
        days.extend([date(2025, 4, 3), date(2025, 4, 7)])
    symbol = "510300.XSHG"
    source = "invented-etf"
    version = digest(["generated", source])
    lake = PriceLake.create(tmp_path / "lake", lambda s, code, d, f: (
        s == source and code == symbol and d in days and set(f) <= set(PRICE_FIELDS)))
    items = []
    for i, day in enumerate(days):
        stamp = cutoff(str(day), "open")
        row = dict(symbol=symbol, session=day)
        values = (None, None, suspended) if i == 3 else ("10.00", f"10.{i}0", False)
        for field, value in zip(PRICE_FIELDS, values, strict=True):
            row.update(encode(cell(field, day, value)))
        path = tmp_path / f"{i}.parquet"
        pq.write_table(pa.Table.from_pylist([row], schema=PRICE_SCHEMA), path, write_statistics=False)
        items.append((Shard(source, str(i), symbol, (day,), path.stat().st_size,
                            file_digest(path), stamp, stamp, stamp, version), path))
    part, path = items[0]
    from dataclasses import replace
    early = part.approved - timedelta(seconds=1)
    with pytest.raises(ValueError, match="queryable"):
        lake.publish(replace(part, received=early, approved=early, public=early), path)
    snapshot = lake.publish_batch(items)
    result = lake.read_pool({symbol: tuple(days[:3])}, ("etf_close",), version=snapshot,
                            as_of=datetime.fromisoformat("2025-04-02T15:31:00+08:00"), include_evidence=False)
    assert result["etf_close"].to_pylist() == [Decimal(x) for x in ("10", "10.10", "10.20")]
    assert "etf_open" not in result.column_names and "etf_close_evidence" not in result.column_names
    provision(tmp_path, "etf", dict(kind="synthetic", source=source, symbols=[symbol], calendar=list(map(str, days)),
              origin=version, modes=["discovery", "validation", "shadow"], fields=list(PRICE_FIELDS), period=1,
              expires="2099-01-01T00:00:00+00:00", version=snapshot))
    return symbol


@pytest.mark.isolation
def test_typed_month_boundary_and_named_run(tmp_path):
    symbol = _prepare(tmp_path)
    report = execute(tmp_path, "etf")
    assert report["rows"][1]["target"] == symbol
    assert report["rows"][2]["state"]["cash"] == "8999.00"


@pytest.mark.isolation
@pytest.mark.parametrize("suspended", [True, False])
def test_missing_etf_marks_require_explicit_suspension(tmp_path, suspended):
    symbol = _prepare(tmp_path, suspended=suspended)
    for mode in ("discovery", "validation", "shadow"):
        if not suspended:
            with pytest.raises(ValueError):
                execute(tmp_path, "etf", mode=mode)
        else:
            assert execute(tmp_path, "etf", mode=mode)["complete"]
        with closing(sqlite3.connect(tmp_path / "state.sqlite")) as db:
            rows = [json.loads(body) for body, in db.execute(
                "SELECT body FROM phases WHERE name='etf' AND mode=? ORDER BY seq", (mode,))]
        assert rows[3]["day"] == "2025-04-02" and rows[3]["phase"] == "close"
        assert rows[3]["state"]["positions"] == {symbol: 100}
        if not suspended:
            assert len(rows) == 4
            continue
        assert [(row["day"], row["phase"]) for row in rows[4:]] == [
            (day, phase) for day in ("2025-04-03", "2025-04-07") for phase in ("open", "close")
        ]
        # The first resumed close still lacks its one-session lookback.
        for row in rows[4:]:
            assert row["scores"] == {} and row["target"] is None
        for role in ("state", "benchmark"):
            assert rows[3][role]["nav"] == "10019.00"
            assert all(rows[i][role]["no_decision"] is True for i in (5, 7))
            for row in rows[4:]:
                book = row[role]
                assert book["positions"] == {symbol: 100} and not book["fills"]
                assert book["cash"] == "8999.00"
            assert [row[role]["nav"] for row in rows[4:]] == [
                "10019.00", "10019.00", "9999.00", "10039.00"
            ]


def test_first_selected_session_halted_without_exposure(tmp_path):
    _prepare(tmp_path, suspended=True)
    rows = execute(tmp_path, "etf", start="2025-04-03")["rows"]
    assert rows[0]["day"] == "2025-04-03" and rows[0]["valuation"] == {}
    assert all(not row["scores"] and row["state"]["nav"] == "10000.00" for row in rows)
