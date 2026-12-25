"""One actual invented pending ledger, with only the private Data source replaced."""
import sqlite3
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from test_pending_real_forward_data_grants import admitted, fixture, pending_account, tracking  # noqa: F401

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_real_forward_source as leaf
from prajna_core.data import etf_shadow_real_forward as data
from prajna_core.governance import named_validation
from prajna_core.market.pit import observed_signal_cutoff
from prajna_core.shadow import ledger as shadow_ledger
from prajna_core.shadow import pending_forward_account as account
from prajna_core.shadow import pending_forward_data_grants as grants
from prajna_core.shadow import real_forward_phase

_NO_PHASE_ADAPTER = leaf._inspect_provider_phase_facts
_NO_PHASE_STATE = data._verified_phase_account_state


def _authorize(case, *, source_digest, purpose=leaf.REAL_FORWARD_DATA_PURPOSE, authorization_id="forward"):
    _, args, named, expiry = case
    return grants.authorize_pending_forward_data_grant(
        *args, **named, source_reference_digest=source_digest, purpose=purpose, data_authorization_id=authorization_id,
        approved_by="Invented Data operator", expires_at=expiry, confirm=True)


def _counts(case):
    roots = case[1][0]
    path = roots.data / "shadow_named_forward_accounts" / "invented" / "authority" / "forward" / "shadow.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return tuple(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in (
            "pending_forward_identity", "pending_forward_approval", "pending_forward_data_grants",
            "pending_forward_data_revoked", "sessions"))


@pytest.fixture
def invented_authorization_clock(monkeypatch):
    # Entirely invented account/admission/authorization fixture: issuance
    # occurs before the two invented observed days, not at a future clock.
    class IssuanceTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) - timedelta(days=3)

    monkeypatch.setattr(named_validation, "datetime", IssuanceTime)
    monkeypatch.setattr(shadow_ledger, "datetime", IssuanceTime)


