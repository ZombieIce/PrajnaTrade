"""Private BaoStock scope is a product rule; these packages are entirely invented."""

import json

import pytest
from cli_helpers import repo_root

from prajna_core.data.daily_package import daily_units, decode_daily


@pytest.mark.parametrize(("fault", "message"), [
    ("source", "native personal BaoStock"), ("license", "native personal BaoStock"),
    ("synthetic", "native personal BaoStock"), ("mixed", "native personal BaoStock"),
    ("stock", "native personal BaoStock"), ("units", "exact catalog units"),
    ("adjusted", "price_basis=unadjusted"), ("scope", "Missing license"),
    ("unknown_policy", "precision policies"), ("wrong_warning", "exact daily observations"),
])
def test_warning_never_widens_invalid_package(fault, message):
    envelope = json.loads((repo_root() / "examples/minimal-etf-synthetic.json").read_text())
    envelope["source"], envelope["data_kind"] = "baostock-public-daily", "real"
    envelope["license"]["reference"] = "baostock-personal-daily-v1"
    warning = {"symbol": "511260", "session": envelope["daily"][0]["date"],
               "fields": ["amount", "volume", "low", "high"], "reason": "baostock_etf_amount_precision_v2"}
    if fault == "source":
        envelope["source"] = "operator-file"
    elif fault == "license":
        envelope["license"]["reference"] = "different-reference"
    elif fault == "synthetic":
        envelope["data_kind"] = "synthetic"
    elif fault in {"mixed", "stock"}:
        stock = dict(envelope["securities"]["511260"], security_type="stock", board="main")
        if fault == "stock":
            envelope["securities"].clear()
        envelope["securities"]["600000"] = stock
        envelope["units"] = daily_units({s["security_type"] for s in envelope["securities"].values()})
    elif fault == "units":
        envelope["units"]["etf_volume"] = "lots"
    elif fault == "adjusted":
        envelope["price_basis"] = "adjusted"
    elif fault == "scope":
        envelope["license"]["scope"] = "zero_retention"
    elif fault == "unknown_policy":
        warning["reason"] = "ignored"
    with pytest.raises(ValueError, match=message):
        decode_daily(json.dumps(envelope).encode(), precision_warnings=[warning])


@pytest.mark.parametrize(("symbol", "extra", "legacy_allowed"), [
    ("511260", None, True), ("515080", None, False), ("511260", "515080", False),
])
def test_legacy_precision_stays_bound_to_its_original_envelope(symbol, extra, legacy_allowed):
    """Use identical bytes for both policy tags. Membership of an unquoted security matters to v1."""
    envelope = json.loads((repo_root() / "examples/minimal-etf-synthetic.json").read_text())
    envelope.update(source="baostock-public-daily", data_kind="real")
    envelope["license"]["reference"] = "baostock-personal-daily-v1"
    identity = envelope["securities"]["511260"]
    envelope["securities"] = {symbol: identity}
    if extra:
        envelope["securities"][extra] = identity
    row = dict(envelope["daily"][0], symbol=symbol, open="2.0005", low="2.0005", high="2.0005",
               close="2.0005", volume=1000, amount="2000.000")
    envelope["daily"] = [row]
    envelope["status"] = [dict(envelope["status"][0], symbol=symbol)]
    raw = json.dumps(envelope).encode()
    warning = {"symbol": symbol, "session": row["date"], "fields": ["amount", "volume", "low", "high"],
               "reason": "baostock_etf_amount_precision_v2"}
    assert decode_daily(raw, precision_warnings=[warning])[1]["daily"] == [row]
    legacy = dict(warning, reason="baostock_etf_whole_yuan_rounding")
    if legacy_allowed:
        assert decode_daily(raw, precision_warnings=[legacy])[1]["daily"] == [row]
    else:
        with pytest.raises(ValueError, match="legacy ETF precision"):
            decode_daily(raw, precision_warnings=[legacy])
    with pytest.raises(ValueError, match="mixed ETF precision"):
        decode_daily(raw, precision_warnings=[warning, legacy])
