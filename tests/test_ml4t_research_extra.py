"""Collected as clean skips when the optional research stack is absent."""

import pytest

pl = pytest.importorskip("polars")
backtest = pytest.importorskip("ml4t.backtest")

from test_ml4t_research import sample  # noqa: E402


def test_optional_native_data_feed_accepts_only_development_prices():
    adapter = sample(72)
    prices = adapter.ml4t_prices()
    backtest.DataFeed(prices_df=prices, calendar=None)
    assert prices.height == 72
    assert prices["timestamp"].max().date().isoformat() == adapter.calendar[71]
    assert prices["asset"].unique().to_list() == ["510300"]
    assert prices["close"].to_list() == adapter.frame()["close"].to_list()
