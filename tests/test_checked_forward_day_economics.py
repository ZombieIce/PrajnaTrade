"""Two-day native economics using only B2's checked invented-source day fixtures."""
import sqlite3
from contextlib import closing
from math import fsum

import pytest
from forward_day_economic_adapter import fixture_economic_prefix, fixture_phase_economic_prefix
from test_forward_day_availability import (  # noqa: F401
    admitted,
    day_case,
    fixture,
    invented_authorization_clock,
    pending_account,
    tracking,
)
from test_v2_observed_discovery import MACOS

from prajna_core.contracts.schema import digest
from prajna_core.governance import named_validation
from prajna_core.registry import RestrictedRunner
from prajna_core.shadow import pending_forward_account
from prajna_core.shadow.named_daily import next_account_day
from prajna_core.shadow.pending_forward_data_grants import revoke_pending_forward_data_grant

_NATIVE_PREFLIGHT = RestrictedRunner.check_available


def _economic_days(case):
    path = (case["args"][0].data / "shadow_named_forward_accounts" / case["named"]["account_id"]
            / "authority" / "forward" / "shadow.sqlite")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute("SELECT count(*) FROM sessions").fetchone()[0]


def _economic_args(case):
    args, named = case["args"], case["named"]
    identity, _ = pending_forward_account.verified_pending_forward_account(*args, **named)
    package, bundle = named_validation.restore_named_forward_package(*args)
    # This is an offline invented projection, not an authorization to run
    # real market economics. The test invokes the actual native isolation.
    return {"package": package, "parameters": bundle["parameters"],
            "identity": identity, "checkpoint": lambda: None}


def _native(monkeypatch, first, second=None, **options):
    # The A inventory fixture mocks its governor's isolation preflight.
    # Restore the actual native worker preflight for the economic test.
    with monkeypatch.context() as native:
        native.setattr(RestrictedRunner, "check_available", _NATIVE_PREFLIGHT)
        return fixture_economic_prefix(first, second, **options)


def _assert_cash_and_costs(first, second, identity, raw_opens):
    initial = identity["cost_rules"]["initial_cash"]
    for role in ("candidate", "benchmark", "buy_hold"):
        before, after = first["accounts"][role], second["accounts"][role]
        assert before["equity"]["cash"] == before["equity"]["nav"] == initial
        assert all(value == 0 for value in before["equity"]["shares"].values())
        assert before["signal"]["date"] == first["date"] and before["signal"]["execution_date"] is None
        assert before["attempt"] is None and not before["fills"]
        assert after["attempt"]["date"] == second["date"] and after["attempt"]["signal_date"] == first["date"]
        assert after["fills"] and sum(fill["fee"] for fill in after["fills"]) > 0
        assert all(fill["side"] == "buy" and fill["date"] == second["date"] and fill["quantity"] > 0
                   for fill in after["fills"])
        for fill in after["fills"]:
            symbol = fill["symbol"]
            assert fill["execution_basis"] == "observed_open_proxy"
            assert after["attempt"]["opening_prices"][symbol] == pytest.approx(float(raw_opens[symbol]))
            assert fill["price"] == pytest.approx(float(raw_opens[symbol]) * (1 + identity["cost_rules"]["slippage_bps"] / 10_000))
            assert fill["notional"] == pytest.approx(fill["quantity"] * fill["raw_open"])
            assert fill["slippage"] == pytest.approx(fill["quantity"] * (fill["price"] - fill["raw_open"]))
            assert fill["fee"] == pytest.approx(fill["quantity"] * fill["price"] * identity["cost_rules"]["transaction_cost_bps"] / 10_000)
        assert after["equity"]["cash"] == pytest.approx(
            initial - fsum(fill["notional"] + fill["slippage"] + fill["fee"] for fill in after["fills"]), abs=0.02,
        )
        for symbol, shares in after["equity"]["shares"].items():
            assert shares == pytest.approx(sum(fill["quantity"] for fill in after["fills"] if fill["symbol"] == symbol))
        equity = after["equity"]
        assert equity["nav"] == pytest.approx(equity["cash"] + fsum(
            quantity * equity["marks"][symbol]["price"] for symbol, quantity in equity["shares"].items() if quantity
        ))
    # These snapshots remain three independent accounts, never shared maps.
    assert len({id(book["equity"]["shares"]) for book in second["accounts"].values()}) == 3


