"""Real-labelled invented release and actual Data custody/finalizer, no market reads."""
import sqlite3
from contextlib import closing, contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_named_personal_tracking_admission import admission, counts, fixture, tracking  # noqa: F401

from prajna_core.data import etf_personal_dataset as data
from prajna_core.governance import named_validation

_REAL_SOURCE_SCOPE = data._validation_views


@pytest.fixture
def admitted(tracking, monkeypatch):  # noqa: F811
    roots, store, identity, report, _, _ = tracking
    reference = store.bundle(identity)["named_reference"]
    state = {"checks": 0, "failure": None, "locked": False}

    def source_check():
        state["checks"] += 1
        assert state["locked"]
        if state["checks"] == state["failure"]:
            raise ValueError("Invented final current source failed")

    @contextmanager
    def actual_source_views(actual_roots, versions):
        assert actual_roots == roots and versions == {reference["dataset_name"]: reference["dataset_id"]}
        assert not state["locked"]
        state["locked"] = True
        try:
            yield {reference["dataset_name"]: SimpleNamespace(checkpoint=source_check)}
        finally:
            state["locked"] = False

    # Substitute only the lower synthetic source view, not A's actual
    # _validation_views, active Data capability, release lease or finalizer.
    monkeypatch.setattr(data, "_validation_views", _REAL_SOURCE_SCOPE)
    monkeypatch.setattr(data, "_personal_views", actual_source_views)
    monkeypatch.setattr(data, "_validation_reference", lambda view: deepcopy(reference))
    release = admission(tracking)
    state["checks"] = 0
    return roots, store, release, reference, report, state


@pytest.fixture(params=("open_named_forward_account_lease", "open_named_forward_data_authorization_lease",
                        "open_named_forward_economic_lease"))
def write_lease(request):
    return getattr(named_validation, request.param)

def test_real_account_lease_commits_only_after_last_source_and_release_check(admitted, write_lease):
    roots, store, release, reference, report, state = admitted
    calls, counts_at_commit = [], []

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE account_opening (name TEXT PRIMARY KEY)")

        def finalize():
            counts_at_commit.append(state["checks"])
            assert state["locked"]
            data.require_active_personal_validation_reference(roots, reference)
            current, _, current_report = named_validation.verified_named_forward_release(roots, release.release_id)
            assert current == release and current_report == report
            calls.append("commit")
            assert db.in_transaction
            db.commit()
            counts_at_commit.append(state["checks"])

        def stage(name):
            with db, write_lease(
                    roots, release.release_id, release.candidate_digest, finalize=finalize) as verified:
                current, bundle, current_report, checkpoint = verified
                assert current == release and current_report == report
                assert bundle == store.bundle(release.candidate_digest)
                checkpoint()
                db.execute("INSERT INTO account_opening VALUES (?)", (name,))
            assert not state["locked"]

        stage("success")
        assert calls == ["commit"]
        assert state["checks"] == counts_at_commit[-1]  # no post-commit source check
        assert db.execute("SELECT name FROM account_opening").fetchall() == [("success",)]
        with pytest.raises(ValueError, match="reference"):
            data.require_active_personal_validation_reference(roots, reference)

        # Fail on the last A source check just before invoking B's transaction
        # finalizer. The body staged a row, but commits none.
        state.update(checks=0, failure=counts_at_commit[0])
        with pytest.raises(ValueError, match="final current source failed"):
            stage("failure")
        assert calls == ["commit"] and not state["locked"]
        assert db.execute("SELECT name FROM account_opening").fetchall() == [("success",)]
        assert counts(store) == (1, 1, 1, 1)

        state.update(checks=0, failure=None)
        stage("retry")
        assert calls == ["commit", "commit"]
        assert db.execute("SELECT name FROM account_opening ORDER BY name").fetchall() == [
            ("retry",), ("success",)]


def test_real_account_lease_denies_invalid_scope_body_error_and_revoked_release(admitted, write_lease):
    roots, store, release, reference, _, state = admitted
    calls = []
    finalize = lambda: calls.append("finalize")  # noqa: E731
    with pytest.raises(ValueError, match="transaction finalizer"):
        with write_lease(roots, release.release_id, release.candidate_digest,
                                                                finalize=None):
            pytest.fail("No finalizer cannot obtain real account write lease")
    with pytest.raises(ValueError, match="requested candidate"):
        with write_lease(roots, release.release_id, "0" * 64, finalize=finalize):
            pytest.fail("Wrong C cannot obtain real account write lease")
    with pytest.raises(ValueError, match="body failed"):
        with write_lease(
                roots, release.release_id, release.candidate_digest, finalize=finalize):
            raise ValueError("body failed")
    assert calls == [] and not state["locked"]

    def failed_commit():
        calls.append("failed")
        raise ValueError("Invented B commit error")

    with pytest.raises(ValueError, match="B commit error"):
        with write_lease(
                roots, release.release_id, release.candidate_digest, finalize=failed_commit):
            pass
    assert calls == ["failed"] and not state["locked"]
    data.require_no_personal_dataset_lease()
    with pytest.raises(ValueError, match="reference"):
        data.require_active_personal_validation_reference(roots, reference)
    # Read-only typed lease remains available and never calls the account finalizer.
    with named_validation.open_named_forward_release_lease(roots, release.release_id, release.candidate_digest) as checked:
        assert checked[0] == release
    assert calls == ["failed"]
    store.revoke_named_release(release.release_id)
    with pytest.raises(ValueError, match="revoked"):
        with write_lease(
                roots, release.release_id, release.candidate_digest, finalize=finalize):
            pytest.fail("Revoked R cannot obtain real account write lease")
    assert calls == ["failed"] and counts(store) == (1, 1, 1, 1)


