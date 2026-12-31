"""Pool-only extraction at intake from an authorized Quark whole-file delivery."""

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from prajna_core.data.daily_lake import MinuteLake
from prajna_core.data.market_daily import ingest_delivery, normalized_bars
from prajna_core.data.pool_minutes import closes


def ingest_minutes(lake, path, sha256, plan, *, part, received, permit, replaces=None):
    if (
        not isinstance(lake, MinuteLake)
        or not plan
        or any(not days or tuple(sorted(set(days))) != days for days in plan.values())
    ):
        raise ValueError("Expected an intraday stock pool")
    expected = {
        symbol: tuple(t for d in days for t in closes(d, 1)) for symbol, days in plan.items()
    }

    def subset(data):
        reader = pq.ParquetFile(pa.BufferReader(data))
        batches = []
        symbols = pa.array(list(expected))
        times = pa.array(
            sorted({int(t.timestamp() * 1000) for session in expected.values() for t in session})
        )
        for batch in reader.iter_batches(use_threads=False):
            filtered = batch.filter(pc.is_in(batch.column("symbol"), value_set=symbols))
            if filtered.num_rows:
                filtered = filtered.filter(pc.is_in(filtered.column("ts"), value_set=times))
                for symbol, ends in expected.items():
                    take = pc.and_(
                        pc.equal(filtered.column("symbol"), symbol),
                        pc.is_in(
                            filtered.column("ts"),
                            value_set=pa.array([int(t.timestamp() * 1000) for t in ends]),
                        ),
                    )
                    if pc.any(take).as_py():
                        batches.append(filtered.filter(take))
        if not batches:
            raise ValueError("No requested minute coverage")
        return normalized_bars(pa.Table.from_batches(batches), expected, False, intraday=True)

    return ingest_delivery(
        lake,
        path,
        sha256,
        expected,
        "quark-stock-1m",
        part,
        permit,
        received,
        received,
        received,
        replaces,
        subset,
    )
