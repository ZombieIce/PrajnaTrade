"""Operator-only parent freeze reference; no protected observation payloads."""

from contextlib import ExitStack, contextmanager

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
            _exercise_paired_checks(checkpoint, monkeypatch)
            checkpoint()
        with pytest.raises(ValueError, match="no longer open"):
            checkpoint()
        from types import SimpleNamespace

        from prajna_core.contracts.schema import digest
        from prajna_core.data import etf_personal_dataset as datasets
        from prajna_core.governance.named_validation import verify_named_report_view

        with monkeypatch.context() as report:
            report.setattr(datasets, "_load_source", lambda *a, **kw: pytest.fail("reopened original shards"))
            # Both registrations are genuine and current. Substitute only the
            # store return to isolate a cross-link between two verified values.
            candidate = {
                "execution_rules": {"validation_mode": "personal_validation"},
                "runtime_identity": {"engine": "prajna-named-etf-validation-v1", "data_kind": "real",
                                     "historical_runtime_status": "unknown",
                                     "execution_provenance": "current_managed_installation_only"},
                "split_identity": digest(reference),
            }
            bundle = {"candidate": candidate, "named_reference": reference}
            store = SimpleNamespace(bundle=lambda identity: bundle)
            verify_named_report_view(roots, store, digest(candidate))
            bundle["named_reference"] = original
            with pytest.raises(ValueError, match="frozen reference"):
                verify_named_report_view(roots, store, digest(candidate))
            for parent_ref in (None, {**original, "source_id": reference["source_id"]}):
                changed = {k: v for k, v in reference.items() if k != "parent"}
                if parent_ref:
                    changed["parent"] = parent_ref
                with pytest.raises(ValueError):
                    datasets.verify_personal_validation_report(roots, changed)
        with pytest.raises(ValueError, match="Changed paired Validation controls"):
            with open_personal_validation_reference(roots, "child", version_id=child["dataset_id"],
                                                    parent_dataset_name="parent",
                                                    parent_version_id=parent["dataset_id"]) as (bound, current):
                with _replace_parent(roots, bound):
                    with pytest.raises(ValueError, match="Changed paired Validation controls"):
                        current()
        _check_last_binding(roots, reference, monkeypatch)
        datasets.withdraw_personal_dataset_source(roots, "parent")
        with pytest.raises(ValueError):
            datasets.verify_personal_validation_report(roots, reference)
    assert len(transfers) == count


def _exercise_paired_checks(checkpoint, monkeypatch):
    from prajna_core.data import etf_personal_dataset as datasets

    original = datasets._check_origin
    observe = datasets._withdrawals
    owner_lake = datasets.current_market_owner_and_lake
    origins, scopes = [], []

    def origin(*args, **kwargs):
        origins.append(True)
        return original(*args, **kwargs)

    def withdrawals(request, record):
        scopes.append(request.name)
        return observe(request, record)

    with monkeypatch.context() as probe:
        probe.setattr(datasets, "_check_origin", origin)
        probe.setattr(datasets, "_withdrawals", withdrawals)
        checkpoint()
        checkpoint()
        assert len(origins) == 2
        assert scopes == ["child", "parent"] * 2
        probe.setattr(datasets, "current_market_owner_and_lake",
                      lambda binding: ("0" * 64, owner_lake(binding)[1]))
        with pytest.raises(ValueError):
            checkpoint()

    with monkeypatch.context() as probe:
        deadlines = []

        def expired(value):
            deadlines.append(value)
            if len(deadlines) == 2:
                raise ValueError("parent expired")

        probe.setattr(datasets, "require_current_evidence", expired)
        with pytest.raises(ValueError, match="parent expired"):
            checkpoint()


@contextmanager
def _replace_parent(roots, ref):
    from prajna_core.data import etf_personal_dataset as datasets

    path = roots.state_path.parent / datasets.PERSONAL_DATASET_RECORDS / f"source-{ref['parent']['source_id']}.json"
    # A byte-identical replacement must not pass as the original physical file.
    other = path.with_suffix(".staged")
    other.write_bytes(path.read_bytes())
    other.chmod(0o600)
    backup = path.with_suffix(".held")
    path.rename(backup)
    try:
        other.rename(path)
        # The normal close also has to reject the changed physical binding.
        yield
    finally:
        backup.replace(path)


