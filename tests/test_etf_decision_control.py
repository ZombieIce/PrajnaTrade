"""A memory-only ledger must not inherit authority from the preceding decision."""
import json
import os
from datetime import UTC, datetime

import pytest
from test_etf_origin_read_context import invented_scope

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data import etf_personal_dataset as data
from prajna_core.workspace.setup import RunWorkspaceBinding


def _view(tmp_path):
    request, original = invented_scope(tmp_path)
    origin = data._local_origin(request)
    origin.write_text(canonical_json(original) + "\n")
    origin.chmod(0o600)
    body = {"test": "invented"}
    key = digest(body)
    raw = (canonical_json(body) + "\n").encode()
    source = data._source_path(request, key)
    source.write_bytes(raw)
    source.chmod(0o600)
    run = data._RunReadContext(RunWorkspaceBinding(request.roots), raw,
                               data.bind_controls(source.parent, source.name))
    pinned = data._PinnedSource(request, key, body, {}, {}, {}, None, run)
    return data.PersonalDatasetView(pinned, {}, {}, [True]), origin, source


@pytest.mark.parametrize("failure", ["expiry", "close", "withdraw", "unindexed", "source", "directory",
                                     "link", "rename", "mode", "corrupt"])
def test_decision_controls_reread_live_state(tmp_path, failure):
    view, origin, source = _view(tmp_path)
    with pytest.raises(RuntimeError, match="decision"):
        with view.decision_scope() as check:
            check()
            if failure == "expiry":
                object.__setattr__(view._source, "deadline", datetime(2000, 1, 1, tzinfo=UTC))
            elif failure == "close":
                view._live.clear()
            elif failure in ("withdraw", "unindexed"):
                record = {"scope": "personal_etf_source_withdrawal_v1", "owner": view._source.request.owner,
                          "shards": [{"symbols": ["510300"], "interval": view._source.request.dates.to_json()}]}
                key = digest(record)
                origin.with_name(f"withdrawn-{key}.json").write_text(canonical_json(record))
                if failure == "withdraw":
                    origin.write_text(canonical_json(dict(json.loads(origin.read_bytes()), withdrawals=[key])))
            elif failure == "source":
                source.write_text("{}")
            elif failure == "directory":
                import shutil
                saved = origin.parent.rename(tmp_path / "saved")
                shutil.copytree(saved, origin.parent)
            elif failure == "link":
                saved = origin.rename(tmp_path / "saved")
                origin.symlink_to(saved)
            elif failure == "rename":
                copy = origin.with_suffix(".other")
                copy.write_bytes(origin.read_bytes())
                copy.chmod(0o600)
                os.replace(copy, origin)
            elif failure == "mode":
                origin.chmod(0o644)
            else:
                origin.write_text("{")
            check()
            pytest.fail("a changed control reached the next decision")


def test_decisions_do_not_walk_installation_but_exit_does(tmp_path, monkeypatch):
    view, _, _ = _view(tmp_path)
    with pytest.raises(data.DecisionStopped):
        with view.decision_scope() as check:
            with monkeypatch.context() as patch:
                patch.setattr(data, "_check_origin", lambda *a: pytest.fail("workspace scan in memory"))
                check()
            view._source.request.roots.state_path.write_text("{}")
            check()
        pytest.fail("invalid workspace accepted at the storage boundary")


def test_decision_exception_does_not_hide_control_replacement(tmp_path):
    view, _, source = _view(tmp_path)
    with pytest.raises(RuntimeError, match="decision"):
        with view.decision_scope() as check:
            check()
            copy = source.with_suffix(".copy")
            copy.write_bytes(source.read_bytes())
            copy.chmod(0o600)
            os.replace(copy, source)
            raise ValueError("strategy failure")


def test_next_ledger_cannot_rebind_a_copied_control_directory(tmp_path):
    import shutil

    view, origin, _ = _view(tmp_path)
    with view.decision_scope() as check:
        check()
    saved = origin.parent.rename(tmp_path / "saved")
    shutil.copytree(saved, origin.parent)
    (saved / "withdrawn-test.json").write_text("{}")
    with pytest.raises(RuntimeError, match="decision"):
        with view.decision_scope() as check:
            pytest.fail("second ledger accepted another control root")


def test_transient_control_failure_cannot_be_saved_as_strategy_failure(tmp_path, monkeypatch):
    view, _, _ = _view(tmp_path)
    current = data.require_current_evidence
    seen = []

    def transient(deadline):
        seen.append(deadline)
        if len(seen) == 1:
            raise ValueError("expired")
        return current(deadline)

    monkeypatch.setattr(data, "require_current_evidence", transient)
    with pytest.raises(data.DecisionStopped):
        with view.decision_scope():
            pytest.fail("expired admission entered the account")
    view.checkpoint()


@pytest.mark.parametrize("failure", ["parent", "copy", "expiry", "withdraw", "closed"])
def test_independent_parent_is_an_active_third_control(tmp_path, monkeypatch, failure):
    from dataclasses import replace

    view, origin, source = _view(tmp_path)
    pinned = view._source
    parent = {"owner": pinned.request.owner, "source_version_id": "b"*64}
    key = digest(parent)
    path = data._source_path(pinned.request, key)
    path.write_text(canonical_json(parent)+"\n")
    path.chmod(0o600)
    controls = data.bind_controls(origin.parent, source.name, path.name)
    request = replace(pinned.request, independent_history={"parent_source_id": key, "parent_version_id": "b"*64})
    view = replace(view, _source=replace(pinned, request=request, run=replace(pinned.run, controls=controls)))
    reads = []
    original = data._check_origin

    def observe(*a, **kw):
        reads.append(1)
        return original(*a, **kw)

    monkeypatch.setattr(data, "_check_origin", observe)
    injected = False
    with pytest.raises(data.DecisionStopped), view.decision_scope() as check:
        reads.clear()
        check()
        assert not reads
        if failure == "parent":
            path.write_text("{}")
        elif failure == "copy":
            other = tmp_path / "copied"
            other.write_bytes(path.read_bytes())
            other.chmod(0o600)
            os.replace(other, path)
        elif failure == "expiry":
            object.__setattr__(view._source, "deadline", datetime(2000, 1, 1, tzinfo=UTC))
        elif failure == "withdraw":
            origin.with_name("withdrawn-new.json").write_text("{}")
        else:
            view._live.clear()
        injected = True
        check()
        pytest.fail("Invalid parent or current right was not rejected at the decision")
    assert injected
