"""Actual same-version synthetic authority, persisted opening, native three-book recovery."""
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_personal_named_validation import data_scope, fixture, install_invented_reference  # noqa: F401
from test_v2_observed_discovery import MACOS

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_personal_dataset as validation_data
from prajna_core.data.etf_personal_fixture import FIXTURE_NAME, fixture_symbols
from prajna_core.data.etf_personal_shadow import prepare_shadow_forward_drill_fixture
from prajna_core.data.etf_synthetic_phase_data import prepare_synthetic_phase_source
from prajna_core.governance import named_etf, named_validation
from prajna_core.governance.named_authority import grant_named
from prajna_core.governance.observed_freeze import frozen_summary
from prajna_core.governance.observed_store import ObservedStore
from prajna_core.registry.portfolio import create_portfolio_package
from prajna_core.shadow.forward_drill import open_forward_drill, read_forward_drill
from prajna_core.shadow.forward_drill_state import forward_drill_identity
from prajna_core.shadow.ledger import ShadowLedger
from prajna_core.shadow.named_data_authority import authorize_named_forward_drill_data
from prajna_core.shadow.named_release import open_shadow_release_lease
from prajna_core.shadow.synthetic_forward_phase_write import (
    activate_synthetic_phase,
    activate_synthetic_phase_recovery_fixture,
    advance_synthetic_phase_closing,
    advance_synthetic_phase_opening,
    authorize_synthetic_phase_data_grant,
    authorize_synthetic_phase_data_grants,
    revoke_synthetic_phase_data_grant,
)
from prajna_core.shadow.synthetic_phase_records import (
    CLOSING_PURPOSE,
    HISTORY_PURPOSE,
    OPENING_PURPOSE,
    PHASE_PURPOSES,
)


