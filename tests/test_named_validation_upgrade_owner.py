"""Invented Data view contract and actual SQLite operator rights; no market access."""
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_personal_named_validation import fixture  # noqa: F401

from prajna_core.data import etf_personal_dataset
from prajna_core.governance import named_etf, named_validation
from prajna_core.governance.named_authority import (
    NamedValidationAuthority,
    check_named_authority,
    grant_named,
    revoke_named,
)
from prajna_core.governance.named_grant_check import check_record
from prajna_core.governance.observed_store import ObservedStore
from prajna_core.workspace.roots import read_workspace_state


@pytest.fixture
def lineage(fixture, monkeypatch):  # noqa: F811
    roots, package, trial, base = fixture
    runtime = named_validation.personal_validation_runtime(roots)
    runtime = {**runtime, "revision": read_workspace_state(roots.root)["revision"]}
    reference = {**base["named_reference"], "owner": "e" * 64, "scope": "personal_etf_validation_reference_v1",
                 "dataset_name": "invented", "dataset_id": "2" * 64, "origin_cycle_id": base["named_reference"]["cycle_id"]}
    assert reference["owner"] != runtime["workspace_ref"]
    proof = {"strategy_identity": trial["package"], "environment_lock": None, "runtime": runtime}
    state = {"opens": 0, "checks": 0, "available": True, "failure": None}

    def checkpoint():
        state["checks"] += 1
        if not state["available"] or state["failure"] == state["checks"]:
            raise ValueError("Invented checked predecessor source no longer current")

    @contextmanager
    def actual_views(actual_roots, versions):
        # The lower Data owner has already proven the exact old source through
        # its official lineage. Tests exercise the real wrapper, not a fake
        # checkpoint/owner returned to Governance. Installed proof is separate.
        assert actual_roots == roots and versions == {reference["dataset_name"]: reference["dataset_id"]}
        state["opens"] += 1
        yield {reference["dataset_name"]: SimpleNamespace(checkpoint=checkpoint)}

    monkeypatch.setattr(etf_personal_dataset, "_personal_views", actual_views)
    monkeypatch.setattr(etf_personal_dataset, "_validation_reference", lambda view: deepcopy(reference))
    store = ObservedStore(roots.data)

    def freeze(ref=reference, current=runtime):
        candidate = named_etf._frozen_bundle(trial, package, ref, {**proof, "runtime": current}, personal_validation=True)
        store.freeze(candidate)
        return candidate

    return roots, store, reference, runtime, state, freeze


def _grant(roots, store, bundle, key="invented-use"):
    return grant_named(roots, store, bundle["candidate"]["identity"], key, approved_by="Invented operator",
                      expires_at=(datetime.now(UTC) + timedelta(minutes=10)).isoformat(), confirm=True,
                      acknowledge_unknown=True, personal_validation=True)


