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
    from test_v2_etf_builds import no_payload
    from test_v2_etf_history import history

    from prajna_core.data.etf_personal_dataset import open_personal_discovery
    from prajna_core.data.etf_personal_fixture import FIXTURE_NAME, FIXTURE_SYMBOLS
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


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.parametrize("legacy", [True, False])
def test_fixture_member_reopen(tmp_path, platform, capsys, monkeypatch, legacy):
    from cli_helpers import data_report
    from test_v2_etf_builds import no_payload

    from prajna_core.data import etf_handoff, etf_members
    from prajna_core.data.etf_personal_dataset import open_personal_discovery
    from prajna_core.data.etf_personal_fixture import FIXTURE_NAME
    from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt
    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path / "fixture"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    args = ("etf-dataset", "--name", "paired")
    with monkeypatch.context() as prior:
        if legacy:
            archive = etf_handoff.archive_pack_receipt

            def old(data, report):
                return archive(data, {k: v for k, v in report.items() if k not in ("member_indexes", "coverage_status")})
            prior.setattr(etf_handoff, "archive_pack_receipt", old)
        first = data_report(ws, capsys, *args, "--fixture", FIXTURE_NAME)
    version = first["source_version_id"]
    report = read_pack_receipt(roots.data, version)
    if legacy:
        members = {}
        key, = report["plan"]["versions"]
        rows = etf_handoff._verified_rows(roots.data, read_daily_version_header(roots.data, key), None)
        etf_members.collect(members, rows, report["plan"])
        etf_members.organize(roots.data, version, members, lambda: None)
    else:
        assert report["coverage_status"] == "complete" and len(report["member_indexes"]) == 13
    cut = (*args, "--warmup", "4", "--discovery-percent", "70")
    preview = data_report(ws, capsys, *cut)
    frozen = data_report(ws, capsys, *cut, "--confirm", preview["preview_id"])
    with open_personal_discovery(roots, "paired", version_id=frozen["dataset_id"]) as view:
        expected = view.observations()["observations"]
    with no_payload(monkeypatch), open_personal_discovery(roots, "paired", version_id=frozen["dataset_id"]) as view:
        assert view.member_observations() == expected
        pins = etf_members.layout(roots.data, version) if legacy else report["member_indexes"]
        pin = pins["510300"]
        lake = roots.data / "market_data"
        import json
        index = json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes())
        file = index["file"]
        member = lake / "etf_members" / file[:2] / (file + ".parquet")
        member.write_bytes(b"broken")
        with pytest.raises(ValueError, match="Changed ETF object"):
            view.member_observations()
    assert read_pack_receipt(roots.data, version) == report
