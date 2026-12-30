"""Explicit in-sample use is local to a new named family. No held-out data is opened."""
import json

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core import discovery
from prajna_core.data import etf_personal_dataset as ds
from prajna_core.data import etf_portfolio
from prajna_core.data.etf_personal_fixture import FIXTURE_NAME
from prajna_core.data.native_cycle_guard import (
    PERSONAL_DATASET_CYCLE,
    CycleProtectionError,
    append_personal_dataset_cycle,
)
from prajna_core.factor.cli import main
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_exploration_is_pinned_in_sample_and_not_validation(tmp_path, capsys, platform, monkeypatch):
    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    data_report(ws, capsys, "etf-dataset", "--name", "desk", "--fixture", FIXTURE_NAME)
    cut = ("etf-dataset", "--name", "desk", "--warmup", "4")
    protected = (*cut, "--discovery-end", "2024-03-08")
    explore = (*cut, "--explore")
    prior = data_report(ws, capsys, *protected)
    assert "in_sample" not in prior
    plan = data_report(ws, capsys, *explore)
    assert plan["in_sample"] is True and plan["development"]["end"] == "2024-03-15"
    assert plan["preview_id"] != prior["preview_id"]
    data_report(ws, capsys, *explore, "--confirm", prior["preview_id"], code=2)
    frozen = data_report(ws, capsys, *explore, "--confirm", plan["preview_id"])
    assert frozen["in_sample"] is True and not frozen["formal_validation_eligible"]
    assert data_report(ws, capsys, *explore, "--confirm", plan["preview_id"]) == frozen
    data_report(ws, capsys, *protected, code=2)

    cli = ["etf", "--workspace", str(ws)]
    name = ["--dataset", "desk"]
    strategy = ["--strategy", "sample", "--template", "fixed"]
    with no_payload(monkeypatch):
        with pytest.raises(ValueError, match="in-sample"):
            with ds.open_personal_validation_reference(resolve_workspace(ws), "desk", version_id=frozen["dataset_id"]):
                pytest.fail("exploration became Validation")
        assert discovery.main([*cli, "preview", *name, *strategy, "--validation-evidence"]) == 2
        assert "in-sample" in capsys.readouterr().out
        assert discovery.main([*cli, "preview", *name, *strategy]) == 0
        preview = json.loads(capsys.readouterr().out)
        assert preview["in_sample"] is True and preview["development"][-1] == "2024-03-15"
    assert main(["research-etf-multi", "--workspace", str(ws), "--factor", "etf_momentum",
                 "--parameters-list", '[{"days":2}]', "--symbols", "513300",
                 "--score-start", "2024-03-11", "--score-end", "2024-03-15", "--execute"]) == 0
    report, = json.loads(capsys.readouterr().out)["reports"]
    assert report["in_sample"] is True and report["selection"]["end"] == "2024-03-15"
    assert report["dataset_id"] == frozen["dataset_id"] == preview["dataset_id"]

    def fail_strategy(*args, **kwargs):
        raise ValueError("invented failure after inputs")

    monkeypatch.setattr(etf_portfolio, "run_portfolio", fail_strategy)
    trial = [*name, "--run", "sample"]
    assert discovery.main([*cli, "run", *trial, *strategy]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["in_sample"] is True and result["development"] == preview["development"]
    with no_payload(monkeypatch):
        assert discovery.main([*cli, "resume", *trial]) == 3
        assert json.loads(capsys.readouterr().out) == result
        assert discovery.main([*cli, "resume", *trial, "--format", "html"]) == 3
        assert "自由探索 · 样本内" in capsys.readouterr().out


def test_missing_validation_is_not_an_implicit_exploration(tmp_path):
    body = dict(scope=PERSONAL_DATASET_CYCLE, warmup=[], development=["2024-02-01", "2024-02-02"], validation=[])
    for extra in ({}, {"split": {"explore": True}}, {"in_sample": True},
                  {"split": {"explore": 1}, "in_sample": True},
                  {"split": {"explore": True}, "in_sample": True, "validation": ["2024-02-05"]}):
        with pytest.raises(CycleProtectionError, match="freeze record"):
            append_personal_dataset_cycle(tmp_path, [], {**body, **extra}, before_write=lambda: pytest.fail("write"))
