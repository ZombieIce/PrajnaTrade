"""Invented pending account and source/grant reference shapes; no actual read."""
import os
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_real_forward_source as source_leaf
from prajna_core.data import etf_shadow_real_forward as data
from prajna_core.market.pit import observed_signal_clock

R, C, V = "1" * 64, "2" * 64, "3" * 64


@pytest.fixture
def pending(monkeypatch):
    identity = {
        "scope": "named_real_pending_forward_account_v1", "mode": "forward", "data_kind": "real",
        "validation_mode": "personal_validation", "account_id": "invented", "release_id": R,
        "candidate_digest": C, "validation_receipt_id": V, "source_reference_digest": "4" * 64,
        "validation_report_digest": "5" * 64,
        "account_roles": {"candidate": {"members": ["511260"]}, "benchmark": {"members": ["511260", "518880"]},
                          "buy_hold": {"members": ["511260", "518880", "CASH"]}},
        "clock": observed_signal_clock(), "warmup_sessions": 4,
        "owner": "6" * 64, "operator_uid": os.geteuid(), "admitted_at": "2025-03-13T16:00:00+08:00",
        "release_expires_at": (datetime.now(UTC) + timedelta(days=2)).isoformat(),
        "validation_scoring_sessions": ["2025-03-12", "2025-03-13"],
    }
    now = datetime.now(UTC)
    approval = {"id": "invented-account-approval", "purpose": "personal_real_forward_account_only",
                "approved_by": "Invented approver", "approved_at": "2025-03-14T16:00:00+08:00",
                "owner": "6" * 64, "operator_uid": os.geteuid(),
                "expires_at": (now + timedelta(days=1)).isoformat()}
    state = {"identity": identity, "approval": approval, "revoked": False}
    roots = object()

    def account(actual, release_id, candidate_id, receipt_id, account_id):
        assert (actual, release_id, candidate_id, receipt_id, account_id) == (roots, R, C, V, "invented")
        if state["revoked"]:
            raise ValueError("Invented account revoked")
        return state["identity"], state["approval"]

    monkeypatch.setattr(data, "_account", account)
    monkeypatch.setattr(source_leaf, "owner_workspace_reference", lambda roots: "6" * 64)
    return roots, state


@pytest.fixture
def detached_pending(pending, monkeypatch):
    """A snapshot-only fixture has no independently recorded grant or source read."""
    roots, state = pending
    state["grant_lookups"] = []

    def missing(actual_roots, release_id, candidate_id, receipt_id, account_id, authorization_id, purpose):
        assert (actual_roots, release_id, candidate_id, receipt_id, account_id) == (roots, R, C, V, "invented")
        assert purpose == source_leaf.REAL_FORWARD_DATA_PURPOSE
        state["grant_lookups"].append(authorization_id)
        raise ValueError("Missing or mismatched independent real forward Data grant")

    def no_source(*args, **kwargs):
        pytest.fail("No independent stored grant: source access must not start")

    monkeypatch.setattr(data, "_recorded_grant_lease", missing)
    monkeypatch.setattr(data, "open_verified_real_forward_source_lease", no_source)
    return roots, state


def inspect(roots):
    return data.inspect_pending_real_forward_data(roots, R, C, receipt_id=V, account_id="invented")


def test_account_bound_scope_does_not_grant_or_read(detached_pending):
    roots, state = detached_pending
    result = inspect(roots)
    assert result["status"] == "hold" and result["data_authorized"] is False
    assert not result["actual_forward"] and not result["schedule_enabled"]
    scope = result["scope"]
    assert scope["symbols"] == ["511260", "518880"] and scope["warmup_sessions"] == 4
    assert scope["account_identity_digest"] == digest(state["identity"])
    assert scope["account_approval_digest"] == digest(state["approval"])
    assert scope["clock"] == observed_signal_clock()
    assert "opening_suspended" in scope["fields"] and "closing_suspended" in scope["fields"]
    with pytest.raises(ValueError, match="Missing or mismatched independent"):
        data.read_pending_real_forward_data(roots, R, C, receipt_id=V, account_id="invented",
                                            data_authorization_id="invented")
    state["revoked"] = True
    with pytest.raises(ValueError, match="revoked"):
        inspect(roots)
    with pytest.raises(ValueError, match="revoked"):
        data.read_pending_real_forward_data(roots, R, C, receipt_id=V, account_id="invented",
                                            data_authorization_id="invented")
    assert state["grant_lookups"] == ["invented"]


