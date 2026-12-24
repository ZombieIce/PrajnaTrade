"""Account-bound Data approval tests through invented A and provider custody only."""
import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from test_named_forward_account_lease import admitted  # noqa: F401
from test_named_personal_tracking_admission import counts, fixture, tracking  # noqa: F401

from prajna_core.contracts.schema import digest
from prajna_core.shadow import pending_forward_account as account
from prajna_core.shadow import pending_forward_data_grants as grants
from prajna_core.shadow.cli import main
from prajna_core.shadow.ledger import ShadowLedger
from prajna_core.shadow.pending_forward_authority import FORWARD_DATA_PURPOSE, WARMUP_DATA_PURPOSE


@pytest.fixture
def pending_account(admitted):  # noqa: F811
    roots, _, release, _, _, _ = admitted
    args = (roots, release.release_id, release.candidate_digest)
    named = {"receipt_id": release.validation_receipt_id, "account_id": "invented"}
    expiry = release.admission_record["personal_tracking_policy"]["expires_at"]
    account.open_pending_forward_account(
        *args, **named, approval_id="independent-opening", approved_by="Fixture operator",
        expires_at=expiry, confirm=True,
    )
    return admitted, args, named, expiry


def _counts(case):
    roots = case[1][0]
    path = roots.data / "shadow_named_forward_accounts" / "invented" / "authority" / "forward" / "shadow.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in (
            "pending_forward_identity", "pending_forward_approval", "pending_forward_data_grants",
            "pending_forward_data_revoked", "sessions",
        ))


def _authorize(case, *, source_digest="e" * 64, purpose=FORWARD_DATA_PURPOSE, authorization_id="forward", **changes):
    _, args, named, expiry = case
    options = {"source_reference_digest": source_digest, "purpose": purpose,
               "data_authorization_id": authorization_id, "approved_by": "Fixture Data operator",
               "expires_at": expiry, "confirm": True}
    return grants.authorize_pending_forward_data_grant(*args, **named, **(options | changes))


def _grant(case, *, purpose=FORWARD_DATA_PURPOSE, authorization_id="forward"):
    _, args, named, _ = case
    return grants.verified_pending_forward_data_grant(
        *args, **named, purpose=purpose, data_authorization_id=authorization_id,
    )


def _revoke(case, *, purpose=FORWARD_DATA_PURPOSE, authorization_id="forward", **changes):
    _, args, named, _ = case
    return grants.revoke_pending_forward_data_grant(
        *args, **named, purpose=purpose, data_authorization_id=authorization_id,
        **({"revoked_by": "Fixture Data operator", "confirm": True} | changes),
    )


def test_default_provider_hold_and_no_confirmation_cannot_write_grant(pending_account):
    scenario, args, named, _ = pending_account
    before = scenario[-1]["checks"]
    with pytest.raises(ValueError, match="Explicit independent real forward Data"):
        _authorize(pending_account, confirm=False)
    assert scenario[-1]["checks"] == before
    with pytest.raises(ValueError, match="HOLD|source|provider"):
        _authorize(pending_account)
    with pytest.raises(ValueError, match="Missing or mismatched independent"):
        _grant(pending_account)
    with pytest.raises(ValueError, match="Missing or mismatched independent"):
        _revoke(pending_account)
    identity, _ = account.verified_pending_forward_account(*args, **named)
    ledger = ShadowLedger.for_pending_forward_account(args[0].data, identity)
    with pytest.raises(ValueError, match="active explicit account approval context"):
        ledger.record_pending_forward_data_grant({})
    assert _counts(pending_account) == (1, 1, 0, 0, 0) and counts(scenario[1]) == (1, 1, 1, 1)


