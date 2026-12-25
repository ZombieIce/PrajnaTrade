"""Actual A release/source finalizer over invented personal synthetic evidence."""
import sqlite3
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import Thread
from types import SimpleNamespace

import pytest
from test_named_personal_tracking_admission import admission, tracking  # noqa: F401
from test_personal_named_validation import data_scope, fixture  # noqa: F401

from prajna_core.data import etf_personal_dataset as data
from prajna_core.governance import named_validation as named
from prajna_core.governance.named_authority import grant_named
from prajna_core.governance.observed_freeze import frozen_summary
from prajna_core.governance.observed_store import ObservedStore


@pytest.fixture
def synthetic(fixture, monkeypatch):  # noqa: F811
    roots, _, trial, bundle = fixture
    store = ObservedStore(roots.data)
    identity = bundle["candidate"]["identity"]
    store.freeze(bundle)
    grant_named(roots, store, identity, "fixture-validation-only", approved_by="Fixture",
                expires_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                confirm=True, acknowledge_unknown=True, personal_validation=True)
    with data_scope(roots, bundle), closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        store.stage_reserve(db, bundle, "fixture-validation-only", acknowledge_overlap=True, named_roots=roots)
        replay = deepcopy(trial)
        for role in ("candidate", "benchmark", "buy_hold"):
            replay[role]["equity_curve"] = [{"date": day, "nav": 1000.0}
                                             for day in bundle["named_reference"]["validation"]]
        replay["limits"] = []
        projection = {"warmup": [trial["development"][-1]], "gaps": []}
        report = named._report(frozen_summary(bundle), projection, replay, "fixture-validation-only",
                               {"use_number": 1, "warnings": []})
        report = store.stage_publish(db, report, named_roots=roots)
    release = named.admit_named(roots, store, identity, report["validation_receipt_id"],
                                admission_id="fixture-only", approved_by="Fixture", confirm=True,
                                personal_validation=True)
    ref = bundle["named_reference"]
    state = {"locked": False, "checks": 0, "fail": None}

    def current():
        assert state["locked"]
        state["checks"] += 1
        if state["checks"] == state["fail"]:
            raise ValueError("Fixture source invalidated at final check")

    @contextmanager
    def views(actual_roots, versions):
        assert actual_roots == roots and versions == {ref["dataset_name"]: ref["dataset_id"]}
        assert not state["locked"]
        state["locked"] = True
        try:
            yield {ref["dataset_name"]: SimpleNamespace(checkpoint=current)}
        finally:
            state["locked"] = False

    monkeypatch.setattr(data, "_personal_views", views)
    return roots, store, release, ref, report, state


def test_synthetic_write_finalizes_once_after_last_source_check(synthetic):
    roots, store, release, ref, report, state = synthetic
    calls, entries = [], []
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE staged (name TEXT PRIMARY KEY)")

        def finalize():
            assert state["locked"] and db.in_transaction
            entries.append(state["checks"])
            data.require_active_personal_validation_reference(roots, ref)
            assert named.verified_personal_named_release(roots, release.release_id)[2] == report
            calls.append(state["checks"])
            db.commit()

        def stage(name):
            with db, named.open_personal_synthetic_forward_drill_write_lease(
                    roots, release.release_id, release.candidate_digest, finalize=finalize) as (r, _, _, check):
                assert r == release
                check()
                db.execute("INSERT INTO staged VALUES (?)", (name,))
            assert not state["locked"]

        stage("first")
        assert calls == [state["checks"]]
        assert db.execute("SELECT name FROM staged").fetchall() == [("first",)]
        state.update(checks=0, fail=entries[0])
        with pytest.raises(ValueError, match="invalidated"):
            stage("failed")
        assert len(calls) == len(entries) == 1 and not state["locked"]
        assert db.execute("SELECT name FROM staged").fetchall() == [("first",)]
        state.update(checks=0, fail=None)
        stage("retry")
        assert len(calls) == 2
    data.require_no_personal_dataset_lease()
    assert len(store.history(release.candidate_digest)["uses"]) == 1


