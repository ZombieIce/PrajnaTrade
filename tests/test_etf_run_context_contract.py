"""Synthetic run-scope contracts. No external data, shared workspace or strategy execution."""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from multiprocessing import get_context
from os import environ
from stat import S_IMODE
from unittest.mock import patch

import pytest
from acceptance_personal_thirteen_installed import freeze_named_fixture
from acceptance_personal_thirteen_installed import (
    named_fixture_workspace as named_fixture_workspace,
)
from cli_helpers import data_report
from test_v2_etf_evidence_handoff import PURPOSE, SCOPE, acquire, publish_args
from test_v2_etf_field_evidence import claim
from test_workspace_setup import platform as platform

from prajna_core.data import etf_evidence_refs as refs
from prajna_core.data import etf_personal_dataset as datasets
from prajna_core.data.etf_threshold_reports import reopen_trial, seal_trial
from prajna_core.workspace.roots import resolve_workspace

_END = datetime(2100, 1, 1, tzinfo=UTC)
_TICK = timedelta(microseconds=1)


@pytest.mark.usefixtures("isolated_market_roots")
@pytest.mark.parametrize("bound", ["expires_at", "revoked_at"])
def test_reopen_field_release_rechecks_the_exact_clock_boundary(tmp_path, capsys, monkeypatch, bound):
    # This field-evidence product admits a finite deadline; the named thirteen fixture does not.
    clock = [_END - _TICK]

    class Clock:
        @staticmethod
        def now(zone):
            return clock[0].astimezone(zone)

    monkeypatch.setattr(refs, "datetime", Clock)
    original = acquire(tmp_path, capsys, [claim(**{bound: _END.isoformat()})])
    publish = publish_args(original)
    plan = data_report(tmp_path, capsys, *publish, "--preview")
    release = data_report(tmp_path, capsys, *publish, "--execute", "--confirm-private-archive", plan["plan_id"])
    read = ("init-packs", "--etf-handoff-version", release["etf_handoff_version"], *SCOPE, *PURPOSE, "--offline")
    assert data_report(tmp_path, capsys, *read) == release

    from prajna_core.data import etf_handoff

    def unexpected_payload(*args, **kwargs):
        pytest.fail("Denied field release opened a native capture")

    monkeypatch.setattr(etf_handoff, "verify_minimal_capture", unexpected_payload)
    for moment in (_END, _END + _TICK):
        clock[0] = moment
        refused = data_report(tmp_path, capsys, *read, code=2)
        assert "permission revoked or expired" in refused["error"]
        assert "etf_handoff_version" not in refused and "shards" not in refused


@pytest.mark.parametrize("lose_permission", [False, True])
def test_trial_publish_checks_after_both_files_are_staged(tmp_path, lose_permission):
    # Storage contract, not a forged scoped run. The deadline clock advances only
    # once both real files are staged; publishing either half must be impossible.
    parent = tmp_path / "runs"
    parent.mkdir(mode=0o700)
    target = parent / "example"
    binding = {"test": "synthetic"}
    report = {"status": "completed", "test": "synthetic"}
    calls = []

    def check():
        staged = tuple(parent.glob(".pending-etf-*"))
        names = frozenset(p.name for d in staged for p in d.iterdir())
        calls.append(names)
        assert not target.exists()
        instant = _END if lose_permission and names == {"comparison.json", "authority.json"} else _END - _TICK
        refs.require_current_evidence(_END, instant=instant)

    if lose_permission:
        with pytest.raises(refs.FieldEvidencePermissionError):
            seal_trial(target, report, binding, check, schema="synthetic-test")
        assert not target.exists()
    else:
        seal_trial(target, report, binding, check, schema="synthetic-test")
        assert reopen_trial(target, binding, lambda: refs.require_current_evidence(_END, _END - _TICK),
                            schema="synthetic-test") == report
    assert not tuple(parent.glob(".pending-etf-*"))
    assert calls[0] == frozenset() and calls[-1] == {"comparison.json", "authority.json"}


def _withdraw(ws, name, pipe):
    """Notify entry into the real lock; never replace its acquisition or result."""
    roots = resolve_workspace(ws)
    original = datasets.legacy_v1.writer_lock

    @contextmanager
    def measured(lake):
        pipe.send("requested")
        with original(lake):
            pipe.send("acquired")
            yield

    with pipe, patch.object(datasets.legacy_v1, "writer_lock", measured):
        reply = datasets.withdraw_personal_dataset_source(roots, name)
        pipe.send(reply["status"])


@pytest.mark.skipif(environ.get("PRAJNA_TEST_NAMED_SCOPE") != "1", reason="opt-in isolated named fixture install")
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_named_subview_close_and_committed_withdrawal(named_fixture_workspace, monkeypatch):
    """No mid-lock preemption is promised. A completed withdrawal denies a fresh view."""
    ws, console = named_fixture_workspace
    authority, frozen, _, scoring, _, _ = freeze_named_fixture(ws, console)
    name, version = authority[1], frozen["dataset_id"]
    roots = resolve_workspace(ws)
    ctx = get_context("spawn")
    receiving, sending = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_withdraw, args=(ws, name, sending))
    with receiving, sending:
        try:
            with datasets.open_personal_discovery(roots, name, version_id=version) as view:
                subview = view.for_scoring(scoring[-2], scoring[-1])
                # The controlled fixture is disposable. Ordinary access checks remain
                # live; neither denial nor subsequent repair grants additional scope.
                registry = ws / ".prajna" / "etf-datasets"
                old_mode = S_IMODE(registry.stat().st_mode)
                assert old_mode == 0o700
                try:
                    registry.chmod(0o750)
                    with pytest.raises(ValueError, match="private"):
                        subview.checkpoint()
                finally:
                    registry.chmod(old_mode)
                subview.checkpoint()
                proc.start()
                assert receiving.poll(30) and receiving.recv() == "requested"
                # The original committed grant still applies while the withdrawal waits.
                view.checkpoint()
                subview.checkpoint()
                assert not receiving.poll()
            assert receiving.poll(30) and receiving.recv() == "acquired"
            assert receiving.poll(30) and receiving.recv() == "completed"
            proc.join(10)
            assert proc.exitcode == 0
        finally:
            if proc.pid is not None and proc.is_alive():
                proc.terminate()
                proc.join(10)
    def no_materialization(*args, **kwargs):
        pytest.fail("A closed or withdrawn scoped view reached payload materialization")

    from prajna_core.data import etf_members

    monkeypatch.setattr(datasets, "materialize_native_etf_cells", no_materialization)
    monkeypatch.setattr(etf_members, "materialize", no_materialization)
    for old in (view, subview):
        with pytest.raises(datasets.DatasetIntakeError, match="no longer open"):
            old.portfolio_projection()
    with pytest.raises(datasets.DatasetIntakeError, match="permission is not current"):
        with datasets.open_personal_discovery(roots, name, version_id=version):
            pytest.fail("Committed withdrawal returned a live view")
    reply = console("prajna-discovery", "etf", "preview", *authority, "--strategy", "allocation",
                    "--template", "permanent", expect=2, allowed=set())
    assert reply["status"] == "blocked" and "preview_id" not in reply
    assert not (ws / ".prajna" / "etf-personal-dataset-reports").exists()