@pytest.fixture
def provider(pending_account, monkeypatch):
    # Only this leaf's actual provider-open boundary is replaced. All public
    # source custody checks, A finalizer, B storage and grant checks are real.
    from prajna_core.data import etf_real_forward_source as leaf

    scenario, args, named, expiry = pending_account
    identity, approval = account.verified_pending_forward_account(*args, **named)
    scope = leaf.real_forward_data_scope(args[0], identity, approval, args[1], args[2],
                                         named["receipt_id"], named["account_id"])
    calendar = ["2030-01-02", "2030-01-03", "2030-01-04"]
    shared = {"data_kind": "real", "account_scope_digest": digest(scope), "source_version": "b" * 64,
              "provider_permission_digest": "c" * 64, "calendar_digest": digest(calendar),
              "permission_expires_at": expiry}
    sources = {
        FORWARD_DATA_PURPOSE: {**shared, "scope": "named_real_forward_source_reference_v1",
                               "purpose": FORWARD_DATA_PURPOSE, "calendar": calendar},
        WARMUP_DATA_PURPOSE: {**shared, "scope": "named_real_forward_warmup_source_reference_v1",
                              "purpose": WARMUP_DATA_PURPOSE, "sessions": calendar[:scope["warmup_sessions"]]},
    }
    state = {"live": False, "checks": 0, "fail": None, "opens": 0, "valid": True,
             "source": "verified", "locked_checks": 0, "before_yield": None}

    @contextmanager
    def invented_source(roots, actual_scope, *, purpose, source_reference_digest):
        assert roots == args[0] and scenario[-1]["locked"] and not state["live"]
        source = dict(sources[purpose])
        if state["source"] == "synthetic":
            source["data_kind"] = "synthetic"
        if state["source"] == "wrong":
            source["source_version"] = "a" * 64
        state["opens"] += 1
        state["live"] = True

        def checkpoint():
            assert state["live"] and scenario[-1]["locked"]
            state["checks"] += 1
            path = roots.data / "shadow_named_forward_accounts" / "invented" / "authority" / "forward" / "shadow.sqlite"
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
                try:
                    db.execute("SELECT count(*) FROM pending_forward_data_grants").fetchone()
                except sqlite3.OperationalError as error:
                    assert "locked" in str(error)
                    state["locked_checks"] += 1
            if not state["valid"] or state["checks"] == state["fail"]:
                raise ValueError("Invented provider source current permission failed")

        try:
            if state["before_yield"] is not None:
                state["before_yield"]()
            yield source, checkpoint
        finally:
            state["live"] = False

    monkeypatch.setattr(leaf, "_open_provider_source", invented_source)
    return sources, state


def test_two_independent_typed_approvals_and_actual_account_snapshot(pending_account, provider):
    sources, state = provider
    scenario, args, named, _ = pending_account
    result = _authorize(pending_account, source_digest=digest(sources[FORWARD_DATA_PURPOSE]))
    assert state["locked_checks"] > 0 and not state["live"] and not scenario[-1]["locked"]
    assert result["status"] == "grant_record_checked" and not result["actual_forward"] and not result["data_authorized"]
    assert result == _authorize(pending_account, source_digest=digest(sources[FORWARD_DATA_PURPOSE]))
    identity, approval, scope, source, grant = _grant(pending_account)
    assert result["scope"] == scope and result["source"] == source and result["grant"] == grant
    assert scope["account_identity_digest"] == digest(identity) and scope["account_approval_digest"] == digest(approval)
    # Detached, consistently rehashed scope cannot change the actual member
    # range even for a checked metadata display.
    from prajna_core.shadow.pending_forward_authority import check_pending_data_grant_record
    forged_scope = {**scope, "symbols": ["510300"]}
    forged_source = {**source, "account_scope_digest": digest(forged_scope)}
    forged_grant = {**grant, "account_scope_digest": digest(forged_scope),
                    "source_reference_digest": digest(forged_source)}
    with pytest.raises(ValueError, match="scope differs from the exact current account scope"):
        check_pending_data_grant_record(args[0], identity, approval,
                                        {"scope": forged_scope, "source": forged_source, "grant": forged_grant})
    history = _authorize(pending_account, source_digest=digest(sources[WARMUP_DATA_PURPOSE]),
                         purpose=WARMUP_DATA_PURPOSE, authorization_id="history")
    assert history["grant"]["scope"] == "named_real_forward_warmup_grant_v1"
    with pytest.raises(ValueError, match="Missing or mismatched"):
        _grant(pending_account, purpose=WARMUP_DATA_PURPOSE)
    with grants.open_pending_forward_data_grant_lease(
            *args, **named, purpose=FORWARD_DATA_PURPOSE, data_authorization_id="forward",
    ) as (checked_identity, checked_approval, checked_scope, checked_source, checked_grant, checkpoint):
        assert scenario[-1]["locked"]
        assert (checked_identity, checked_approval, checked_scope, checked_source, checked_grant) == (
            identity, approval, scope, source, grant,
        )
        checkpoint()
    with pytest.raises(ValueError, match="no longer live"):
        checkpoint()
    assert _counts(pending_account) == (1, 1, 2, 0, 0) and counts(scenario[1]) == (1, 1, 1, 1)
    from prajna_core.data import etf_shadow_real_forward

    checked = etf_shadow_real_forward.read_pending_real_forward_data(
        *args, **named, data_authorization_id="forward",
    )
    assert checked["status"] == "verified_data_reference" and not checked["actual_forward"]
    with pytest.raises(ValueError, match="Missing or mismatched independent"):
        etf_shadow_real_forward.read_pending_real_forward_data(*args, **named, data_authorization_id="history")
    assert etf_shadow_real_forward.read_pending_real_forward_data(
        *args, **named, data_authorization_id="history", purpose=WARMUP_DATA_PURPOSE,
    )["status"] == "verified_data_reference"
    from prajna_core.shadow.pending_forward_daily import check_pending_forward_day
    daily = check_pending_forward_day(*args, **named, data_authorization_id="forward")
    assert daily["reason_zh"] and daily["last_valid_session"] is None
    assert daily["sessions"] == daily["trades"] == 0 and daily["performance"] is None
    assert not daily["actual_forward"] and not daily["schedule_enabled"] and not daily["tracking_enabled"]
    state["valid"] = False
    with pytest.raises(ValueError, match="permission failed"):
        etf_shadow_real_forward.read_pending_real_forward_data(*args, **named, data_authorization_id="forward")
    state["valid"] = True
    assert _revoke(pending_account)["status"] == "revoked"
    assert _revoke(pending_account)["status"] == "revoked"
    with pytest.raises(ValueError, match="revoked"):
        _grant(pending_account)
    with pytest.raises(ValueError, match="revoked"):
        etf_shadow_real_forward.read_pending_real_forward_data(*args, **named, data_authorization_id="forward")
    with pytest.raises(ValueError, match="revoked"):
        _authorize(pending_account, source_digest=digest(sources[FORWARD_DATA_PURPOSE]))
    assert _grant(pending_account, purpose=WARMUP_DATA_PURPOSE, authorization_id="history")[4] == history["grant"]
    assert _counts(pending_account) == (1, 1, 2, 1, 0)