@pytest.fixture
def phase_release(fixture, monkeypatch):  # noqa: F811
    roots, _, original, base = fixture
    symbols = list(fixture_symbols(FIXTURE_NAME))
    package = create_portfolio_package(roots.strategies, "phase_allocation", symbols, template="fixed")
    params = package.normalized_parameters()
    trial = deepcopy(original)
    trial.update(strategy_id="phase_allocation", label="phase_allocation", package=package.identity(params).to_json(),
                 parameters=params, symbols=symbols, benchmark_members=symbols)
    trial["candidate"]["variant"] = "phase_allocation"
    ref = {**base["named_reference"], "symbols": symbols}
    runtime = named_validation.personal_validation_runtime(roots)
    install_invented_reference(monkeypatch, roots, ref)
    proof = {"strategy_identity": trial["package"], "environment_lock": None, "runtime": runtime}
    bundle = named_etf._frozen_bundle(trial, package, ref, proof, personal_validation=True)
    store = ObservedStore(roots.data)
    identity = bundle["candidate"]["identity"]
    store.freeze(bundle)
    expiry = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
    grant_named(roots, store, identity, "synthetic-phase-v", approved_by="Fixture", expires_at=expiry,
                confirm=True, acknowledge_unknown=True, personal_validation=True)
    with data_scope(roots, bundle), closing(store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        store.stage_reserve(db, bundle, "synthetic-phase-v", acknowledge_overlap=True, named_roots=roots)
        replay = deepcopy(trial)
        for role in ("candidate", "benchmark", "buy_hold"):
            replay[role]["equity_curve"] = [{"date": day, "nav": 1000.0} for day in ref["validation"]]
        replay["limits"] = []
        report = named_validation._report(frozen_summary(bundle), {"warmup": [trial["development"][-1]], "gaps": []},
                                          replay, "synthetic-phase-v", {"use_number": 1, "warnings": []})
        report = store.stage_publish(db, report, named_roots=roots)
    release = named_validation.admit_named(roots, store, identity, report["validation_receipt_id"],
                                           admission_id="synthetic-phase-admission", approved_by="Fixture", confirm=True,
                                           personal_validation=True)
    state = {"locked": False, "checks": 0, "fail": None}

    @contextmanager
    def views(actual_roots, versions):
        assert actual_roots == roots and versions == {ref["dataset_name"]: ref["dataset_id"]}
        assert not state["locked"]
        state["locked"] = True
        def checkpoint():
            assert state["locked"]
            state["checks"] += 1
            if state["checks"] == state["fail"]:
                raise ValueError("Invented Validation final checkpoint denied")
        try:
            yield {ref["dataset_name"]: SimpleNamespace(checkpoint=checkpoint)}
        finally:
            state["locked"] = False

    monkeypatch.setattr(validation_data, "_personal_views", views)
    return roots, release, expiry, state, ref, runtime


def _setup_account(case, name, *, prior=False, activate=True, closing_recipe="shadow-forward-drill-timely-v1",
                   opening_recipe="shadow-forward-drill-timely-v1"):
    roots, release, expiry, *_ = case
    args = roots, release.release_id, release.candidate_digest
    common = {"account_id": name, "approved_by": "Fixture", "expires_at": expiry, "confirm": True}
    open_forward_drill(*args, approval_id=f"account-{name}", **common)
    if prior:
        old = prepare_shadow_forward_drill_fixture(*args, account_id=name, recipe="shadow-forward-drill-timely-v1", confirm=True)
        authorize_named_forward_drill_data(*args, source_digest=old["source_digest"], data_authorization_id="old-independent", **common)
        read_forward_drill(*args, account_id=name, action="step", data_authorization_id="old-independent", advance_id="real-invented-prior")
    identity = forward_drill_identity(*args, name)
    ledger = ShadowLedger.for_forward_drill(roots.data, identity)
    approval = ledger.account_approval()
    refs = {}
    for purpose in PHASE_PURPOSES:
        with open_shadow_release_lease(*args):
            source = prepare_synthetic_phase_source(roots, identity, approval, purpose=purpose,
                                                    recipe=(closing_recipe if purpose == CLOSING_PURPOSE else opening_recipe
                                                            if purpose == OPENING_PURPOSE else "shadow-forward-drill-timely-v1"),
                                                    confirm=True)
        refs[purpose] = source
    authorize_synthetic_phase_data_grants(*args, sources={purpose: {"source_digest": source["source_digest"],
        "data_authorization_id": f"{name}-{purpose}"} for purpose, source in refs.items()}, confirmation_id=f"confirm-{name}", **common)
    if activate:
        if prior:
            activate_synthetic_phase_recovery_fixture(*args, activation_id=f"activate-{name}", prior_head=ledger.days()[1], **common)
        else:
            activate_synthetic_phase(*args, activation_id=f"activate-{name}", **common)
    return args, ledger, refs


def _first_opening(roots, release_id, candidate_id, *, account_id, advance_id):
    identity = forward_drill_identity(roots, release_id, candidate_id, account_id)
    state = ShadowLedger.for_forward_drill(roots.data, identity).synthetic_phase_authority()
    activation = state["activation"]
    return advance_synthetic_phase_opening(roots, release_id, candidate_id, account_id=account_id, advance_id=advance_id,
                                           expected_day=activation["first_forward_day"], expected_prior_head=activation["prior_head"])


def _count(ledger):
    with closing(sqlite3.connect(ledger.path.as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                     for table in ("sessions", "synthetic_phase_activation", "synthetic_phase_openings"))


@pytest.mark.isolation
@MACOS
def test_activated_fresh_account_opening_is_zero_fill_then_recovered_without_market_body(phase_release, monkeypatch):
    from prajna_core.shadow import ledger as phase_data

    args, ledger, refs = _setup_account(phase_release, "fresh")
    assert _count(ledger) == (0, 1, 0)
    activation = ledger.synthetic_phase_authority()["activation"]
    day = activation["first_forward_day"]
    with pytest.raises(ValueError, match="old timing writer"):
        ledger.record_synthetic_forward_timing(
            ledger.account_approval(), advance_id="old-clock", calendar=refs[OPENING_PURPOSE]["calendar"], session=day,
            source_version=refs[OPENING_PURPOSE]["source_digest"], required=[], observations={}, scheduled_phase="primary_18",
            job_at=datetime.fromisoformat(f"{day}T18:00:00+08:00"), checkpoint=lambda: pytest.fail("legacy timing after activation"),
        )
    with pytest.raises(ValueError, match="old whole-day writer"):
        read_forward_drill(*args, account_id="fresh", action="step", data_authorization_id="old", advance_id="old-day")
    assert _count(ledger) == (0, 1, 0)
    record = _first_opening(*args, account_id="fresh", advance_id="request-first")
    assert _count(ledger) == (0, 1, 1)
    assert all(not book["fills"] and book["attempt"] is None and not any(book["shares"].values())
               and book["cash"] == ledger.identity["cost_rules"]["initial_cash"] for book in record["accounts"].values())
    from prajna_core.data import etf_synthetic_phase_source
    from prajna_core.data.etf_synthetic_phase_data import inspect_synthetic_phase_opening

    with monkeypatch.context() as recovery:
        recovery.setattr(phase_data, "open_synthetic_phase_data_lease", lambda *_a, **_kw: pytest.fail("no phase body after commit"))
        recovery.setattr(etf_synthetic_phase_source, "read_day_object", lambda *_a, **_kw: pytest.fail("no packet body during recovery display"))
        assert _first_opening(*args, account_id="fresh", advance_id="new-id") == record
        report = inspect_synthetic_phase_opening(*args, account_id="fresh")
        assert report["status"] == "opening_recorded_closing_hold" and report["opening_record_digest"] == digest(record)
        assert report["opening_day"] == record["day"] and report["last_complete_day"] is None
        assert report["nav"] is report["pnl"] is report["closing_orders"] is None
        assert report["actual_forward"] is report["schedule_enabled"] is False
    assert _count(ledger) == (0, 1, 1)
    revoke_synthetic_phase_data_grant(*args, account_id="fresh", purpose=OPENING_PURPOSE, revoked_by="Fixture", confirm=True)
    with pytest.raises(ValueError, match="grant"):
        _first_opening(*args, account_id="fresh", advance_id="after-withdrawal")
    assert _count(ledger) == (0, 1, 1)


@pytest.mark.isolation
@MACOS
def test_actual_prior_opening_rollback_and_new_process_recovery(phase_release, monkeypatch):
    args, ledger, _ = _setup_account(phase_release, "recovery", prior=True)
    before = ledger.synthetic_phase_authority()
    assert _count(ledger) == (1, 1, 0)
    assert all(row["signal"] for row in before["attempts"][0]["session"]["snapshot"]["accounts"].values())
    original_stage = ShadowLedger._stage_synthetic_phase_record
    captured, captured_records = [], []

    @contextmanager
    def interrupt(self, kind, request):
        with original_stage(self, kind, request) as record:
            if kind == "opening":
                captured.append(deepcopy(record["accounts"]))
                captured_records.append(deepcopy(record))
                phase_release[3]["fail"] = phase_release[3]["checks"] + 1
            yield record

    with monkeypatch.context() as error:
        error.setattr(ShadowLedger, "_stage_synthetic_phase_record", interrupt)
        with pytest.raises(ValueError, match="checkpoint denied"):
            _first_opening(*args, account_id="recovery", advance_id="precommit-interrupt")
    phase_release[3]["fail"] = None
    assert _count(ledger) == (1, 1, 0) and ledger.synthetic_phase_authority() == before

    # No public registry/record API remains. A test-only fault inside the
    # actual owner can perturb the generated record before private staging;
    # the real source checks and ledger order check must still reject it.
    from prajna_core.shadow import ledger as owner
    from prajna_core.shadow import synthetic_forward_phase_write as api

    assert not hasattr(ShadowLedger, "stage_synthetic_phase_record")
    assert not any(hasattr(api, name) for name in ("bind_phase_write_request", "register_phase_write_stage", "synthetic_phase_write_authority"))
    original_bind = owner._stage

    def corrupt_order(stack, actual_ledger, kind, current, record, checks):
        if kind == "opening":
            record = deepcopy(record)
            record["accounts"]["candidate"]["pending_order"] = None
        return original_bind(stack, actual_ledger, kind, current, record, checks)

    with monkeypatch.context() as corrupt:
        corrupt.setattr(owner, "_stage", corrupt_order)
        with pytest.raises(ValueError, match="order differs"):
            _first_opening(*args, account_id="recovery", advance_id="forged-order-rejected")
    assert _count(ledger) == (1, 1, 0) and ledger.synthetic_phase_authority() == before

    # In a new process reconstitute only the invented lower A fixture; actual
    # A/B1/B2 authority, persisted grants and native economics remain intact.
    roots, release, _, _, ref, runtime = phase_release
    child = """
import json, os, sys, time
from contextlib import contextmanager
from pathlib import Path
from pytest import MonkeyPatch
from test_personal_named_validation import install_invented_reference
from prajna_core.workspace import resolve_workspace
from prajna_core.governance import named_etf, named_validation
from test_synthetic_phase_opening_recovery import _first_opening
from prajna_core.shadow.ledger import ShadowLedger
root, release, candidate, ref, runtime, mode = sys.argv[1:]
roots = resolve_workspace(root)
marker, contender = Path(root) / 'opening-staged.marker', Path(root) / 'opening-contender.marker'
with MonkeyPatch.context() as m:
    install_invented_reference(m, roots, json.loads(ref))
    for mod in (named_etf, named_validation):
        m.setattr(mod, 'personal_validation_runtime', lambda roots: json.loads(runtime))
    if mode == 'lost-response':
        original = getattr(ShadowLedger, "_stage_synthetic_phase_record")
        @contextmanager
        def wait_with_real_stage(self, kind, request):
            with original(self, kind, request) as record:
                if kind == 'opening':
                    marker.touch()
                    deadline = time.monotonic() + 15
                    while not contender.exists() and time.monotonic() < deadline:
                        time.sleep(.05)
                    if not contender.exists():
                        raise RuntimeError('concurrent synthetic reader did not arrive')
                yield record
        m.setattr(ShadowLedger, '_stage_synthetic_phase_record', wait_with_real_stage)
    elif mode == 'concurrent-id':
        contender.touch()
    record = _first_opening(roots, release, candidate, account_id='recovery', advance_id=mode)
    if mode == 'lost-response':
        os._exit(73)
    print(json.dumps(record, sort_keys=True))
"""
    pythonpath = os.pathsep.join((os.path.abspath("src"), os.path.abspath("tests")))
    env = {**os.environ, "PYTHONPATH": pythonpath, "PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, "-c", child, str(roots.root), release.release_id, release.candidate_digest,
               json.dumps(ref), json.dumps(runtime)]
    # First process holds the real staged SQLite transaction before A's
    # finalizer. A concurrent different-ID process enters while it is live;
    # neither receives a synthetic lock bypass or alternate write path.
    marker = Path(roots.root) / "opening-staged.marker"
    with subprocess.Popen([*command, "lost-response"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as lost:
        deadline = time.monotonic() + 90
        while not marker.exists() and lost.poll() is None and time.monotonic() < deadline:
            time.sleep(.05)
        if not marker.exists():
            if lost.poll() is None:
                lost.kill()
            _, error = lost.communicate(timeout=10)
            pytest.fail(f"Native synthetic opening never reached actual staging: {error}")
        concurrent = subprocess.run([*command, "concurrent-id"], env=env, capture_output=True, text=True, timeout=90)
        _, error = lost.communicate(timeout=90)
        assert lost.returncode == 73, error
        assert concurrent.returncode == 0, concurrent.stderr
    assert _count(ledger) == (1, 1, 1)
    reopened = subprocess.run([*command, "recovery-different-id"], env=env, capture_output=True, text=True, timeout=90)
    assert reopened.returncode == 0, reopened.stderr
    recovered = json.loads(reopened.stdout)
    assert json.loads(concurrent.stdout) == recovered
    assert recovered == ledger.synthetic_phase_authority()["openings"][recovered["day"]]
    assert recovered["advance_id"] == "lost-response" and recovered["accounts"] == captured[0]
    assert all(book["fills"] for book in recovered["accounts"].values())
    assert _count(ledger) == (1, 1, 1) and ledger.days()[1] == before["head"]
    with pytest.raises(ValueError, match="old whole-day writer"):
        read_forward_drill(*args, account_id="recovery", action="step", data_authorization_id="old-independent", advance_id="old-bypass")
    assert _count(ledger) == (1, 1, 1)

    # Old immutable grant retirement is a separate narrow lock path. A
    # withdrawal after recovery has opened both source metadata references
    # must be noticed before the already-booked result can be treated current.
    from prajna_core.shadow import ledger as writer
    original_source = writer.open_synthetic_phase_source_lease

    @contextmanager
    def withdraw_during_recovery(*a, **kw):
        with original_source(*a, **kw) as acquired:
            if kw["purpose"] == OPENING_PURPOSE:
                ledger.revoke_named_data_grant("old-independent", {"data_authorization_id": "old-independent",
                                               "revoked_by": "Fixture", "revoked_at": datetime.now(UTC).isoformat()},
                                               approval=before["approval"])
            yield acquired

    with monkeypatch.context() as changed:
        changed.setattr(writer, "open_synthetic_phase_source_lease", withdraw_during_recovery)
        with pytest.raises(ValueError, match="changed during opening recovery"):
            _first_opening(*args, account_id="recovery", advance_id="racing-revocation")
    assert _count(ledger) == (1, 1, 1)


def test_actual_sources_cannot_finalize_a_forged_activation_state(phase_release, monkeypatch):
    from prajna_core.data.etf_synthetic_phase_source import open_synthetic_phase_source_lease
    from prajna_core.shadow import ledger as owner
    from prajna_core.shadow import synthetic_forward_phase_write as api

    args, ledger, _ = _setup_account(phase_release, "wrong-state", activate=False)
    roots, _, _ = args
    identity = ledger.identity
    current = ledger.synthetic_phase_authority()
    approval = current["approval"]
    source_records = current["phase_grants"]
    history, forward = (source_records[purpose]["source"] for purpose in (HISTORY_PURPOSE, OPENING_PURPOSE))
    calendar = forward["calendar"]
    from prajna_core.data import etf_synthetic_phase_source as phase_source
    from prajna_core.data.etf_synthetic_phase_data import open_synthetic_phase_data_lease
    from prajna_core.data.etf_synthetic_phase_source import (
        require_live_synthetic_phase_source_checkpoint,
    )

    # Metadata custody is real but cannot open arbitrary packet bodies or
    # manufacture the evidence proof required by the writer finalizer.
    body_reads = []
    actual_read = phase_source.read_day_object

    def tracked_read(*a, **kw):
        body_reads.append(True)
        return actual_read(*a, **kw)

    monkeypatch.setattr(phase_source, "read_day_object", tracked_read)
    with open_shadow_release_lease(*args):
        for purpose in PHASE_PURPOSES:
            reference = source_records[purpose]["source"]
            with open_synthetic_phase_source_lease(roots, identity, approval, purpose=purpose,
                                                   source_digest=reference["source_digest"]) as (checked, low):
                assert checked == reference
                assert not any(hasattr(low, attr) for attr in (
                    "opening", "closing", "history_prefix", "_opening_facts", "_history_day", "_historical_projection"))
                with pytest.raises(ValueError):
                    require_live_synthetic_phase_source_checkpoint(roots, checked, low, opening_evidence={"facts": []})
                with pytest.raises(ValueError):
                    require_live_synthetic_phase_source_checkpoint(roots, checked, low, history_projection_digest="0" * 64)
            with open_synthetic_phase_data_lease(roots, identity, approval, purpose=purpose,
                                                 source_digest=reference["source_digest"]) as (_, high):
                with pytest.raises(ValueError, match="activat"):
                    if purpose == OPENING_PURPOSE:
                        high.opening(calendar[identity["warmup_sessions"]])
                    elif purpose == CLOSING_PURPOSE:
                        high.closing(calendar[identity["warmup_sessions"]])
                    else:
                        high.history_prefix(calendar[:identity["warmup_sessions"]])
    assert body_reads == []
    assert not any(hasattr(api, name) for name in ("bind_phase_write_request", "register_phase_write_stage", "synthetic_phase_write_authority"))
    assert not hasattr(ShadowLedger, "stage_synthetic_phase_record")
    # This private fault injection occurs after both actual source references
    # are held in the normal activation entry. No public record parameter exists.
    original_bind = owner._stage

    def corrupt_day(stack, actual_ledger, kind, state, record, checks):
        if kind == "activation":
            record = {**record, "first_forward_day": calendar[-1]}
        return original_bind(stack, actual_ledger, kind, state, record, checks)

    with monkeypatch.context() as corrupt:
        corrupt.setattr(owner, "_stage", corrupt_day)
        with pytest.raises(ValueError, match="warmup or initial phase day"):
            activate_synthetic_phase(*args, account_id="wrong-state", activation_id="wrong-day", approved_by="Fixture",
                                     expires_at=phase_release[2], confirm=True)
    assert _count(ledger) == (0, 0, 0) and ledger.synthetic_phase_authority() == current
    activation = activate_synthetic_phase(*args, account_id="wrong-state", activation_id="fixed", approved_by="Fixture",
                                          expires_at=phase_release[2], confirm=True)
    from threading import Thread

    with open_shadow_release_lease(*args):
        for purpose in PHASE_PURPOSES:
            reference = source_records[purpose]["source"]
            with open_synthetic_phase_data_lease(roots, identity, approval, purpose=purpose,
                                                 source_digest=reference["source_digest"]) as (checked, high):
                if purpose == OPENING_PURPOSE:
                    with pytest.raises(ValueError):
                        high.opening(calendar[-1])
                    with pytest.raises(ValueError):
                        high.history_prefix(activation["initial_warmup"])
                else:
                    with pytest.raises(ValueError):
                        high.opening(activation["first_forward_day"])
                    with pytest.raises(ValueError):
                        high.history_prefix([*activation["initial_warmup"], activation["first_forward_day"]])
            with open_synthetic_phase_source_lease(roots, identity, approval, purpose=purpose,
                                                   source_digest=reference["source_digest"]) as (checked, low):
                denied = []
                def wrong_thread(result=denied, reference=checked, checkpoint=low):
                    try:
                        require_live_synthetic_phase_source_checkpoint(roots, reference, checkpoint)
                    except ValueError:
                        result.append(True)
                thread = Thread(target=wrong_thread)
                thread.start()
                thread.join(timeout=5)
                assert denied == [True] and not thread.is_alive()
    assert body_reads == []
    from prajna_core.shadow import synthetic_phase_records as records

    class ExpiredClock(datetime):
        @classmethod
        def now(cls, tz=None):
            future = datetime.fromisoformat(phase_release[2]) + timedelta(seconds=1)
            return future.astimezone(tz) if tz else future.replace(tzinfo=None)

    with monkeypatch.context() as expired:
        expired.setattr(records, "datetime", ExpiredClock)
        with pytest.raises(ValueError, match="expired"):
            _first_opening(*args, account_id="wrong-state", advance_id="expired")
    assert _count(ledger) == (0, 1, 0)
    revoke_synthetic_phase_data_grant(*args, account_id="wrong-state", purpose=OPENING_PURPOSE,
                                     revoked_by="Fixture", confirm=True)
    with pytest.raises(ValueError, match="grant"):
        _first_opening(*args, account_id="wrong-state", advance_id="revoked-before-opening")
    assert _count(ledger) == (0, 1, 0)


def test_existing_timing_or_unscored_old_grant_cannot_be_promoted_to_fresh_phase(phase_release):
    roots, release, expiry, *_ = phase_release
    args = roots, release.release_id, release.candidate_digest
    for account_id in ("pure-timing", "old-authorized-no-day"):
        common = {"account_id": account_id, "approved_by": "Fixture", "expires_at": expiry, "confirm": True}
        open_forward_drill(*args, approval_id=f"account-{account_id}", **common)
        identity = forward_drill_identity(*args, account_id)
        ledger = ShadowLedger.for_forward_drill(roots.data, identity)
        approval = ledger.account_approval()
        if account_id == "pure-timing":
            ledger.record_synthetic_forward_timing(approval, advance_id="pure", calendar=["2030-01-03", "2030-01-04"],
                session="2030-01-03", source_version="a" * 64, required=["invented"], observations={}, scheduled_phase="primary_18",
                job_at=datetime.fromisoformat("2030-01-03T18:00:00+08:00"), checkpoint=lambda: None)
        else:
            old = prepare_shadow_forward_drill_fixture(*args, account_id=account_id, recipe="shadow-forward-drill-timely-v1", confirm=True)
            authorize_named_forward_drill_data(*args, source_digest=old["source_digest"], data_authorization_id="old-only", **common)
        before = ledger.synthetic_phase_authority()
        with open_shadow_release_lease(*args):
            with pytest.raises(ValueError, match="authority unavailable"):
                prepare_synthetic_phase_source(roots, identity, approval, purpose=OPENING_PURPOSE,
                                               recipe="shadow-forward-drill-timely-v1", confirm=True)
        assert ledger.synthetic_phase_authority() == before and _count(ledger) == (0, 0, 0)

@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("prior", [False, True])
def test_close_reuses_exact_opening_and_original_three_books(phase_release, monkeypatch, prior):
    from prajna_core.adapters.observed_replay import ObservedReplay
    from prajna_core.data import etf_synthetic_phase_source as source
    from prajna_core.data.etf_portfolio import run_shadow_forward_phase_sessions
    from prajna_core.data.etf_synthetic_phase_data import inspect_synthetic_phase_opening
    from prajna_core.shadow import ledger as owner

    name = "close-prior" if prior else "close-fresh"
    args, ledger, refs = _setup_account(phase_release, name, prior=prior)
    opening = _first_opening(*args, account_id=name, advance_id="open")
    day, before = opening["day"], ledger.synthetic_phase_authority()
    assert all(book["starting"] is not None for book in opening["accounts"].values())
    # Even a caller with live high opening lease cannot substitute it for the
    # mandatory metadata-only opening during closing. No historical/day body.
    if prior:
        from contextlib import ExitStack
        with monkeypatch.context() as deny:
            deny.setattr(source, "read_day_object", lambda *_a, **_kw: pytest.fail("high opening lease replacement read body"))
            with open_shadow_release_lease(*args), ExitStack() as leases:
                checks = {}
                for purpose in PHASE_PURPOSES:
                    _, checks[purpose] = leases.enter_context(source.open_synthetic_phase_data_lease(
                        args[0], ledger.identity, before["approval"], purpose=purpose, source_digest=refs[purpose]["source_digest"]))
                with pytest.raises(ValueError, match="metadata"):
                    checks[HISTORY_PURPOSE].history_prefix([*before["activation"]["initial_warmup"], *before["dates"]], phase="closing")
    original = owner.run_shadow_forward_closing
    captured, replay, body = [], [], []
    original_body = source.read_day_object
    original_settle = ObservedReplay._settle_opening
    original_step = ObservedReplay.step
    def capture(*a, **kw):
        captured.append((a, kw))
        return original(*a, **kw)
    def no_target_open(book):
        assert book.panel.dates[book.index] != day, "D opening repeated"
        return original_settle(book)
    def track_prefix(book):
        start = time.perf_counter()
        result = original_step(book)
        replay.append((result["date"], time.perf_counter() - start))
        return result
    def track_body(*a, **kw):
        packet = original_body(*a, **kw)
        body.append(packet.get("scope"))
        assert packet.get("scope") != "synthetic_forward_opening_packet_v1"
        return packet
    original_stage = ShadowLedger._stage_synthetic_phase_record
    @contextmanager
    def interrupted(self, kind, request):
        with original_stage(self, kind, request) as record:
            if kind == "closing":
                phase_release[3]["fail"] = phase_release[3]["checks"] + 1
            yield record
    with monkeypatch.context() as checks:
        checks.setattr(owner, "run_shadow_forward_closing", capture)
        checks.setattr(ObservedReplay, "_settle_opening", no_target_open)
        checks.setattr(ObservedReplay, "step", track_prefix)
        checks.setattr(source, "read_day_object", track_body)
        checks.setattr(ShadowLedger, "_stage_synthetic_phase_record", interrupted)
        with pytest.raises(ValueError, match="checkpoint denied"):
            advance_synthetic_phase_closing(*args, account_id=name, advance_id="rollback",
                                            opening_record_digest=digest(opening))
    phase_release[3]["fail"] = None
    assert ledger.synthetic_phase_authority() == before
    if prior:
        # Reopen the actual persisted opening in a fresh process. An
        # ambiguous successful commit and a concurrent different request
        # recover one immutable full day without reading D opening/deciding twice.
        roots, release, _, _, ref, runtime = phase_release
        child = """
import json, os, sys, time
from contextlib import contextmanager
from pathlib import Path
from pytest import MonkeyPatch
from test_personal_named_validation import install_invented_reference
from prajna_core.workspace import resolve_workspace
from prajna_core.governance import named_etf, named_validation
from prajna_core.shadow.synthetic_forward_phase_write import advance_synthetic_phase_closing
from prajna_core.shadow.ledger import ShadowLedger
from prajna_core.adapters.observed_replay import ObservedReplay
from prajna_core.data import etf_synthetic_phase_source as source
root, release, candidate, ref, runtime, digest, target, mode = sys.argv[1:]
roots = resolve_workspace(root)
marker, contender = Path(root) / 'close-staged.marker', Path(root) / 'close-contender.marker'
with MonkeyPatch.context() as m:
    install_invented_reference(m, roots, json.loads(ref))
    for mod in (named_etf, named_validation):
        m.setattr(mod, 'personal_validation_runtime', lambda roots: json.loads(runtime))
    old_settle = ObservedReplay._settle_opening
    old_step = ObservedReplay.step
    old_body = source.read_day_object
    timings = []
    def no_target_open(book):
        assert book.panel.dates[book.index] != target
        return old_settle(book)
    def track_prior(book):
        start = time.perf_counter()
        result = old_step(book)
        timings.append((result['date'], time.perf_counter()-start))
        return result
    def no_opening_body(*a, **kw):
        packet = old_body(*a, **kw)
        assert packet.get('scope') != 'synthetic_forward_opening_packet_v1'
        if mode != 'lost-response':
            raise RuntimeError('completed closing recovery attempted body')
        return packet
    m.setattr(ObservedReplay, '_settle_opening', no_target_open)
    m.setattr(ObservedReplay, 'step', track_prior)
    m.setattr(source, 'read_day_object', no_opening_body)
    if mode == 'lost-response':
        original = ShadowLedger._stage_synthetic_phase_record
        @contextmanager
        def wait_with_real_stage(self, kind, request):
            with original(self, kind, request) as record:
                if kind == 'closing':
                    marker.touch()
                    deadline = time.monotonic() + 15
                    while not contender.exists() and time.monotonic() < deadline:
                        time.sleep(.05)
                    if not contender.exists():
                        raise RuntimeError('concurrent close reader did not arrive')
                yield record
        m.setattr(ShadowLedger, '_stage_synthetic_phase_record', wait_with_real_stage)
    elif mode == 'concurrent-id':
        contender.touch()
    record = advance_synthetic_phase_closing(roots, release, candidate, account_id='close-prior',
                                              advance_id=mode, opening_record_digest=digest)
    if mode == 'lost-response':
        (Path(root) / 'close-prefix-timing.json').write_text(json.dumps(timings))
        os._exit(73)
    assert not timings
    print(json.dumps(record, sort_keys=True))
"""
        pythonpath = os.pathsep.join((os.path.abspath("src"), os.path.abspath("tests")))
        env = {**os.environ, "PYTHONPATH": pythonpath, "PYTHONDONTWRITEBYTECODE": "1"}
        command = [sys.executable, "-c", child, str(roots.root), release.release_id, release.candidate_digest,
                   json.dumps(ref), json.dumps(runtime), digest(opening), day]
        marker = Path(roots.root) / "close-staged.marker"
        with subprocess.Popen([*command, "lost-response"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as lost:
            deadline = time.monotonic() + 90
            while not marker.exists() and lost.poll() is None and time.monotonic() < deadline:
                time.sleep(.05)
            if not marker.exists():
                if lost.poll() is None:
                    lost.kill()
                _, error = lost.communicate(timeout=10)
                pytest.fail(f"Synthetic closing never reached actual staging: {error}")
            concurrent = subprocess.run([*command, "concurrent-id"], env=env, capture_output=True, text=True, timeout=90)
            _, error = lost.communicate(timeout=90)
            assert lost.returncode == 73, error
            assert concurrent.returncode == 0, concurrent.stderr
        recovered = subprocess.run([*command, "new-process-id"], env=env, capture_output=True, text=True, timeout=90)
        assert recovered.returncode == 0, recovered.stderr
        closed = json.loads(recovered.stdout)
        assert closed == json.loads(concurrent.stdout) and closed["advance_id"] == "lost-response"
        timing = json.loads((Path(roots.root) / "close-prefix-timing.json").read_text())
        assert len(timing) == 3 and all(session < day for session, _ in timing)
        print(f"fresh process prefix replay {len(timing)} book-days: {sum(elapsed for _, elapsed in timing):.6f}s")
    else:
        with monkeypatch.context() as checks:
            checks.setattr(owner, "run_shadow_forward_closing", capture)
            checks.setattr(ObservedReplay, "_settle_opening", no_target_open)
            checks.setattr(ObservedReplay, "step", track_prefix)
            checks.setattr(source, "read_day_object", track_body)
            closed = advance_synthetic_phase_closing(*args, account_id=name, advance_id="close",
                                                     opening_record_digest=digest(opening))
    latest = ledger.synthetic_phase_authority()
    assert latest["openings"] == before["openings"] and len(latest["closings"]) == 1
    assert len(latest["dates"]) == len(before["dates"]) + 1 and latest["head"] == closed["complete_head"]
    assert all(session < day for session, _ in replay)
    print(f"prefix replay {len(replay)} book-days: {sum(elapsed for _, elapsed in replay):.6f}s")
    a, kw = captured[-1]
    ordinary = run_shadow_forward_phase_sessions(*a, options=kw["options"], checkpoint=lambda: None, account_roles=kw["account_roles"])
    assert ordinary[-1] == closed["attempt"]["session"]["snapshot"]
    for role, book in ordinary[-1]["accounts"].items():
        assert book["fills"] == opening["accounts"][role]["fills"]
        assert book["equity"]["shares"] == opening["accounts"][role]["shares"]
        pending = closed["next_orders"][role]
        assert pending is None or pending["execution_date"] == refs[OPENING_PURPOSE]["calendar"][refs[OPENING_PURPOSE]["calendar"].index(day)+1]
    with monkeypatch.context() as read_only:
        read_only.setattr(source, "read_day_object", lambda *_a, **_kw: pytest.fail("closed recovery read body"))
        read_only.setattr(owner, "run_shadow_forward_closing", lambda *_a, **_kw: pytest.fail("closed recovery re-decided"))
        assert advance_synthetic_phase_closing(*args, account_id=name, advance_id="new-id",
                                               opening_record_digest=digest(opening)) == closed
        report = inspect_synthetic_phase_opening(*args, account_id=name)
        assert report["last_complete_day"] == day
        with pytest.raises(ValueError, match="exact committed opening"):
            advance_synthetic_phase_closing(*args, account_id=name, advance_id="bad-head",
                                            opening_record_digest="1"*64)


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("recipe", ["shadow-forward-phase-late-closing-v1", "shadow-forward-phase-missing-closing-v1",
                                   "shadow-forward-phase-closing-halt-v1"])
def test_close_missing_or_late_evidence_keeps_opening(phase_release, recipe):
    args, ledger, refs = _setup_account(phase_release, "hold-close", closing_recipe=recipe)
    opening = _first_opening(*args, account_id="hold-close", advance_id="open")
    before = ledger.synthetic_phase_authority()
    hold = advance_synthetic_phase_closing(*args, account_id="hold-close", advance_id="close",
                                           opening_record_digest=digest(opening))
    assert hold["status"] == "hold" and hold["nav"] is hold["closing_orders"] is None
    assert hold["last_complete_day"] is None and ledger.synthetic_phase_authority() == before


def test_single_confirmation_requires_three_current_purposes_and_no_body_before_activation(phase_release, monkeypatch):
    from prajna_core.data import etf_synthetic_phase_source as source
    roots, release, expiry, *_ = phase_release
    args = roots, release.release_id, release.candidate_digest
    name = "three-scope-required"
    common = {"account_id": name, "approved_by": "Fixture", "expires_at": expiry, "confirm": True}
    open_forward_drill(*args, approval_id="account-three", **common)
    identity = forward_drill_identity(*args, name)
    ledger = ShadowLedger.for_forward_drill(roots.data, identity)
    approval = ledger.account_approval()
    refs = {}
    for purpose in PHASE_PURPOSES:
        with open_shadow_release_lease(*args):
            refs[purpose] = prepare_synthetic_phase_source(roots, identity, approval, purpose=purpose,
                                                              recipe="shadow-forward-drill-timely-v1", confirm=True)
    before = ledger.synthetic_phase_authority()
    monkeypatch.setattr(source, "read_day_object", lambda *_a, **_kw: pytest.fail("unapproved market body"))
    requests = {purpose: {"source_digest": ref["source_digest"], "data_authorization_id": purpose} for purpose, ref in refs.items()}
    with pytest.raises(ValueError, match="three-purpose"):
        authorize_synthetic_phase_data_grant(*args, purpose=OPENING_PURPOSE, source_digest=refs[OPENING_PURPOSE]["source_digest"],
                                              data_authorization_id="old", **common)
    with pytest.raises(ValueError, match="Exact independent"):
        authorize_synthetic_phase_data_grants(*args, sources={purpose: requests[purpose] for purpose in (HISTORY_PURPOSE, OPENING_PURPOSE)},
                                               confirmation_id="one", **common)
    assert ledger.synthetic_phase_authority() == before
    with pytest.raises(ValueError, match="grant"):
        activate_synthetic_phase(*args, activation_id="not-authorized", **common)
    assert ledger.synthetic_phase_authority() == before
    granted = authorize_synthetic_phase_data_grants(*args, sources=requests, confirmation_id="one", **common)
    assert len(granted) == 3 and {r["grant"]["confirmation_id"] for r in granted.values()} == {"one"}
    assert authorize_synthetic_phase_data_grants(*args, sources=requests, confirmation_id="one", **common) == granted
    with pytest.raises(ValueError, match="conflict"):
        authorize_synthetic_phase_data_grants(*args, sources=requests, confirmation_id="different", **common)
    assert ledger.synthetic_phase_authority()["phase_grants"] == granted
    with pytest.raises(ValueError, match="activat"):
        advance_synthetic_phase_closing(*args, account_id=name, advance_id="no-activation", opening_record_digest="0"*64)
    activate_synthetic_phase(*args, activation_id="three", **common)
    wrong = {**requests, CLOSING_PURPOSE: {**requests[CLOSING_PURPOSE], "source_digest": refs[OPENING_PURPOSE]["source_digest"]}}
    # No grant may be modified after activation, even with a known source.
    with pytest.raises(ValueError):
        authorize_synthetic_phase_data_grants(*args, sources=wrong, confirmation_id="one", **common)
    revoke_synthetic_phase_data_grant(*args, account_id=name, purpose=CLOSING_PURPOSE, revoked_by="Fixture", confirm=True)
    with pytest.raises(ValueError, match="grant"):
        advance_synthetic_phase_closing(*args, account_id=name, advance_id="withdrawn", opening_record_digest="0"*64)
    assert _count(ledger) == (0, 1, 0)


@pytest.mark.isolation
@MACOS
def test_new_account_incremental_two_days_no_prior_engine_or_source_replay(phase_release, monkeypatch):
    from prajna_core.data import etf_synthetic_phase_source as source
    from prajna_core.data.etf_portfolio import run_shadow_forward_phase_sessions
    from prajna_core.shadow import ledger as owner
    from prajna_core.shadow.synthetic_phase_records import check_synthetic_phase_state

    name = "incremental-two-days"
    args, ledger, refs = _setup_account(phase_release, name)
    root_state = ledger.synthetic_phase_authority()
    activation = root_state["activation"]
    calendar = refs[OPENING_PURPOSE]["calendar"]
    day = activation["first_forward_day"]
    next_day = calendar[calendar.index(day)+1]
    assert (datetime.fromisoformat(next_day) - datetime.fromisoformat(day)).days > 1
    with monkeypatch.context() as blocked:
        blocked.setattr(source, "read_day_object", lambda *_a, **_kw: pytest.fail("wrong target read body"))
        with pytest.raises(ValueError, match="exact next day"):
            advance_synthetic_phase_opening(*args, account_id=name, advance_id="jump",
                                            expected_day=next_day, expected_prior_head=root_state["head"])
    opening = advance_synthetic_phase_opening(*args, account_id=name, advance_id="day-one-open",
                                             expected_day=day, expected_prior_head=root_state["head"])
    original = owner.run_shadow_forward_closing
    captured = []
    def capture(*a, **kw):
        captured.append((a, kw))
        return original(*a, **kw)
    with monkeypatch.context() as checks:
        checks.setattr(owner, "run_shadow_forward_closing", capture)
        first = advance_synthetic_phase_closing(*args, account_id=name, advance_id="day-one-close",
                                               opening_record_digest=digest(opening))
    first_state = ledger.synthetic_phase_authority()
    assert first_state["dates"] == (day,) and first["complete_head"] == first_state["head"]
    assert first["resume_state_digest"] == digest(first["resume_state"])
    assert first["history_archive"] and first["history_projection_digest"] == digest(first["history_archive"])
    assert first["valuation_archive_digest"] == digest(first["valuation_archive"])
    assert first["report"]["previous_complete_day"] is None
    assert all(first["next_orders"][role]["execution_date"] == next_day for role in first["resume_state"])
    broken = deepcopy(first_state)
    broken["closings"][day]["history_archive"]["warmup"] = []
    with pytest.raises(ValueError):
        check_synthetic_phase_state(args[0], ledger.identity, root_state["approval"], broken)
    broken = deepcopy(first_state)
    state = broken["closings"][day]["resume_state"]
    del state["candidate"]["months"]
    broken["closings"][day]["resume_state_digest"] = digest(state)
    with pytest.raises(ValueError, match="required exact state"):
        check_synthetic_phase_state(args[0], ledger.identity, root_state["approval"], broken)
    with monkeypatch.context() as no_body:
        no_body.setattr(source, "read_day_object", lambda *_a, **_kw: pytest.fail("idempotent D reread source"))
        assert advance_synthetic_phase_opening(*args, account_id=name, advance_id="repeat-D-open",
                                               expected_day=day, expected_prior_head=root_state["head"]) == opening
        assert advance_synthetic_phase_closing(*args, account_id=name, advance_id="repeat-D-close",
                                               opening_record_digest=digest(opening)) == first
        with pytest.raises(ValueError, match="prior head"):
            advance_synthetic_phase_opening(*args, account_id=name, advance_id="wrong-head",
                                             expected_day=next_day, expected_prior_head="1"*64)
        read_forward_drill(*args, account_id=name, action="pause")
        with pytest.raises(ValueError, match="authority"):
            advance_synthetic_phase_opening(*args, account_id=name, advance_id="paused",
                                             expected_day=next_day, expected_prior_head=first_state["head"])
        read_forward_drill(*args, account_id=name, action="resume")

    roots, release, _, _, ref, runtime = phase_release
    child = """
import json, os, sys, time
from contextlib import contextmanager
from pathlib import Path
from pytest import MonkeyPatch
from test_personal_named_validation import install_invented_reference
from prajna_core.workspace import resolve_workspace
from prajna_core.governance import named_etf, named_validation
from prajna_core.contracts.schema import digest
from prajna_core.shadow.synthetic_forward_phase_write import advance_synthetic_phase_opening, advance_synthetic_phase_closing
from prajna_core.shadow.ledger import ShadowLedger
from prajna_core.adapters.observed_replay import ObservedReplay
from prajna_core.data import etf_synthetic_phase_source as source
root, release, candidate, ref, runtime, target, head, mode = sys.argv[1:]
roots = resolve_workspace(root)
marker, contender = Path(root) / 'incremental-staged.marker', Path(root) / 'incremental-contender.marker'
with MonkeyPatch.context() as m:
    install_invented_reference(m, roots, json.loads(ref))
    for mod in (named_etf, named_validation):
        m.setattr(mod, 'personal_validation_runtime', lambda roots: json.loads(runtime))
    old_open, old_close = ObservedReplay._settle_opening, ObservedReplay._close
    old_body = source.read_day_object
    calls = {'opening': [], 'closing': [], 'body': [], 'restore_s': []}
    old_restore = ObservedReplay.restore_continuation
    def timed_restore(book, previous, snapshots):
        start = time.perf_counter()
        result = old_restore(book, previous, snapshots)
        calls['restore_s'].append(time.perf_counter() - start)
        return result
    m.setattr(ObservedReplay, 'restore_continuation', timed_restore)
    def only_target_open(book):
        day = book.panel.dates[book.index]
        assert day == target and mode == 'lost-response'
        calls['opening'].append(day)
        return old_open(book)
    def only_target_close(book, day):
        assert day == target and mode == 'lost-response'
        calls['closing'].append(day)
        return old_close(book, day)
    def no_previous_step(*a, **kw):
        raise AssertionError('old or new full-day replay in incremental phase')
    def only_target_body(*a, **kw):
        packet = old_body(*a, **kw)
        assert mode == 'lost-response' and packet.get('day') == target
        assert packet.get('scope') in ('synthetic_forward_opening_packet_v1','synthetic_forward_closing_packet_v1')
        calls['body'].append((packet['scope'], packet['day']))
        return packet
    m.setattr(ObservedReplay, '_settle_opening', only_target_open)
    m.setattr(ObservedReplay, '_close', only_target_close)
    m.setattr(ObservedReplay, 'step', no_previous_step)
    m.setattr(source, 'read_day_object', only_target_body)
    if mode == 'lost-response':
        original = ShadowLedger._stage_synthetic_phase_record
        @contextmanager
        def wait_with_stage(self, kind, request):
            with original(self, kind, request) as record:
                if kind == 'closing':
                    marker.touch()
                    deadline = time.monotonic() + 15
                    while not contender.exists() and time.monotonic() < deadline:
                        time.sleep(.05)
                    assert contender.exists()
                yield record
        m.setattr(ShadowLedger, '_stage_synthetic_phase_record', wait_with_stage)
    elif mode == 'concurrent-id':
        contender.touch()
    opening = advance_synthetic_phase_opening(roots, release, candidate, account_id='incremental-two-days',
                                               advance_id=mode+'-open', expected_day=target, expected_prior_head=head)
    close = advance_synthetic_phase_closing(roots, release, candidate, account_id='incremental-two-days',
                                             advance_id=mode+'-close', opening_record_digest=digest(opening))
    if mode == 'lost-response':
        (Path(root) / 'incremental-calls.json').write_text(json.dumps(calls))
        os._exit(73)
    assert calls == {'opening': [], 'closing': [], 'body': [], 'restore_s': []}
    print(json.dumps({'opening': opening, 'closing': close}, sort_keys=True))
"""
    pythonpath = os.pathsep.join((os.path.abspath("src"), os.path.abspath("tests")))
    env = {**os.environ, "PYTHONPATH": pythonpath, "PYTHONDONTWRITEBYTECODE": "1"}
    command = [sys.executable, "-c", child, str(roots.root), release.release_id, release.candidate_digest,
               json.dumps(ref), json.dumps(runtime), next_day, first_state["head"]]
    marker = Path(roots.root) / "incremental-staged.marker"
    with subprocess.Popen([*command, "lost-response"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as lost:
        deadline = time.monotonic() + 90
        while not marker.exists() and lost.poll() is None and time.monotonic() < deadline:
            time.sleep(.05)
        if not marker.exists():
            if lost.poll() is None:
                lost.kill()
            _, error = lost.communicate(timeout=10)
            pytest.fail(f"Incremental D+1 never reached actual closing stage: {error}")
        concurrent = subprocess.run([*command, "concurrent-id"], env=env, capture_output=True, text=True, timeout=90)
        _, error = lost.communicate(timeout=90)
        assert lost.returncode == 73, error
        assert concurrent.returncode == 0, concurrent.stderr
    recovered = subprocess.run([*command, "new-process-id"], env=env, capture_output=True, text=True, timeout=90)
    assert recovered.returncode == 0, recovered.stderr
    second = json.loads(recovered.stdout)
    assert second == json.loads(concurrent.stdout)
    assert second["opening"]["advance_id"] == "lost-response-open"
    assert second["closing"]["advance_id"] == "lost-response-close"
    calls = json.loads((Path(roots.root) / "incremental-calls.json").read_text())
    assert calls["opening"] == calls["closing"] == [next_day] * 3 and all(item[1] == next_day for item in calls["body"])
    assert len(calls["restore_s"]) == 6
    print("incremental native/source calls", calls, "native state restore total seconds", sum(calls["restore_s"]))
    current = ledger.synthetic_phase_authority()
    assert current["dates"] == (day, next_day) and len(current["openings"]) == len(current["closings"]) == 2
    assert len(current["phase_grants"]) == 3 and current["activation"] == activation
    assert current["openings"][day] == opening and current["closings"][day] == first
    assert second["closing"]["history_archive"] is None and second["closing"]["valuation_archive"] is None
    assert second["closing"]["valuation_archive_digest"] == first["valuation_archive_digest"]
    assert second["closing"]["report"]["previous_complete_day"] == day
    assert second["closing"]["initial_history_archive_digest"] == first["initial_history_archive_digest"]
    # Independent ordinary continuous two-day comparison. It is not used by
    # incremental execution/recovery and uses only already sealed test facts.
    (projection, package, parameters), kw = captured[0]
    combined = deepcopy(projection)
    combined["dev_calendar"].append(next_day)
    for evidence in (second["opening"]["opening_evidence"], second["closing"]["closing_evidence"]):
        for fact in evidence["facts"]:
            field = fact["field"]
            if field == "share_event_coverage":
                if evidence["purpose"] == OPENING_PURPOSE:
                    combined["share_events"].extend(fact["value"])
            elif field != "previous_close" and fact["value"] is not None:
                combined["observations"].append({"session": next_day, "symbol": fact["symbol"], "field": field,
                    "unit": fact["unit"], "value": fact["value"], "record_id": fact["fact_digest"], "grade": "L1",
                    "effective_at": fact["effective_at"], "release": {"upper": fact["queryable_observed_by"]}})
    ordinary = run_shadow_forward_phase_sessions(combined, package, parameters, options=kw["options"],
                                                  checkpoint=lambda: None, account_roles=kw["account_roles"])
    assert ordinary == [first["attempt"]["session"]["snapshot"], second["closing"]["attempt"]["session"]["snapshot"]]
    assert all(role["fills"] for role in second["opening"]["accounts"].values())
    assert all(second["closing"]["attempt"]["session"]["snapshot"]["accounts"][role]["fills"] == book["fills"]
               for role, book in second["opening"]["accounts"].items())
    with monkeypatch.context() as no_body:
        no_body.setattr(source, "read_day_object", lambda *_a, **_kw: pytest.fail("completed repeat read body"))
        assert advance_synthetic_phase_opening(*args, account_id=name, advance_id="D-again",
                                               expected_day=day, expected_prior_head=root_state["head"]) == opening
        assert advance_synthetic_phase_closing(*args, account_id=name, advance_id="D-close-again",
                                               opening_record_digest=digest(opening)) == first
        from prajna_core.data.etf_synthetic_phase_data import inspect_synthetic_phase_opening
        report = inspect_synthetic_phase_opening(*args, account_id=name)
        assert report["last_complete_day"] == next_day and report["status"] == "closing_recorded"
