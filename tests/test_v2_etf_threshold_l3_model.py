"""Invented wire-shaped inputs verify the L3 rules without any market source."""

from copy import deepcopy

import pytest

from prajna_core.data.etf_threshold_model import assumed_daily_cell, modeled_open

DAY = "2024-04-29"


def invented(field="etf_open", clock="09:30:00", value="10", **changes):
    return {
        "field": field, "value": value, "grade": "L3", "reason": "daily_price_exploration_assumption",
        "unit": "flag" if field == "suspended" else "CNY/unit",
        "state": "observed", "revision": None, "replaces": None,
        "effective_at": f"{DAY}T{clock}+08:00", "source": "baostock-public-daily",
        "release": {"kind": "exploratory_assumption", "lower": None, "upper": None,
                    "precision": "unknown", "basis": "daily_bar_after_close_for_exploration"},
        **changes,
    }


def test_unknown_open_status_does_not_require_invented_evidence():
    opening = invented()
    assert assumed_daily_cell(opening) and opening["release"]["upper"] is None
    assert modeled_open(opening, None, DAY) is None
    eod = invented("suspended", "15:00:00", value=False)
    assert modeled_open(opening, eod, DAY) is None
    assert modeled_open(opening, {**eod, "value": True}, DAY) == "known_suspended_or_conflicting_daily_quote"
    assert modeled_open({**opening, "effective_at": DAY + "T01:30:00Z"}, eod, DAY) is None


@pytest.mark.parametrize("opening", [
    None,
    invented(clock="09:29:59"),
    invented(clock="09:30:00.000001"),
    invented(effective_at="2024-04-28T09:30:00+08:00"),
    invented(reason="untraded_placeholder", grade=None),
    invented(reason="known_after_cutoff", grade="L4"),
    invented(source="unverified_vendor"),
    invented("etf_close"),
    invented(unit="CNY/lot"),
    invented(state="corrected", revision="retrospective_change"),
])
def test_missing_uncertain_late_or_conflicting_open_never_supplied_as_proxy(opening):
    eod = invented("suspended", "15:00:00", value=False)
    assert modeled_open(opening, eod, DAY) == "reported_open_missing_or_not_admitted"


def test_grade_alone_cannot_forge_ordinary_daily_assumption():
    opening = deepcopy(invented())
    opening["release"]["upper"] = DAY + "T09:30:00+08:00"
    assert not assumed_daily_cell(opening)