@pytest.fixture
def day_case(invented_authorization_clock, pending_account, monkeypatch):  # noqa: F811
    scenario, args, named, expiry = pending_account
    identity, approval = account.verified_pending_forward_account(*args, **named)
    scope = leaf.real_forward_data_scope(args[0], identity, approval, args[1], args[2],
                                        named["receipt_id"], named["account_id"])
    now = datetime.now(UTC)
    local = now.astimezone(observed_signal_cutoff("2024-01-01", scope["clock"]).tzinfo)
    day = local.date() - timedelta(days=2)
    calendar = [(day + timedelta(days=i)).isoformat() for i in range(-2, 3)]
    day, next_day = calendar[2:4]
    state = {"clock": local.replace(hour=19, minute=0), "live": None, "reads": [], "valid": True,
             "remove": None, "alter": None, "price": {}, "status": {}, "sources": {}, "after_read": None, "phase_reads": [], "phase_state": None,
             "archive_reads": [], "archives": {}, "state_checks": 0, "state_change": None}

    class TestDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return state["clock"].astimezone(tz) if tz else state["clock"].replace(tzinfo=None)

    monkeypatch.setattr(data, "datetime", TestDateTime)
    shared = {"data_kind": "real", "account_scope_digest": digest(scope),
              "provider_permission_digest": "c" * 64, "calendar_digest": digest(calendar), "permission_expires_at": expiry}
    forward = {**shared, "scope": "named_real_forward_source_reference_v1", "purpose": leaf.REAL_FORWARD_DATA_PURPOSE,
               "calendar": calendar, "source_version": "a" * 64}
    historical = {day: {**shared, "scope": "named_real_forward_warmup_source_reference_v1", "purpose": leaf.REAL_FORWARD_WARMUP_PURPOSE,
                       "sessions": calendar[calendar.index(day)-scope["warmup_sessions"]:calendar.index(day)],
                       "source_version": ch * 64} for day, ch in ((day, "b"), (next_day, "d"))}
    state["sources"] = {digest(source): source for source in (forward, *historical.values())}

    @contextmanager
    def provider(roots, actual_scope, *, purpose, source_reference_digest):
        assert roots == args[0] and actual_scope == scope and scenario[-1]["locked"] and state["live"] is None
        source = state["sources"][source_reference_digest]
        assert source["purpose"] == purpose
        state["live"] = source

        def checkpoint():
            assert state["live"] is source and scenario[-1]["locked"]
            if not state["valid"]:
                raise ValueError("Invented source withdrawn")

        try:
            yield source, checkpoint
        finally:
            state["live"] = None

    def make_rows(source, days, fields=None):
        result = {}
        for d in days:
            for symbol in scope["symbols"]:
                for field in scope["fields"] if fields is None else fields:
                    key = f"{d}/{symbol}/{field}"
                    price = field in {"etf_open", "etf_close", "previous_close"}
                    value = (state["price"].get((d, symbol, field), "1") if price else
                             [] if field == "share_event_coverage" else state["status"].get((d, symbol, field), False))
                    unit = "CNY/unit" if price else "share_events" if field == "share_event_coverage" else "flag"
                    time = "09:30" if field in {"etf_open", "opening_suspended", "share_event_coverage", "previous_close"} else "15:00"
                    at = f"{d}T{time}:00+08:00"
                    body = {"value": value, "unit": unit, "price_basis": "unadjusted" if price else None,
                            "source_version": source["source_version"], "effective_at": at}
                    row = {**body, "fact_digest": digest({"session": d, "symbol": symbol, "field": field, **body}),
                           "packet_digest": digest([key, "packet"]), "receipt_digest": digest([key, "receipt"]),
                           "query_digest": digest([key, "query"]), "received_at": at, "queryable_observed_by": at}
                    if key == state["remove"]:
                        continue
                    if state["alter"]:
                        state["alter"](key, row)
                    result[key] = row
        return result

    def facts(roots, actual_scope, source, days, fields=None):
        assert roots == args[0] and actual_scope == scope and source == state["live"] and scenario[-1]["locked"]
        state["reads"].append((source["purpose"], days))
        result = make_rows(source, days, fields)
        if state["after_read"] is not None:
            state["after_read"](source)
        return result

    def phase_facts(roots, actual_scope, source, d, fields):
        assert source["purpose"] == leaf.REAL_FORWARD_DATA_PURPOSE
        assert fields in (("etf_open", "opening_suspended", "share_event_coverage"),
                          ("etf_close", "previous_close", "closing_suspended", "share_event_coverage"))
        state["phase_reads"].append((d, fields))
        return facts(roots, actual_scope, source, (d,), fields=fields)

    monkeypatch.setattr(leaf, "_open_provider_source", provider)
    monkeypatch.setattr(leaf, "_inspect_provider_market_facts", facts)
    monkeypatch.setattr(leaf, "_inspect_provider_phase_facts", phase_facts)
    forward_grant = _authorize(pending_account, source_digest=digest(forward))["grant"]
    historical_grants = {}
    for i, d in enumerate((day, next_day)):
        historical_grants[d] = _authorize(pending_account, source_digest=digest(historical[d]),
                                          purpose=leaf.REAL_FORWARD_WARMUP_PURPOSE,
                                          authorization_id=f"history-{i}")["grant"]

    def phase_state(roots, actual_scope, source, grant, phase):
        assert roots == args[0] and actual_scope == scope and source == state["live"] and scenario[-1]["locked"]
        state["state_checks"] += 1
        if state["state_change"] == state["state_checks"] and state["phase_state"] is not None:
            state["phase_state"]["paused"] = True
        if state["phase_state"] is None:
            return _NO_PHASE_STATE(roots, actual_scope, source, grant, phase)
        return deepcopy(state["phase_state"])

    def committed_facts(roots, actual_scope, source, grant, d, facts_digest):
        assert roots == args[0] and actual_scope == scope and source == state["live"] == forward
        assert grant == forward_grant and scenario[-1]["locked"]
        state["archive_reads"].append((d, facts_digest))
        if d not in state["archives"]:
            raise leaf.RealForwardSourceUnavailable("Invented committed archive unavailable")
        return deepcopy(state["archives"][d])

    monkeypatch.setattr(data, "_verified_phase_account_state", phase_state)
    monkeypatch.setattr(real_forward_phase, "verified_real_committed_facts_in_custody", committed_facts)
    monkeypatch.setattr(leaf, "_inspect_provider_committed_forward_facts",
                        lambda *args: pytest.fail("Completed ledger archive must not re-read provider market bodies"))

    def configure_phase_state(d, phase):
        # Explicit synthetic phase rehearsal only: invent immutable committed
        # heads and archive bytes without storing activation or economic rows.
        # The trusted production seam has no such records and stays HOLD.
        prior = None if d == day else day
        head = digest(["invented-complete", prior]) if prior else None
        archives = []
        if prior and scope["warmup_sessions"]:
            if prior not in state["archives"]:
                state["archives"][prior] = make_rows(forward, (prior,))
            archives.append({"day": prior, "source_version": forward["source_version"], "scope_digest": digest(scope),
                             "source_digest": digest(forward), "grant_digest": digest(forward_grant),
                             "facts_digest": digest(state["archives"][prior]), "complete_digest": head})
        activation = max(datetime.fromisoformat(approval["approved_at"]), datetime.fromisoformat(forward_grant["approved_at"]),
                         datetime.fromisoformat(historical_grants[day]["approved_at"]))
        opening = None if phase == "opening" else {"day": d, "scope_digest": digest(scope), "source_digest": digest(forward),
                    "grant_digest": digest(forward_grant), "calendar_digest": forward["calendar_digest"],
                    "prior_complete_digest": head, "digest": digest(["invented-opening", d]), "facts_digest": digest(["opening-facts", d])}
        state["phase_state"] = {"scope_digest": digest(scope), "account_identity_digest": scope["account_identity_digest"],
            "account_approval_digest": digest(approval), "activation_digest": digest(["invented-activation", day]),
            "activated_at": activation.isoformat(), "activation_expires_at": expiry, "account_approved_at": approval["approved_at"],
            "calendar_digest": forward["calendar_digest"], "forward_grant_digest": digest(forward_grant),
            "forward_source_digest": digest(forward), "history_authorization_id": "history-0",
            "history_grant_digest": digest(historical_grants[day]), "history_source_digest": digest(historical[day]),
            "first_forward_day": day, "initial_warmup": historical[day]["sessions"], "last_complete_day": prior,
            "last_complete_digest": head, "opening": opening, "paused": False, "revoked": False, "completed_forward_window": archives}

    def read(d=day, **changes):
        state["clock"] = datetime.fromisoformat(f"{d}T19:00:00+08:00")
        return data.read_pending_real_forward_day(*args, **named, **({
            "day": d, "data_authorization_id": "forward", "historical_authorization_id": f"history-{(day, next_day).index(d)}",
        } | changes))

    def read_phase(d=day, *, phase, observed_at=None, configure_state=True, **changes):
        if configure_state:
            configure_phase_state(d, phase)
        clock = observed_at or ("09:30" if phase == "opening" else "15:31")
        state["clock"] = datetime.fromisoformat(f"{d}T{clock}:00+08:00")
        options = {"day": d, "phase": phase, "data_authorization_id": "forward"}
        if phase == "closing":
            options["historical_authorization_id"] = "history-0"
        return data.read_pending_real_forward_phase(*args, **named, **(options | changes))

    return dict(read=read, read_phase=read_phase, configure_phase_state=configure_phase_state, day=day, next_day=next_day,
                scope=scope, state=state, account=pending_account, calendar=calendar, args=args, named=named)


