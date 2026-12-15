"""Same synthetic ETF, same two-session horizon, different quote requirements."""

import json

import pytest
from cli_helpers import repo_root


@pytest.mark.parametrize("name, expected", [
    ("returns", ["warmup", "warmup", .25, "suspended", 0, 1, 0, "stale", -.4, "stale", 1/3]),
    ("momentum", ["warmup", "warmup", .25, "suspended", 0, 1, 0, "stale", -.4, "stale", 1/3]),
    ("reversal", ["warmup", "warmup", -.25, "suspended", 0, -1, 0, "stale", .4, "stale", -1/3]),
    ("trend", ["warmup", "suspended", "suspended", -1/3, 1/3, 0, 0, "stale", "stale", -.2, 1/3]),
    ("breakout", ["warmup", "warmup", "suspended", "suspended", False, False, False,
                  "stale", "stale", "stale", True]),
    ("downside_risk", ["warmup", "warmup", "suspended", "suspended", .353553390593, 0, 0,
                       "stale", "stale", "stale", .235702260396]),
])
def test_etf_endpoint_and_full_windows_recover_on_different_sessions(factor, name, expected):
    sample = (repo_root() / "examples" / "factor-etf-windows-synthetic.json").read_text()
    args = ("expression", "--scope", "builtin", "--factor", "etf_" + name,
            "--parameters", '{"days":2}', "--sample")
    report = factor(*args, sample)
    fixture = json.loads(sample)
    assert report["scope"] == report["data_kind"] == "synthetic"
    assert report["plan"]["history"] == (2 if name == "trend" else 3)
    for row, session, outcome in zip(report["rows"], fixture["sessions"], expected, strict=True):
        assert row["session"] == session
        if isinstance(outcome, str):
            assert row["value"] is None and row["reason"] == outcome
        elif name == "breakout":
            assert row["value"] is outcome and row["reason"] is None
        else:
            assert type(row["value"]) in (int, float)
            assert row["value"] == pytest.approx(outcome) and row["reason"] is None

    # A ledger mark is neither a high nor a zero-price observation.
    fixture["fields"]["etf_close"][1] = 999
    fixture["fields"]["etf_close"][7] = 0
    assert factor(*args, json.dumps(fixture))["rows"] == report["rows"]
