"""Typed real account setup tested with invented governance responses only.

No real candidate, governance admission, Validation run, or source is acquired.
"""
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from test_v2_shadow_named_gate import roots as workspace_roots

from prajna_core.contracts import StrategyRelease
from prajna_core.contracts.schema import digest
from prajna_core.governance import named_validation
from prajna_core.shadow import forward_release, pending_forward_authority
from prajna_core.shadow import pending_forward_account as pending
from prajna_core.shadow.cli import main
from prajna_core.shadow.ledger import ShadowLedger

R = "a" * 64
OWNER = "f" * 64


@pytest.fixture
def mock_lease(tmp_path, monkeypatch):
    workspace = workspace_roots(tmp_path)
    now = datetime.now(UTC)
    expiry = (now + timedelta(days=2)).isoformat()
    ref = {"invented": "personal reference"}
    strategy = {"package": "invented"}
    roles = {
        "candidate": {"variant": "allocation", "members": ["510300"], "strategy_identity": strategy},
        "benchmark": {"variant": "monthly_equal_weight", "members": ["510300"]},
        "buy_hold": {"variant": "buy_and_hold", "members": ["510300"]},
    }
    rules = {"validation_mode": "personal_validation", "account_roles": roles, "symbol_order": ["510300"],
             "benchmark_members": ["510300"], "warmup_sessions": 1, "clock": {"cutoff": "15:31"}}
    candidate = {"runtime_identity": {"engine": "prajna-named-etf-validation-v1",
                                      "workspace_ref": OWNER, "data_kind": "real", "install": "fixture-release"},
                 "cost_rules": {"initial_cash": 500_000}, "strategy_code_identity": strategy,
                 "execution_rules": rules}
    candidate = {**candidate, "identity": digest(candidate)}
    bundle = {"candidate": candidate, "strategy_id": "allocation", "parameters": {"fixed": True},
              "named_reference": ref, "discovery_window": {"warmup": ["2030-01-02"]}}
    report = {"execution_rules": rules, "status": "completed", "data_kind": "real",
              "assessment_kind": "personal_historical_validation", "candidate_digest": candidate["identity"],
              "formal_validation_eligible": False, "shadow_eligible": False, "independence_verified": False,
              "runtime_identity": candidate["runtime_identity"], "strategy_code_identity": strategy,
              "cost_rules": candidate["cost_rules"], "parameters": bundle["parameters"], "strategy_id": "allocation",
              "scoring_sessions": ["2030-01-03"], "known_record_count": 1}
    receipt = digest(report)
    report = {**report, "validation_receipt_id": receipt}
    release = StrategyRelease(
        release_id=R, candidate_digest=candidate["identity"], validation_receipt_id=receipt,
        admission_record={"approved_at": (now - timedelta(minutes=1)).isoformat(), "personal_tracking_policy": {
            "purpose": "personal_real_market_simulation", "owner": OWNER, "operator_uid": os.geteuid(),
            "reference_digest": digest(ref), "expires_at": expiry, "acknowledge_unknown": True}},
        scope="real", data_kind="real",
    )
    state = SimpleNamespace(workspace=workspace, release=release, bundle=bundle, report=report,
                            route="personal_real_market_simulation", calls=0, fail_at=None,
                            owner=OWNER, package_strategy=strategy, active=True, skip_finalize=False, finalize_calls=0, before_finalize=None,
                            expires_at=(now + timedelta(days=1)).isoformat())
    monkeypatch.setattr(forward_release, "owner_workspace_reference", lambda *_: state.owner)
    monkeypatch.setattr(pending_forward_authority, "owner_workspace_reference", lambda *_: state.owner)
    monkeypatch.setattr(named_validation, "named_release_validation_mode", lambda *_: state.route)

    def check():
        state.calls += 1
        if not state.active or state.calls == state.fail_at:
            raise ValueError("Mock release custody revoked or failed")

    @contextmanager
    def lease(*_):
        if not state.active:
            raise ValueError("Mock release custody revoked")
        yield state.release, state.bundle, state.report, check

    def restore(*_):
        return SimpleNamespace(identity=lambda *_: SimpleNamespace(to_json=lambda: state.package_strategy)), state.bundle

    monkeypatch.setattr(named_validation, "open_named_forward_release_lease", lease, raising=False)
    @contextmanager
    def finalizing_lease(*args, finalize):
        with lease(*args) as verified:
            yield verified
            # Stand-in for A's real custody exit: all final source and
            # release checks finish before calling B, not after it.
            check()
            if not state.skip_finalize:
                if state.before_finalize is not None:
                    state.before_finalize()
                state.finalize_calls += 1
                finalize()

    monkeypatch.setattr(named_validation, "open_named_forward_account_lease", finalizing_lease, raising=False)
    monkeypatch.setattr(named_validation, "restore_named_forward_package", restore, raising=False)
    return state


