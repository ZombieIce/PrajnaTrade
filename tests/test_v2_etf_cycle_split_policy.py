"""Prospective ETF splits use the verified session axis, never market outcomes."""

import pytest

from prajna_core.contracts.schema import canonical_json
from prajna_core.data.etf_research_cycle_plan import plan_split

DAYS = ["2023-02-23", "2023-02-24", "2023-02-27", "2023-02-28", "2023-03-01", "2024-02-29"]
FIELDS = {("synthetic", "close")}


def preview(days=DAYS, *, warmup=2, evidence=lambda day, prior: (FIELDS, {}), **options):
    return plan_split(days, FIELDS, warmup=warmup, evidence=evidence, **options)


def test_three_controls_and_default_resolve_to_identical_bytes():
    expected = {"status": "planned", "warmup": DAYS[:2], "development": DAYS[2:4], "validation": DAYS[4:]}
    for policy in ({}, {"discovery_end": "2023-02-28"}, {"holdout_years": 1},
                   {"discovery_percent": 50}, {"discovery_percent": 70}):
        assert canonical_json(preview(**policy)) == canonical_json(expected)


def test_holiday_aligns_backward_not_forward_and_never_probes_past_it():
    calls = []
    def prefix_only(day, prior):
        calls.append(day)
        assert day <= "2023-02-24"
        return FIELDS, {}
    plan = preview(warmup=1, discovery_end="2023-02-26", evidence=prefix_only)
    assert plan["development"] == ["2023-02-24"]
    assert plan["validation"] == DAYS[2:]
    assert calls == DAYS[:2]
    assert preview(warmup=0, discovery_end=DAYS[0])["development"] == DAYS[:1]


def test_unsupported_anchor_never_probes_beyond_explicit_limit():
    def missing(day, prior):
        assert day <= "2023-02-24"
        return set(), {}
    assert preview(warmup=0, discovery_end="2023-02-26", evidence=missing)["status"] == "partial"


def test_ratio_uses_actual_joint_anchor_after_missing_evidence_not_nominal_warmup():
    def late(day, prior):
        return (set() if day == DAYS[0] else FIELDS), {}
    plan = preview(discovery_percent=66, evidence=late)
    assert (plan["warmup"], plan["development"], plan["validation"]) == (DAYS[1:3], DAYS[3:4], DAYS[4:])


@pytest.mark.parametrize("days, options", [
    (DAYS, {"discovery_end": "2022-01-01"}), (DAYS, {"discovery_end": DAYS[1]}),
    (DAYS, {"discovery_percent": 1}), (DAYS, {"holdout_years": 3}),
    (DAYS, {"discovery_end": DAYS[-1]}), (DAYS[:2], {"discovery_percent": 70}),
    ([], {"holdout_years": 1}),
])
def test_short_or_empty_scoring_or_holdout_is_not_reported_as_planned(days, options):
    assert preview(days, **options)["status"] == "partial"


@pytest.mark.parametrize("options", [
    {"discovery_percent": 70.0}, {"discovery_percent": True}, {"discovery_percent": 0},
    {"discovery_percent": 100}, {"holdout_years": True}, {"holdout_years": 0},
    {"discovery_end": "2023-02-29"}, {"holdout_years": 1, "discovery_percent": 70},
])
def test_invalid_or_ambiguous_policy_rejected_before_evidence(options):
    with pytest.raises(ValueError):
        preview(evidence=lambda *_: pytest.fail("unexpected probe"), **options)


@pytest.mark.parametrize("days", [DAYS[::-1], DAYS + [DAYS[-1]], ["20230230"], ["2023-02-29"], [None]])
def test_malformed_calendar_rejected_before_evidence(days):
    with pytest.raises(ValueError):
        preview(days, discovery_percent=70, evidence=lambda *_: pytest.fail("unexpected probe"))


def test_original_frozen_boundary_reused_and_cannot_be_replaced():
    visible, reserved = DAYS[:4], DAYS[4:]
    before = canonical_json([visible, reserved])
    original = preview(visible, warmup=1, inherited_validation=reserved)
    assert original == {"status": "planned", "warmup": visible[:1], "development": visible[1:],
                        "validation": reserved}
    for policy in ({"discovery_end": DAYS[3]}, {"holdout_years": 1}, {"discovery_percent": 70}):
        with pytest.raises(ValueError, match="inherited"):
            preview(visible, warmup=1, inherited_validation=reserved,
                    evidence=lambda *_: pytest.fail("unexpected probe"), **policy)
    assert preview(visible, warmup=1, inherited_validation=reserved) == original
    assert canonical_json([visible, reserved]) == before


@pytest.mark.parametrize(("warmup", "score_count"), [(120, 918), (120, 286)])
def test_reference_freeze_sizes_remain_intact_under_newer_calendar_metadata(warmup, score_count):
    # Weekday-only synthetic calendar, not evidence of any real market session.
    from datetime import date, timedelta

    cutoff = date(2025, 2, 18)
    history = []
    day = cutoff
    while len(history) < warmup + score_count:
        if day.weekday() < 5:
            history.append(day.isoformat())
        day -= timedelta(days=1)
    visible = list(reversed(history))
    reserved = ["2025-02-19", "2025-02-20"]
    document = canonical_json({"visible": visible, "reserved": reserved})
    seen = []
    def checked(day, prior):
        assert day in visible
        seen.append(day)
        return FIELDS, {}
    result = preview(visible, warmup=warmup, inherited_validation=reserved, evidence=checked)
    assert (len(result["warmup"]), len(result["development"]), result["development"][-1]) == (
        warmup, score_count, cutoff.isoformat())
    assert result["validation"] == reserved and seen == visible[:warmup + 1]
    assert canonical_json({"visible": visible, "reserved": reserved}) == document
    with pytest.raises(ValueError, match="boundary"):
        preview(visible + ["2025-02-21"], warmup=warmup, inherited_validation=reserved,
                evidence=lambda *_: pytest.fail("overlapping suffix must not be inspected"))


def test_new_ratio_does_not_probe_unusable_tail_looking_for_an_anchor():
    called = []

    def missing(day, prior):
        called.append(day)
        return set(), {}

    # A 50% share requires at least 2 sessions *after* 2 warmup sessions.
    result = preview(discovery_percent=50, evidence=missing)
    assert result["status"] == "partial"
    assert called == DAYS[:3]
