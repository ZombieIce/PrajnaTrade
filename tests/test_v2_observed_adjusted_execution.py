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