def test_actual_stored_grants_open_only_exact_day_and_warmup(day_case):
    case = day_case
    day, scope, state = case["day"], case["scope"], case["state"]
    result = case["read"]()
    assert result.status == "ready" and result.opening_ready and result.decision_ready and not result.actual_forward
    assert all(f.session == day for f in result.opening + result.closing)
    assert len(result.warmup) == scope["warmup_sessions"] * len(scope["symbols"]) * len(scope["fields"])
    assert {f.field for f in result.opening} == {"etf_open", "opening_suspended", "share_event_coverage"}
    assert {f.field for f in result.closing} == set(scope["fields"]) - {"etf_open", "opening_suspended"}
    assert len(state["reads"]) == 2 and state["live"] is None
    assert case["read"]() == result
    opening_key = f"{day}/{scope['symbols'][0]}/etf_open"

    def late_open(key, row):
        if key == opening_key:
            row["queryable_observed_by"] = f"{day}T09:31:00+08:00"

    state["alter"] = late_open
    late = case["read"]()
    assert opening_key in late.late_fields and not late.opening_ready and not late.decision_ready
    assert not late.opening and not late.closing
    assert _counts(case["account"]) == (1, 1, 3, 0, 0)


def test_missing_history_permission_before_any_payload(day_case):
    result = day_case["read"](historical_authorization_id="unrecorded")
    assert result.status == "hold" and not result.opening_ready and not result.decision_ready
    assert day_case["state"]["reads"] == [] and not result.warmup