def test_synthetic_write_wrong_version_revoke_body_and_read(synthetic):
    roots, store, release, _, _, state = synthetic
    calls = []
    lease = named.open_personal_synthetic_forward_drill_write_lease

    def finalizer():
        calls.append(True)

    with pytest.raises(ValueError, match="finalizer"):
        with lease(roots, release.release_id, release.candidate_digest, finalize=None):
            pytest.fail("missing finalizer")
    with pytest.raises(ValueError, match="requested candidate"):
        with lease(roots, release.release_id, "0" * 64, finalize=finalizer):
            pytest.fail("wrong version")
    with pytest.raises(ValueError, match="interruption"):
        with lease(roots, release.release_id, release.candidate_digest, finalize=finalizer):
            raise ValueError("interruption")
    with named.open_personal_named_release_lease(roots, release.release_id, release.candidate_digest):
        pass
    assert calls == [] and not state["locked"]
    for other in (named.open_named_forward_account_lease, named.open_named_forward_data_authorization_lease,
                  named.open_named_forward_economic_lease):
        with pytest.raises(ValueError, match="approved named"):
            with other(roots, release.release_id, release.candidate_digest, finalize=finalizer):
                pytest.fail("synthetic must not enter real writer")
    # The ordinary internal route cannot be used for a finalizer either.
    with pytest.raises(ValueError, match="dedicated personal"):
        with named._open_named_release_lease(roots, release.release_id, release.candidate_digest,
                                             "ordinary", finalize=finalizer):
            pytest.fail("ordinary writer")
    store.revoke_named_release(release.release_id)
    with pytest.raises(ValueError, match="revoked"):
        with lease(roots, release.release_id, release.candidate_digest, finalize=finalizer):
            pytest.fail("revoked release")
    assert calls == []


def test_synthetic_write_real_release_denied(tracking):  # noqa: F811
    roots, _, _, _, _, _ = tracking
    release = admission(tracking)
    with pytest.raises(ValueError, match="approved named"):
        with named.open_personal_synthetic_forward_drill_write_lease(
                roots, release.release_id, release.candidate_digest, finalize=lambda: pytest.fail("real commit")):
            pytest.fail("real release accepted by synthetic writer")


def test_synthetic_writer_rechecks_runtime_and_thread(synthetic, monkeypatch):
    roots, _, release, _, _, state = synthetic
    results = []
    lease = named.open_personal_synthetic_forward_drill_write_lease
    runtime = named.personal_validation_runtime
    with pytest.raises(ValueError, match="runtime"):
        with lease(roots, release.release_id, release.candidate_digest,
                   finalize=lambda: pytest.fail("drift commit")) as (_, _, _, check):
            def foreign():
                try:
                    check()
                except ValueError as error:
                    results.append(str(error))
            thread = Thread(target=foreign)
            thread.start()
            thread.join(timeout=1)
            assert not thread.is_alive()
            assert results and "thread" in results[0]
            monkeypatch.setattr(named, "personal_validation_runtime",
                                lambda r: {**runtime(r), "revision": "changed"})
    assert not state["locked"]


def test_synthetic_writer_requires_synthetic_report_and_source(synthetic, monkeypatch):
    roots, _, release, _, _, state = synthetic
    report = ObservedStore.report
    monkeypatch.setattr(ObservedStore, "report", lambda self, v: {**report(self, v), "data_kind": "real"})
    # The immutable release reader may reject the modified report even
    # before the dedicated synthetic writer checks its provenance.
    with pytest.raises(ValueError, match="synthetic report and source|completed Validation receipt"):
        with named.open_personal_synthetic_forward_drill_write_lease(
                roots, release.release_id, release.candidate_digest, finalize=lambda: pytest.fail("commit")):
            pytest.fail("real report accepted")
    assert state["checks"] == 0 and not state["locked"]
