import json
from dataclasses import replace

import pytest

from prajna_core.contracts.shadow import (
    PendingOrder,
    ShadowAlert,
    ShadowFill,
    ShadowPosition,
    ShadowResult,
    ShadowStatusEvidence,
)

SESSION = "2026-01-05"


def result(**overrides):
    fields = {
        "strategy_id": "sample",
        "release_id": "release",
        "scope": "real",
        "data_kind": "replay",
        "as_of_session": None,
        "status_evidence": ShadowStatusEvidence(),
    }
    return ShadowResult(**(fields | overrides))


def test_unstarted_result_preserves_null_accounting_and_requires_provenance():
    payload = json.loads(json.dumps(result().to_json()))
    assert payload["run_status"] == "not_started"
    assert payload["scope"] == "real" and payload["data_kind"] == "replay"
    for field in ("as_of_session", "cash", "positions", "pending_orders", "fills", "nav",
                  "flow_adjusted_return", "drawdown"):
        assert payload[field] is None
    with pytest.raises(ValueError, match="committed session"):
        result(cash=0)
    inputs = {
        "strategy_id": "sample", "release_id": "release", "scope": "real", "data_kind": "replay",
        "as_of_session": None, "status_evidence": ShadowStatusEvidence(),
    }
    for field in ("scope", "data_kind"):
        with pytest.raises(ValueError, match=field):
            result(**{field: None})
        with pytest.raises(TypeError, match=field):
            ShadowResult(**{name: value for name, value in inputs.items() if name != field})


@pytest.mark.parametrize(
    ("evidence", "as_of_session", "expected"),
    [
        (ShadowStatusEvidence(ended=True, lifecycle="retired", blocked=True), None, "ended"),
        (ShadowStatusEvidence(lifecycle="retired", blocked=True), None, "retired"),
        (ShadowStatusEvidence(lifecycle="paused", blocked=True), None, "paused"),
        (ShadowStatusEvidence(blocked=True), None, "blocked"),
        (ShadowStatusEvidence(blocked=True, committed_status="committed"), SESSION, "blocked"),
        (ShadowStatusEvidence(committed_status="committed_with_anomalies"), SESSION,
         "committed_with_anomalies"),
        (ShadowStatusEvidence(committed_status="committed"), SESSION, "committed"),
    ],
)
def test_effective_run_status_uses_trusted_evidence_precedence(evidence, as_of_session, expected):
    assert result(status_evidence=evidence, as_of_session=as_of_session).run_status == expected


def test_replay_outcome_is_not_a_committed_account_status():
    with pytest.raises(ValueError, match="committed_status"):
        ShadowStatusEvidence(committed_status="already_committed")
    with pytest.raises(ValueError, match="as_of_session"):
        result(status_evidence=ShadowStatusEvidence(committed_status="committed"))


def test_pending_weight_does_not_invent_share_quantity_or_order_side():
    order = PendingOrder(
        order_id="order", symbol="510300", signal_date=SESSION, execution_date="2026-01-06",
        submitted_at="2026-01-05T15:01:00+08:00", deadline="2026-01-06T09:30:00+08:00",
        target_weight=0.75,
    )
    payload = result(
        status_evidence=ShadowStatusEvidence(committed_status="committed"),
        as_of_session=SESSION, pending_orders=[order], cash=-1, nav=0,
    ).to_json()
    assert payload["pending_orders"][0]["side"] is None
    assert payload["pending_orders"][0]["quantity"] is None
    assert payload["cash"] == -1
    assert payload["nav"] == 0
    assert payload["drawdown"] is None
    with pytest.raises(ValueError, match="deadline"):
        replace(order, submitted_at=order.deadline)


def test_paused_snapshot_preserves_committed_marks_and_block_alerts():
    evidence = ShadowStatusEvidence(lifecycle="paused", blocked=True, committed_status="committed")
    fill = ShadowFill(
        date=SESSION, order_id="order", symbol="510300", side="buy",
        quantity=100, raw_open=3.2, price=3.21, fee=5, slippage=0.01,
    )
    snapshot = result(
        as_of_session=SESSION, status_evidence=evidence, fills=[fill],
        positions={"510300": ShadowPosition(
            quantity=100, close=None, market_value=320, valuation_price=3.2,
            valuation_basis="carry_forward",
        )},
        alerts=[ShadowAlert(source="scope_pause", session=SESSION, code="data_gap", category="feed")],
    )
    payload = json.loads(json.dumps(snapshot.to_json()))
    assert payload["run_status"] == "paused"
    assert payload["alerts"][0]["code"] == "data_gap"
    assert payload["positions"]["510300"]["close"] is None
    assert payload["positions"]["510300"]["valuation_price"] == 3.2
    with pytest.raises(ValueError, match="Fills"):
        replace(snapshot, fills=[replace(fill, date="2026-01-06")], status_evidence=evidence)
