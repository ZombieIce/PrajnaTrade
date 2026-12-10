"""Collected as clean skips when the optional research stack is absent."""

import pytest

pl = pytest.importorskip("polars")
backtest = pytest.importorskip("ml4t.backtest")

from prajna_core.adapters.ml4t_research import ML4TResearchAdapter
from test_dev_projection import full_interval, materialize


def test_optional_native_data_feed_accepts_only_development_prices(tmp_path):
    source = full_interval(103)
    adapter = ML4TResearchAdapter(materialize(tmp_path / "dev_snapshots", source).path)
    prices = adapter.ml4t_prices()
    backtest.DataFeed(prices_df=prices, calendar=None)
    assert prices.height == 72
    assert prices["timestamp"].max().date().isoformat() == source["calendar"][71]["date"]
    assert prices["asset"].unique().to_list() == ["510300"]
    assert prices["close"].to_list() == adapter.frame()["close"].to_list()
    assert adapter.polars("trading_status").height == 72
