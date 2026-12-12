"""Development-only frames for ML4T research, not an A-share accounting engine."""

import json
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from prajna_core.contracts import DevDataProjection
from prajna_core.data.development import (
    OBSERVED_AXIS,
    dividend_disclosures,
    projection_digest,
    visible_rows,
)
from prajna_core.market.pit import OBSERVED_INITIAL_AVAILABILITY, observed_signal_clock


class ML4TResearchAdapter:
    def __init__(self, path: Path, *, expected_id: str | None = None):
        self.path = path.resolve(strict=True)
        if expected_id is not None and (path.is_symlink() or self.path != path):
            raise ValueError("Development snapshot must be a direct directory")
        metadata = self.path / "projection.json"
        if not metadata.is_file() or metadata.is_symlink():
            raise ValueError("Development metadata must be a direct regular file")
        self.projection = DevDataProjection(**json.loads(
            metadata.read_text(encoding="ascii"),
        ))
        quality = self.projection.to_json()["quality_metadata"]
        names = ("bars", "trading_status", "corporate_actions")
        for extra in ("valuation_marks", "dividend_facts", "adjusted_marks", "recovered_bars"):
            if extra in quality.get("row_counts", {}):
                names += (extra,)
        if expected_id is not None and self.projection.dev_snapshot_id != expected_id:
            raise ValueError("Development projection identity differs from the requested snapshot")
        if expected_id is not None:
            expected_files = {"projection.json", *(f"{name}.parquet" for name in names)}
            if {entry.name for entry in self.path.iterdir()} != expected_files:
                raise ValueError("Development projection contains unexpected or missing files")
        self.tables = {}
        for name in names:
            path = self.path / f"{name}.parquet"
            if not path.is_file() or path.is_symlink():
                raise ValueError("Development table must be a direct regular file")
            self.tables[name] = pq.read_table(path).to_pylist()
        actual = projection_digest(self.projection.dev_calendar, self.tables, quality)
        if actual != self.projection.dev_slice_digest or actual != self.projection.dev_snapshot_id:
            raise ValueError("Development artifact digest does not match its projection")
        if (
            self.tables["trading_status"] != self.projection.to_json()["trading_status"]
            or self.tables["corporate_actions"] != self.projection.to_json()["corporate_actions"]
        ):
            raise ValueError("Development auxiliary tables differ from projection metadata")
        allowed = set(self.projection.dev_calendar)
        if any(
            row["date"] not in allowed
            for name, rows in self.tables.items() if name != "dividend_facts"
            for row in rows
        ) or (
            (disclosures := self.tables.get("dividend_facts", []))
            != dividend_disclosures(disclosures, self.projection.dev_as_of)
        ):
            raise ValueError("Development artifact contains a cross-cut row")
        if quality.get("date_axis") == OBSERVED_AXIS:
            calendar = self.projection.dev_calendar
            bars = self.tables["bars"]
            recovered = self.tables.get("recovered_bars", [])
            clock = quality.get("observed_signal_clock")
            if not isinstance(clock, dict) or clock != observed_signal_clock(clock):
                raise ValueError("Observed Development requires a frozen signal clock; refresh with observed sync")
            if (
                bars != visible_rows(bars, calendar, daily=True, observed_clock=clock)
                or recovered != visible_rows(recovered, calendar, daily=False)
                or visible_rows(recovered, calendar, daily=True, observed_clock=clock)
                or any(row.get("availability_basis") not in (OBSERVED_INITIAL_AVAILABILITY, "observed_at_collection")
                       for row in recovered)
                or {row["date"] for row in bars if row.get("availability_basis") == OBSERVED_INITIAL_AVAILABILITY}
                != allowed
            ):
                raise ValueError("Observed Development axis or bar availability does not match its tables")

    def frame(self, table: str = "bars") -> pd.DataFrame:
        if table not in self.tables:
            raise ValueError("Unknown Development table")
        return pd.DataFrame(self.tables[table]).sort_values(
            ["date", "symbol"],
        ).reset_index(drop=True) if self.tables[table] else pd.DataFrame(columns=["date", "symbol"])

    def polars(self, table: str = "bars"):
        try:
            import polars as pl
        except ImportError as error:
            raise ImportError("Polars views require PrajnaTrade's [ml4t] extra") from error
        return pl.from_pandas(self.frame(table))

    def ml4t_prices(self):
        """Native DataFeed input; raw daily prices, not A-share execution semantics."""
        prices = self.polars()
        import polars as pl

        return prices.select(
            pl.col("date").str.to_datetime().dt.replace_time_zone("Asia/Shanghai").alias("timestamp"),
            pl.col("symbol").alias("asset"),
            *(pl.col(name).cast(pl.Float64) for name in (
                "open", "high", "low", "close", "volume",
            )),
        ).sort(["timestamp", "asset"])

    def features(self, *, lookback: int = 1) -> pd.DataFrame:
        if type(lookback) is not int or lookback < 1:
            raise ValueError("lookback must be a positive session count")
        bars = self.frame()
        if bars.empty:
            raise ValueError("No Development bars available for features")
        if self.projection.quality_metadata.get("date_axis") == OBSERVED_AXIS:
            # Sparse observed signals count each symbol's own timely bars,
            # never an empty union slot or the current row's close.
            close = bars.groupby("symbol", sort=False)["close"]
            return bars.assign(past_return=close.shift(1) / close.shift(lookback + 1) - 1)
        closes = bars.pivot(index="date", columns="symbol", values="close").reindex(
            self.projection.dev_calendar,
        )
        returns = closes.pct_change(periods=lookback, fill_method=None).shift(1)
        feature = returns.rename_axis(index="date", columns="symbol").stack(
            future_stack=True,
        ).rename("past_return").reset_index()
        return bars.merge(feature, on=["date", "symbol"], validate="one_to_one")

    def training_set(self, *, horizon: int, lookback: int = 1) -> pd.DataFrame:
        if type(horizon) is not int or horizon < 1:
            raise ValueError("horizon must be a positive session count")
        features = self.features(lookback=lookback)
        calendar = self.projection.dev_calendar
        endpoints = dict(zip(calendar[:-horizon], calendar[horizon:], strict=True))
        features["label_end"] = features["date"].map(endpoints).astype("string")
        targets = self.frame()[["date", "symbol", "close"]].rename(
            columns={"date": "label_end", "close": "target_close"},
        )
        training = features.merge(
            targets, on=["label_end", "symbol"], how="inner", validate="many_to_one",
        )
        training["forward_return"] = training["target_close"] / training["close"] - 1
        return training.dropna(subset=["past_return", "forward_return"]).drop(
            columns="target_close",
        ).reset_index(drop=True)