@pytest.mark.parametrize("failure", ["provider_final", "a_final"])
def test_last_current_failure_rolls_back_grant_and_can_retry(pending_account, provider, failure):
    sources, state = provider
    scenario, _, _, _ = pending_account
    source_digest = digest(sources[FORWARD_DATA_PURPOSE])
    scenario[-1]["checks"] = 0
    baseline = _authorize(pending_account, source_digest=source_digest, authorization_id="control")
    assert baseline["status"] == "grant_record_checked"
    a_checks, source_checks = scenario[-1]["checks"], state["checks"]
    scenario[-1].update(checks=0, failure=a_checks if failure == "a_final" else None)
    state.update(checks=0, fail=source_checks if failure == "provider_final" else None, locked_checks=0)
    with pytest.raises(ValueError, match="Invented (provider source current permission|final current source) failed"):
        _authorize(pending_account, source_digest=source_digest)
    assert state["locked_checks"] > 0 and not state["live"] and not scenario[-1]["locked"]
    assert _counts(pending_account) == (1, 1, 1, 0, 0)
    scenario[-1].update(checks=0, failure=None)
    state.update(checks=0, fail=None)
    with pytest.raises(ValueError, match="Missing or mismatched"):
        _grant(pending_account)
    assert _authorize(pending_account, source_digest=source_digest)["status"] == "grant_record_checked"
    assert _counts(pending_account) == (1, 1, 2, 0, 0)


@pytest.mark.parametrize("fault", ["synthetic", "wrong", "expired", "wrong_purpose", "unverified"])
def test_real_grant_rejects_bad_source_purpose_or_expiry(pending_account, provider, fault):
    sources, state = provider
    source_digest = digest(sources[FORWARD_DATA_PURPOSE])
    options = {}
    if fault in ("synthetic", "wrong"):
        state["source"] = fault
    elif fault == "expired":
        options["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    elif fault == "wrong_purpose":
        options["purpose"] = WARMUP_DATA_PURPOSE
    else:
        state["valid"] = False
    with pytest.raises(ValueError):
        _authorize(pending_account, source_digest=source_digest, **options)
    assert _counts(pending_account) == (1, 1, 0, 0, 0)


def test_cli_daily_check_no_tracking_and_no_system_schedule(pending_account, capsys):
    _, args, named, _ = pending_account
    argv = ["forward-account-daily-check", "--workspace", str(args[0].root), "--release", args[1],
            "--candidate", args[2], "--receipt", named["receipt_id"], "--account-id", named["account_id"]]
    assert main(argv) == 0
    import json

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "hold" and result["reason_zh"]
    assert result["missing_fields"] and result["last_valid_session"] is None
    assert result["sessions"] == result["trades"] == 0 and result["performance"] is None
    assert not result["actual_forward"] and not result["schedule_enabled"] and not result["tracking_enabled"]
    assert _counts(pending_account) == (1, 1, 0, 0, 0)



def test_missing_dedicated_data_authorization_lease_never_falls_back(pending_account, provider, monkeypatch):
    from prajna_core.governance import named_validation

    sources, state = provider
    monkeypatch.delattr(named_validation, "open_named_forward_data_authorization_lease")
    with pytest.raises(ValueError, match="dedicated authorization custody is not installed"):
        _authorize(pending_account, source_digest=digest(sources[FORWARD_DATA_PURPOSE]))
    assert state["opens"] == 0 and _counts(pending_account) == (1, 1, 0, 0, 0)


def test_account_revoked_while_source_acquired_before_account_stage(pending_account, provider):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    sources, state = provider
    _, args, named, _ = pending_account
    source_entered, continue_to_account = Event(), Event()

    def wait_before_source_yield():
        source_entered.set()
        assert continue_to_account.wait(timeout=10)

    state["before_yield"] = wait_before_source_yield
    with ThreadPoolExecutor(max_workers=1) as worker:
        future = worker.submit(_authorize, pending_account, source_digest=digest(sources[FORWARD_DATA_PURPOSE]))
        try:
            assert source_entered.wait(timeout=10)
            assert account.revoke_pending_forward_account(
                *args, **named, revoked_by="Fixture account owner", confirm=True,
            )["status"] == "revoked"
        finally:
            continue_to_account.set()
        with pytest.raises(ValueError, match="revoked"):
            future.result(timeout=10)
    assert _counts(pending_account) == (1, 1, 0, 0, 0)
    # The account retirement is in its separate account revocation table.
    path = args[0].data / "shadow_named_forward_accounts" / "invented" / "authority" / "forward" / "shadow.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT count(*) FROM pending_forward_revocation").fetchone() == (1,)