def opening(state, **options):
    return pending.open_pending_forward_account(
        state.workspace, R, state.release.candidate_digest, receipt_id=state.release.validation_receipt_id,
        **({"account_id": "new", "approval_id": "opening-only", "approved_by": "fixture operator",
            "expires_at": state.expires_at, "confirm": True} | options),
    )


def query(state, **options):
    return pending.report_pending_forward_account(
        state.workspace, R, state.release.candidate_digest,
        **({"receipt_id": state.release.validation_receipt_id, "account_id": "new"} | options),
    )


def revoke(state, **options):
    return pending.revoke_pending_forward_account(
        state.workspace, R, state.release.candidate_digest,
        **({"receipt_id": state.release.validation_receipt_id, "account_id": "new",
            "revoked_by": "fixture operator", "confirm": True} | options),
    )


def test_pending_cli_opens_three_empty_independent_books(mock_lease, capsys):
    s = mock_lease
    args = ["--workspace", str(s.workspace.root), "--release", R, "--candidate", s.release.candidate_digest,
            "--receipt", s.release.validation_receipt_id, "--account-id", "new"]
    assert main(["open-forward-account", *args, "--approval-id", "opening-only", "--approved-by", "fixture operator",
                 "--expires-at", s.expires_at, "--confirm"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "awaiting_data_authorization" and result["data_kind"] == "real"
    assert result["account_authorized"] is True
    assert all(result[key] is False for key in ("data_authorized", "schedule_enabled", "actual_forward", "simulated_tracking"))
    assert result["sessions"] == 0 and result["as_of_session"] is None and result["data_authorization"] is None
    assert result["validation_report_digest"] == digest(s.report)
    assert result["runtime_identity"] == s.bundle["candidate"]["runtime_identity"]
    assert result["account_approval"]["purpose"] == pending.PENDING_FORWARD_PURPOSE
    assert {key for key in result["accounts"]} == {"candidate", "benchmark", "buy_hold"}
    for book in result["accounts"].values():
        assert book["initial_cash"] == book["cash"] == book["nav"] == 500_000
        assert not book["positions"] and not book["pending_orders"] and not book["fills"] and book["fees"] == 0
        assert book["return"] is None
    assert main(["forward-account-report", *args]) == 0
    assert json.loads(capsys.readouterr().out) == result
    assert opening(s) == result
    assert not (s.workspace.data / "market_data").exists()
    assert not (s.workspace.data / "shadow_named_accounts").exists()
    assert not (s.workspace.data / "shadow_named_forward_drills").exists()
    assert not (s.workspace.data / "trusted_store").exists()
    identity, approval = pending.verified_pending_forward_account(
        s.workspace, R, s.release.candidate_digest, receipt_id=s.release.validation_receipt_id, account_id="new",
    )
    assert approval == result["account_approval"]
    ledger = ShadowLedger.for_pending_forward_account(s.workspace.data, identity)
    assert ledger.days()[0] == []
    with pytest.raises(ValueError, match="cannot advance"):
        ledger.append(digest(identity), {"date": "2030-01-04"})
    with closing(sqlite3.connect(ledger.path)) as db, pytest.raises(sqlite3.IntegrityError, match="cannot execute"):
        db.execute("INSERT INTO sessions VALUES ('2030-01-04','invented','{}')")
    assert ledger.days()[0] == []


@pytest.mark.parametrize("fault", ["no_confirm", "expired", "beyond_release", "synthetic", "missing_lease",
                                   "bad_receipt", "bad_report", "wrong_package", "owner", "release_revoked",
                                   "wrong_candidate", "wrong_runtime"])
def test_invalid_opening_fails_without_account(mock_lease, monkeypatch, fault):
    s = mock_lease
    options = {}
    if fault == "no_confirm":
        options["confirm"] = False
    elif fault == "expired":
        options["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    elif fault == "beyond_release":
        options["expires_at"] = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    elif fault == "synthetic":
        s.route = "personal_validation"
    elif fault == "missing_lease":
        monkeypatch.delattr(named_validation, "open_named_forward_account_lease")
    elif fault == "bad_receipt":
        s.release = replace(s.release, validation_receipt_id="e" * 64)
    elif fault == "bad_report":
        s.report["known_record_count"] = 2
    elif fault == "wrong_package":
        s.package_strategy = {"package": "other"}
    elif fault == "owner":
        s.owner = "d" * 64
    elif fault == "release_revoked":
        s.active = False
    elif fault == "wrong_candidate":
        s.release = replace(s.release, candidate_digest="e" * 64)
    else:
        # Internally coherent receipt digest, but not the same runtime.
        s.report = {**s.report, "runtime_identity": {"install": "old"}}
        receipt = digest({key: val for key, val in s.report.items() if key != "validation_receipt_id"})
        s.report["validation_receipt_id"] = receipt
        s.release = replace(s.release, validation_receipt_id=receipt)
    with pytest.raises(ValueError):
        opening(s, **options)
    assert not (s.workspace.data / "shadow_named_forward_accounts").exists()


def test_opening_identity_conflict_and_revocation(mock_lease):
    s = mock_lease
    original = opening(s)
    with pytest.raises(ValueError, match="immutable approval"):
        opening(s, approval_id="different")
    with pytest.raises(ValueError):
        query(s, receipt_id="b" * 64)
    with pytest.raises(ValueError):
        revoke(s, receipt_id="b" * 64)
    with pytest.raises(ValueError):
        revoke(s, confirm=False)
    assert query(s) == original
    # Revocation narrows the exact stored local approval even when its
    # upstream release is no longer usable; it never reads or reinstates it.
    s.active = False
    retired = revoke(s)
    assert retired["status"] == "revoked" and retired["account_authorized"] is False
    assert revoke(s) == retired
    s.active = True
    with pytest.raises(ValueError, match="revoked"):
        query(s)
    with pytest.raises(ValueError, match="revoked"):
        opening(s)
    with pytest.raises(ValueError, match="revoked"):
        revoke(s, revoked_by="other")


def test_failed_final_checkpoint_rolls_back_and_exact_new_request_recovers(mock_lease):
    s = mock_lease
    s.fail_at = 2
    with pytest.raises(ValueError, match="Mock release custody"):
        opening(s)
    path = next((s.workspace.data / "shadow_named_forward_accounts").rglob("shadow.sqlite"))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for table in ("pending_forward_identity", "pending_forward_approval", "pending_forward_revocation", "sessions"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
    with pytest.raises(ValueError, match="Missing or mismatched"):
        query(s)
    s.fail_at = None
    assert opening(s)["sessions"] == 0
    assert query(s) == opening(s)


def test_pending_account_never_uses_a_synthetic_namespace(mock_lease):
    s = mock_lease
    result = opening(s)
    identity, _ = pending.verified_pending_forward_account(
        s.workspace, R, s.release.candidate_digest, receipt_id=s.release.validation_receipt_id, account_id="new",
    )
    for method in (ShadowLedger.for_named_account, ShadowLedger.for_forward_drill):
        with pytest.raises(ValueError):
            method(s.workspace.data, identity, create=True)
    with pytest.raises(ValueError):
        ShadowLedger.for_pending_forward_account(s.workspace.data, {**identity, "data_kind": "synthetic"}, create=True)
    assert query(s) == result



def test_pending_approval_expiry_blocks_read_and_reopen_but_retirement_narrows(mock_lease, monkeypatch):
    from prajna_core.shadow import named_account_state

    s = mock_lease
    result = opening(s)
    assert datetime.fromisoformat(result["admitted_at"]) <= datetime.fromisoformat(result["account_approval"]["approved_at"])
    future = datetime.fromisoformat(s.expires_at) + timedelta(seconds=1)

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return future.astimezone(tz)

    monkeypatch.setattr(pending_forward_authority, "datetime", FixtureClock)
    monkeypatch.setattr(named_account_state, "datetime", FixtureClock)
    with pytest.raises(ValueError, match="Account approval expired"):
        query(s)
    with pytest.raises(ValueError, match="Account approval expired"):
        opening(s)
    assert revoke(s)["status"] == "revoked"


def test_different_report_even_if_independently_admitted_cannot_rebind_existing_account(mock_lease):
    s = mock_lease
    original = opening(s)
    old_release, old_report = s.release, s.report
    s.report = {**s.report, "known_record_count": 2}
    receipt = digest({key: value for key, value in s.report.items() if key != "validation_receipt_id"})
    s.report["validation_receipt_id"] = receipt
    s.release = replace(s.release, validation_receipt_id=receipt)
    with pytest.raises(ValueError, match="mismatched pending"):
        opening(s)
    with pytest.raises(ValueError, match="mismatched pending"):
        query(s)
    s.release, s.report = old_release, old_report
    assert query(s) == original


def test_no_low_level_pending_approval_without_active_writer(mock_lease):
    s = mock_lease
    original = opening(s)
    identity, approval = pending.verified_pending_forward_account(
        s.workspace, R, s.release.candidate_digest, receipt_id=s.release.validation_receipt_id, account_id="new",
    )
    other = {**identity, "account_id": "not-approved"}
    ledger = ShadowLedger.for_pending_forward_account(s.workspace.data, other, create=True)
    request = {key: value for key, value in approval.items() if key != "approved_at"}
    with pytest.raises(ValueError, match="active explicit account approval context"):
        ledger.record_pending_forward_opening(request)
    assert not ledger.path.exists()
    assert query(s) == original


def test_interrupted_before_schema_has_no_account_and_can_recover(mock_lease, monkeypatch):
    s = mock_lease
    original_init = ShadowLedger._initialize_schema

    def fail_before_schema(ledger, db):
        raise ValueError("invented interrupted initialization")

    monkeypatch.setattr(ShadowLedger, "_initialize_schema", fail_before_schema)
    with pytest.raises(ValueError, match="interrupted initialization"):
        opening(s)
    path = next((s.workspace.data / "shadow_named_forward_accounts").rglob("shadow.sqlite"))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    monkeypatch.setattr(ShadowLedger, "_initialize_schema", original_init)
    with pytest.raises(ValueError, match="Invalid pending real forward account schema"):
        query(s)
    assert opening(s)["sessions"] == 0
    assert query(s) == opening(s)


def test_pending_commit_waits_before_final_approval_check(mock_lease, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from prajna_core.shadow import named_account_state

    s = mock_lease
    original = opening(s)
    reached_writer = Event()
    path = next((s.workspace.data / "shadow_named_forward_accounts").rglob("shadow.sqlite"))
    original_open = ShadowLedger.open
    now = datetime.now(UTC)
    clock = [now]

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    @contextmanager
    def observed_open(self, **kwargs):
        reached_writer.set()
        with original_open(self, **kwargs) as db:
            yield db

    monkeypatch.setattr(pending_forward_authority, "datetime", FixtureClock)
    monkeypatch.setattr(named_account_state, "datetime", FixtureClock)
    monkeypatch.setattr(ShadowLedger, "open", observed_open)
    baseline = s.calls
    with ThreadPoolExecutor(max_workers=1) as worker, closing(sqlite3.connect(path)) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT 1 FROM pending_forward_approval").fetchone() == (1,)
        try:
            future = worker.submit(opening, s)
            assert reached_writer.wait(timeout=5)
            # First lease checkpoint before waiting for exclusive SQLite
            # access is allowed. Final approval check must not yet be done.
            assert s.calls == baseline + 1 and not future.done()
            clock[0] = datetime.fromisoformat(s.expires_at) + timedelta(seconds=1)
        finally:
            reader.rollback()
        with pytest.raises(ValueError, match="Account approval expired"):
            future.result(timeout=10)
    clock[0] = now
    assert query(s) == original


def test_active_context_cannot_publish_a_different_account_request(mock_lease, monkeypatch):
    s = mock_lease
    original = ShadowLedger.record_pending_forward_opening

    def tampered(self, request):
        return original(self, {**request, "id": "not-confirmed"})

    monkeypatch.setattr(ShadowLedger, "record_pending_forward_opening", tampered)
    with pytest.raises(ValueError, match="differs from the active account approval context"):
        opening(s)
    assert not list((s.workspace.data / "shadow_named_forward_accounts").rglob("shadow.sqlite"))
    monkeypatch.setattr(ShadowLedger, "record_pending_forward_opening", original)
    assert opening(s)["sessions"] == 0


def test_raw_tuple_cannot_issue_real_opening_authority(mock_lease):
    from threading import get_ident

    s = mock_lease
    opening(s)
    identity, approval = pending.verified_pending_forward_account(
        s.workspace, R, s.release.candidate_digest, receipt_id=s.release.validation_receipt_id, account_id="new",
    )
    other = {**identity, "account_id": "never-confirmed"}
    ledger = ShadowLedger.for_pending_forward_account(s.workspace.data, other, create=True)
    request = {key: value for key, value in approval.items() if key != "approved_at"}
    s.active = False
    token = pending_forward_authority._OPENING_CONTEXT.set(
        (s.workspace, ledger, get_ident(), digest(other), digest(request), lambda: None)
    )
    try:
        with pytest.raises(ValueError, match="active explicit account approval context"):
            ledger.record_pending_forward_opening(request)
    finally:
        pending_forward_authority._OPENING_CONTEXT.reset(token)
    assert not ledger.path.exists()


def test_copied_opening_context_cannot_outlive_real_registered_lease(mock_lease):
    from contextvars import copy_context

    s = mock_lease
    with pytest.raises(ValueError, match="No exact staged pending account transaction"):
        with pending_forward_authority.pending_opening_authority(
            s.workspace, R, s.release.candidate_digest, receipt_id=s.release.validation_receipt_id, account_id="new",
            approval_id="opening-only", approved_by="fixture operator", expires_at=s.expires_at, confirm=True,
        ) as (identity, request):
            ledger = ShadowLedger.for_pending_forward_account(s.workspace.data, identity, create=True)
            copied = copy_context()
    with pytest.raises(ValueError, match="active explicit account approval context"):
        copied.run(ledger.record_pending_forward_opening, request)
    assert not ledger.path.exists()



@pytest.mark.parametrize("fault", ["outer_failure", "no_finalizer"])
def test_outer_final_custody_failure_cannot_leave_pending_approval(mock_lease, fault):
    s = mock_lease
    if fault == "outer_failure":
        s.fail_at = 3
    else:
        s.skip_finalize = True
    with pytest.raises(ValueError, match="Mock release custody|did not finalize"):
        opening(s)
    assert s.finalize_calls == 0
    path = next((s.workspace.data / "shadow_named_forward_accounts").rglob("shadow.sqlite"))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for table in ("pending_forward_identity", "pending_forward_approval", "pending_forward_revocation", "sessions"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
    with pytest.raises(ValueError, match="Missing or mismatched"):
        query(s)
    s.fail_at = None
    s.skip_finalize = False
    assert opening(s)["sessions"] == 0
    assert s.finalize_calls == 1
    assert query(s) == opening(s)
    assert s.finalize_calls == 2



def test_actual_account_stage_stays_exclusive_until_finalizer(mock_lease):
    s = mock_lease
    checked = []

    def before_finalize():
        path = next((s.workspace.data / "shadow_named_forward_accounts").rglob("shadow.sqlite"))
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as reader:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                reader.execute("SELECT count(*) FROM pending_forward_approval").fetchone()
        checked.append(True)

    s.before_finalize = before_finalize
    result = opening(s)
    assert checked == [True] and s.finalize_calls == 1
    path = next((s.workspace.data / "shadow_named_forward_accounts").rglob("shadow.sqlite"))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT count(*) FROM pending_forward_approval").fetchone() == (1,)
    assert query(s) == result


def test_expired_at_actual_finalizer_rolls_back_staged_account(mock_lease, monkeypatch):
    s = mock_lease
    clock = [None]

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (clock[0] or datetime.now(UTC)).astimezone(tz)

    monkeypatch.setattr(pending_forward_authority, "datetime", FixtureClock)

    def expire_at_finalizer():
        clock[0] = datetime.fromisoformat(s.expires_at) + timedelta(seconds=1)

    s.before_finalize = expire_at_finalizer
    with pytest.raises(ValueError, match="Account approval expired"):
        opening(s)
    path = next((s.workspace.data / "shadow_named_forward_accounts").rglob("shadow.sqlite"))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT count(*) FROM pending_forward_approval").fetchone() == (0,)
    s.before_finalize = None
    clock[0] = None
    assert opening(s)["sessions"] == 0