@pytest.mark.parametrize("drift", ("expiry", "runtime", "report"))
def test_real_account_finalizer_rechecks_exact_evidence_after_staging(admitted, monkeypatch, drift, write_lease):
    """An initially eligible R/C/V is not enough at the write boundary."""
    from datetime import datetime, timedelta

    from prajna_core.governance import named_tracking_policy
    from prajna_core.governance.observed_store import ObservedStore

    roots, _, release, _, _, state = admitted
    calls = []
    expected = {"expiry": "expiry", "runtime": "runtime", "report": "evidence"}
    with pytest.raises(ValueError, match=expected[drift]):
        with write_lease(
                roots, release.release_id, release.candidate_digest, finalize=lambda: calls.append("commit")):
            if drift == "expiry":
                far_future = datetime.fromisoformat(release.admission_record["personal_tracking_policy"]["expires_at"]) + timedelta(seconds=1)

                class Later(datetime):
                    @classmethod
                    def now(cls, tz=None):
                        return far_future.astimezone(tz)

                monkeypatch.setattr(named_tracking_policy, "datetime", Later)
            elif drift == "runtime":
                runtime = named_validation.personal_validation_runtime(roots)
                revised = {**runtime, "revision": "not the installed revision"}
                monkeypatch.setattr(named_validation, "personal_validation_runtime", lambda *_: revised)
            else:
                previous = ObservedStore.report

                def changed(self, receipt):
                    return {**previous(self, receipt), "known_record_count": 2}

                monkeypatch.setattr(ObservedStore, "report", changed)
    assert calls == [] and not state["locked"]
    data.require_no_personal_dataset_lease()

def test_real_data_authorization_writer_does_not_fallback_to_account_or_read_lease(admitted, monkeypatch):
    roots, _, release, reference, _, state = admitted
    calls = []

    def forbidden(*args, **kwargs):
        pytest.fail("Data authorization must not invoke an account or read lease fallback")

    monkeypatch.setattr(named_validation, "open_named_forward_account_lease", forbidden)
    monkeypatch.setattr(named_validation, "open_named_forward_release_lease", forbidden)

    def finalize():
        assert state["locked"]
        data.require_active_personal_validation_reference(roots, reference)
        calls.append("commit")

    with named_validation.open_named_forward_data_authorization_lease(
            roots, release.release_id, release.candidate_digest, finalize=finalize) as (R, C, V, checkpoint):
        assert R == release and C["candidate"]["identity"] == R.candidate_digest and V["validation_receipt_id"] == R.validation_receipt_id
        checkpoint()
        with pytest.raises(ValueError, match="non-reentrant"):
            with named_validation.open_named_forward_data_authorization_lease(
                    roots, release.release_id, release.candidate_digest, finalize=finalize):
                pytest.fail("Cannot reacquire R while the Data transaction is staged")
    assert calls == ["commit"] and not state["locked"]


def test_real_economic_writer_does_not_fallback_to_opening_grant_or_read(admitted, monkeypatch):
    roots, _, release, reference, _, state = admitted
    calls = []

    def forbidden(*args, **kwargs):
        pytest.fail("Real economic writer must not invoke opening, Data approval or read custody fallback")

    for name in ("open_named_forward_account_lease", "open_named_forward_data_authorization_lease",
                 "open_named_forward_release_lease", "open_personal_synthetic_forward_drill_write_lease"):
        monkeypatch.setattr(named_validation, name, forbidden)

    def finalize():
        assert state["locked"]
        data.require_active_personal_validation_reference(roots, reference)
        calls.append("commit")

    write = named_validation.open_named_forward_economic_lease
    with write(roots, release.release_id, release.candidate_digest, finalize=finalize) as (_, _, _, checkpoint):
        checkpoint()
        with pytest.raises(ValueError, match="non-reentrant"):
            with write(roots, release.release_id, release.candidate_digest, finalize=finalize):
                pytest.fail("duplicate economic lease")
    assert calls == ["commit"] and not state["locked"]
    data.require_no_personal_dataset_lease()