@pytest.mark.parametrize("key,value", [("scope", "named_synthetic_forward_drill_account_v1"),
                                       ("data_kind", "synthetic"), ("mode", "replay"),
                                       ("validation_receipt_id", "7" * 64), ("account_id", "another"),
                                       ("clock", {"signal_cutoff": "15:32", "signal_timezone": "Asia/Shanghai"})])
def test_wrong_account_or_clock_rejects(pending, key, value):
    roots, state = pending
    state["identity"][key] = value
    with pytest.raises(ValueError):
        inspect(roots)


def shape(pending):
    roots, state = pending
    scope = inspect(roots)["scope"]
    calendar = ["2025-03-11", "2025-03-12", "2025-03-13", "2025-03-14", "2025-03-17", "2025-03-18", "2025-03-19"]
    now = datetime.now(UTC)
    source = {"scope": "named_real_forward_source_reference_v1", "purpose": scope["purpose"], "data_kind": "real",
              "account_scope_digest": digest(scope), "source_version": "7" * 64,
              "provider_permission_digest": "8" * 64, "calendar": calendar, "calendar_digest": digest(calendar),
              "permission_expires_at": (now + timedelta(hours=2)).isoformat()}
    grant = {"scope": "named_real_forward_data_grant_v1", "purpose": scope["purpose"], "data_kind": "real",
             "account_scope_digest": digest(scope), "source_reference_digest": digest(source),
             "data_authorization_id": "invented-data", "approved_by": "Invented source approver",
             "approved_at": "2025-03-17T09:00:00+08:00", "expires_at": (now + timedelta(hours=1)).isoformat()}
    return scope, state["approval"], source, grant


def test_detached_grant_match_has_no_authority_side_effect(detached_pending):
    scope, approval, source, grant = shape(detached_pending)
    assert data.check_real_forward_data_grant(scope, approval, source, grant, "invented-data") is None
    # Even a perfectly shaped body cannot be supplied to the actual read gate.
    roots, state = detached_pending
    with pytest.raises(ValueError, match="Missing or mismatched independent"):
        data.read_pending_real_forward_data(roots, R, C, receipt_id=V, account_id="invented",
                                            data_authorization_id="invented-data")
    assert state["grant_lookups"] == ["invented-data"]


@pytest.mark.parametrize("change", ["scope", "source", "grant", "data_id", "provider_expired", "grant_expired",
                                    "account_expired", "warmup", "calendar_digest", "synthetic"])
