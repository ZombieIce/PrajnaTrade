"""Shared frozen price selection. These fixtures never fetch real observations."""
import json

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core import discovery
from prajna_core.data import etf_members, etf_research_builds
from prajna_core.data.etf_personal_fixture import FIXTURE_NAME
from prajna_core.factor.cli import main

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_named_factor_uses_same_freeze_and_heldout_boundary(tmp_path, capsys, platform, monkeypatch):
    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    data_report(ws, capsys, "etf-dataset", "--name", "desk", "--fixture", FIXTURE_NAME)
    cut = ("etf-dataset", "--name", "desk", "--warmup", "4", "--discovery-end", "2024-03-08")
    plan = data_report(ws, capsys, *cut)
    frozen = data_report(ws, capsys, *cut, "--confirm", plan["preview_id"])
    assert discovery.main(["etf", "--workspace", str(ws), "preview", "--dataset", "desk",
                           "--strategy", "sample", "--template", "fixed"]) == 0
    preview = json.loads(capsys.readouterr().out)

    def study(*options, family="etf_momentum", code=0):
        result = main(["research-etf-multi", "--workspace", str(ws), "--factor", family,
                       "--parameters-list", '[{"days":2}]', "--symbols", "513300",
                       "--score-start", "2024-03-04", *options])
        out = capsys.readouterr().out
        assert result == code, out
        return json.loads(out)

    with no_payload(monkeypatch):
        data_report(ws, capsys, "etf-dataset", "--name", "desk", "--warmup", "4", "--explore", code=2)
        selected = study("--preview")
        assert selected["status"] == "preview"
        assert "etf_volume" in study("--execute", family="etf_price_volume", code=2)["error"]
        study("--score-end", "2024-03-11", "--execute", code=2)
        study("--dataset", "another", "--execute", code=2)
    reads = []
    original = etf_members._read_member

    def member(data, source, symbol, requested, check):
        assert symbol == "513300"
        assert sorted(requested) == ["2024-02-29", "2024-03-01", *preview["development"][-5:]]
        assert all(fields == {"close", "available_at", "suspended", "status_available_at"}
                   for fields in requested.values())
        reads.append(symbol)
        return original(data, source, symbol, requested, check)

    monkeypatch.setattr(etf_members, "_read_member", member)
    monkeypatch.setattr(etf_research_builds, "read_native_etf_partition", lambda *a, **k: pytest.fail("daily scan"))
    report, = study("--dataset", "desk", "--execute")["reports"]
    assert reads == ["513300"]
    assert report["frozen_id"] == selected["frozen_id"]
    assert report["version_id"] == preview["version_id"] and report["cycle_id"] == preview["cycle_id"]
    assert report["dataset_id"] == frozen["dataset_id"] == preview["dataset_id"]
    assert report["selection"] == selected["plans"][0]["selection"]
    assert report["selection"]["fields"] == ["etf_close", "suspended"]
    assert report["selection"]["start"] == "2024-02-29"
    assert report["selection"]["end"] == "2024-03-08"
    assert report["coverage"]["513300"]["development_sessions"] == 5
    assert "research_grant" not in report
    data_report(ws, capsys, "etf-dataset", "--name", "desk", "--withdraw-source")
    with no_payload(monkeypatch):
        study("--execute", code=2)


def test_withdrawn_required_parent_does_not_hide_single_valid_scope(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from prajna_core.data import etf_personal_dataset as ds

    anchor = ds._DatasetIntake(None, "selection", "owner", None, (), None, "real", None)
    rows = [dict(scope=ds.PERSONAL_DATASET_CYCLE, workspace_ref="owner", dataset_name=name, data_kind="real",
                 development=["2024-02-22"], projection_reference={"selection": {"symbols": ["A", "B"]}},
                 source_id=name, dataset_id=name) for name in ("child", "ordinary")]
    monkeypatch.setattr(ds, "_checked_anchor", lambda *_: anchor)
    monkeypatch.setattr(ds, "market_lake", lambda *_: None)
    monkeypatch.setattr(ds.legacy_v1, "writer_lock", lambda *_: nullcontext())
    monkeypatch.setattr(ds, "workspace_state_lock", lambda *_: nullcontext())
    monkeypatch.setattr(ds, "shared_native_cycle_records", lambda *_: rows)
    monkeypatch.setattr(ds, "_frozen_parent", lambda *_: {"source_id": "parent", "dataset_name": "parent"})

    def registration(candidate, key):
        assert candidate.name == key
        binding = {"parent_version_id": "p"} if key == "child" else None
        request = SimpleNamespace(independent_history=binding, name=key)
        return SimpleNamespace(request=request, body={"source_deadline": None})

    def rights(request):
        if request.name == "parent":
            raise ds._WithdrawnSource("withdrawn")

    monkeypatch.setattr(ds, "_registration", registration)
    monkeypatch.setattr(ds, "_require_named_source_rights", rights)
    choices = ds.personal_development_choices(SimpleNamespace(data=None), name=None, symbols=["A", "B"],
                                               start=None, end=None, data_kind="real")
    assert list(choices) == ["ordinary"]