@pytest.mark.isolation
@MACOS
def test_checked_two_day_native_prefix_cash_costs_and_future_price_isolation(day_case, monkeypatch):  # noqa: F811
    case = day_case
    options = _economic_args(case)
    identity = options["identity"]
    first = case["read"](case["day"])
    second = case["read"](case["next_day"])
    assert first.status == second.status == "ready"
    assert all(fact.session == case["day"] for fact in first.opening + first.closing)
    assert all(fact.session != case["next_day"] for fact in first.warmup)
    one = _native(monkeypatch, first, **options)
    two = _native(monkeypatch, first, second, **options)
    assert one["status"] == two["status"] == "synthetic_fixture_economic_rehearsal"
    assert not one["actual_forward"] and not two["actual_forward"]
    assert len(one["days"]) == 1 and len(two["days"]) == 2
    d1, d2 = two["days"]
    assert one["days"][0] == d1
    assert [row["date"] for row in two["days"]] == [case["day"], case["next_day"]]
    raw_opens = {fact.symbol: fact.value for fact in second.opening if fact.field == "etf_open"}
    _assert_cash_and_costs(d1, d2, identity, raw_opens)

    # Recompute a solely invented D+1 future-price scenario. Do not mutate
    # already checked D or warmup snapshots.
    symbol = identity["account_roles"]["candidate"]["members"][0]
    for field in ("etf_open", "etf_close"):
        case["state"]["price"][(case["next_day"], symbol, field)] = "1.05"
    changed_second = case["read"](case["next_day"])
    assert changed_second.status == "ready"
    changed = _native(monkeypatch, first, changed_second, **options)
    assert changed["days"][0] == d1 and changed["days"][1] != d2
    assert {first_day["signal"]["date"] for first_day in changed["days"][0]["accounts"].values()} == {case["day"]}

    # Idempotent replay of the same invented input produces exact snapshots;
    # the existing next-day consumer refuses an already-complete prefix.
    repeat = _native(monkeypatch, first, changed_second, **options)
    assert repeat == changed
    prefix = [next_account_day(identity, [], one["days"], [case["day"]])]
    prefix.append(next_account_day(identity, prefix, changed["days"], [case["day"], case["next_day"]]))
    assert prefix == changed["days"]
    with pytest.raises(ValueError, match="one new session"):
        next_account_day(identity, prefix, repeat["days"], [case["day"], case["next_day"]])
    assert _economic_days(case) == 0


def _fixture_status(case, day, symbol, *, open_halt, close_halt):
    state = case["state"]
    for field, halt in (("etf_open", open_halt), ("etf_close", close_halt)):
        if halt:
            state["price"][(day, symbol, field)] = None

    def alter(key, row):
        current, member, field = key.split("/")
        states = {"opening_suspended": open_halt, "closing_suspended": close_halt}
        if current == day and member == symbol and field in states:
            row["value"] = states[field]
            # This is solely the invented provider's own fact digest, not
            # a caller-supplied typed day or a real source observation.
            body = {name: row[name] for name in ("value", "unit", "price_basis", "source_version", "effective_at")}
            row["fact_digest"] = digest({"session": current, "symbol": member, "field": field, **body})

    state["alter"] = alter


@pytest.mark.isolation
@MACOS
def test_confirmed_halt_is_checked_input_not_missing_quote_or_faked_trade(day_case, monkeypatch):  # noqa: F811
    case = day_case
    options = _economic_args(case)
    first = case["read"](case["day"])
    symbol = options["identity"]["account_roles"]["candidate"]["members"][0]
    _fixture_status(case, case["next_day"], symbol, open_halt=True, close_halt=True)
    next_day = case["read"](case["next_day"])
    assert next_day.status == "ready" and next_day.opening_ready and next_day.decision_ready
    result = _native(monkeypatch, first, next_day, **options)
    assert result["status"] == "synthetic_fixture_economic_rehearsal"
    for role in ("candidate", "benchmark", "buy_hold"):
        book = result["days"][1]["accounts"][role]
        assert book["attempt"]["expired"][symbol] == "suspended"
        assert all(fill["symbol"] != symbol for fill in book["fills"])
        assert book["equity"]["shares"][symbol] == 0
    # A confirmed halt is valid non-tradability, not the same as no evidence.
    assert _economic_days(case) == 0


