"""#221: observable synthetic ETF invariants to carry across the #218 migration."""

import json

import pytest
from cli_helpers import repo_root
from test_v2_observed_discovery import MACOS, discover_observed, sync_observed
from test_v2_observed_validation import operator
from test_v2_shadow_account import shadow
from test_v2_shadow_update import DECEMBER, NOVEMBER, november_release, reveal
from test_v2_threshold import A, B, C
from test_v2_threshold import threshold as threshold

pytestmark = [pytest.mark.isolation, MACOS]


@pytest.fixture
def baseline():
    sample = json.loads((repo_root() / "tests/fixtures/issue221-synthetic.json").read_bytes())
    assert sample["scope"] == sample["data_kind"] == "synthetic"
    return sample


def order(attempt):
    return [
        attempt["signal_date"], attempt["date"], attempt["batch_complete"],
        attempt["shares"], attempt["cash"],
    ]


def test_synthetic_monthly_basket_uses_actual_open_lots_not_threshold_signals(threshold, baseline):
    workspace, provider = threshold
    market = provider.market
    market.closes[A, "2026-11-02"] = 10.5  # Exactly 5% is not a crossing.
    market.quotes[A, "2026-11-03"] = {"open": 12, "high": 12}
    market.quotes[C, "2026-11-03"] = {"open": 9, "low": 9}
    snapshot = sync_observed(workspace, provider, "etf_daily")["dev_snapshot_id"]
    _, report = discover_observed(workspace, "etf_daily", snapshot, "monthly", initial_cash=30_000)

    for side in ("candidate", "benchmark"):
        expected = baseline["discovery"][side]
        account = report[side]
        assert [order(a) for a in account["order_attempts"]] == expected["orders"]
        assert account["equity_curve"][-1]["nav"] == expected["final_nav"]


def test_synthetic_receipt_and_partial_rebalance_survive_replay_restart(threshold, baseline):
    workspace, provider = threshold
    cycle, account = november_release(workspace, provider)
    initial = shadow(workspace, "report", *account)
    assert initial["status"] == "not_started" and initial["cycle_id"] == cycle["cycle_id"]
    assert initial["scope"] == initial["data_kind"] == "synthetic" and initial["mode"] == "replay"
    identity = initial["candidate_digest"]
    receipt = initial["validation_receipt_id"]
    validation = operator(workspace, "report", "--receipt", receipt)
    assert validation["candidate_digest"] == identity and validation["status"] == "completed"
    assert validation["data_kind"] == "synthetic" and validation["cycle_id"] == cycle["cycle_id"]
    assert validation["scoring_sessions"] == NOVEMBER[14:]
    for side in ("candidate", "benchmark"):
        assert [row["nav"] for row in validation[side]["equity_curve"]] == [30_000] * 7
    use, = operator(workspace, "history", "--candidate", identity)["uses"]
    assert use["validation_receipt_id"] == receipt and use["variant"] == "pct5"

    market = provider.market
    for day in DECEMBER[:3]:
        reveal(market, day)
    market.closes[A, "2026-12-02"] = 10.5
    market.closes[A, "2026-12-03"] = 11
    args = ("update", *account, "--sync", "--through")
    pending = shadow(workspace, *args, "2026-12-03", env=provider.env())
    assert pending["advanced"] == DECEMBER[:3]
    assert pending["pending_intents"]["candidate"]["cycle"] == "2026-12-03"

    for day in DECEMBER[3:]:
        reveal(market, day)
    market.closes[A, "2026-12-04"] = 12
    market.quotes[B, "2026-12-04"] = None
    market.quotes[C, "2026-12-07"] = {"open": 10.2, "high": 10.2}
    resumed = shadow(workspace, *args, "2026-12-11", env=provider.env())
    assert resumed["advanced"] == DECEMBER[3:]
    duplicate = shadow(workspace, *args, "2026-12-11", env=provider.env())
    assert not duplicate["advanced"] and duplicate["ledger_digest"] == resumed["ledger_digest"]
    report = shadow(workspace, "report", *account)
    assert report["validation_receipt_id"] == receipt and report["candidate_digest"] == identity
    assert [d["date"] for d in report["days"]] == DECEMBER
    for side in ("candidate", "benchmark"):
        expected = baseline["replay"][side]
        rows = [d[side] for d in report["days"]]
        assert [row["equity"]["nav"] for row in rows] == expected["nav"]
        assert [order(row["attempt"]) for row in rows if row["attempt"]] == expected["orders"]
    failed, completed = [d["candidate"] for d in report["days"][3:5]]
    assert failed["attempt"]["expired"] == {B: "missing_observed_bar"}
    assert failed["strategy_state"]["reference_date"] == "2026-12-01"
    assert failed["strategy_state"]["reference_prices"] == {A: 10, B: 10, C: 10}
    assert completed["strategy_state"]["reference_date"] == "2026-12-07"
    assert completed["strategy_state"]["reference_prices"] == {A: 10, B: 10, C: 10.2}
