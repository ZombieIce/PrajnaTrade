"""Explicit synthetic new engine scope; test inputs never confer Data authority."""
import pytest
from test_v2_etf_portfolio import DAYS, FUNDS, ZERO_COST, halt
from test_v2_observed_discovery import MACOS
from test_v2_shadow_replay_engine import shadow_projection

from prajna_core.data.etf_portfolio import (
    run_portfolio,
    run_shadow_forward_drill_sessions,
    run_shadow_replay_sessions,
    run_validation_portfolio,
)
from prajna_core.registry.portfolio import preview_portfolio_package


def _drill_projection(days):
    return {**shadow_projection(days), "scope": "native_etf_shadow_forward_drill_projection_v1",
            "purpose": "synthetic_forward_drill_economic_rehearsal", "actual_forward": False}


def _roles(package, parameters, members):
    return {
        "candidate": {"variant": "allocation", "members": sorted(FUNDS),
                      "strategy_identity": package.identity(parameters).to_json()},
        "benchmark": {"variant": "monthly_equal_weight", "members": members},
        "buy_hold": {"variant": "buy_and_hold", "members": members},
    }


def test_forward_drill_scope_is_exclusive_and_one_day_can_reach_identity_checks():
    package = preview_portfolio_package("allocation", FUNDS)
    params = package.normalized_parameters()
    data = _drill_projection(DAYS[:1])
    wrong_roles = _roles(package, params, sorted(FUNDS))
    wrong_roles["candidate"]["members"] = []

    def run(engine, projected):
        return engine(projected, package, params, options=ZERO_COST, checkpoint=lambda: None, account_roles=wrong_roles)

    with pytest.raises(ValueError, match="admitted account roles"):
        run(run_shadow_forward_drill_sessions, data)
    for corrupted in (
        {**data, "data_kind": "real"}, {**data, "actual_forward": True},
        {k: v for k, v in data.items() if k != "actual_forward"},
        {**data, "purpose": "historical_shadow_replay"}, {**data, "dividend_evidence": {}},
        shadow_projection(DAYS[:1]),
    ):
        with pytest.raises(ValueError, match="scope"):
            run(run_shadow_forward_drill_sessions, corrupted)
    with pytest.raises(ValueError, match="scope"):
        run(run_shadow_replay_sessions, data)
    with pytest.raises(ValueError, match="scope"):
        run_portfolio(data, package, options=ZERO_COST, checkpoint=lambda: None)
    with pytest.raises(ValueError, match="scope"):
        run_validation_portfolio(data, package, params, options=ZERO_COST, score_start=None,
                                 checkpoint=lambda: None, include_cash=False)


@pytest.mark.isolation
@MACOS
def test_native_forward_drill_and_old_replay_same_immutable_economics():
    # This opt-in native synthetic calculation compares only the unchanged
    # economy after the two explicitly distinct scopes passed their own gate.
    # It is not a Data grant, an installed account or actual-forward proof.
    package = preview_portfolio_package("allocation", FUNDS, template="fixed", parameters={"frequency": "monthly"})
    params = package.normalized_parameters()
    roles = _roles(package, params, [*sorted(FUNDS), "CASH"])
    options = {**ZERO_COST, "transaction_cost_bps": 1, "slippage_bps": 2}
    old = shadow_projection(DAYS)
    new = _drill_projection(DAYS)
    halt(old, FUNDS[0], DAYS[4])
    halt(new, FUNDS[0], DAYS[4])
    a = run_shadow_replay_sessions(old, package, params, options=options, checkpoint=lambda: None, account_roles=roles)
    b = run_shadow_forward_drill_sessions(new, package, params, options=options, checkpoint=lambda: None, account_roles=roles)
    assert a == b
    assert all(book["signal"] and not book["fills"] for book in b[0]["accounts"].values())
    assert all(book["fills"] for book in b[1]["accounts"].values())
    for role in ("candidate", "benchmark"):
        attempt = b[4]["accounts"][role]["attempt"]
        assert FUNDS[0] in attempt["expired"] and b[4]["accounts"][role]["signal"] is not None
        assert b[5]["accounts"][role]["attempt"]["signal_date"] == DAYS[4]