def test_upgraded_owner_requires_actual_canonical_reference_at_grant_and_reservation(lineage):
    roots, store, reference, runtime, state, freeze = lineage
    bundle = freeze()
    identity = bundle["candidate"]["identity"]
    grant = _grant(roots, store, bundle)
    assert grant["owner"] == runtime["workspace_ref"] != reference["owner"]
    assert state["opens"] == 1
    authority = NamedValidationAuthority(identity, grant["authorization_id"])
    with closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="reference"):
            store.stage_reserve(db, bundle, authority.authorization_id, acknowledge_overlap=True, named_roots=roots)
    assert store.history(identity)["uses"] == []
    assert check_named_authority(roots, authority, reserved=False) == bundle
    with etf_personal_dataset.open_personal_validation_reference(roots, reference["dataset_name"], version_id=reference["dataset_id"]):
        with closing(store.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            assert store.stage_reserve(db, bundle, authority.authorization_id, acknowledge_overlap=True, named_roots=roots)[1]["use_number"] == 1
            assert check_record(db, roots, authority, bundle, reserved=True) == {key: value for key, value in grant.items() if key != "status"}
        assert check_named_authority(roots, authority) == bundle
    assert store.history(identity)["use_history"] == {"status": "unknown", "known_record_count": 1}
    state["available"] = False
    with pytest.raises(ValueError, match="source"):
        check_named_authority(roots, authority)
    state["available"] = True
    revoke_named(store, authority.authorization_id)
    with pytest.raises(ValueError, match="revoked"):
        check_named_authority(roots, authority)


def test_wrong_origin_or_revision_cannot_become_current_grant(lineage):
    roots, store, ref, runtime, _state, freeze = lineage
    altered = freeze({**ref, "owner": "a" * 64})
    with pytest.raises(ValueError, match="reference"):
        _grant(roots, store, altered, "forged-source")
    bad_runtime = freeze(ref, {**runtime, "revision": "f" * 40 if runtime["revision"] != "f" * 40 else "0" * 40})
    with pytest.raises(ValueError, match="revision|runtime"):
        _grant(roots, store, bad_runtime, "forged-runtime")
    with closing(store.connect()) as db:
        assert db.execute("SELECT count(*) FROM named_authorizations").fetchone() == (0,)


def test_source_failure_between_insert_and_commit_rolls_back_grant(lineage, monkeypatch):
    roots, store, _ref, _runtime, state, freeze = lineage
    bundle = freeze()
    original = store.connect

    def connect():
        db = original()

        def before_sql(sql):
            if sql.startswith("INSERT INTO named_authorizations"):
                state["available"] = False

        db.set_trace_callback(before_sql)
        return db

    monkeypatch.setattr(store, "connect", connect)
    with pytest.raises(ValueError, match="source"):
        _grant(roots, store, bundle, "failed-final-source")
    with closing(original()) as db:
        assert db.execute("SELECT count(*) FROM named_authorizations").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM uses").fetchone() == (0,)


def test_checked_reference_does_not_survive_close_or_other_reference(lineage):
    from contextvars import copy_context
    roots, _store, ref, _runtime, _state, _freeze = lineage
    with etf_personal_dataset.open_personal_validation_reference(roots, ref["dataset_name"], version_id=ref["dataset_id"]):
        etf_personal_dataset.require_active_personal_validation_reference(roots, ref)
        with pytest.raises(ValueError, match="reference"):
            etf_personal_dataset.require_active_personal_validation_reference(roots, {**ref, "frozen_id": "0" * 64})
        old_context = copy_context()
    with pytest.raises(ValueError, match="reference"):
        etf_personal_dataset.require_active_personal_validation_reference(roots, ref)
    with pytest.raises(ValueError, match="reference"):
        old_context.run(etf_personal_dataset.require_active_personal_validation_reference, roots, ref)


def test_raw_callback_tuple_or_unissued_object_cannot_forge_actual_source_lease(lineage):
    from threading import get_ident

    from prajna_core.contracts.schema import digest
    roots, store, ref, _runtime, _state, freeze = lineage
    bundle = freeze()
    identity = bundle["candidate"]["identity"]
    _grant(roots, store, bundle)
    authority = NamedValidationAuthority(identity, "invented-use")
    for value in ((roots, get_ident(), digest(ref), lambda: None), object()):
        token = etf_personal_dataset._ACTIVE_VALIDATION_REFERENCE.set(value)
        try:
            with closing(store.connect()) as db, db, pytest.raises(ValueError, match="reference"):
                check_record(db, roots, authority, bundle, reserved=False)
            with closing(store.connect()) as db, db, pytest.raises(ValueError, match="reference"):
                store.stage_reserve(db, bundle, authority.authorization_id, acknowledge_overlap=True, named_roots=roots)
        finally:
            etf_personal_dataset._ACTIVE_VALIDATION_REFERENCE.reset(token)
    assert store.history(identity)["uses"] == []
