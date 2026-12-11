"""Synthetic end-to-end checks at the trusted materialization boundary."""

import json
from copy import deepcopy

import pandas as pd
import pytest

from prajna_core.contracts import DateRange
from prajna_core.data.development import materialize_dev_projection
from prajnatrade.snapshot import discovery_split


def full_interval(sessions=100):
    days = pd.bdate_range("2025-01-02", periods=sessions).strftime("%Y-%m-%d").tolist()
    return {
        "calendar": [{"date": day} for day in days],
        "raw_bars": [
            {
                "date": day, "symbol": "510300", "open": 100.0 + index,
                "high": 102.0 + index, "low": 99.0 + index, "close": 101.0 + index,
                "volume": 1000, "trading_status": "trading",
                "available_at": day + "T15:00:00+08:00",
                "evidence_ids": ["synthetic-full-evidence"],
            }
            for index, day in enumerate(days)
        ],
        "corporate_actions": [],
        "derived": [],
    }


def materialize(root, content, *, build_id="synthetic-build"):
    days = [row["date"] for row in content["calendar"]]
    return materialize_dev_projection(
        content, dev_snapshots=root, build_id=build_id, snapshot_id="synthetic-snapshot",
        history_range=DateRange(days[0], days[-1]), as_of=days[-1],
        data_kind="synthetic",
    )


@pytest.mark.parametrize(("sessions", "development", "trailing"), [(100, 70, 30), (103, 72, 31)])
def test_full_authorized_interval_is_cut_once(tmp_path, sessions, development, trailing):
    content = full_interval(sessions)
    result = materialize(tmp_path / "dev_snapshots", content)
    legacy = discovery_split(content)
    assert len(result.projection.dev_calendar) == development
    assert len(result.snapshot.trading_calendar) - development == trailing
    assert result.snapshot.split_descriptor.development.end == legacy["development"]["end"]
    assert result.snapshot.split_descriptor.trailing.start == legacy["trailing"]["start"]
    assert result.projection.dev_as_of == legacy["development"]["end"]
    assert len(pd.read_parquet(result.path / "bars.parquet")) == development
    assert len(pd.read_parquet(result.path / "trading_status.parquet")) == development
    visible = json.loads((result.path / "projection.json").read_text())
    assert visible == result.projection.to_json()
    assert not {"build_id", "snapshot_id", "trailing_hash", "quality_summary"} & visible.keys()
    assert set(visible["quality_metadata"]) >= {"scope", "data_kind", "row_counts"}


def directory_bytes(path):
    return {item.name: item.read_bytes() for item in path.iterdir()}


def test_trailing_prices_late_notices_and_corrections_cannot_change_visible_bytes(tmp_path):
    original = full_interval()
    original["corporate_actions"] = [{
        "date": original["calendar"][20]["date"], "symbol": "510300",
        "type": "cash_dividend", "sequence": 1, "cash_per_share": 0.1,
        "available_at": original["calendar"][19]["date"] + "T09:00:00+08:00",
    }]
    first = materialize(tmp_path / "first", original)
    perturbed = deepcopy(original)
    for row in perturbed["raw_bars"][70:]:
        row["close"] *= 50
        row["trading_status"] = "suspended"
    late = original["calendar"][80]["date"] + "T09:00:00+08:00"
    perturbed["raw_bars"].append({
        **perturbed["raw_bars"][10], "close": 900000.0, "available_at": late,
    })
    perturbed["corporate_actions"].append({
        **perturbed["corporate_actions"][0], "cash_per_share": 100.0, "available_at": late,
    })
    second = materialize(tmp_path / "second", perturbed, build_id="changed-full-build")
    assert first.snapshot.split_descriptor.trailing_hash != second.snapshot.split_descriptor.trailing_hash
    assert first.snapshot.build_id != second.snapshot.build_id
    assert first.projection.to_json() == second.projection.to_json()
    assert directory_bytes(first.path) == directory_bytes(second.path)
    assert len(first.projection.corporate_actions) == 1
    assert len(first.projection.trading_status) == 70
    assert b"synthetic-full-evidence" not in b"".join(directory_bytes(first.path).values())


