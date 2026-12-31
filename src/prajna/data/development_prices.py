"""Admission of the approved, offline ETF field batch."""
import tempfile
from datetime import date, datetime
from pathlib import Path

from prajna.contracts.schema import digest
from prajna.data.column_io import PRICE_FIELDS
from prajna.data.etf_events import share_events

SOURCE = "archive-etf-price"


def require_current(check):
    if check() is not True:
        raise PermissionError("Price intake is no longer authorized")


def admit(lake, window, records, *, check):
    """Only the intake operator receives the sealed source batch. No old runtime inputs."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from prajna.data.daily_lake import Shard, file_digest
    from prajna.data.daily_parquet import qualified
    from prajna.data.price_columns import PRICE_SCHEMA, encode

    require_current(check)
    if digest(records) != window["origin"]:
        raise ValueError("Changed source batch")
    symbols = window["symbols"]
    calendar = window["warmup"] + window["development"]
    if (
        not window["warmup"]
        or not window["development"]
        or not symbols
        or calendar != sorted(set(calendar))
        or symbols != sorted(set(symbols))
    ):
        raise ValueError("Invalid Development scope")
    days = tuple(map(date.fromisoformat, calendar))
    cells = {(r["symbol"], r["session"], r["field"]): r for r in records}
    if len(cells) != len(records) or len(cells) != len(days) * len(symbols) * len(PRICE_FIELDS):
        raise ValueError("Incomplete or duplicate observations")
    if window["events"] != share_events(symbols, calendar, data_kind="real"):
        raise ValueError("Unexpected share events")
    approved = datetime.fromisoformat(window["approved"])
    with tempfile.TemporaryDirectory(dir=lake.root) as stage:
        items = []
        for symbol in symbols:
            code = qualified(symbol)
            data = []
            received = []
            for day in calendar:
                row = {"symbol": code, "session": date.fromisoformat(day)}
                for field in PRICE_FIELDS:
                    cell = cells[symbol, day, field]
                    if (
                        "system" in cell
                        and datetime.fromisoformat(cell["system"]["queryable_observed_by"])
                        > approved
                    ):
                        raise ValueError("Not yet queryable")
                    if "system" in cell:
                        received.append(datetime.fromisoformat(cell["system"]["received_at"]))
                    row.update(encode(cell))
                data.append(row)
            path = Path(stage) / (symbol + ".parquet")
            pq.write_table(
                pa.Table.from_pylist(data, schema=PRICE_SCHEMA),
                path,
                compression="zstd",
                row_group_size=1,
                write_statistics=False,
                use_dictionary=False,
            )
            part = Shard(
                SOURCE,
                window["name"] + "/" + symbol,
                code,
                days,
                path.stat().st_size,
                file_digest(path),
                None,
                max(received),
                approved,
                window["origin"],
            )
            items.append((part, path))

        def current(*_):
            require_current(check)
            return True

        return lake.publish_batch(items, permit=current)
