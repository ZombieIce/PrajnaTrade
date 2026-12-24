"""Operator-only parent freeze reference; no protected observation payloads."""

import pytest
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_operator_reference_is_exact_original_parent_and_read_only(tmp_path, capsys, monkeypatch, platform):
    from cli_helpers import data_report
    from test_v2_etf_builds import no_payload

    from prajna_core.contracts.schema import digest
    from prajna_core.data.etf_personal_dataset import (
        open_personal_discovery,
        open_personal_validation_reference,
    )
    from prajna_core.data.etf_personal_fixture import FIXTURE_NAME, FIXTURE_SYMBOLS
    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    source = data_report(ws, capsys, "etf-dataset", "--name", "first", "--fixture", FIXTURE_NAME)
    cut_args = ("etf-dataset", "--name", "first", "--warmup", "4", "--discovery-percent", "70")
    preview = data_report(ws, capsys, *cut_args)
    frozen = data_report(ws, capsys, *cut_args, "--confirm", preview["preview_id"])
    version = frozen["dataset_id"]
    with no_payload(monkeypatch):
        with open_personal_discovery(roots, "first", version_id=version) as view:
            ordinary = view.metadata
            assert "validation" not in ordinary
            assert "validation_dates" not in ordinary
        with pytest.raises(ValueError), open_personal_validation_reference(roots, "first", version_id="f" * 64):
            pytest.fail("wrong dataset must not open")
        with open_personal_validation_reference(roots, "first", version_id=version) as (ref, checkpoint):
            assert ref["scope"] == "personal_etf_validation_reference_v1"
            assert ref["dataset_id"] == version and ref["source_version_id"] == source["source_version_id"]
            assert ref["cycle_id"] == ref["origin_cycle_id"] == ordinary["cycle_id"]
            assert ref["data_kind"] == "synthetic" and ref["symbols"] == list(FIXTURE_SYMBOLS)
            assert ref["warmup"] == ordinary["warmup"] and ref["development"] == ordinary["dev_calendar"]
            assert ref["validation"] and min(ref["validation"]) > max(ref["development"])
            assert ref["frozen_id"] == digest({key: ref[key] for key in (
                "warmup", "development", "validation", "calendar_sha256",
            )})
            assert ref["frozen_id"] == ordinary["frozen_id"] and ref["build_id"] == ordinary["build_id"]
            actual_validation = list(ref["validation"])
            ref["validation"].clear()
            checkpoint()
        with pytest.raises(ValueError, match="no longer open"):
            checkpoint()
        with open_personal_validation_reference(roots, "first", version_id=version) as (reopened, _):
            assert reopened["validation"] == actual_validation
        with open_personal_discovery(roots, "first", version_id=version) as view:
            assert view.metadata == ordinary
