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
            from prajna_core.data.etf_personal_dataset import require_no_personal_dataset_lease
            from prajna_core.governance import named_validation, release_lock

            with pytest.raises(ValueError, match="source lease is already active"):
                require_no_personal_dataset_lease()
            with pytest.raises(ValueError, match="source lease is already active"):
                with open_personal_validation_reference(roots, "different", version_id="f" * 64):
                    pytest.fail("non-reentrant source must reject before another lock")
            with monkeypatch.context() as check_order:
                def forbidden_guard(*args, **kwargs):
                    pytest.fail("R guard must not be acquired while Data is locked")

                check_order.setattr(release_lock, 'named_release_guard', forbidden_guard)
                for verify in (named_validation.verified_named_release, named_validation.verified_personal_named_release,
                               named_validation.verified_named_forward_release):
                    with pytest.raises(ValueError, match="source lease is already active"):
                        verify(roots, "0" * 64)
                for lease in (named_validation.open_named_release_lease, named_validation.open_personal_named_release_lease,
                              named_validation.open_named_forward_release_lease):
                    with pytest.raises(ValueError, match="source lease is already active"):
                        with lease(roots, "0" * 64, "1" * 64):
                            pytest.fail("R lease must not invert source lock order")
            actual_validation = list(ref["validation"])
            ref["validation"].clear()
            checkpoint()
        with pytest.raises(ValueError, match="no longer open"):
            checkpoint()
        require_no_personal_dataset_lease()
        with open_personal_validation_reference(roots, "first", version_id=version) as (reopened, _):
            assert reopened["validation"] == actual_validation
        with open_personal_discovery(roots, "first", version_id=version) as view:
            assert view.metadata == ordinary
        from prajna_core.data import etf_personal_dataset as datasets

        # Existing synthetic source cannot authorize the real-only finalizer.
        finalized = []
        with pytest.raises(ValueError, match="real named source"):
            with datasets.open_personal_validation_reference_for_admission(
                    roots, "first", version_id=version, finalize=lambda: finalized.append(True)):
                pytest.fail("synthetic source cannot admit a real version")
        assert finalized == []

        # Invent only the provenance label for this operator gate test. The
        # actual Data locks, frozen metadata and no-payload checks still run.
        reference = datasets._validation_reference
        monkeypatch.setattr(datasets, '_validation_reference', lambda view: {**reference(view), 'data_kind': 'real'})
        checkpoint_method = datasets.PersonalDatasetView.checkpoint
        failing = [False]

        def checked(self):
            if failing[0]:
                raise ValueError('Final invented source check failed')
            checkpoint_method(self)

        monkeypatch.setattr(datasets.PersonalDatasetView, 'checkpoint', checked)

        def finalize():
            with pytest.raises(ValueError, match="source lease is already active"):
                datasets.require_no_personal_dataset_lease()
            finalized.append(True)

        with pytest.raises(ValueError, match='Final invented source check failed'):
            with datasets.open_personal_validation_reference_for_admission(roots, "first", version_id=version, finalize=finalize):
                failing[0] = True
        assert finalized == []
        failing[0] = False
        with datasets.open_personal_validation_reference_for_admission(roots, "first", version_id=version, finalize=finalize):
            assert finalized == []
        assert finalized == [True]
        datasets.require_no_personal_dataset_lease()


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
