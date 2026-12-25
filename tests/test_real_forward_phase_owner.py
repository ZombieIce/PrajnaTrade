"""Invented provider/time only; actual A leases, B1 SQLite and B3 economic path."""

import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
import test_named_personal_tracking_admission as tracking_tests
from test_named_forward_account_lease import admitted  # noqa: F401
from test_personal_named_validation import fixture  # noqa: F401

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_portfolio
from prajna_core.data import etf_real_forward_source as leaf
from prajna_core.governance import named_validation
from prajna_core.registry.portfolio_example import decide
from prajna_core.shadow import ledger as owner
from prajna_core.shadow.pending_forward_account import (
    open_pending_forward_account,
    report_pending_forward_account,
    verified_pending_forward_account,
)
from prajna_core.shadow.pending_forward_authority import FORWARD_DATA_PURPOSE, WARMUP_DATA_PURPOSE
from prajna_core.shadow.pending_forward_data_grants import (
    authorize_pending_forward_data_grant,
    revoke_pending_forward_data_grant,
)

_SH = ZoneInfo("Asia/Shanghai")


@pytest.fixture
def tracking(fixture, monkeypatch):  # noqa: F811
    # Extend only the invented approval fixture to include adjacent future sessions.
    monkeypatch.setattr(tracking_tests, "timedelta",
                        lambda **kw: timedelta(days=15) if kw == {"minutes": 5} else timedelta(**kw))
    return tracking_tests.tracking.__wrapped__(fixture, monkeypatch)


@pytest.fixture
def phase_case(admitted, monkeypatch):  # noqa: F811
    roots, _, release, _, _, a_state = admitted
    ids = (roots, release.release_id, release.candidate_digest)
    named = {"receipt_id": release.validation_receipt_id, "account_id": "invented-real-phase"}
    expiry = release.admission_record["personal_tracking_policy"]["expires_at"]
    open_pending_forward_account(*ids, **named, approval_id="approved-account", approved_by="Invented",
                                 expires_at=expiry, confirm=True)
    identity, approval = verified_pending_forward_account(*ids, **named)
    scope = leaf.real_forward_data_scope(roots, identity, approval, *ids[1:], named["receipt_id"], named["account_id"])
    today = datetime.now(_SH).date()
    calendar = [(today + timedelta(days=i)).isoformat() for i in range(-10, 11)
                if (today + timedelta(days=i)).weekday() < 5]
    first = next(i for i, day in enumerate(calendar) if day > today.isoformat())
    warmup = calendar[first-scope["warmup_sessions"]:first]
    assert len(warmup) == scope["warmup_sessions"]
    source = {"data_kind": "real", "account_scope_digest": digest(scope),
              "provider_permission_digest": "b" * 64, "calendar_digest": digest(calendar),
              "permission_expires_at": expiry}
    sources = {
        WARMUP_DATA_PURPOSE: {**source, "scope": "named_real_forward_warmup_source_reference_v1",
                              "purpose": WARMUP_DATA_PURPOSE, "source_version": "c"*64, "sessions": warmup},
        FORWARD_DATA_PURPOSE: {**source, "scope": "named_real_forward_source_reference_v1",
                               "purpose": FORWARD_DATA_PURPOSE, "source_version": "d"*64, "calendar": calendar},
    }
    state = {"live": [], "body": [], "final": False, "fault_final": False, "on_forward": None, "clock": None,
             "late": False, "missing": False, "engine": []}

    @contextmanager
    def provider(actual_roots, actual_scope, *, purpose, source_reference_digest):
        assert actual_roots == roots and actual_scope == scope and a_state["locked"]
        assert source_reference_digest == digest(sources[purpose])
        if state["live"]:
            assert state["live"] == [WARMUP_DATA_PURPOSE] and purpose == FORWARD_DATA_PURPOSE
        state["live"].append(purpose)

        def current():
            assert a_state["locked"] and purpose in state["live"]
            if state["final"] and state["fault_final"] and purpose == FORWARD_DATA_PURPOSE:
                raise ValueError("Invented final source verification failed")

        try:
            if purpose == FORWARD_DATA_PURPOSE and state["on_forward"] is not None:
                action = state["on_forward"]
                state["on_forward"] = None
                action()
            yield sources[purpose], current
        finally:
            assert state["live"].pop() == purpose

    def make_rows(reference, days, fields):
        rows = {}
        for day in days:
            for symbol in scope["symbols"]:
                for field in fields:
                    price = field in {"etf_open", "etf_close", "previous_close"}
                    unit = "CNY/unit" if price else "share_events" if field == "share_event_coverage" else "flag"
                    value = "10" if price else [] if unit == "share_events" else False
                    at = f"{day}T{'15:00' if field in ('etf_close','closing_suspended') else '09:30'}:00+08:00"
                    body = {"value": value, "unit": unit, "price_basis": "unadjusted" if price else None,
                            "source_version": reference["source_version"], "effective_at": at}
                    key = f"{day}/{symbol}/{field}"
                    rows[key] = {**body, "fact_digest": digest({"session": day, "symbol": symbol, "field": field, **body}),
                                 "packet_digest": digest([key, "packet"]), "receipt_digest": digest([key, "receipt"]),
                                 "query_digest": digest([key, "query"]), "received_at": at, "queryable_observed_by": at}
        return rows

    def facts(actual_roots, actual_scope, reference, days):
        assert actual_roots == roots and actual_scope == scope and reference == sources[WARMUP_DATA_PURPOSE]
        assert state["live"] == [WARMUP_DATA_PURPOSE, FORWARD_DATA_PURPOSE]
        state["body"].append(("history", days))
        return make_rows(reference, days, scope["fields"])

    def phase_facts(actual_roots, actual_scope, reference, day, fields):
        assert actual_roots == roots and actual_scope == scope and reference == sources[FORWARD_DATA_PURPOSE]
        assert state["live"] == [WARMUP_DATA_PURPOSE, FORWARD_DATA_PURPOSE]
        phase = "opening" if "etf_open" in fields else "closing"
        state["body"].append((phase, day))
        rows = make_rows(reference, (day,), fields)
        first_key = next(iter(rows))
        if state["late"]:
            rows[first_key]["received_at"] = rows[first_key]["queryable_observed_by"] = f"{day}T16:00:00+08:00"
        if state["missing"]:
            rows.pop(first_key)
        return rows

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (state["clock"] or datetime.now(UTC)).astimezone(tz)

    class FixtureRunner:
        """Existing strategy callable only; not proof of OS isolation."""
        def check_available(self):
            pass

        @contextmanager
        def replay(self, package, params, **_kwargs):
            def invented_decision(context, decision_state, *, history=None):
                state["engine"].append(context)
                return decide(context, decision_state, params)
            yield invented_decision

    actual_lease = named_validation.open_named_forward_economic_lease

    @contextmanager
    def witness_lease(*args, finalize, **kwargs):
        def witness_finalizer():
            assert a_state["locked"] and state["live"] == [WARMUP_DATA_PURPOSE, FORWARD_DATA_PURPOSE]
            state["final"] = True
            try:
                finalize()
            finally:
                state["final"] = False
        with actual_lease(*args, finalize=witness_finalizer, **kwargs) as checked:
            yield checked

    monkeypatch.setattr(leaf, "_open_provider_source", provider)
    monkeypatch.setattr(leaf, "_inspect_provider_market_facts", facts)
    monkeypatch.setattr(leaf, "_inspect_provider_phase_facts", phase_facts)
    monkeypatch.setattr(owner, "datetime", FixtureClock)
    monkeypatch.setattr(etf_portfolio, "RestrictedRunner", FixtureRunner)
    monkeypatch.setattr(named_validation, "open_named_forward_economic_lease", witness_lease)
    for purpose, identifier in ((WARMUP_DATA_PURPOSE, "history"), (FORWARD_DATA_PURPOSE, "forward")):
        authorize_pending_forward_data_grant(*ids, **named, purpose=purpose,
                                             source_reference_digest=digest(sources[purpose]), data_authorization_id=identifier,
                                             approved_by="Invented", expires_at=expiry, confirm=True)
    path = owner.ShadowLedger.for_pending_forward_account(roots.data, identity).path
    return ids, named, expiry, calendar[first:first+3], state, path


