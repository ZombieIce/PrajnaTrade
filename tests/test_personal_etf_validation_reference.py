"""Operator-only parent freeze reference; no protected observation payloads."""

import pytest
from test_v2_etf_history import transfers as transfers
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
    from prajna_core.data.validation_reference_lease import require_active_validation_reference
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
            from contextvars import copy_context
            from copy import deepcopy
            from dataclasses import replace
            from threading import Event, Thread

            bound = deepcopy(ref)
            require_active_validation_reference(roots, bound)
            with pytest.raises(ValueError, match="active checked source lease"):
                require_active_validation_reference(roots, {**bound, "dataset_id": "0" * 64})
            with pytest.raises(ValueError, match="active checked source lease"):
                require_active_validation_reference(replace(roots, root=tmp_path), bound)
            with pytest.raises(ValueError, match="already active"):
                with open_personal_validation_reference(roots, "different", version_id="f" * 64):
                    pytest.fail("nested reference must not acquire another source lock")
            copied = copy_context()
            denied = Event()

            def cross_thread():
                try:
                    copied.run(require_active_validation_reference, roots, bound)
                except ValueError:
                    denied.set()

            reader = Thread(target=cross_thread)
            reader.start()
            reader.join(timeout=1)
            assert denied.is_set() and not reader.is_alive()
            actual_validation = list(ref["validation"])
            ref["validation"].clear()
            checkpoint()
            require_active_validation_reference(roots, bound)
            with pytest.raises(ValueError, match="active checked source lease"):
                require_active_validation_reference(roots, ref)
        with pytest.raises(ValueError, match="no longer open"):
            checkpoint()
        with pytest.raises(ValueError, match="active checked source lease"):
            require_active_validation_reference(roots, bound)
        with pytest.raises(ValueError, match="no longer current"):
            copied.run(require_active_validation_reference, roots, bound)
        with open_personal_validation_reference(roots, "first", version_id=version) as (reopened, _):
            assert reopened["validation"] == actual_validation
        with open_personal_discovery(roots, "first", version_id=version) as view:
            assert view.metadata == ordinary


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_invented_sdk_child_requires_explicit_parent_and_exact_source_members(tmp_path, capsys, monkeypatch,
                                                                           platform, transfers):
    from cli_helpers import data_report
    from test_personal_etf_shared_cut import CUT, END
    from test_v2_etf_basket_continuity import START, THIRTEEN, invented_basket_history
    from test_v2_etf_builds import no_payload
    from test_v2_etf_history import history

    from prajna_core.data.etf_personal_dataset import open_personal_validation_reference
    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    invented_basket_history(transfers)

    def intake_and_freeze(name, symbols):
        source = history(ws, capsys, "--execute", "--personal-research", "--dataset", name,
                         "--symbols", *symbols, start=START, end=END)
        opts = ("etf-dataset", "--name", name, "--source-version", source["etf_handoff_version"],
                "--warmup", "2", "--discovery-end", CUT)
        plan = data_report(ws, capsys, *opts)
        return data_report(ws, capsys, *opts, "--confirm", plan["preview_id"])

    # Only wholly invented SDK bytes via the existing transport stub, not a
    # market source. The production real-shaped metadata route is under test.
    parent = intake_and_freeze("parent", THIRTEEN)
    child = intake_and_freeze("child", THIRTEEN[:-1])
    count = len(transfers)
    with no_payload(monkeypatch):
        with pytest.raises(ValueError, match="requires both exact child"):
            with open_personal_validation_reference(roots, "child", version_id=child["dataset_id"]):
                pytest.fail("a child cannot become the original parent")
        with pytest.raises(ValueError):
            with open_personal_validation_reference(roots, "child", version_id=child["dataset_id"],
                                                     parent_dataset_name="parent", parent_version_id="0" * 64):
                pytest.fail("wrong parent identity")
        with open_personal_validation_reference(roots, "child", version_id=child["dataset_id"],
                                                parent_dataset_name="parent",
                                                parent_version_id=parent["dataset_id"]) as (reference, checkpoint):
            original = reference["parent"]
            assert reference["dataset_id"] == child["dataset_id"] != original["dataset_id"]
            assert original["dataset_id"] == parent["dataset_id"]
            assert reference["cycle_id"] != original["cycle_id"] == reference["origin_cycle_id"]
            assert reference["source_version_id"] != original["source_version_id"]
            assert reference["owner"] == original["owner"]
            assert set(reference["symbols"]) < set(original["symbols"])
            assert reference["calendar_sha256"] == original["calendar_sha256"]
            assert reference["validation"] == original["validation"]
            assert reference["development"][-1] == original["development"][-1]
            assert len(reference["warmup"]) == len(original["warmup"]) == 2
            checkpoint()
        with pytest.raises(ValueError, match="no longer open"):
            checkpoint()
    assert len(transfers) == count
