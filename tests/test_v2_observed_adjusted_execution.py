"""Observed exploratory returns use the evidence at the actual holding endpoint."""

import json

import pytest
from test_v2_observed_discovery import (
    DAYS,
    ETF,
    MACOS,
    SSE,
    discover_observed,
    sync_observed,
)
from test_v2_observed_discovery import (
    observed_discovery as observed_fixture,
)

observed_discovery = observed_fixture


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("post_sale_close", (9, 10, 11))
def test_retrospective_return_stops_at_the_sale_open(observed_discovery, monkeypatch, post_sale_close):
    workspace, provider = observed_discovery
    package = workspace / "PrajnaStrategies/single"
    buy_day, sale_day = DAYS[1:3]
    (package / "strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        f"    targets = {{{SSE!r}: 1.0}} if context.signal_date == {DAYS[0]!r} else (\n"
        f"        {{'CASH': 1.0}} if context.signal_date == {buy_day!r} else None)\n"
        "    return TargetAllocationIntent(weights=targets), state\n"
    )
    original_factors = provider.market.factor_response

    def factors(code, kind):
        if code != f"sh{SSE}":
            return original_factors(code, kind)
        payload = {"total": 2, "data": [
            {"d": sale_day, "f": "1.1111111111111112"},
            {"d": "1900-01-01", "f": "1"},
        ]}
        return f"var {code}{kind}={json.dumps(payload)};".encode()

    monkeypatch.setattr(provider.market, "factor_response", factors)
    provider.market.quotes[SSE, buy_day] = {"open": 10}
    provider.market.closes[SSE, sale_day] = post_sale_close
    provider.market.quotes[SSE, sale_day] = {"open": 9, "low": 9}
    sync = sync_observed(workspace, provider, "single")
    _, report = discover_observed(workspace, "single", sync["dev_snapshot_id"], "sale-open")
    result = report["candidate"]
    assert [(f["side"], f["quantity"], f["raw_open"]) for f in result["fills"]] == [
        ("buy", 1_000, 10), ("sell", 1_000, 9),
    ]
    assert result["equity_curve"][2]["cash"] == 9_000
    assert result["equity_curve"][2]["shares"][SSE] == 0
    assert result["metrics"]["raw_price_return"] == pytest.approx(-0.1)
    # The adjusted opening level is 10, so the held-state adjustment bridges
    # the raw price decline only up to the sale. Subsequent prices belong to
    # the market, not this exited position, and no fictional cash is credited.
    assert result["metrics"]["complete_interval"] is True
    assert result["metrics"]["total_return"] == pytest.approx(0)


@pytest.mark.isolation
@MACOS
def test_retrospective_purchase_starts_at_its_affine_adjusted_open(observed_discovery, monkeypatch):
    workspace, provider = observed_discovery
    package = workspace / "PrajnaStrategies/single"
    buy_day = DAYS[1]
    (package / "strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        f"    weights = {{{ETF!r}: 1.0}} if context.signal_date == {DAYS[0]!r} else None\n"
        "    return TargetAllocationIntent(weights=weights), state\n"
    )
    original_factors = provider.market.factor_response

    def factors(code, kind):
        if code != f"sh{ETF}":
            return original_factors(code, kind)
        payload = {"total": 2, "data": [
            {"d": buy_day, "f": "1", "s": "1.5", "u": "2"},
            {"d": "1900-01-01", "f": "1", "s": "1", "u": "0"},
        ]}
        return f"var {code}{kind}={json.dumps(payload)};".encode()

    monkeypatch.setattr(provider.market, "factor_response", factors)
    for day in DAYS[1:]:
        provider.market.closes[ETF, day] = 11
        provider.market.quotes[ETF, day] = {"open": 10, "low": 10}
    sync = sync_observed(workspace, provider, "single")
    _, report = discover_observed(workspace, "single", sync["dev_snapshot_id"], "purchase-open")
    result = report["candidate"]
    assert [(f["side"], f["quantity"], f["raw_open"]) for f in result["fills"]] == [("buy", 1_000, 10)]
    assert result["equity_curve"][1]["cash"] == 0
    assert result["metrics"]["raw_price_return"] == pytest.approx(0.1)
    # Using the same day's affine terms, the purchased holding grew from
    # adjusted levels 18 to 19.5 (8 1/3%), not from yesterday's level of 10.
    assert result["metrics"]["total_return"] == pytest.approx(1 / 12)


def _stock_holding_path(workspace, provider, monkeypatch, middle_close, *, partial_sale=False, fees=None):
    package = workspace / "PrajnaStrategies/single"
    adjustment_day = DAYS[2]
    (package / "strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        f"    if context.signal_date == {DAYS[0]!r}:\n"
        f"        return TargetAllocationIntent(weights={{{SSE!r}: 1.0}}), state\n"
        f"    if {partial_sale!r} and context.signal_date == {adjustment_day!r}:\n"
        f"        order = {{{SSE!r}: {{'purpose': 'core', 'side': 'sell', 'amount': 3000}}}}\n"
        "        return TargetAllocationIntent(purpose_orders=order), state\n"
        "    return TargetAllocationIntent(), state\n"
    )
    original_factors = provider.market.factor_response

    def factors(code, kind):
        if code != f"sh{SSE}":
            return original_factors(code, kind)
        payload = {"total": 2, "data": [
            {"d": adjustment_day, "f": "2"},
            {"d": "1900-01-01", "f": "1"},
        ]}
        return f"var {code}{kind}={json.dumps(payload)};".encode()

    monkeypatch.setattr(provider.market, "factor_response", factors)
    provider.market.quotes[SSE, DAYS[1]] = {"open": 10}
    provider.market.closes[SSE, adjustment_day] = middle_close
    for day in DAYS[3:]:
        provider.market.closes[SSE, day] = 7 if partial_sale else 6
    if partial_sale:
        provider.market.quotes[SSE, DAYS[3]] = {"open": 6, "low": 6}
    sync = sync_observed(workspace, provider, "single")
    _, report = discover_observed(
        workspace, "single", sync["dev_snapshot_id"], "holding-path",
        initial_cash=10_000 if fees is None else 10_020, trading_cost_policy=fees,
    )
    return report["candidate"]


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("middle_close", (5, 6))
def test_retrospective_hold_return_depends_on_endpoints_not_intermediate_raw_close(
    observed_discovery, monkeypatch, middle_close,
):
    result = _stock_holding_path(*observed_discovery, monkeypatch, middle_close)
    fill, = result["fills"]
    assert (fill["side"], fill["quantity"], fill["raw_open"]) == ("buy", 1_000, 10)
    assert result["equity_curve"][-1]["nav"] == 6_000
    assert result["equity_curve"][-1]["cash"] == 0
    # 1,000 adjusted units bought at 10 and held through a period ending at
    # adjusted close 12 are worth 12,000 regardless of intermediate marks.
    assert result["metrics"]["complete_interval"] is True
    assert result["equity_curve"][-1]["retrospective_nav"] == pytest.approx(12_000)
    assert result["metrics"]["total_return"] == pytest.approx(0.20)


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("with_fees", (False, True))
def test_retrospective_partial_sale_keeps_remaining_adjusted_units(observed_discovery, monkeypatch, with_fees):
    fees = {"version": "dated-trading-cost-v1", "schedule": [{
        "effective_from": "2000-01-01", "policy_id": "synthetic-observed",
        "minimum_commission": 5, "commission_rate": 0, "transfer_fee_rate": 0,
        "buy_tax_rate": 0, "sell_tax_rate": 0,
    }]} if with_fees else None
    result = _stock_holding_path(*observed_discovery, monkeypatch, 5, partial_sale=True, fees=fees)
    assert [(f["side"], f["quantity"], f["raw_open"]) for f in result["fills"]] == [
        ("buy", 1_000, 10), ("sell", 500, 6),
    ]
    assert [f["fee"] for f in result["fills"]] == ([5, 5] if with_fees else [0, 0])
    point = result["equity_curve"][-1]
    assert point["cash"] == (3_010 if with_fees else 3_000)
    assert point["shares"][SSE] == 500
    assert point["nav"] == (6_510 if with_fees else 6_500)
    # The disposed half realizes 6,000 at adjusted open 12; the retained half
    # is worth 7,000 at adjusted close 14. Native cash includes each fee once.
    assert point["retrospective_nav"] == pytest.approx(13_010 if with_fees else 13_000)
    assert result["metrics"]["total_return"] == pytest.approx(13_010 / 10_020 - 1 if with_fees else 0.30)
