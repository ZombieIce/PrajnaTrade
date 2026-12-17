"""Reviewed public terms only; no prices or private data."""

import pytest

from prajna_core.data.etf_events import session_issue, share_events

DAYS = ["2022-09-01", "2022-09-02", "2022-09-05"]


def test_only_in_scope_terms_known_before_registration():
    event, = share_events(["512100"], DAYS[:2], data_kind="real")
    assert event == {
        "symbol": "512100", "record_date": DAYS[0], "effective_date": DAYS[1], "known_on": "2022-08-24",
        "ratio": "0.36555", "rounding": "ceil", "full_day_halt": True,
        "source": "https://www.sse.com.cn/disclosure/fund/announcement/c/new/2022-08-24/512100_20220824_1_x5QccCZk.pdf",
    }
    assert not share_events(["518880"], DAYS, data_kind="real")
    assert not share_events(["512100"], DAYS[:1], data_kind="real")
    assert not share_events(["512100"], DAYS, data_kind="synthetic")
    event["ratio"] = "1"
    assert share_events(["512100"], DAYS, data_kind="real")[0]["ratio"] == "0.36555"
    assert share_events(["512100"], DAYS[1:], data_kind="real") == [
        {"symbol": "512100", "effective_date": DAYS[1], "reason": "missing_event_evidence"},
    ]


@pytest.mark.parametrize(("opening", "close", "status", "previous", "event", "expected"), [
    (False, False, True, True, None, "confirmed_halt"),
    (False, False, None, True, {"full_day_halt": True}, "confirmed_halt"),
    (False, False, True, False, None, "missing_previous_close"),
    (False, False, False, True, None, "missing_quote"),
    (False, False, None, True, None, "missing_quote"),
    (True, False, True, True, None, "missing_quote"),
    (False, True, True, True, None, "missing_open"),
    (True, True, True, True, None, None),
    (True, True, None, True, None, None),
    (False, False, False, True, {"full_day_halt": True}, "missing_event_evidence"),
    (True, True, True, True, {"full_day_halt": True}, "missing_event_evidence"),
    (True, True, False, True, {"reason": "missing_event_evidence"}, "missing_event_evidence"),
])
def test_only_proven_full_halts_can_carry_a_previous_close(opening, close, status, previous, event, expected):
    assert session_issue(has_open=opening, has_close=close, suspended=status, has_previous=previous,
                         event=event) == expected


@pytest.mark.parametrize("change", [
    {"known_on": DAYS[0]}, {"known_on": DAYS[2]}, {"ratio": "NaN"}, {"ratio": "0"},
    {"source": ""}, {"rounding": "nearest_lot"}, {"full_day_halt": None},
])
def test_unproven_or_retrospective_terms_never_supply_a_ratio(change, monkeypatch):
    event, = share_events(["512100"], DAYS, data_kind="real")
    monkeypatch.setattr("prajna_core.data.etf_events._SHARE_TERMS", ({**event, **change},))
    assert share_events(["512100"], DAYS, data_kind="real") == [
        {"symbol": "512100", "effective_date": DAYS[1], "reason": "missing_event_evidence"},
    ]


def test_duplicate_terms_apply_once_conflicting_or_extra_terms_do_not_propagate():
    from prajna_core.data.etf_events import validated_events

    terms, = share_events(["512100"], DAYS, data_kind="real")
    terms.update(symbol="510000", ratio="2", rounding="floor", full_day_halt=False)
    assert validated_events([terms, dict(terms)], ["510000"], DAYS) == [terms]
    for invalid in ([terms, {**terms, "ratio": "3"}, terms], [{**terms, "future_quote": 5}]):
        assert validated_events(invalid, ["510000"], DAYS) == [
            {"symbol": "510000", "effective_date": DAYS[1], "reason": "missing_event_evidence"},
        ]
