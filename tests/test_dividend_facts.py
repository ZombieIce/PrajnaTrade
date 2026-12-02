from __future__ import annotations

from datetime import date, timedelta

from prajnatrade.data import ETF_SYMBOLS
from prajnatrade.dividend_facts import for_decision
from prajnatrade.snapshot_baseline import run_discovery_strategy


def _fact(**overrides: object) -> dict:
    fact = {
        "date": "2024-01-02",
        "event_id": "dividend-1",
        "symbol": "600000",
        "stage": "proposal",
        "source": "synthetic-exchange",
        "security_class": "A_share",
        "currency": "HKD",
        "amount": 5.0,
        "amount_unit": "per_10_shares",
        "record_date": None,
        "ex_date": "2024-02-01",
        "pay_date": None,
        "cash_per_share_cny": None,
        "available_at": "2024-01-02T10:00:00+08:00",
        "availability_evidence": "synthetic notice",
    }
    fact.update(overrides)
    return fact


def test_decision_view_preserves_sources_normalizes_units_and_flags_conflicts() -> None:
    facts = [
        _fact(),
        _fact(source="synthetic-fund-site"),
        _fact(source="synthetic-broker", amount=6.0),
        _fact(
            source="synthetic-implementation",
            stage="implementation",
            date="2024-01-04",
            available_at="2024-01-04T15:00:00+08:00",
            currency="CNY",
            amount=2.0,
            amount_unit="per_10_shares",
            record_date="2024-02-05",
            pay_date="2024-02-20",
            cash_per_share_cny=0.2,
        ),
        _fact(
            source="synthetic-filing",
            stage="implementation",
            date="2024-01-04",
            available_at="2024-01-04T15:00:00+08:00",
            currency="CNY",
            amount=2.1,
            amount_unit="per_10_shares",
            record_date="2024-02-05",
            pay_date="2024-02-20",
            cash_per_share_cny=0.21,
        ),
    ]

    before_implementation = for_decision(facts, "2024-01-03T09:30:00+08:00")
    assert len(before_implementation) == 1
    proposal = before_implementation[0]
    assert proposal["event_id"] == "dividend-1"
    assert proposal["stage"] == "proposal"
    assert proposal["conflict_fields"] == ["amount_per_share"]
    assert [entry["source"] for entry in proposal["observations"]] == [
        "synthetic-broker",
        "synthetic-exchange",
        "synthetic-fund-site",
    ]
    assert proposal["observations"][0]["amount_per_share"] == 0.6
    assert proposal["observations"][1]["amount_per_share"] == 0.5
    assert proposal["observations"][1]["currency"] == "HKD"
    assert proposal["observations"][1]["missing_fields"] == ["record_date", "pay_date"]
    assert all(entry["stage"] == "proposal" for entry in proposal["observations"])

    after_implementation = for_decision(facts, "2024-01-05T09:30:00+08:00")
    assert [event["stage"] for event in after_implementation] == [
        "implementation",
        "proposal",
    ]
    assert after_implementation[0]["conflict_fields"] == [
        "amount_per_share",
        "cash_per_share_cny",
    ]
    implementation = next(
        entry for entry in after_implementation[0]["observations"]
        if entry["source"] == "synthetic-implementation"
    )
    assert implementation["amount_per_share"] == 0.2
    assert implementation["currency"] == "CNY"
    assert implementation["cash_per_share_cny"] == 0.2


def test_decision_view_hides_undated_or_unproven_facts() -> None:
    facts = [
        _fact(available_at="2024-01-04T15:00:00+08:00"),
        _fact(
            event_id="future-publication-date",
            date="2024-01-04",
            available_at="2024-01-02T09:00:00+08:00",
        ),
        _fact(event_id="missing-time", available_at=None),
        _fact(event_id="missing-evidence", availability_evidence=None),
    ]

    assert for_decision(facts, "2024-01-03T09:30:00+08:00") == []


def test_discovery_plugin_receives_only_disclosures_known_by_each_signal_cutoff() -> None:
    days = [(date(2024, 1, 2) + timedelta(days=index)).isoformat() for index in range(8)]
    data = {
        "calendar": [{"date": day} for day in days],
        "raw_bars": [],
        "derived": [],
        "corporate_actions": [],
        "dividend_facts": [
            _fact(
                date=days[1],
                available_at=f"{days[1]}T10:00:00+08:00",
                event_id="proposal",
            ),
            _fact(
                date=days[3],
                available_at=f"{days[3]}T10:00:00+08:00",
                event_id="implementation",
                stage="implementation",
                currency="CNY",
                amount=2.0,
                amount_unit="per_10_shares",
                cash_per_share_cny=0.2,
            ),
            _fact(
                date=days[5],
                available_at=f"{days[5]}T10:00:00+08:00",
                event_id="correction",
                stage="correction",
                currency="CNY",
                amount=3.0,
                amount_unit="per_10_shares",
                cash_per_share_cny=0.3,
            ),
        ],
    }
    for day in days:
        for symbol in ETF_SYMBOLS:
            data["raw_bars"].append({
                "date": day,
                "symbol": symbol,
                "open": 10.0,
                "high": 10.0,
                "low": 10.0,
                "close": 10.0,
                "volume": 1000,
                "trading_status": "trading",
            })
            data["derived"].append({
                "date": day,
                "symbol": symbol,
                "value": 10.0,
                "available_at": f"{day}T15:05:00+08:00",
                "availability_evidence": "synthetic close",
            })

    observed: dict[str, list[str]] = {}

    def strategy(history, state):
        observed[history["date"].max()] = [
            f"{event['event_id']}:{event['stage']}"
            for event in state["dividend_facts"]
        ]
        return None

    run_discovery_strategy(
        data,
        "synthetic-snapshot",
        "synthetic-discovery-content",
        strategy,
        signal_window_sessions=1,
    )

    assert observed[days[1]] == ["proposal:proposal"]
    assert observed[days[3]] == ["implementation:implementation", "proposal:proposal"]
    assert observed[days[5]] == [
        "correction:correction",
        "implementation:implementation",
        "proposal:proposal",
    ]
