"""Synthetic accounting seam: explicitly distinct scope with identical economics."""
import pytest
from test_v2_etf_portfolio import (
    DAYS,
    FUNDS,
    ZERO_COST,
    cell,
    conversion,
    execute,
    halt,
    projection,
)
from test_v2_observed_discovery import MACOS

from prajna_core.data.etf_portfolio import run_portfolio, run_validation_portfolio
from prajna_core.registry.portfolio import preview_portfolio_package


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize(("ratio", "rounding", "new_units", "resumed"), [
    ("2", "floor", 20000, "5"), ("0.36555", "ceil", 3656, "27.35"),
])
def test_validation_inherits_share_conversion_and_halt_without_counting_warmup(ratio, rounding, new_units, resumed):
    days = ["2026-01-27", *DAYS[:4]]
    data = projection(days=days, warmup=1)
    symbol = FUNDS[0]
    data["share_events"] = [conversion(symbol, DAYS, ratio=ratio, rounding=rounding)]
    halt(data, symbol, DAYS[2])
    for field in ("etf_open", "etf_close"):
        cell(data, symbol, DAYS[3], field)["value"] = resumed
    package = preview_portfolio_package("conversion", FUNDS)
    options = {**ZERO_COST, "initial_cash": 400_000}
    discovery = execute(data, package, options=options, include_cash=True)
    held = {**data, "scope": "native_etf_validation_projection_v1", "purpose": "historical_validation"}
    result = run_validation_portfolio(held, package, None, options=options,
                                     score_start=DAYS[0], checkpoint=lambda: None, include_cash=True)
    assert result["scope"] == "validation"
    for key in ("candidate", "benchmark", "buy_hold"):
        ledger = result[key]
        assert ledger == discovery[key]
        assert [row["date"] for row in ledger["equity_curve"]] == DAYS[:4]
        before, event_day = ledger["equity_curve"][1:3]
        assert event_day["shares"][symbol] == new_units
        assert event_day["nav"] == before["nav"]
        assert all(fill["date"] != DAYS[2] for fill in ledger["fills"])
    with pytest.raises(ValueError):
        run_portfolio(held, package, options=options, checkpoint=lambda: None, include_cash=True)
