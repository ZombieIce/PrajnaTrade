"""Fixed invented 120-warmup Validation recipe; never market or account access."""

from argparse import Namespace
from copy import deepcopy
from datetime import UTC, datetime
from hashlib import sha256

from prajna_core.data import acquisition
from prajna_core.data.capture_validation import inspect_capture
from prajna_core.data.etf_personal_fixture import (
    FIXTURE_NAME,
    ORIGINAL_TWELVE_121_FIXTURE_NAME,
    TWELVE_FIXTURE_NAME,
    fixture_capture,
    fixture_member_sessions,
    fixture_plan_recipe,
    fixture_sha256,
    fixture_shards,
    fixture_symbols,
    verify_fixture_windows,
)


def test_original_twelve_121_fixed_mixed_exchange_fixture():
    recipe = ORIGINAL_TWELVE_121_FIXTURE_NAME
    members = ("159980", "159981", "159985", "510360", "510880", "511010",
               "511260", "512100", "513300", "513500", "513520", "518880")
    assert fixture_symbols(recipe) == members
    assert fixture_symbols(TWELVE_FIXTURE_NAME) != members
    start, end, symbols = fixture_shards(recipe)[0]
    assert fixture_shards(recipe) == (("2024-01-02", "2024-12-04", members),)
    dates = sorted(fixture_member_sessions(recipe))
    assert len(dates) == 242 and dates[119] == "2024-06-17" and dates[120] == "2024-06-18"
    assert dates[239:] == ["2024-12-02", "2024-12-03", "2024-12-04"]
    fingerprint = fixture_sha256(start, end, recipe=recipe, symbols=symbols)
    raw = fixture_capture(start, end, recipe=recipe, symbols=symbols)
    assert sha256(raw).hexdigest() == fingerprint
    plan = acquisition._plan(Namespace(start=start, end=end, asset="etf", profile="minimal", market=None,
                           symbols=list(members), synthetic_sha256=fingerprint, synthetic_sdk=None,
                           mode="preview"))["plan"]
    assert fixture_plan_recipe(plan) == recipe and verify_fixture_windows(recipe, [plan])
    assert not verify_fixture_windows(recipe, [plan, plan])
    assert plan["codes"] == sorted(("sz." if code.startswith("159") else "sh.") + code for code in members)
    assert fixture_capture(start, end, recipe=recipe,
                           symbols=tuple(code[3:] for code in plan["codes"])) == raw
    for wrong in ({**plan, "data_kind": "real"}, {**plan, "fixture_sha256": "a" * 64}):
        assert fixture_plan_recipe(wrong) is None
    wrong = deepcopy(plan)
    wrong["codes"][-1] = "sh.159985"
    assert fixture_plan_recipe(wrong) is None
    assert sha256(fixture_capture()).hexdigest() == fixture_sha256(recipe=FIXTURE_NAME)
    candidate, coverage, _, cells = inspect_capture(plan, raw, datetime.now(UTC).isoformat())
    assert not coverage.get("quarantined")
    assert {day for day, open_ in candidate["calendar"].items() if open_} == set(dates)
    assert set(candidate["securities"]) == set(members)
    expected = {(code, day) for code in members for day in dates}
    for table in ("daily", "status"):
        assert {(row["symbol"], row["date"]) for row in candidate[table]} == expected
    assert {(cell["symbol"], cell["session"], cell["field"]) for cell in cells
            if cell["historical"]["grade"] == "L1"} == {
                (code, day, field) for code, day in expected for field in ("etf_open", "etf_close", "suspended")}
