"""Optional arithmetic never opens or authorizes a source."""
import pytest
from test_rebuild_stock_window import sample as sample_window  # noqa: E402,F401

pd = pytest.importorskip("pandas")
from prajna.research import ML4TResearchAdapter  # noqa: E402


def sample(n=70, gap=None):
    dates = pd.date_range("2024-01-01", periods=n, freq="B").strftime("%Y-%m-%d").tolist()
    bars = [dict(date=d, symbol="510300", open=100+i, high=102+i, low=99+i, close=101+i, volume=200)
            for i, d in enumerate(dates) if i != gap]
    return ML4TResearchAdapter(bars, dates)


def test_lags_and_development_cut():
    adapter = sample()
    features = adapter.features(lookback=2)
    assert pd.isna(features.iloc[0]["past_return"])
    assert features.iloc[3]["past_return"] == pytest.approx(103 / 101 - 1)
    training = adapter.training_set(horizon=3, lookback=2)
    assert training["date"].max() == adapter.calendar[66]
    assert training["label_end"].max() == adapter.calendar[69]
    assert training.iloc[0]["forward_return"] == pytest.approx(107 / 104 - 1)
    with pytest.raises(ValueError, match="Outside"):
        ML4TResearchAdapter(sample(71).tables["bars"], adapter.calendar)


def test_training_horizon_uses_calendar_not_next_available_bar():
    adapter = sample(gap=65)
    training = adapter.training_set(horizon=3, lookback=2)
    assert adapter.calendar[62] not in set(training["date"])
    assert adapter.calendar[66] not in set(training["date"])
    assert training["date"].max() == adapter.calendar[64]
    empty = adapter.training_set(horizon=70)
    assert empty.empty
    assert {"date", "symbol", "past_return", "label_end", "forward_return"} <= set(empty)


@pytest.mark.parametrize("sample_window", ["decision"], indirect=True)
def test_named_research_respects_revocation(tmp_path, monkeypatch, sample_window):
    from test_rebuild_stock_window import control

    from prajna.app import execute

    owner = tmp_path.parent / (tmp_path.name + "-owner")
    owner.mkdir(mode=0o700)
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(owner))
    output = tmp_path.parent / (tmp_path.name + "-account")
    control(tmp_path, data_kind="synthetic")
    options = dict(workspace=tmp_path, period=1)
    execute(output, "three", **options)
    adapter = execute(output, "three", show=True, research=True, **options)
    assert adapter.frame()["close"].tolist() == [10.0002, 10.0003, 10.0006]
    assert adapter.warmup == 1
    control(tmp_path, active=False)
    with pytest.raises(PermissionError):
        execute(output, "three", show=True, research=True, **options)