@pytest.mark.parametrize("problem", ["status_mismatch", "missing", "late", "revoked"])
def test_incomplete_or_unrepresentable_day_does_not_call_the_native_engine(day_case, monkeypatch, problem):  # noqa: F811
    import forward_day_economic_adapter as adapter

    case = day_case
    options = _economic_args(case)
    d, symbol = case["next_day"], options["identity"]["account_roles"]["candidate"]["members"][0]
    first = case["read"](case["day"])
    state = case["state"]
    if problem == "status_mismatch":
        _fixture_status(case, d, symbol, open_halt=True, close_halt=False)
    elif problem == "missing":
        state["remove"] = f"{d}/{symbol}/etf_close"
    elif problem == "late":
        def alter(key, row):
            if key == f"{d}/{symbol}/etf_close":
                row["queryable_observed_by"] = f"{d}T15:32:00+08:00"
        state["alter"] = alter
    else:
        revoke_pending_forward_data_grant(
            *case["args"], **case["named"], purpose="personal_real_forward_data_only",
            data_authorization_id="forward", revoked_by="Invented operator", confirm=True,
        )
    second = case["read"](d)
    if problem == "status_mismatch":
        # B2 can correctly prove different open and close statuses. The
        # current native single-status economic seam cannot represent these.
        assert second.status == "ready" and second.opening_ready and second.decision_ready
    else:
        assert second.status == "hold"

    def no_economics(*_args, **_kwargs):
        pytest.fail("Incomplete or unsupported input must never invoke the original engine")

    monkeypatch.setattr(adapter, "run_shadow_forward_drill_sessions", no_economics)
    result = fixture_economic_prefix(first, second, **options)
    assert result["status"] == "hold" and result["days"] is None and result["performance"] is None
    assert not result["actual_forward"]
    if problem == "status_mismatch":
        assert result["reason"] == "native_opening_closing_status_differ"
    assert _economic_days(case) == 0


def _pair(case, day):
    return (case["read_phase"](day, phase="opening"), case["read_phase"](day, phase="closing"))


def _phase_native(monkeypatch, first, second, options):
    with monkeypatch.context() as native:
        native.setattr(RestrictedRunner, "check_available", _NATIVE_PREFLIGHT)
        return fixture_phase_economic_prefix(first, second, **options)


@pytest.mark.isolation
@MACOS
def test_four_checked_phase_states_match_old_and_do_not_rewrite_opening(day_case, monkeypatch):  # noqa: F811
    case = day_case
    options = _economic_args(case)
    first = _pair(case, case["day"])
    day = case["next_day"]
    symbol = options["identity"]["account_roles"]["candidate"]["members"][0]
    state = case["state"]
    snapshots = {}
    for open_halt, close_halt in ((False, False), (True, True), (True, False), (False, True)):
        for field, quote, halt in (("opening_suspended", "etf_open", open_halt),
                                   ("closing_suspended", "etf_close", close_halt)):
            state["status"][(day, symbol, field)] = halt
            state["price"][(day, symbol, quote)] = None if halt else "1"
        second = _pair(case, day)
        assert all(packet.ready for packet in (*first, *second))
        result = _phase_native(monkeypatch, first, second, options)
        assert result["status"] == "synthetic_fixture_economic_rehearsal" and not result["actual_forward"]
        snapshots[open_halt, close_halt] = result["days"]
        if open_halt == close_halt:
            legacy = _native(monkeypatch, case["read"](case["day"]), case["read"](day), **options)
            assert legacy["days"] == result["days"]
    assert all(rows[0] == snapshots[False, False][0] for rows in snapshots.values())
    for role in ("candidate", "benchmark", "buy_hold"):
        active, halt, resumed, late_halt = (snapshots[key][1]["accounts"][role] for key in (
            (False, False), (True, True), (True, False), (False, True)))
        assert active["attempt"] == late_halt["attempt"] and active["fills"] == late_halt["fills"]
        assert halt["attempt"] == resumed["attempt"] and halt["fills"] == resumed["fills"]
        assert halt["attempt"]["expired"][symbol] == "suspended"
        assert all(row["symbol"] != symbol for row in resumed["fills"])
        assert resumed["equity"]["marks"][symbol]["price"] == 1
        assert late_halt["equity"]["shares"] == active["equity"]["shares"]
        assert late_halt["equity"]["cash"] == active["equity"]["cash"]
        assert late_halt["equity"]["shares"][symbol] > 0
        assert late_halt["equity"]["nav"] is None and symbol in late_halt["equity"]["valuation_gaps"]
    assert _economic_days(case) == 0


def test_checked_phase_wrong_day_and_missing_close_hold_without_engine(day_case, monkeypatch):  # noqa: F811
    import forward_day_economic_adapter as adapter

    case = day_case
    options = _economic_args(case)
    first = _pair(case, case["day"])
    second = _pair(case, case["next_day"])

    def no_economics(*_args, **_kwargs):
        pytest.fail("Unmatched or missing phase must not invoke native economics")

    monkeypatch.setattr(adapter, "run_shadow_forward_phase_sessions", no_economics)
    for mixed in ((first[0], second[1]), (second[0], first[1]), (first[1], first[0])):
        rejected = fixture_phase_economic_prefix(mixed, **options)
        assert rejected["status"] == "hold" and rejected["days"] is None and rejected["performance"] is None
    symbol = options["identity"]["account_roles"]["candidate"]["members"][0]
    case["state"]["remove"] = f"{case['next_day']}/{symbol}/etf_close"
    missing = _pair(case, case["next_day"])
    assert missing[0].ready and not missing[1].ready
    rejected = fixture_phase_economic_prefix(first, missing, **options)
    assert rejected["status"] == "hold" and rejected["days"] is None and rejected["performance"] is None
    assert _economic_days(case) == 0