def _check_last_binding(roots, reference, monkeypatch):
    from prajna_core.data import etf_personal_dataset as datasets

    checked = datasets.PersonalDatasetView.checkpoint
    committed, replaced = [], []
    with ExitStack() as changes, monkeypatch.context() as probe:
        def swap_after_child(view):
            checked(view)
            if not replaced:
                changes.enter_context(_replace_parent(roots, reference))
                replaced.append(True)

        with pytest.raises(ValueError, match="Changed paired Validation controls"):
            with datasets.open_personal_validation_reference_for_admission(
                    roots, "child", version_id=reference["dataset_id"], parent_dataset_name="parent",
                    parent_version_id=reference["parent"]["dataset_id"], finalize=lambda: committed.append(True)):
                probe.setattr(datasets.PersonalDatasetView, "checkpoint", swap_after_child)
    assert replaced and not committed


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_independent_validation_keeps_supply_and_founding_controls(tmp_path, capsys, monkeypatch, platform, transfers):
    from cli_helpers import data_report
    from test_v2_etf_basket_continuity import THIRTEEN, invented_basket_history
    from test_v2_etf_builds import no_payload
    from test_v2_etf_history import history

    from prajna_core.data import etf_personal_dataset as datasets
    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    start, cut, end = "2025-01-06", "2025-07-11", "2025-07-18"
    invented_basket_history(transfers, listed=start)

    def register(name, size, *args):
        return history(ws, capsys, "--personal-research", "--dataset", name, "--symbols", *THIRTEEN[:size],
                       *args, start=start, end=end)

    def freeze(name, version):
        args = ("etf-dataset", "--name", name, "--source-version", version,
                "--warmup", "120", "--discovery-end", cut)
        plan = data_report(ws, capsys, *args)
        return data_report(ws, capsys, *args, "--confirm", plan["preview_id"])["dataset_id"]

    founding = freeze("founding", register("founding", 4, "--execute")["etf_handoff_version"])
    archive = register("archive", 3, "--execute")
    freeze("archive", archive["etf_handoff_version"])
    opts = ("--independent-history", "--version", archive["etf_handoff_version"])
    preview = register("child", 2, "--preview", *opts)
    source = register("child", 2, "--offline", *opts, "--confirm-independent-history", preview["preview_id"])
    child = freeze("child", source["source_version_id"])
    sample, withdraw = datasets._check_origin, datasets._withdrawals
    samples, scopes = [], []

    def observed(*args, **kwargs):
        samples.append(True)
        return sample(*args, **kwargs)

    def withdrawals(request, record):
        scopes.append(request.name)
        return withdraw(request, record)

    supply = archive["dataset_source"]["source_id"]
    path = roots.state_path.parent / datasets.PERSONAL_DATASET_RECORDS / f"source-{supply}.json"
    read = datasets.read_local_packet
    reads = []

    def packet(target, *args, **kwargs):
        if target == path:
            reads.append(True)
        return read(target, *args, **kwargs)

    with no_payload(monkeypatch), pytest.raises(ValueError, match="Validation controls"):
        with datasets.open_personal_validation_reference(
                roots, "child", version_id=child, parent_dataset_name="founding",
                parent_version_id=founding) as (ref, current):
            assert supply not in {ref["source_id"], ref["parent"]["source_id"]}
            with monkeypatch.context() as probe:
                probe.setattr(datasets, "_check_origin", observed)
                probe.setattr(datasets, "_withdrawals", withdrawals)
                probe.setattr(datasets, "read_local_packet", packet)
                current()
                assert len(reads) == 1
                current()
                assert len(reads) == len(samples) == 2
                assert scopes == ["child", "founding"] * 2
            with _replace_parent(roots, {"parent": {"source_id": supply}}):
                with pytest.raises(ValueError, match="Validation controls"):
                    current()

    # Alter only the file, so the common directory pin cannot detect
    # the change. Restoring the bytes must still fail the supplier pin.
    changed = "Changed independent Validation controls"
    with no_payload(monkeypatch), pytest.raises(ValueError, match=changed):
        with datasets.open_personal_validation_reference(
                roots, "child", version_id=child, parent_dataset_name="founding",
                parent_version_id=founding) as (_, current):
            directory_time = path.parent.stat().st_ctime_ns
            saved = path.read_bytes()
            try:
                path.write_bytes(saved + b" ")
                with pytest.raises(ValueError, match=changed):
                    current()
            finally:
                path.write_bytes(saved)
            assert path.parent.stat().st_ctime_ns == directory_time
            with pytest.raises(ValueError, match=changed):
                current()
