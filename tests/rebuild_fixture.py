"""Invented March and April weekday observations, supplied via the #472 intake."""
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from prajna.app import MODES, provision
from prajna.contracts.schema import digest
from prajna.data.daily_lake import DailyLake, Shard
from prajna.data.daily_parquet import SCHEMA, file_digest


def prepare(root, *, first_b=105000):
    root.mkdir(mode=0o700, exist_ok=True)
    symbols = ["000001.XSHE", "000002.XSHE"]
    days = [date(2025, 3, 3) + timedelta(days=i) for i in range(31) if i % 7 < 5]
    source = "invented-daily"
    lake = DailyLake.create(root / "lake", lambda src, s, d, f: (
        src == source and s in symbols and d in days))
    origin = digest([source, first_b, symbols, list(map(str, days))])
    items = []
    for i, day in enumerate(days):
        stamp = datetime.fromisoformat(f"{day}T15:01:00+08:00")
        for j, symbol in enumerate(symbols):
            opening = 99000 if i == 22 and j else 100000
            close = (100000 if i < 20 else [103000, first_b][j] if i == 20
                     else [106000, 99000][j])
            path = root / f"{day}-{j}.parquet"
            row = dict(symbol=symbol, session=day, open_e4=opening, high_e4=max(opening, close),
                       low_e4=min(opening, close), close_e4=close, volume=200, amount_e4=200*close)
            pq.write_table(pa.Table.from_pylist([row], schema=SCHEMA), path,
                           compression="NONE", write_statistics=False)
            items.append((Shard(source, path.stem, symbol, (day,), path.stat().st_size,
                                file_digest(path), stamp, stamp, stamp, origin), path))
    version = lake.publish_batch(items)
    grant = dict(kind="synthetic", source=source, symbols=symbols, calendar=list(map(str, days)),
                 origin=origin, modes=list(MODES), fields=["open_e4", "close_e4"], period=20,
                 expires="2099-01-01T00:00:00+00:00", version=version)
    provision(root, "demo", grant)
    return grant["calendar"][20:]


if __name__ == "__main__":
    print(json.dumps(prepare(Path(sys.argv[1]))))


STOCK_ACCOUNT = dict(precision="exact", lot=100, min_commission="0", sell_tax_rate="0", units=100,
                     cash="100000", fee_rate="0.0005", budget="notional")
