"""Opt-in Data intake rehearsal. No Discovery run or strategy execution."""

import json
import os

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core.data import acquisition
from prajna_core.data import etf_personal_fixture as f
from prajna_core.data.etf_personal_dataset import open_personal_discovery
from prajna_core.data.market_versions import read_pack_receipt
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.parametrize("recipe,n,parts,count,cut,score", [
    (f.TWELVE_FIXTURE_NAME, 12, 60, 1267, "2024-10-23", 1133),
    (f.RISK_FIXTURE_NAME, 13, 3, 635, "2025-05-19", 501),
    (f.FOUR_FIXTURE_NAME, 4, 5, 1052, "2024-10-28", 918),
], ids=["twelve", "thirteen", "four"])
def test_fixed_intake(tmp_path, platform, capsys, monkeypatch, recipe, n, parts, count, cut, score):
    def denied(*args, **kwargs):
        pytest.fail("Unexpected provider or payload access")

    monkeypatch.setattr(acquisition, "collect_sdk", denied)
    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    args = ("etf-dataset", "--name", "fixed")
    first = data_report(ws, capsys, *args, "--fixture", recipe)
    assert first["requests"] == 0 and first["data_kind"] == "synthetic"
    report = read_pack_receipt(roots.data, first["source_version_id"])
    assert report["coverage_status"] == "complete" and not report["gaps"]
    assert len(report["shards"]) == parts and len(report["member_indexes"]) == n
    assert len(list(roots.data.rglob("*.parquet"))) == n
    lake = roots.data / "market_data"
    for symbol, pin in report["member_indexes"].items():
        index = json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes())
        assert index["symbol"] == symbol and set(index["locations"]) == f.fixture_member_sessions(recipe)
        if recipe == f.TWELVE_FIXTURE_NAME and os.getenv("PRAJNA_TEST_LAYOUT430") == "1":
            chunks = [index["locations"][day] for day in sorted(index["locations"])]
            for a, b in zip(chunks, chunks[1:], strict=False):
                assert all(a[field][1] == b[field][0] for field in a)
    dates = sorted(f.fixture_member_sessions(recipe))
    assert len(dates) == count and len(dates) == 120 + score + 14
    with no_payload(monkeypatch):
        monkeypatch.setattr(os, "pread", denied)
        monkeypatch.setattr(f, "fixture_capture", denied)
        selection = (*args, "--warmup", "120", "--discovery-end", cut)
        plan = data_report(ws, capsys, *selection)
        frozen = data_report(ws, capsys, *selection, "--confirm", plan["preview_id"])
        assert data_report(ws, capsys, *args, "--fixture", recipe) == first
        with open_personal_discovery(roots, "fixed", version_id=frozen["dataset_id"]) as view:
            assert view.metadata["warmup"] == dates[:120]
            assert view.metadata["dev_calendar"] == dates[120:-14]