def test_pre_sliced_or_future_calendars_are_rejected(tmp_path):
    content = full_interval()
    days = [row["date"] for row in content["calendar"]]
    with pytest.raises(ValueError, match="full authorized"):
        materialize_dev_projection(
            {**content, "calendar": content["calendar"][:60]}, dev_snapshots=tmp_path,
            build_id="b", snapshot_id="s", history_range=DateRange(days[0], days[-1]),
            as_of=days[-1], data_kind="synthetic",
        )
    with pytest.raises(ValueError, match="as_of"):
        materialize_dev_projection(
            content, dev_snapshots=tmp_path, build_id="b", snapshot_id="s",
            history_range=DateRange(days[0], days[-1]), as_of=days[-2], data_kind="synthetic",
        )


def test_existing_verified_parquet_build_is_materialized_without_legacy_partitioning(tmp_path):
    from test_issue127_data_golden_cli import write_market_response

    from prajna_core.data.development import materialize_dev_build
    from prajnatrade.local_data import sync

    source, days = write_market_response(tmp_path / "synthetic-incoming")
    data_root = tmp_path / "market_data"
    built = sync(data_root, source)
    result = materialize_dev_build(
        data_root, build_id=built["build_id"], dev_snapshots=tmp_path / "dev_snapshots",
        history_range=DateRange(days[0], days[-1]), as_of=days[-1],
    )
    assert result.snapshot.build_id == built["build_id"]
    assert len(result.snapshot.trading_calendar) == 20
    assert len(result.projection.dev_calendar) == 14
    assert len(pd.read_parquet(result.path / "bars.parquet")) == 28
    assert len(result.projection.trading_status) == 28
    assert {row["trading_status"] for row in result.projection.trading_status} == {"trading"}
    assert result.projection.quality_metadata["data_kind"] == "synthetic"
    assert result.projection.dev_as_of == days[13]


def test_a_share_precheck_terms_survive_without_full_evidence_metadata(tmp_path):
    source = full_interval()
    source["raw_bars"][0].update({
        "trading_status": "partial_halt",
        "halt": {"start": "09:30:00", "end": "10:00:00", "evidence_ids": ["full"]},
        "price_limits": {"lower": 90.0, "upper": 110.0, "evidence": "full-build-secret"},
        "open_available_at": source["calendar"][0]["date"] + "T10:00:00+08:00",
    })
    source["corporate_actions"] = [{
        "date": source["calendar"][10]["date"], "symbol": "510300",
        "type": "share_split", "ratio": 2.0, "sequence": 2,
        "available_at": source["calendar"][9]["date"] + "T09:00:00+08:00",
        "terms_evidence": "full-build-secret",
    }]
    result = materialize(tmp_path / "dev_snapshots", source)
    status = next(row for row in result.projection.to_json()["trading_status"]
                  if row["date"] == source["calendar"][0]["date"])
    assert status["price_limits"] == {"lower": 90.0, "upper": 110.0}
    assert status["halt"] == {"start": "09:30:00", "end": "10:00:00"}
    assert status["open_available_at"].endswith("T10:00:00+08:00")
    assert result.projection.corporate_actions[0]["ratio"] == 2.0
    assert b"full-build-secret" not in b"".join(directory_bytes(result.path).values())


def test_materializer_refuses_to_publish_private_data_inside_git(tmp_path):
    repo = tmp_path / "synthetic-platform"
    repo.mkdir()
    (repo / ".git").write_text("synthetic worktree marker")
    with pytest.raises(ValueError, match="outside Git"):
        materialize(repo / "dev_snapshots", full_interval())
    assert not (repo / "dev_snapshots").exists()



def test_dated_disclosure_first_available_after_cut_enters_only_trailing(tmp_path):
    from prajna_core.contracts.schema import digest

    original = full_interval(10)
    days = [row["date"] for row in original["calendar"]]
    baseline = materialize(tmp_path / "first", original)
    fact = {
        "date": days[6], "symbol": "510300", "event_id": "synthetic-dividend",
        "available_at": days[7] + "T09:00:00+08:00", "availability_evidence": "synthetic-notice",
    }
    changed = {**original, "dividend_facts": [fact]}
    actual = materialize(tmp_path / "second", changed)
    assert directory_bytes(actual.path) == directory_bytes(baseline.path)
    expected_trailing = {
        **{name: [row for row in rows if row["date"] in days[7:]] for name, rows in original.items()},
        "dividend_facts": [fact],
    }
    assert actual.snapshot.split_descriptor.trailing_hash == digest(expected_trailing)