@pytest.mark.parametrize("problem", ["missing", "late", "digest", "adjusted", "unit", "halt_conflict", "withdrawn"])
def test_bad_forward_fact_never_licenses_decision(day_case, problem):
    case = day_case
    state, day, symbol = case["state"], case["day"], case["scope"]["symbols"][0]
    key = f"{day}/{symbol}/etf_close"
    if problem == "missing":
        state["remove"] = key
    elif problem == "halt_conflict":
        state["price"][(day, symbol, "etf_close")] = None
    elif problem == "withdrawn":
        state["after_read"] = lambda source: state.update(valid=False)
    else:
        def alter(actual, row):
            if actual == key:
                if problem == "late":
                    row["queryable_observed_by"] = f"{day}T15:32:00+08:00"
                elif problem == "digest":
                    row["value"] = "2"
                elif problem == "unit":
                    row["unit"] = "cent/unit"
                else:
                    row["price_basis"] = "adjusted"
        state["alter"] = alter
    result = case["read"]()
    assert result.status == "hold" and not result.decision_ready and not result.closing and not result.actual_forward
    if problem == "missing":
        assert key in result.missing_fields
    if problem == "late":
        assert key in result.late_fields
    assert _counts(case["account"]) == (1, 1, 3, 0, 0)


def test_actual_withdrawn_historical_grant_before_payload(day_case):
    grants.revoke_pending_forward_data_grant(*day_case["args"], **day_case["named"],
                                            purpose=leaf.REAL_FORWARD_WARMUP_PURPOSE, data_authorization_id="history-0",
                                            revoked_by="Invented Data operator", confirm=True)
    result = day_case["read"]()
    assert result.status == "hold" and not result.warmup and not result.opening
    assert day_case["state"]["reads"] == []


