"""Unit-level selection on invented receipts, including the legacy derived layout."""

import pytest

from prajna_core.data import etf_subset_member_refs as refs


@pytest.fixture
def receipt_pair(monkeypatch):
    parent_version = "c" * 64
    scope = {"etf_symbols": ["A", "B"], "interval": {"start": "2025-01-01", "end": "2025-01-31"}}
    parent = {"plan": scope}
    pins = {"A": "a" * 64, "B": "b" * 64}
    frozen = {"scope": refs.PERSONAL_DATASET_CYCLE, "version_id": parent_version, "workspace_ref": "workspace",
              "warmup": ["a"], "development": ["b", "c"], "validation": ["d"]}
    inputs = dict(data="invented", parents=[parent_version], interval=scope["interval"], symbols=("B",),
                  warmup=["a"], development=["b", "c"], workspace_ref="workspace", validation=["d"],
                  checkpoint=lambda: None)
    calls = []
    monkeypatch.setattr(refs, "market_lake", lambda data: data)
    monkeypatch.setattr(refs, "shared_native_cycle_records", lambda *a, **kw: [frozen])
    monkeypatch.setattr(refs, "read_pack_receipt", lambda data, key: parent if key == parent_version else {})
    def legacy(data, key):
        calls.append((data, key))
        return pins
    monkeypatch.setattr(refs, "layout", legacy)
    return inputs, parent, pins, calls, parent_version


def test_inherited_index_ids_only_select_the_frozen_subset(receipt_pair):
    inputs, parent, pins, calls, version = receipt_pair
    assert refs.subset_member_indexes(**inputs) == {"B": pins["B"]}
    assert calls == [("invented", version)]
    parent["member_indexes"] = dict(pins)
    assert refs.subset_member_indexes(**inputs) == {"B": pins["B"]}
    assert calls == [("invented", version)]


def test_incomplete_parent_binding_is_not_an_unindexed_parent(receipt_pair, monkeypatch):
    inputs, parent, _, _, _ = receipt_pair
    monkeypatch.setattr(refs, "layout", lambda *a: None)
    assert refs.subset_member_indexes(**inputs) is None
    parent["member_indexes"] = {}
    with pytest.raises(ValueError, match="Incomplete frozen ETF parent"):
        refs.subset_member_indexes(**inputs)


def test_parent_cut_is_not_replaceable_by_a_scoring_window(receipt_pair):
    inputs, _, _, calls, _ = receipt_pair
    with pytest.raises(ValueError, match="original frozen parent"):
        refs.subset_member_indexes(**{**inputs, "development": ["c"]})
    assert calls == []


def test_no_single_parent_inference_for_multi_parent_views(receipt_pair):
    inputs, _, _, calls, _ = receipt_pair
    assert refs.subset_member_indexes(**{**inputs, "parents": ["c" * 64, "e" * 64]}) is None
    assert calls == []