def _counts(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in (
            "real_forward_activation", "real_forward_openings", "real_forward_closings", "sessions"))


def _activate(case, **changes):
    ids, named, expiry, *_ = case
    options = dict(history_authorization_id="history", forward_authorization_id="forward", activation_id="independent",
                   approved_by="Invented", expires_at=expiry, confirm=True)
    return owner.activate_real_forward_account(*ids, **named, **(options | changes))


def _opening(case, day, head):
    ids, named, _, _, state, _ = case
    state["clock"] = datetime.fromisoformat(day + "T18:00:00+08:00")
    return owner.advance_real_forward_opening(*ids, **named, expected_day=day, expected_prior_head=head)


def _closing(case, day, opening):
    ids, named, _, _, state, _ = case
    state["clock"] = datetime.fromisoformat(day + "T21:00:00+08:00")
    return owner.advance_real_forward_closing(*ids, **named, expected_day=day, opening_record_digest=digest(opening))


def test_actual_activation_and_two_day_owner_transaction_recovery(phase_case):
    ids, named, _, days, state, path = phase_case
    first, second, _ = days
    with pytest.raises(ValueError, match="confirmation"):
        _activate(phase_case, confirm=False)
    assert _counts(path) == (0, 0, 0, 0)
    activation = _activate(phase_case)
    assert activation["first_forward_day"] == first and _counts(path) == (1, 0, 0, 0)
    assert _activate(phase_case) == activation and not state["body"]
    opening = _opening(phase_case, first, None)
    assert _counts(path) == (1, 1, 0, 0)
    assert all(not b["fills"] for b in opening["economic"]["accounts"].values())
    assert state["body"] == [("opening", first)] and not state["engine"]
    state["fault_final"] = True
    with pytest.raises(ValueError, match="final source"):
        _closing(phase_case, first, opening)
    assert _counts(path) == (1, 1, 0, 0) and not state["live"]
    state["fault_final"] = False
    close = _closing(phase_case, first, opening)
    assert all(book["signal"] for book in close["snapshot"]["accounts"].values())
    assert close["next_day"] == second and _counts(path) == (1, 1, 1, 1)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        head = db.execute("SELECT fingerprint FROM sessions").fetchone()[0]
    # Re-enter public operation: no continuous account object, no old-day source or strategy rerun.
    state["body"].clear()
    before = path.read_bytes()
    assert _closing(phase_case, first, opening) == close
    assert _opening(phase_case, first, None) == opening
    assert state["body"] == [] and path.read_bytes() == before
    state["body"].clear()
    op2 = _opening(phase_case, second, head)
    assert all(book["fills"] for book in op2["economic"]["accounts"].values())
    close2 = _closing(phase_case, second, op2)
    assert all(close2["snapshot"]["accounts"][r]["fills"] == op2["economic"]["accounts"][r]["fills"]
               for r in op2["economic"]["accounts"])
    assert _counts(path) == (1, 2, 2, 2) and state["body"] == [("opening", second), ("closing", second)]
    assert report_pending_forward_account(*ids, **named)["sessions"] == 2
    assert set(close2["valuation_archive"]) == {second}
    before = path.read_bytes()
    assert _closing(phase_case, second, op2) == close2
    assert path.read_bytes() == before


