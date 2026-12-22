"""Explicit installed-workspace withdrawal acceptance; never a default fast-suite skip."""
from contextlib import contextmanager
from multiprocessing import get_context
from stat import S_IMODE
from unittest.mock import patch

import pytest
from acceptance_personal_thirteen_installed import freeze_named_fixture
from acceptance_personal_thirteen_installed import (
    named_fixture_workspace as named_fixture_workspace,
)
from test_workspace_setup import platform as platform

from prajna_core.data import etf_personal_dataset as datasets
from prajna_core.workspace.roots import resolve_workspace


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
