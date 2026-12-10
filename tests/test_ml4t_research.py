"""Discovery-facing adapter tests; base Pandas path requires no ML4T extra."""

import pandas as pd
import pytest

from prajna_core.adapters.ml4t_research import ML4TResearchAdapter
from test_dev_projection import full_interval, materialize


def test_adapter_features_and_training_never_read_across_the_cut(tmp_path):
    source = full_interval()
    result = materialize(tmp_path / "dev_snapshots", source)
    adapter = ML4TResearchAdapter(result.path)
    features = adapter.features(lookback=2)
    assert features.iloc[0]["past_return"] != features.iloc[0]["past_return"]  # no history
    assert features.iloc[3]["past_return"] == pytest.approx(103 / 101 - 1)
    training = adapter.training_set(horizon=3, lookback=2)
    assert training["date"].max() == source["calendar"][66]["date"]
    assert training["label_end"].max() == source["calendar"][69]["date"]
    assert training.iloc[0]["forward_return"] == pytest.approx(107 / 104 - 1)
    assert training["label_end"].le(result.projection.dev_as_of).all()

    changed = full_interval()
    for row in changed["raw_bars"][70:]:
        row["close"] *= 100
    other = ML4TResearchAdapter(materialize(tmp_path / "other", changed).path)
    assert features.to_csv(index=False) == other.features(lookback=2).to_csv(index=False)
    assert training.to_csv(index=False) == other.training_set(horizon=3, lookback=2).to_csv(index=False)


def test_adapter_rejects_modified_artifact_instead_of_trusting_manifest(tmp_path):
    result = materialize(tmp_path / "dev_snapshots", full_interval())
    frame = pd.read_parquet(result.path / "bars.parquet")
    frame.loc[0, "close"] = 1234567.0
    frame.to_parquet(result.path / "bars.parquet", index=False)
    with pytest.raises(ValueError, match="digest"):
        ML4TResearchAdapter(result.path)


def test_training_horizon_uses_calendar_not_next_available_bar(tmp_path):
    source = full_interval()
    source["raw_bars"] = [row for index, row in enumerate(source["raw_bars"]) if index != 65]
    adapter = ML4TResearchAdapter(materialize(tmp_path / "dev_snapshots", source).path)
    training = adapter.training_set(horizon=3, lookback=2)
    assert source["calendar"][62]["date"] not in set(training["date"])
    assert source["calendar"][66]["date"] not in set(training["date"])
    assert training["date"].max() == source["calendar"][64]["date"]


def test_training_horizon_covering_all_dev_sessions_has_no_eligible_labels(tmp_path):
    adapter = ML4TResearchAdapter(materialize(tmp_path / "dev_snapshots", full_interval()).path)
    training = adapter.training_set(horizon=70)
    assert training.empty
    assert {"date", "symbol", "past_return", "label_end", "forward_return"} <= set(training)

