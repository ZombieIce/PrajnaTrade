"""Fixed registered scopes only. Never accept an external benchmark manifest."""

from datetime import date, timedelta

import pytest

from prajna_core.data import etf_personal_fixture as f


@pytest.mark.parametrize("recipe,amount,days,cut", [
    (f.TWELVE_FIXTURE_NAME, 60, 1267, "2024-10-23"),
    (f.RISK_FIXTURE_NAME, 3, 635, "2025-05-19"),
    (f.FOUR_FIXTURE_NAME, 5, 1052, "2024-10-28"),
])
def test_fixed_calendar_and_unique_source_windows(recipe, amount, days, cut):
    expected = f.fixture_member_sessions(recipe)
    start, end = f.fixture_windows(recipe)[0][0], f.fixture_windows(recipe)[-1][1]
    day, final = date.fromisoformat(start), date.fromisoformat(end)
    independent = []
    while day <= final:
        if day.weekday() < 5:
            independent.append(day.isoformat())
        day += timedelta(days=1)
    assert len(expected) == days and sorted(expected) == independent and independent[-15] == cut
    plans = []
    for first, last, symbols in f.fixture_shards(recipe):
        plans.append({"source": f.FIXTURE_SOURCE, "data_kind": "synthetic", "price_basis": "unadjusted",
                      "profile": "minimal", "asset": "etf", "codes": ["sh." + s for s in symbols],
                      "interval": {"start": first, "end": last},
                      "fixture_sha256": f.fixture_sha256(first, last, recipe=recipe, symbols=symbols)})
    assert len(plans) == amount and f.verify_fixture_windows(recipe, plans)
    assert not f.verify_fixture_windows(recipe, plans[1:])
    assert not f.verify_fixture_windows(recipe, plans[1:] + [plans[-1]])
    for change in ({"fixture_sha256": "0" * 64}, {"interval": plans[-1]["interval"]}, {"data_kind": "real"}):
        assert not f.verify_fixture_windows(recipe, [{**plans[0], **change}, *plans[1:]])
