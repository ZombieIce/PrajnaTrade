"""Optional arithmetic on already delivered Development observations. No file access."""

import pandas as pd


class ML4TResearchAdapter:
    def __init__(self, bars, calendar, *, observed=False, warmup=0, time_basis=None):
        self.time_basis = time_basis
        self.warmup = warmup
        self.calendar = tuple(calendar)
        if not self.calendar or tuple(sorted(set(self.calendar))) != self.calendar:
            raise ValueError("Expected ordered Development sessions")
        self.observed = observed
        self.tables = {"bars": [dict(row) for row in bars]}
        if any(row["date"] not in self.calendar for row in self.tables["bars"]):
            raise ValueError("Outside Development calendar")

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
        if not {"open", "high", "low", "close", "volume"} <= set(prices.columns):
            raise ValueError("Native DataFeed requires actual OHLCV")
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
        if self.observed:
            # Sparse observed signals count each symbol's own timely bars,
            # never an empty union slot or the current row's close.
            close = bars.groupby("symbol", sort=False)["close"]
            return bars.assign(past_return=close.shift(1) / close.shift(lookback + 1) - 1)
        closes = bars.pivot(index="date", columns="symbol", values="close").reindex(
            self.calendar,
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
        features = features[features["date"].isin(self.calendar[self.warmup:])].copy()
        calendar = self.calendar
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
