"""The named fixture operator accepts the fixed recipe, not a market source."""

import pytest
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_fixed_fixture_uses_a_distinct_origin_and_reopens_without_price_reads(tmp_path, capsys, monkeypatch,
                                                                             transfers, platform):
    from cli_helpers import data_report
    from prajna_core.data.etf_personal_fixture import FIXTURE_NAME, FIXTURE_SYMBOLS
    from test_v2_etf_builds import no_payload
    from test_v2_etf_history import history

    from prajna_core.data.etf_personal_dataset import open_personal_discovery
    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    args = ("etf-dataset", "--name", "十三只", "--fixture")
    invalid = data_report(ws, capsys, *args, "not-a-fixture", code=2)
    assert invalid["error"] == "Select the supported personal ETF synthetic fixture recipe"
    assert not (ws / ".prajna/etf-datasets").exists()

    first = data_report(ws, capsys, *args, FIXTURE_NAME)
    assert first["status"] == "recorded" and first["requests"] == 0
    assert first["data_kind"] == "synthetic" and not first["formal_validation_eligible"] and not first["shadow_eligible"]
    assert first["source_version_id"] == first["dataset_source"]["source_version_id"]
    assert first["dataset_source"]["symbols"] == list(FIXTURE_SYMBOLS)
    assert not (ws / ".prajna/etf-research").exists()

    cut = ("etf-dataset", "--name", "十三只", "--warmup", "4", "--discovery-percent", "70")
    with no_payload(monkeypatch):
        preview = data_report(ws, capsys, *cut)
        assert preview["status"] == "planned" and preview["data_kind"] == "synthetic"
        frozen = data_report(ws, capsys, *cut, "--confirm", preview["preview_id"])
        assert frozen["status"] == "recorded" and frozen["data_kind"] == "synthetic"
        assert data_report(ws, capsys, *args, FIXTURE_NAME) == first
        with open_personal_discovery(resolve_workspace(ws), "十三只", version_id=frozen["dataset_id"]) as view:
            assert view.metadata["data_kind"] == "synthetic"
            assert view.metadata["source_version_id"] == first["source_version_id"]
            assert view.evidence()["exploration_only"] is False
        history(ws, capsys, "--execute", "--personal-research", "--dataset", "十三只", code=2)
    assert not transfers