def test_confirmed_halt_and_independent_open_close_timing(day_case):
    case = day_case
    state, day, symbol = case["state"], case["day"], case["scope"]["symbols"][0]
    for field in ("etf_open", "etf_close", "opening_suspended", "closing_suspended"):
        if field in {"etf_open", "etf_close"}:
            state["price"][(day, symbol, field)] = None

    previous = case["calendar"][case["calendar"].index(day)-1]
    known = case["calendar"][case["calendar"].index(day)-2]

    def status(key, row):
        if key in {f"{day}/{symbol}/opening_suspended", f"{day}/{symbol}/closing_suspended"}:
            row["value"] = True
        elif key == f"{day}/{symbol}/share_event_coverage":
            row["value"] = [{"symbol": symbol, "record_date": previous, "effective_date": day, "known_on": known,
                            "ratio": "2", "rounding": "floor", "full_day_halt": True,
                            "source": "https://www.sse.com.cn/disclosure/invented"}]
        else:
            return
        d, s, f = key.split("/")
        row["fact_digest"] = digest({"session": d, "symbol": s, "field": f, **{n: row[n] for n in (
            "value", "unit", "price_basis", "source_version", "effective_at")}})

    state["alter"] = status
    result = case["read"]()
    assert result.status == "ready" and result.opening_ready and result.decision_ready
    assert any(f.symbol == symbol and f.field == "etf_open" and f.value is None for f in result.opening)
    assert any(f.symbol == symbol and f.field == "opening_suspended" and f.value is True for f in result.opening)
    assert any(f.symbol == symbol and f.field == "share_event_coverage" and f.value[0].ratio == "2" for f in result.opening)
    # A complete explicitly covered halt is not a missing quote. Still no trade or account ledger write.
    assert _counts(case["account"]) == (1, 1, 3, 0, 0)


def test_wrong_warmup_interval_refuses_before_payload(day_case):
    result = day_case["read"](historical_authorization_id="history-1")
    assert result.reason == "calendar_or_warmup_mismatch" and not result.opening_ready
    assert day_case["state"]["reads"] == []


@pytest.mark.parametrize("open_halt,close_halt", [(False, False), (True, True), (True, False), (False, True)])
def test_independent_phase_observations_preserve_all_four_status_pairs(day_case, open_halt, close_halt):
    case = day_case
    state, day, symbol = case["state"], case["day"], case["scope"]["symbols"][0]
    for flag, price, field in ((open_halt, "etf_open", "opening_suspended"),
                               (close_halt, "etf_close", "closing_suspended")):
        state["status"][(day, symbol, field)] = flag
        if flag:
            state["price"][(day, symbol, price)] = None
    opening = case["read_phase"](phase="opening")
    assert opening.ready and opening.phase == "opening" and not opening.actual_forward and not opening.warmup
    assert state["reads"] == [(leaf.REAL_FORWARD_DATA_PURPOSE, (day,))]
    assert set(f.field for f in opening.facts) == {"etf_open", "opening_suspended", "share_event_coverage"}
    assert all(f.session == day for f in opening.facts)
    assert any(f.field == "opening_suspended" and f.symbol == symbol and f.value is open_halt for f in opening.facts)
    # Changing both future and same-day closing prices cannot change the opening or expose those bodies.
    if not close_halt:
        state["price"][(day, symbol, "etf_close")] = "2"
    state["price"][(case["next_day"], symbol, "etf_open")] = "3"
    assert case["read_phase"](phase="opening") == opening
    closing = case["read_phase"](phase="closing")
    assert closing.ready and closing.phase == "closing" and not closing.actual_forward
    assert closing.scope_digest == opening.scope_digest and closing.calendar_digest == opening.calendar_digest
    assert set(f.field for f in closing.facts) == {"etf_close", "previous_close", "closing_suspended", "share_event_coverage"}
    assert all(f.session == day for f in closing.facts)
    assert any(f.field == "closing_suspended" and f.symbol == symbol and f.value is close_halt for f in closing.facts)
    assert any(f.field == "etf_close" and f.symbol == symbol and f.value == (None if close_halt else "2") for f in closing.facts)
    assert state["phase_reads"] == [
        (day, ("etf_open", "opening_suspended", "share_event_coverage")),
        (day, ("etf_open", "opening_suspended", "share_event_coverage")),
        (day, ("etf_close", "previous_close", "closing_suspended", "share_event_coverage")),
    ]
    assert all(f.session < day for f in closing.warmup) and _counts(case["account"]) == (1, 1, 3, 0, 0)