def test_actual_activation_final_source_failure_and_pending_default(phase_case):
    _, _, _, _, state, path = phase_case
    state["fault_final"] = True
    with pytest.raises(ValueError, match="final source"):
        _activate(phase_case)
    assert _counts(path) == (0, 0, 0, 0) and not state["body"] and not state["live"]
    state["fault_final"] = False
    assert _activate(phase_case)["activation_id"] == "independent"
    assert _counts(path) == (1, 0, 0, 0)


@pytest.mark.parametrize("fault", ["late", "missing", "revoked", "expired"])
def test_actual_real_phase_denies_late_missing_or_waiting_authority_change(phase_case, fault):
    ids, named, expiry, days, state, path = phase_case
    _activate(phase_case)
    day = days[0]
    if fault in ("late", "missing"):
        state[fault] = True
    elif fault == "revoked":
        def revoke():
            revoke_pending_forward_data_grant(*ids, **named, purpose=FORWARD_DATA_PURPOSE,
                                               data_authorization_id="forward", revoked_by="Invented", confirm=True)
        state["on_forward"] = revoke
    else:
        state["on_forward"] = lambda: state.update(clock=datetime.fromisoformat(expiry) + timedelta(seconds=1))
    with pytest.raises(ValueError):
        _opening(phase_case, day, None)
    assert _counts(path) == (1, 0, 0, 0) and not state["live"]
    if fault in ("revoked", "expired"):
        assert not state["body"]


def test_real_phase_exact_entry_assertions_preserve_account_bytes(phase_case):
    ids, named, _, days, state, path = phase_case
    first, second, _ = days
    activation = _activate(phase_case)
    before = path.read_bytes()
    with pytest.raises(ValueError):
        _activate(phase_case, activation_id="different")
    assert not state["body"] and path.read_bytes() == before

    state["clock"] = datetime.fromisoformat(first + "T09:29:59+08:00")
    with pytest.raises(ValueError):
        owner.advance_real_forward_opening(*ids, **named, expected_day=first, expected_prior_head=None)
    assert not state["body"] and path.read_bytes() == before

    state["clock"] = datetime.fromisoformat(first + "T18:00:00+08:00")
    for mismatched in ({"receipt_id": "f" * 64}, {"account_id": "other-invented-account"}):
        with pytest.raises((ValueError, FileNotFoundError)):
            owner.advance_real_forward_opening(*ids, **(named | mismatched), expected_day=first,
                                               expected_prior_head=None)
        assert not state["body"] and path.read_bytes() == before
    with pytest.raises(ValueError):
        owner.advance_real_forward_opening(*ids, **named, expected_day=first, expected_prior_head="e" * 64)
    assert not state["body"] and path.read_bytes() == before

    opening = _opening(phase_case, first, None)
    state["body"].clear()
    before = path.read_bytes()
    with pytest.raises(ValueError):
        owner.advance_real_forward_opening(*ids, **named, expected_day=first, expected_prior_head="e" * 64)
    state["clock"] = datetime.fromisoformat(first + "T15:30:59+08:00")
    with pytest.raises(ValueError):
        owner.advance_real_forward_closing(*ids, **named, expected_day=first, opening_record_digest=digest(opening))
    state["clock"] = datetime.fromisoformat(first + "T18:00:00+08:00")
    with pytest.raises(ValueError):
        owner.advance_real_forward_closing(*ids, **named, expected_day=first, opening_record_digest="e" * 64)
    with pytest.raises(ValueError):
        owner.advance_real_forward_closing(*ids, **named, expected_day=second, opening_record_digest=digest(opening))
    assert not state["body"] and path.read_bytes() == before
    assert _counts(path) == (1, 1, 0, 0)
    assert activation["first_forward_day"] == first