def test_checked_phase_late_withdrawn_and_event_conflict_hold_without_engine(day_case, monkeypatch):  # noqa: F811
    import forward_day_economic_adapter as adapter

    case = day_case
    options = _economic_args(case)
    first = _pair(case, case["day"])
    day, symbol = case["next_day"], case["scope"]["symbols"][0]
    state = case["state"]

    def no_economics(*_args, **_kwargs):
        pytest.fail("Unproved phase pair must not invoke native economics")

    monkeypatch.setattr(adapter, "run_shadow_forward_phase_sessions", no_economics)

    def late(key, row):
        if key == f"{day}/{symbol}/opening_suspended":
            row["queryable_observed_by"] = f"{day}T09:31:00+08:00"

    state["alter"] = late
    missing = (case["read_phase"](day, phase="opening", observed_at="15:31"),
               case["read_phase"](day, phase="closing"))
    assert not missing[0].ready and missing[1].ready
    assert fixture_phase_economic_prefix(first, missing, **options)["days"] is None
    state["alter"] = None
    opened = case["read_phase"](day, phase="opening")

    def different_event(key, row):
        if key == f"{day}/{symbol}/share_event_coverage":
            row["value"] = [{"symbol": symbol, "record_date": case["day"], "effective_date": day,
                             "known_on": case["calendar"][0], "ratio": "2", "rounding": "floor", "full_day_halt": False,
                             "source": "https://www.sse.com.cn/disclosure/invented-phase-test"}]
            body = {n: row[n] for n in ("value", "unit", "price_basis", "source_version", "effective_at")}
            row["fact_digest"] = digest({"session": day, "symbol": symbol, "field": "share_event_coverage", **body})

    state["alter"] = different_event
    closed = case["read_phase"](day, phase="closing")
    assert opened.ready and closed.ready
    rejected = fixture_phase_economic_prefix(first, (opened, closed), **options)
    assert rejected["reason"] == "phase_event_coverage_conflict" and rejected["days"] is None
    state["alter"] = None
    revoke_pending_forward_data_grant(
        *case["args"], **case["named"], purpose="personal_real_forward_data_only",
        data_authorization_id="forward", revoked_by="Invented operator", confirm=True,
    )
    closed = case["read_phase"](day, phase="closing")
    assert not closed.ready
    rejected = fixture_phase_economic_prefix(first, (opened, closed), **options)
    assert rejected["status"] == "hold" and rejected["days"] is None and rejected["performance"] is None
    assert _economic_days(case) == 0


def test_checked_phase_scope_cannot_cross_into_old_drill_or_real(day_case, monkeypatch):  # noqa: F811
    import forward_day_economic_adapter as adapter

    from prajna_core.data.etf_portfolio import (
        run_shadow_forward_drill_sessions,
        run_shadow_forward_phase_sessions,
    )

    case = day_case
    options = _economic_args(case)
    opening, closing = _pair(case, case["day"])
    captured = {}

    def capture(projection, *args, **kwargs):
        captured[projection["scope"]] = (projection, args, kwargs)
        return []  # No native worker needed to inspect rejected scope boundaries.

    with monkeypatch.context() as recording:
        recording.setattr(adapter, "run_shadow_forward_phase_sessions", capture)
        recording.setattr(adapter, "run_shadow_forward_drill_sessions", capture)
        fixture_phase_economic_prefix((opening, closing), **options)
        fixture_economic_prefix(case["read"](case["day"]), **options)
    phase, args, kwargs = captured["native_etf_shadow_forward_phase_projection_v1"]
    old, old_args, old_kwargs = captured["native_etf_shadow_forward_drill_projection_v1"]
    with pytest.raises(ValueError, match="execution scope"):
        run_shadow_forward_drill_sessions(phase, *args, **kwargs)
    with pytest.raises(ValueError, match="execution scope"):
        run_shadow_forward_phase_sessions(old, *old_args, **old_kwargs)
    for changes in ({"data_kind": "real"}, {"actual_forward": True}, {"dividend_evidence": {}},
                    {"purpose": "historical_validation"}):
        with pytest.raises(ValueError, match="scope"):
            run_shadow_forward_phase_sessions({**phase, **changes}, *args, **kwargs)
    assert _economic_days(case) == 0