def test_phase_missing_authority_and_early_check_never_read_payload(day_case):
    case = day_case
    assert not case["read_phase"](phase="opening", data_authorization_id="missing").ready
    assert not case["read_phase"](phase="closing", historical_authorization_id="missing").ready
    assert not case["read_phase"](phase="opening", observed_at="09:29").ready
    assert not case["read_phase"](phase="closing", observed_at="15:30").ready
    assert case["state"]["reads"] == case["state"]["phase_reads"] == []
    grants.revoke_pending_forward_data_grant(*case["args"], **case["named"], purpose=leaf.REAL_FORWARD_DATA_PURPOSE,
                                            data_authorization_id="forward", revoked_by="Invented operator", confirm=True)
    assert not case["read_phase"](phase="opening").ready and not case["read_phase"](phase="closing").ready
    assert case["state"]["reads"] == case["state"]["phase_reads"] == []


def test_late_open_or_event_cannot_be_backfilled_by_closing(day_case):
    case = day_case
    day, symbol = case["day"], case["scope"]["symbols"][0]
    keys = {f"{day}/{symbol}/etf_open", f"{day}/{symbol}/share_event_coverage"}

    def late(key, row):
        if key in keys:
            row["queryable_observed_by"] = f"{day}T09:31:00+08:00"

    case["state"]["alter"] = late
    opened = case["read_phase"](phase="opening", observed_at="15:31")
    assert not opened.ready and set(opened.late_fields) == keys and not opened.facts
    closed = case["read_phase"](phase="closing")
    assert closed.ready and not closed.late_fields and not any(f.field == "etf_open" for f in closed.facts)
    assert case["read_phase"](phase="opening", observed_at="15:31") == opened
    # A later closing result never rewrites the already-late opening evidence.
    # An absent opening state cannot be inferred from the closing state.
    case["state"]["alter"] = None
    state_key = f"{day}/{symbol}/opening_suspended"
    case["state"]["remove"] = state_key
    absent = case["read_phase"](phase="opening", observed_at="15:31")
    assert not absent.ready and state_key in absent.missing_fields and not absent.facts
    assert case["read_phase"](phase="closing").ready
    case["state"]["remove"] = None
    # A first positive auction quote at 10:30 is not the 09:30 opening
    # observation for a security that was halted at the actual open.
    case["state"]["status"][(day, symbol, "opening_suspended")] = True

    def later_first_quote(key, row):
        if key == f"{day}/{symbol}/etf_open":
            row.update(effective_at=f"{day}T10:30:00+08:00", received_at=f"{day}T10:30:00+08:00",
                       queryable_observed_by=f"{day}T10:30:00+08:00")
            row["fact_digest"] = digest({"session": day, "symbol": symbol, "field": "etf_open", **{n: row[n] for n in (
                "value", "unit", "price_basis", "source_version", "effective_at")}})

    case["state"]["alter"] = later_first_quote
    recovered_quote = case["read_phase"](phase="opening", observed_at="15:31")
    assert recovered_quote.reason == "phase_fact_conflict" and not recovered_quote.facts
    assert case["read_phase"](phase="closing").ready
    assert _counts(case["account"]) == (1, 1, 3, 0, 0)


def test_phase_adapter_unavailable_or_extra_fields_never_uses_full_day(day_case, monkeypatch):
    case = day_case
    with monkeypatch.context() as unavailable:
        unavailable.setattr(leaf, "_inspect_provider_phase_facts", _NO_PHASE_ADAPTER)
        result = case["read_phase"](phase="opening")
    assert result.reason == "lawful_source_unverified" and not result.facts
    assert case["state"]["reads"] == []
    provider = leaf._inspect_provider_phase_facts

    def excess(roots, scope, source, day, fields):
        rows = provider(roots, scope, source, day, fields)
        rows[f"{day}/{scope['symbols'][0]}/etf_close"] = {}  # impossible extra identity, no close body
        return rows

    monkeypatch.setattr(leaf, "_inspect_provider_phase_facts", excess)
    result = case["read_phase"](phase="opening")
    assert result.reason == "phase_fact_conflict" and not result.facts
    assert case["state"]["phase_reads"] == [(case["day"], ("etf_open", "opening_suspended", "share_event_coverage"))]


