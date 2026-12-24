"""Read-boundary planning, before any source object is opened."""

from copy import deepcopy

import pytest

from prajna_core.data.etf_shadow_fixture import FIXTURE_RECIPES, fixture_metadata
from prajna_core.data.etf_shadow_replay_scope import replay_prefix


def identity(source):
    return {
        "scope": "named_synthetic_shadow_account_v1", "data_kind": "synthetic", "mode": "replay",
        "clock": source["clock"], "warmup_sessions": 6,
        "validation_scoring_sessions": ["2024-03-12", "2024-03-13"],
        "account_roles": {role: {"members": source["symbols"]} for role in ("candidate", "benchmark", "buy_hold")},
    }


def test_only_actual_prefix_after_independent_warmup_is_selected():
    source = fixture_metadata(FIXTURE_RECIPES[0])
    account = identity(source)
    warmup, days = replay_prefix(source, account, ())
    assert warmup == source["calendar"][:6] and days == ["2025-03-28"]
    _, next_days = replay_prefix(source, account, tuple(days))
    assert next_days == ["2025-03-28", "2025-03-31"]
    _, after_month = replay_prefix(source, account, tuple(next_days))
    assert after_month == ["2025-03-28", "2025-03-31", "2025-04-01"]


@pytest.mark.parametrize("field,value", [
    ("data_kind", "real"), ("mode", "forward"), ("scope", "historical_validation"),
    ("clock", {"signal_cutoff": "15:32", "signal_timezone": "Asia/Shanghai"}),
    ("warmup_sessions", -1), ("warmup_sessions", True), ("warmup_sessions", 16),
    ("validation_scoring_sessions", ["2025-03-20"]),
    ("validation_scoring_sessions", ["2025-06-12"]),
    ("validation_scoring_sessions", ["2024-03-13", "2024-03-12"]),
])
def test_wrong_scope_or_protected_dates_are_rejected_before_payload(field, value):
    source = fixture_metadata(FIXTURE_RECIPES[0])
    account = identity(source)
    account[field] = value
    with pytest.raises(ValueError):
        replay_prefix(source, account, ())


def test_mismatched_member_or_stale_or_exhausted_prefix_stays_blocked():
    source = fixture_metadata(FIXTURE_RECIPES[0])
    account = identity(source)
    wrong = deepcopy(account)
    wrong["account_roles"]["candidate"]["members"] = source["symbols"][1:]
    for changed, days in ((wrong, ()), (account, ("2025-03-31",)), (account, tuple(source["calendar"][6:]))):
        with pytest.raises(ValueError):
            replay_prefix(source, changed, days)