def test_invalid_or_expired_grant_shapes_fail(pending, change):
    scope, approval, source, grant = deepcopy(shape(pending))
    authorization_id = "invented-data"
    if change == "scope":
        scope["account_id"] = "another"
    elif change == "source":
        source["source_version"] = "9" * 64
    elif change == "grant":
        grant["source_reference_digest"] = "9" * 64
    elif change == "data_id":
        authorization_id = "another"
    elif change == "provider_expired":
        source["permission_expires_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
        grant["source_reference_digest"] = digest(source)
    elif change == "grant_expired":
        grant["expires_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    elif change == "account_expired":
        approval["expires_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    elif change == "warmup":
        source["calendar"] = ["2025-03-13", "2025-03-17", "2025-03-18"]
        source["calendar_digest"] = digest(source["calendar"])
        grant["source_reference_digest"] = digest(source)
    elif change == "calendar_digest":
        source["calendar_digest"] = "9" * 64
        grant["source_reference_digest"] = digest(source)
    else:
        source["data_kind"] = "synthetic"
    with pytest.raises(ValueError):
        data.check_real_forward_data_grant(scope, approval, source, grant, authorization_id)


def warmup_case(pending):
    scope, approval, source, grant = shape(pending)
    activated = "2025-03-17T16:00:00+08:00"
    use = "2025-03-18T15:20:00+08:00"
    day = "2025-03-18"
    plan = data.plan_real_forward_window(scope, approval, source, grant, "invented-data", activated_at=activated)
    assert plan["first_forward_day"] == day
    assert plan["warmup"] == ["2025-03-12", "2025-03-13", "2025-03-14", "2025-03-17"]
    assert plan["overlap_with_validation"] == ["2025-03-12", "2025-03-13"]
    history = {"scope": "named_real_forward_warmup_source_reference_v1", "data_kind": "real",
               "purpose": "personal_real_forward_historical_warmup_only", "account_scope_digest": digest(scope),
               "calendar_digest": source["calendar_digest"], "sessions": plan["warmup"],
               "source_version": "a" * 64, "provider_permission_digest": "b" * 64,
               "permission_expires_at": source["permission_expires_at"]}
    permission = {"scope": "named_real_forward_warmup_grant_v1", "data_kind": "real", "purpose": history["purpose"],
                  "account_scope_digest": digest(scope), "source_reference_digest": digest(history),
                  "data_authorization_id": "invented-warmup", "approved_by": "Invented independent Data operator",
                  "approved_at": grant["approved_at"], "expires_at": grant["expires_at"]}
    inputs = {f"{session}/{symbol}/{field}": {
        "source_version": history["source_version"], "fact_digest": digest([session, symbol, field]),
        "effective_at": f"{session}T15:00:00+08:00",
        "receipt_digest": digest([session, symbol, field, "receipt"]), "received_at": "2025-03-18T09:01:00+08:00",
        "query_digest": digest([session, symbol, field, "query"]), "queryable_observed_by": "2025-03-18T09:02:00+08:00",
    } for session in plan["warmup"] for symbol in scope["symbols"] for field in scope["fields"]}
    return (scope, approval, source, grant, "invented-data"), dict(
        activated_at=activated, requested_day=day, historical_source=history, historical_grant=permission,
        historical_authorization_id="invented-warmup", observations=inputs, first_use_at=use,
    )


def test_independent_partial_date_overlap_is_permitted_without_historical_decisions(detached_pending):
    args, kwargs = warmup_case(detached_pending)
    result = data.check_real_forward_warmup(*args, **kwargs)
    assert result["warmup"] == ["2025-03-12", "2025-03-13", "2025-03-14", "2025-03-17"]
    assert result["first_forward_day"] == "2025-03-18" and result["overlap_with_validation"] == ["2025-03-12", "2025-03-13"]
    # An invented semantic-check success cannot enable the actual Data read.
    roots, state = detached_pending
    with pytest.raises(ValueError, match="Missing or mismatched independent"):
        data.read_pending_real_forward_data(roots, R, C, receipt_id=V, account_id="invented",
                                            data_authorization_id="invented-data")
    assert state["grant_lookups"] == ["invented-data"]


@pytest.mark.parametrize("change", ["one_missing_day", "mix_first_day", "skip_day", "late", "no_right",
                                    "revoked", "early", "wrong_purpose", "wrong_source", "expiry", "unproven_query"])
def test_historical_warmup_rejects_scope_timing_or_permission_errors(pending, change):
    args, kwargs = warmup_case(pending)
    history, permission, inputs = kwargs["historical_source"], kwargs["historical_grant"], kwargs["observations"]
    key = next(iter(inputs))
    if change == "one_missing_day":
        for item in list(inputs):
            if item.startswith("2025-03-12/"):
                del inputs[item]
    elif change == "mix_first_day":
        history["sessions"] = [*history["sessions"][1:], kwargs["requested_day"]]
        permission["source_reference_digest"] = digest(history)
    elif change == "skip_day":
        history["sessions"] = ["2025-03-11", "2025-03-13", "2025-03-14", "2025-03-17"]
        permission["source_reference_digest"] = digest(history)
    elif change == "late":
        inputs[key]["queryable_observed_by"] = "2025-03-18T15:32:00+08:00"
    elif change == "no_right":
        kwargs["historical_grant"] = None
    elif change == "revoked":
        kwargs["revoked"] = True
    elif change == "early":
        kwargs["requested_day"] = "2025-03-17"
    elif change == "wrong_purpose":
        permission["purpose"] = args[3]["purpose"]
    elif change == "wrong_source":
        inputs[key]["source_version"] = "c" * 64
    elif change == "expiry":
        permission["expires_at"] = "2025-03-18T15:00:00+08:00"
    else:
        inputs[key]["query_digest"] = None
    with pytest.raises(ValueError):
        data.check_real_forward_warmup(*args, **kwargs)


def test_authoritative_calendar_never_shortens_immediate_window(pending):
    args, kwargs = warmup_case(pending)
    scope, approval, source, grant, authority_id = args
    source["calendar"] = ["2025-03-13", "2025-03-14", "2025-03-17",
                          "2025-03-18", "2025-03-19", "2025-03-20"]
    source["calendar_digest"] = digest(source["calendar"])
    grant["source_reference_digest"] = digest(source)
    with pytest.raises(ValueError, match="full warmup"):
        data.plan_real_forward_window(scope, approval, source, grant, authority_id, activated_at=kwargs["activated_at"])


def test_exact_120_authoritative_sessions_before_first_day_and_shanghai_date(pending):
    from datetime import date

    scope, approval, source, grant = shape(pending)
    scope["warmup_sessions"] = 120
    source["account_scope_digest"] = digest(scope)
    # Invented irregular authoritative session sequence, not weekday inference
    # in the implementation. Include permitted gaps in the supplied authority.
    start = date(2024, 9, 1)
    calendar = [(start + timedelta(days=i)).isoformat() for i in range(200)
                if (start + timedelta(days=i)).weekday() < 5]
    source["calendar"] = calendar
    source["calendar_digest"] = digest(calendar)
    grant["account_scope_digest"] = digest(scope)
    grant["source_reference_digest"] = digest(source)
    # UTC March 17 evening is already Shanghai March 18.
    plan = data.plan_real_forward_window(scope, approval, source, grant, "invented-data",
                                         activated_at="2025-03-17T16:30:00+00:00")
    assert plan["first_forward_day"] == "2025-03-19"
    index = calendar.index("2025-03-19")
    assert len(plan["warmup"]) == 120 and plan["warmup"] == calendar[index - 120:index]
    assert "2025-03-19" not in plan["warmup"]


def test_no_provider_cannot_finalize_or_read(pending):
    roots, state = pending
    called = []
    with pytest.raises(source_leaf.RealForwardSourceUnavailable):
        with source_leaf.open_verified_real_forward_source_lease(
                roots, state["identity"], state["approval"], purpose=source_leaf.REAL_FORWARD_DATA_PURPOSE,
                source_reference_digest="f" * 64, finalize=lambda: called.append(True)):
            pytest.fail("No lawful source")
    assert called == []


@pytest.fixture
def source_lease(pending, monkeypatch):
    from contextlib import contextmanager

    roots, state = pending
    scope, approval, source, grant = shape(pending)
    live = {"source": source, "held": False, "withdrawn": False, "check_count": 0}
    seen = []

    @contextmanager
    def provider(actual_roots, actual_scope, *, purpose, source_reference_digest):
        assert actual_roots is roots and actual_scope == scope
        assert purpose == source_leaf.REAL_FORWARD_DATA_PURPOSE
        assert source_reference_digest == digest(live["source"])
        assert not live["held"]
        live["held"] = True

        def checkpoint():
            assert live["held"]
            if live["withdrawn"]:
                raise ValueError("Invented provider withdrawn")
            live["check_count"] += 1

        try:
            yield live["source"], checkpoint
        finally:
            live["held"] = False

    monkeypatch.setattr(source_leaf, "_open_provider_source", provider)

    @contextmanager
    def recorded(actual_roots, release_id, candidate_id, receipt_id, account_id, authorization_id, purpose):
        assert (actual_roots, release_id, candidate_id, receipt_id, account_id, authorization_id) == (
            roots, R, C, V, "invented", "invented-data")
        assert purpose == source_leaf.REAL_FORWARD_DATA_PURPOSE
        seen.append("A-enter")

        def checkpoint():
            assert live["held"]
            if state["revoked"] or state.get("grant_revoked"):
                raise ValueError("Invented stored grant withdrawn")
            seen.append("account-recheck")

        yield state["identity"], approval, scope, source, grant, checkpoint
        assert not live["held"]
        seen.append("A-exit")

    monkeypatch.setattr(data, "_recorded_grant_lease", recorded)
    return roots, state, scope, approval, source, grant, live, seen


def test_source_wrapper_finalizes_once_in_live_thread(source_lease):
    roots, state, _, approval, source, _, live, _ = source_lease
    called = []

    def finalize():
        assert live["held"]
        called.append(live["check_count"])

    with source_leaf.open_verified_real_forward_source_lease(
            roots, state["identity"], approval, purpose=source_leaf.REAL_FORWARD_DATA_PURPOSE,
            source_reference_digest=digest(source), finalize=finalize) as (_, actual, checkpoint):
        assert actual == source
        checkpoint.finalize()
        # After commit there is no automatic post-commit source check.
        live["withdrawn"] = True
        with pytest.raises(ValueError, match="unconsumed"):
            checkpoint.finalize()
    assert not live["held"] and len(called) == 1
    with pytest.raises(ValueError, match="no longer active"):
        checkpoint()


def test_withdrawal_before_source_final_check_prevents_commit(source_lease):
    roots, state, _, approval, source, _, live, _ = source_lease
    called = []
    with pytest.raises(ValueError, match="withdrawn"):
        with source_leaf.open_verified_real_forward_source_lease(
                roots, state["identity"], approval, purpose=source_leaf.REAL_FORWARD_DATA_PURPOSE,
                source_reference_digest=digest(source), finalize=lambda: called.append(True)
        ) as (_, _, checkpoint):
            live["withdrawn"] = True
            checkpoint.finalize()
    assert called == [] and not live["held"]


def test_recorded_grant_live_source_scope_read_only(source_lease):
    roots, state, _, _, _, grant, live, seen = source_lease
    result = data.read_pending_real_forward_data(roots, R, C, receipt_id=V, account_id="invented",
                                                  data_authorization_id="invented-data")
    assert result["status"] == "verified_data_reference" and result["data_authorized"]
    assert not result["market_payload_read"] and not result["actual_forward"]
    assert seen == ["A-enter", "account-recheck", "account-recheck", "A-exit"] and not live["held"]
    state["grant_revoked"] = True
    with pytest.raises(ValueError, match="stored grant withdrawn"):
        data.read_pending_real_forward_data(roots, R, C, receipt_id=V, account_id="invented",
                                            data_authorization_id="invented-data")
    state["grant_revoked"] = False
    grant["expires_at"] = "2025-03-18T15:00:00+08:00"
    with pytest.raises(ValueError, match="expired"):
        data.read_pending_real_forward_data(roots, R, C, receipt_id=V, account_id="invented",
                                            data_authorization_id="invented-data")
    state["revoked"] = True
    with pytest.raises(ValueError, match="revoked"):
        data.read_pending_real_forward_data(roots, R, C, receipt_id=V, account_id="invented",
                                            data_authorization_id="invented-data")


def test_pending_check_no_grant_and_source_observation_unavailable(pending, monkeypatch):
    roots, _ = pending
    result = data.check_pending_real_forward_data(roots, R, C, receipt_id=V, account_id="invented")
    assert result["reason"] == "independent_data_grant_missing" and result["reason_zh"]
    assert result["last_valid_session"] is None and len(result["missing_fields"]) == 12
    assert not result["data_authorized"] and not result["actual_forward"]


def day_case(pending):
    scope, _, source, _ = shape(pending)
    day = "2025-03-18"
    rows = {}
    for symbol in scope["symbols"]:
        for field in scope["fields"]:
            opening = field in {"etf_open", "opening_suspended"}
            # Invented event clocks and hash-shaped evidence only.
            rows[f"{symbol}/{field}"] = {
                "source_version": source["source_version"], "fact_digest": digest([symbol, field]),
                "receipt_digest": digest([symbol, field, "receipt"]), "query_digest": digest([symbol, field, "query"]),
                "effective_at": day + ("T09:25:00+08:00" if opening else "T15:00:00+08:00"),
                "received_at": day + ("T09:26:00+08:00" if opening else "T15:05:00+08:00"),
                "queryable_observed_by": day + ("T09:27:00+08:00" if opening else "T15:06:00+08:00"),
            }
    return scope, source, day, rows


def test_day_check_timely_repeat_and_recovery_are_metadata_only(pending):
    scope, source, day, rows = day_case(pending)
    now = datetime.fromisoformat(day + "T18:00:00+08:00")
    before = deepcopy(rows)
    first = data.check_real_forward_day_evidence(scope, source, day, rows, checked_at=now, last_valid_session="2025-03-17")
    second = data.check_real_forward_day_evidence(scope, source, day, rows, checked_at=now, last_valid_session="2025-03-17")
    assert first == second and rows == before
    assert first["reason"] == "timing_ready_not_activated" and first["last_valid_session"] == day
    assert first["last_valid_economic_session"] is None and not first["actual_forward"]
    recovery = data.check_real_forward_day_evidence(scope, source, day, rows,
                                                    checked_at=datetime.fromisoformat("2025-03-19T08:30:00+08:00"),
                                                    last_valid_session="2025-03-17")
    assert recovery["reason"] == "recovery_only" and recovery["last_valid_session"] == "2025-03-17"


@pytest.mark.parametrize("damage,reason", [
    ("open_late", "opening_cutoff_missed"), ("open_missing", "opening_cutoff_missed"),
    ("close_late", "decision_cutoff_missed"), ("close_missing", "decision_cutoff_missed"),
])
def test_day_check_missed_cutoff_withholds_valid_day(pending, damage, reason):
    scope, source, day, rows = day_case(pending)
    key = "511260/etf_open" if damage.startswith("open") else "511260/etf_close"
    if damage.endswith("missing"):
        del rows[key]
    else:
        rows[key]["queryable_observed_by"] = day + ("T09:31:00+08:00" if damage.startswith("open") else "T15:32:00+08:00")
    result = data.check_real_forward_day_evidence(scope, source, day, rows,
                                                  checked_at=datetime.fromisoformat(day + "T21:00:00+08:00"),
                                                  last_valid_session="2025-03-17")
    assert result["reason"] == reason and result["last_valid_session"] == "2025-03-17"
    assert key in result["missing_fields"] + result["late_fields"] and not result["actual_forward"]


def test_intraday_latest_is_not_terminal_close_evidence(pending):
    scope, source, day, rows = day_case(pending)
    row = rows["511260/etf_close"]
    row["effective_at"] = day + "T10:00:00+08:00"
    with pytest.raises(ValueError, match="earlier intraday"):
        data.check_real_forward_day_evidence(scope, source, day, rows,
                                             checked_at=datetime.fromisoformat(day + "T18:00:00+08:00"))


def test_source_finalizer_cannot_be_transferred_to_another_thread(source_lease):
    from threading import Thread

    roots, state, _, approval, source, _, _, _ = source_lease
    calls, failures = [], []

    def attempt(checkpoint):
        try:
            checkpoint.finalize()
        except ValueError as exc:
            failures.append(str(exc))

    with source_leaf.open_verified_real_forward_source_lease(
            roots, state["identity"], approval, purpose=source_leaf.REAL_FORWARD_DATA_PURPOSE,
            source_reference_digest=digest(source), finalize=lambda: calls.append(True)
    ) as (_, _, checkpoint):
        thread = Thread(target=attempt, args=(checkpoint,))
        thread.start()
        thread.join()
        assert failures and "thread" in failures[0] and not calls
        checkpoint.finalize()
    assert calls == [True]