def test_pending_phase_without_real_state_holds_before_any_payload(day_case, monkeypatch):
    case = day_case
    monkeypatch.setattr(data, "_verified_phase_account_state", _NO_PHASE_STATE)
    for phase in ("opening", "closing"):
        result = case["read_phase"](phase=phase, configure_state=False)
        assert result.reason == "activation_or_phase_state_unavailable" and not result.facts and not result.warmup
    assert case["state"]["reads"] == case["state"]["phase_reads"] == case["state"]["archive_reads"] == []
    assert _counts(case["account"]) == (1, 1, 3, 0, 0)


def test_derived_day_and_committed_opening_are_required_before_payload(day_case):
    case, state = day_case, day_case["state"]
    case["configure_phase_state"](case["day"], "opening")
    assert case["read_phase"](case["next_day"], phase="opening", configure_state=False).reason == "phase_state_mismatch"
    assert case["read_phase"](phase="closing", configure_state=False).reason == "phase_state_mismatch"
    case["configure_phase_state"](case["day"], "closing")
    assert case["read_phase"](phase="opening", configure_state=False).reason == "phase_state_mismatch"
    state["phase_state"]["opening"]["prior_complete_digest"] = "9" * 64
    assert case["read_phase"](phase="closing", configure_state=False).reason == "phase_state_mismatch"
    case["configure_phase_state"](case["day"], "opening")
    state["phase_state"]["paused"] = True
    assert case["read_phase"](phase="opening", configure_state=False).reason == "phase_state_mismatch"
    assert state["reads"] == state["phase_reads"] == state["archive_reads"] == []


def test_first_then_next_rolling_warmup_keeps_original_grant_and_committed_forward_archive(day_case):
    case, state = day_case, day_case["state"]
    first = case["read_phase"](phase="closing")
    assert first.ready and first.historical_authorization_id == "history-0" and first.opening_digest
    assert {f.session for f in first.warmup} == set(state["phase_state"]["initial_warmup"])
    case["configure_phase_state"](case["next_day"], "closing")
    archived = deepcopy(state["phase_state"]["completed_forward_window"])
    assert len(archived) == 1 and archived[0]["day"] == case["day"]
    state["reads"].clear()
    state["phase_reads"].clear()
    # An independently stored shifted historical grant cannot replace the one
    # fixed at activation, even when that same day window would otherwise fit.
    wrong = case["read_phase"](case["next_day"], phase="closing", configure_state=False, historical_authorization_id="history-1")
    assert wrong.reason == "historical_grant_mismatch" and not state["reads"] and not state["archive_reads"]
    # Current market values may change; old forward warmup must reopen its
    # immutable committed observation archive, never current/history source.
    symbol = case["scope"]["symbols"][0]
    state["price"][(case["day"], symbol, "etf_close")] = "9"
    second = case["read_phase"](case["next_day"], phase="closing", configure_state=False)
    assert second.ready and second.historical_authorization_id == "history-0"
    assert {f.session for f in second.warmup} == {case["day"]}
    assert any(f.symbol == symbol and f.field == "etf_close" and f.value == "1" for f in second.warmup)
    assert state["archive_reads"] == [(case["day"], archived[0]["facts_digest"])]
    assert state["reads"] == [(leaf.REAL_FORWARD_DATA_PURPOSE, (case["next_day"],))]  # no moved history or old-day fresh read
    assert _counts(case["account"]) == (1, 1, 3, 0, 0)
    state["archives"].clear()
    state["phase_reads"].clear()
    absent = case["read_phase"](case["next_day"], phase="closing", configure_state=False)
    assert absent.reason == "committed_forward_archive_unavailable" and not absent.facts and not state["phase_reads"]