def test_grant_expires_while_waiting_exclusive_account_lock(pending_account, provider, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from prajna_core.data import etf_real_forward_source
    from prajna_core.shadow import pending_forward_authority

    sources, state = provider
    _, args, _, _ = pending_account
    source_entered, continue_to_account, writer_reached = Event(), Event(), Event()
    clock = [None]
    expiry = datetime.now(UTC) + timedelta(minutes=1)

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (clock[0] or datetime.now(UTC)).astimezone(tz)

    def wait_before_source_yield():
        source_entered.set()
        assert continue_to_account.wait(timeout=10)

    original_open = ShadowLedger.open

    @contextmanager
    def observed_open(self, **kwargs):
        if state["live"]:
            writer_reached.set()
        with original_open(self, **kwargs) as db:
            yield db

    state["before_yield"] = wait_before_source_yield
    monkeypatch.setattr(pending_forward_authority, "datetime", FixtureClock)
    monkeypatch.setattr(etf_real_forward_source, "datetime", FixtureClock)
    monkeypatch.setattr(ShadowLedger, "open", observed_open)
    path = args[0].data / "shadow_named_forward_accounts" / "invented" / "authority" / "forward" / "shadow.sqlite"
    with ThreadPoolExecutor(max_workers=1) as worker, closing(sqlite3.connect(path)) as reader:
        future = worker.submit(_authorize, pending_account, source_digest=digest(sources[FORWARD_DATA_PURPOSE]),
                               expires_at=expiry.isoformat())
        try:
            assert source_entered.wait(timeout=10)
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM pending_forward_data_grants").fetchall()
            continue_to_account.set()
            assert writer_reached.wait(timeout=10) and not future.done()
            clock[0] = expiry + timedelta(seconds=1)
        finally:
            continue_to_account.set()
            reader.rollback()
        with pytest.raises(ValueError, match="expiry|expired"):
            future.result(timeout=10)
    assert _counts(pending_account) == (1, 1, 0, 0, 0)



def test_same_id_with_other_verified_source_or_account_cannot_rebind(pending_account, provider):
    sources, state = provider
    scenario, args, _, expiry = pending_account
    saved_source = sources[FORWARD_DATA_PURPOSE]
    original = _authorize(pending_account, source_digest=digest(saved_source))
    calendar = [*saved_source["calendar"], "2030-01-07"]
    different = {**saved_source, "source_version": "f" * 64, "calendar": calendar,
                 "calendar_digest": digest(calendar)}
    sources[FORWARD_DATA_PURPOSE] = different
    with pytest.raises(ValueError, match="already binds another exact source or scope"):
        _authorize(pending_account, source_digest=digest(different))
    sources[FORWARD_DATA_PURPOSE] = saved_source
    assert _authorize(pending_account, source_digest=digest(saved_source)) == original
    release = scenario[2]
    other = {"receipt_id": release.validation_receipt_id, "account_id": "other"}
    account.open_pending_forward_account(
        *args, **other, approval_id="other-approval", approved_by="Fixture operator", expires_at=expiry, confirm=True,
    )
    with pytest.raises(ValueError, match="source does not match"):
        grants.authorize_pending_forward_data_grant(
            *args, **other, purpose=FORWARD_DATA_PURPOSE, source_reference_digest=digest(saved_source),
            data_authorization_id="forward", approved_by="Fixture Data operator", expires_at=expiry, confirm=True,
        )
    assert not state["live"] and _counts(pending_account) == (1, 1, 1, 0, 0)
    other_path = args[0].data / "shadow_named_forward_accounts" / "other" / "authority" / "forward" / "shadow.sqlite"
    with closing(sqlite3.connect(other_path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("SELECT count(*) FROM pending_forward_data_grants").fetchone() == (0,)
