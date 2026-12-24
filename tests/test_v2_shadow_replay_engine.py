"""Explicit native scope and isolated synthetic replay engine acceptance."""
import pytest
from test_v2_etf_portfolio import DAYS, FUNDS, ZERO_COST, cell, conversion, halt, projection
from test_v2_observed_discovery import MACOS

from prajna_core.data.etf_portfolio import (
    run_portfolio,
    run_shadow_replay_sessions,
    run_validation_portfolio,
)
from prajna_core.registry.portfolio import preview_portfolio_package


def shadow_projection(days, *, warmup=0):
    return {**projection(days=days, warmup=warmup), "scope": "native_etf_shadow_replay_projection_v1",
            "purpose": "historical_shadow_replay"}


def test_only_shadow_scope_accepts_the_first_single_scoring_session():
    package = preview_portfolio_package("allocation", FUNDS)
    params = package.normalized_parameters()
    data = shadow_projection(DAYS[:1])
    # Deliberately invalid role membership proves a one-day valid synthetic
    # projection reaches the role checks, without bypassing the native runner.
    wrong_roles = {
        "candidate": {"variant": "allocation", "members": [], "strategy_identity": package.identity(params).to_json()},
        "benchmark": {"variant": "monthly_equal_weight", "members": sorted(FUNDS)},
        "buy_hold": {"variant": "buy_and_hold", "members": sorted(FUNDS)},
    }
    def inspect(projected):
        return run_shadow_replay_sessions(projected, package, params, options=ZERO_COST,
                                          checkpoint=lambda: None, account_roles=wrong_roles)
    with pytest.raises(ValueError, match="admitted account roles"):
        inspect(data)
    with pytest.raises(ValueError, match="scope"):
        run_portfolio(data, package, options=ZERO_COST, checkpoint=lambda: None)
    with pytest.raises(ValueError, match="scope"):
        run_validation_portfolio(data, package, params, options=ZERO_COST, score_start=None,
                                 checkpoint=lambda: None, include_cash=False)
    with pytest.raises(ValueError, match="scope"):
        inspect({**data, "data_kind": "real"})
    with pytest.raises(ValueError, match="scope"):
        inspect(projection(days=DAYS[:1]))
    with pytest.raises(ValueError, match="at least two"):
        run_portfolio(projection(days=DAYS[:1]), package, options=ZERO_COST, checkpoint=lambda: None)


@pytest.mark.isolation
@MACOS
def test_native_shadow_prefix_and_continuous_month_boundary_match():
    from prajna_core.shadow.named_daily import next_account_day

    package = preview_portfolio_package("allocation", FUNDS, template="fixed", parameters={"frequency": "monthly"})
    params = package.normalized_parameters()
    roles = {
        "candidate": {"variant": "allocation", "members": sorted(FUNDS),
                      "strategy_identity": package.identity(params).to_json()},
        "benchmark": {"variant": "monthly_equal_weight", "members": [*sorted(FUNDS), "CASH"]},
        "buy_hold": {"variant": "buy_and_hold", "members": [*sorted(FUNDS), "CASH"]},
    }
    options = {**ZERO_COST, "transaction_cost_bps": 1, "slippage_bps": 2}
    identity = {"account_roles": roles, "cost_rules": options}
    symbol = FUNDS[0]
    def run(days):
        # All rows and the announcement are invented; never open an observed or
        # protected source. Clip not-yet-effective events out of the prefix.
        data = shadow_projection(days)
        if DAYS[2] in days:
            data["share_events"] = [conversion(symbol, DAYS, ratio="2", rounding="floor")]
            halt(data, symbol, DAYS[2])
        for day in days:
            if day >= DAYS[3]:
                for field in ("etf_open", "etf_close"):
                    cell(data, symbol, day, field)["value"] = "5"
                    cell(data, FUNDS[1], day, field)["value"] = "20"
        if DAYS[4] in days:
            halt(data, symbol, DAYS[4])
        return run_shadow_replay_sessions(data, package, params, options=options,
                                          checkpoint=lambda: None, account_roles=roles)
    full = run(DAYS)
    prefix = []
    for i in range(len(DAYS)):
        rows = run(DAYS[:i + 1])
        assert rows == full[:i + 1]
        prefix.append(next_account_day(identity, prefix, rows, DAYS[:i + 1]))
    assert prefix == full
    first = prefix[0]["accounts"]
    assert all(first[role]["equity"]["cash"] == options["initial_cash"] and first[role]["signal"]
               for role in roles)
    assert all(first[role]["signal"]["execution_date"] is None for role in roles)
    assert all(prefix[1]["accounts"][role]["fills"] for role in roles)
    for role in roles:
        before, changed = prefix[1]["accounts"][role], prefix[2]["accounts"][role]
        assert changed["equity"]["shares"][symbol] == before["equity"]["shares"][symbol] * 2
        assert not changed["fills"]
    # The fixed strategy schedules monthly but emits the generic rebalance
    # intent; the equal-weight benchmark uses its own monthly intent.
    for role, purpose in (("candidate", "rebalance"), ("benchmark", "monthly")):
        assert prefix[2]["accounts"][role]["signal"] is None
        month_signal = prefix[3]["accounts"][role]["signal"]
        assert month_signal["purpose"] == purpose
        assert month_signal["decision_date"] == DAYS[3] == "2026-02-02"
        assert month_signal["execution_date"] is None
        attempt = prefix[4]["accounts"][role]["attempt"]
        assert attempt["signal_date"] == DAYS[3] and attempt["date"] == DAYS[4]
        assert attempt["purpose"] == purpose
        assert symbol in attempt["expired"]
        retry = prefix[4]["accounts"][role]["signal"]
        assert retry["decision_date"] == DAYS[4] and retry["purpose"] == purpose
        next_attempt = prefix[5]["accounts"][role]["attempt"]
        assert next_attempt["signal_date"] == DAYS[4] and next_attempt["date"] == DAYS[5]
        assert next_attempt["purpose"] == purpose
    assert prefix[3]["accounts"]["buy_hold"]["signal"] is None
    assert prefix[4]["accounts"]["buy_hold"]["attempt"] is None