def test_state_change_after_source_reacquire_or_body_stops_before_next_payload(day_case):
    case, state = day_case, day_case["state"]
    case["configure_phase_state"](case["day"], "closing")
    state["state_change"] = state["state_checks"] + 2  # historical lease, before body
    early = case["read_phase"](phase="closing", configure_state=False)
    assert early.reason == "phase_state_mismatch" and not early.facts and state["reads"] == []
    case["configure_phase_state"](case["day"], "closing")
    state["state_change"] = state["state_checks"] + 3  # after history body, before today's phase
    late = case["read_phase"](phase="closing", configure_state=False)
    assert late.reason == "phase_state_mismatch" and not late.facts and not late.warmup
    assert state["phase_reads"] == [] and state["reads"] == [(leaf.REAL_FORWARD_WARMUP_PURPOSE, tuple(state["phase_state"]["initial_warmup"]))]


def test_pure_120_session_state_rolls_exact_historical_tail_and_committed_prefix():
    from datetime import date

    from prajna_core.data.etf_forward_phase_state import (
        ForwardArchiveUnavailable,
        checked_phase_state,
    )
    from prajna_core.market.pit import observed_signal_clock

    calendar = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(123)]
    first, second = calendar[120:122]
    approved = f"{calendar[119]}T09:00:00+08:00"
    expiry = f"{calendar[-1]}T23:59:00+08:00"
    approval = {"approved_at": approved, "expires_at": expiry}
    scope = {"account_identity_digest": "1" * 64, "admitted_at": approved, "validation_end": calendar[119],
             "clock": observed_signal_clock(), "warmup_sessions": 120}
    source = {"calendar": calendar, "calendar_digest": digest(calendar), "source_version": "2" * 64}
    grant = {"approved_at": approved, "expires_at": expiry}
    head = "3" * 64
    reference = {"scope_digest": digest(scope), "source_digest": digest(source), "grant_digest": digest(grant),
                 "calendar_digest": source["calendar_digest"]}
    state = {"scope_digest": digest(scope), "account_identity_digest": scope["account_identity_digest"],
             "account_approval_digest": digest(approval), "activation_digest": "a" * 64, "activated_at": approved,
             "activation_expires_at": expiry, "account_approved_at": approved, "calendar_digest": source["calendar_digest"],
             "forward_grant_digest": digest(grant), "forward_source_digest": digest(source), "history_authorization_id": "fixed-history",
             "history_grant_digest": "4" * 64, "history_source_digest": "5" * 64, "first_forward_day": first,
             "initial_warmup": calendar[:120], "last_complete_day": first, "last_complete_digest": head,
             "opening": {**reference, "day": second, "digest": "6" * 64, "facts_digest": "7" * 64, "prior_complete_digest": head},
             "paused": False, "revoked": False, "completed_forward_window": [{"day": first, "source_version": source["source_version"],
                 "scope_digest": digest(scope), "source_digest": digest(source), "grant_digest": digest(grant),
                 "facts_digest": "8" * 64, "complete_digest": head}]}
    now = datetime.fromisoformat(f"{second}T15:31:00+08:00")
    day, tail, archived = checked_phase_state(state, scope, approval, source, grant, "closing", now=now)
    assert day == second and tail == tuple(calendar[1:120]) and len(tail) == 119
    assert [row["day"] for row in archived] == [first] and len(tail) + len(archived) == 120
    state["completed_forward_window"] = []
    with pytest.raises(ForwardArchiveUnavailable):
        checked_phase_state(state, scope, approval, source, grant, "closing", now=now)
    # Opening does not depend on or read rolling-history archive contents.
    state["opening"] = None
    assert checked_phase_state(state, scope, approval, source, grant, "opening", now=now) == (second, (), [])
