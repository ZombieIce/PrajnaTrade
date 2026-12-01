from __future__ import annotations

from typing import Any

import pytest

from prajnatrade.discovery_compare import assess_discovery, compare_discovery


def discovery_subject(identity: dict[str, str]) -> dict[str, Any]:
    dates = ["2024-01-02", "2024-01-03", "2024-01-04"]

    def run(navs: list[float], total_return: float) -> dict[str, Any]:
        return {
            "snapshot_id": "snapshot-a",
            "partition_content_hash": "partition-a",
            "start_date": dates[0],
            "end_date": dates[-1],
            "initial_cash": 1000.0,
            "equity_curve": [
                {"date": day, "nav": nav} for day, nav in zip(dates, navs, strict=True)
            ],
            "metrics": {
                "total_return": total_return,
                "ending_equity": navs[-1],
                "max_drawdown": 0.0,
                "sessions": 3,
                "valued_sessions": 3,
                "valuation_gaps": 0,
            },
        }

    return {
        **identity,
        "scope": "synthetic",
        "snapshot_id": "snapshot-a",
        "partition_content_hash": "partition-a",
        "interval": [dates[0], dates[-1]],
        "calendar": dates,
        "costs": {
            "initial_cash": 1000.0,
            "transaction_cost_bps": 5.0,
            "slippage_bps": 0.0,
        },
        "execution_rules": {"version": "next-open-v1"},
        "candidate": run([1000.0, 1050.0, 1100.0], 0.1),
        "baseline": run([1000.0, 1025.0, 1050.0], 0.05),
    }


def test_comparison_accepts_release_and_experiment_subjects() -> None:
    release = discovery_subject({"release_id": "release-a"})
    experiment = discovery_subject({"experiment_id": "experiment-b"})

    comparison = compare_discovery([release, experiment])[0]

    assert comparison["versions"] == ["release-a", "experiment-b"]
    assert comparison["comparable"] is True
    assert comparison["candidate_delta"]["total_return"] == pytest.approx(0.0)


def test_cost_mismatch_preserves_each_version_own_baseline_excess() -> None:
    standard = discovery_subject({"subject_id": "standard"})
    stressed = discovery_subject({"experiment_id": "stressed"})
    stressed["costs"].update(transaction_cost_bps=20.0, slippage_bps=10.0)
    stressed["candidate"]["metrics"].update(total_return=0.02, ending_equity=1020.0)
    stressed["candidate"]["equity_curve"][1]["nav"] = 1010.0
    stressed["candidate"]["equity_curve"][-1]["nav"] = 1020.0
    stressed["baseline"]["metrics"].update(
        total_return=-0.01, ending_equity=990.0, max_drawdown=-0.01,
    )
    stressed["baseline"]["equity_curve"][1]["nav"] = 995.0
    stressed["baseline"]["equity_curve"][-1]["nav"] = 990.0

    comparison = compare_discovery([standard, stressed])[0]

    assert comparison["comparable"] is False
    assert comparison["reason"] == "COST_MISMATCH"
    assert comparison["candidate_delta"] is None
    assert comparison["candidate_vs_baseline"] is None
    assert comparison["per_version"]["standard"]["vs_baseline"]["total_return"] == pytest.approx(0.05)
    assert comparison["per_version"]["stressed"]["vs_baseline"]["total_return"] == pytest.approx(0.03)
    assert comparison["per_version"]["stressed"]["vs_baseline"]["ending_equity"] == pytest.approx(30.0)
    for entry in comparison["per_version"].values():
        assert entry["baseline_status"] == "verified"
        assert any("cost" in warning.lower() and "version" in warning.lower()
                   for warning in entry["basis_warnings"])


def test_complete_frozen_basis_marks_a_baseline_verified_for_strict_ranking() -> None:
    subjects = [
        discovery_subject({"experiment_id": "experiment-a"}),
        discovery_subject({"experiment_id": "experiment-b"}),
    ]

    comparison = compare_discovery(subjects)[0]
    entry = comparison["per_version"]["experiment-a"]

    assert entry["baseline_status"] == "verified"
    assert entry["unverified_dimensions"] == []
    assert entry["basis_warnings"] == []
    assert entry["strict_ranking_eligible"] is True


def test_legacy_baseline_discloses_missing_evidence_without_losing_official_excess() -> None:
    legacy = discovery_subject({"release_id": "legacy"})
    reference = discovery_subject({"release_id": "reference"})
    legacy.pop("calendar")
    for run in (legacy["candidate"], legacy["baseline"]):
        run.pop("equity_curve")
    legacy["baseline"].pop("snapshot_id")
    legacy["baseline"].pop("partition_content_hash")

    comparison = compare_discovery([legacy, reference])[0]
    entry = comparison["per_version"]["legacy"]

    assert comparison["comparable"] is True
    assert comparison["candidate_vs_baseline"]["legacy"]["total_return"] == pytest.approx(0.05)
    assert entry["baseline_status"] == "limited_evidence"
    assert set(entry["unverified_dimensions"]) >= {
        "snapshot_id", "partition_content_hash", "calendar",
        "candidate.valuation_dates", "baseline.valuation_dates",
    }
    assert all(
        dimension in " ".join(entry["basis_warnings"])
        for dimension in entry["unverified_dimensions"]
    )
    assert entry["strict_ranking_eligible"] is False
    assert entry["vs_baseline"]["total_return"] == pytest.approx(0.05)


@pytest.mark.parametrize("dimension", ["snapshot_id", "partition_content_hash"])
def test_one_conflicting_baseline_does_not_hide_the_other_versions_excess(
    dimension: str,
) -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    invalid["baseline"][dimension] = "different"

    comparison = compare_discovery([invalid, valid])[0]
    invalid_entry = comparison["per_version"]["invalid"]
    valid_entry = comparison["per_version"]["valid"]

    assert comparison["comparable"] is False
    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert comparison["candidate_delta"] is None
    assert comparison["candidate_vs_baseline"] is None
    assert invalid_entry["baseline_status"] == "conflict"
    assert invalid_entry["vs_baseline"] is None
    assert any(dimension in warning for warning in invalid_entry["basis_warnings"])
    assert valid_entry["baseline_status"] == "verified"
    assert valid_entry["vs_baseline"]["total_return"] == pytest.approx(0.05)
    assert any("partner" in warning.lower() for warning in valid_entry["basis_warnings"])


@pytest.mark.parametrize("evidence", ["curve", "valid_dates"])
def test_different_valuation_dates_preserve_metrics_with_sufficient_coverage(
    evidence: str,
) -> None:
    subject = discovery_subject({"experiment_id": "subject"})
    valid = discovery_subject({"experiment_id": "valid"})
    subject["candidate"]["equity_curve"][0]["nav"] = None
    subject["baseline"]["equity_curve"][1]["nav"] = None
    for run in (subject["candidate"], subject["baseline"]):
        run["metrics"].update(valuation_gaps=1, valued_sessions=2, max_drawdown=None)
        if evidence == "valid_dates":
            run["valid_valuation_dates"] = [
                point["date"] for point in run.pop("equity_curve") if point["nav"] is not None
            ]

    comparison = compare_discovery([subject, valid])[0]
    entry = comparison["per_version"]["subject"]

    assert comparison["comparable"] is True
    assert entry["baseline_status"] == "verified"
    assert entry["vs_baseline"]["total_return"] == pytest.approx(0.05)
    assert entry["vs_baseline"]["ending_equity"] == pytest.approx(50.0)
    assert "max_drawdown" not in entry["vs_baseline"]


@pytest.mark.parametrize(
    ("dimension", "warning"),
    [
        ("snapshot_id", "snapshot_id"),
        ("partition_content_hash", "partition_content_hash"),
        ("interval", "interval"),
        ("valuation_dates", "valuation_dates"),
    ],
)
def test_different_valuation_dates_do_not_hide_explicit_conflicts(
    dimension: str, warning: str,
) -> None:
    subject = discovery_subject({"experiment_id": "invalid"})
    subject["candidate"]["equity_curve"][0]["nav"] = None
    subject["baseline"]["equity_curve"][1]["nav"] = None
    for run in (subject["candidate"], subject["baseline"]):
        run["metrics"].update(valuation_gaps=1, valued_sessions=2, max_drawdown=None)
    if dimension == "interval":
        subject["baseline"]["start_date"] = "2024-01-03"
    elif dimension == "valuation_dates":
        subject["baseline"]["valid_valuation_dates"] = ["2024-01-03", "2024-01-04"]
    else:
        subject["baseline"][dimension] = "different"

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any(warning in message for message in entry["basis_warnings"])


@pytest.mark.parametrize("evidence", ["curve", "valid_dates"])
def test_different_gap_counts_allow_the_same_valid_valuation_dates(evidence: str) -> None:
    subject = discovery_subject({"experiment_id": "different-gaps"})
    reference = discovery_subject({"experiment_id": "reference"})
    subject["calendar"] = [{"date": day} for day in subject["calendar"]]
    for run, gap_count in ((subject["candidate"], 1), (subject["baseline"], 3)):
        if evidence == "curve":
            run["equity_curve"][1]["nav"] = None
        else:
            run.pop("equity_curve")
            run["valid_valuation_dates"] = ["2024-01-02", "2024-01-04"]
        run["metrics"].update(
            valuation_gaps=gap_count, valued_sessions=2, max_drawdown=None,
        )

    comparison = compare_discovery([subject, reference])[0]
    entry = comparison["per_version"]["different-gaps"]

    assert comparison["comparable"] is True
    assert entry["baseline_status"] == "verified"
    assert entry["vs_baseline"]["total_return"] == pytest.approx(0.05)
    assert "max_drawdown" not in entry["vs_baseline"]


def test_equally_missing_curve_session_conflicts_with_frozen_calendar() -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    for run in (invalid["candidate"], invalid["baseline"]):
        run["equity_curve"].pop(1)

    comparison = compare_discovery([invalid, valid])[0]
    entry = comparison["per_version"]["invalid"]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("calendar" in warning for warning in entry["basis_warnings"])


@pytest.mark.parametrize(
    ("missing_index", "metric"),
    [(1, "max_drawdown"), (2, "total_return"), (2, "ending_equity")],
)
def test_reported_metric_requires_its_valuation_coverage(
    missing_index: int, metric: str,
) -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    for run in (invalid["candidate"], invalid["baseline"]):
        run["equity_curve"][missing_index]["nav"] = None
        run["metrics"].update(valuation_gaps=1, valued_sessions=2)
        if missing_index == 2:
            run["metrics"]["max_drawdown"] = None
            other_end_metric = "ending_equity" if metric == "total_return" else "total_return"
            run["metrics"][other_end_metric] = None

    comparison = compare_discovery([invalid, valid])[0]
    entry = comparison["per_version"]["invalid"]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any(metric in warning for warning in entry["basis_warnings"])


@pytest.mark.parametrize(
    "cost", ["initial_cash", "transaction_cost_bps", "slippage_bps"],
)
def test_recorded_baseline_cost_conflict_suppresses_only_its_excess(cost: str) -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    invalid["baseline"]["costs"] = dict(invalid["costs"])
    invalid["baseline"]["costs"][cost] += 1

    comparison = compare_discovery([invalid, valid])[0]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert comparison["per_version"]["invalid"]["baseline_status"] == "conflict"
    assert comparison["per_version"]["invalid"]["vs_baseline"] is None
    assert comparison["per_version"]["valid"]["vs_baseline"]["total_return"] == pytest.approx(0.05)


@pytest.mark.parametrize("dimension", ["interval", "execution_rules"])
def test_runs_cannot_contradict_their_frozen_subject_basis(dimension: str) -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    if dimension == "interval":
        invalid["interval"] = ["2024-01-03", "2024-01-04"]
    else:
        invalid["baseline"]["execution_rules"] = {"version": "different"}

    comparison = compare_discovery([invalid, valid])[0]
    entry = comparison["per_version"]["invalid"]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any(dimension in warning for warning in entry["basis_warnings"])


def test_available_sharpe_and_turnover_are_included_in_each_version_excess() -> None:
    standard = discovery_subject({"experiment_id": "standard"})
    stressed = discovery_subject({"experiment_id": "stressed"})
    stressed["costs"]["transaction_cost_bps"] = 20.0
    standard["candidate"]["metrics"].update(sharpe=1.4, turnover=0.4)
    standard["baseline"]["metrics"].update(sharpe=0.9, turnover=0.3)

    comparison = compare_discovery([standard, stressed])[0]
    excess = comparison["per_version"]["standard"]["vs_baseline"]

    assert comparison["reason"] == "COST_MISMATCH"
    assert excess["sharpe"] == pytest.approx(0.5)
    assert excess["turnover"] == pytest.approx(0.1)


def test_sharpe_excess_requires_two_adjacent_valued_returns() -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    for run in (invalid["candidate"], invalid["baseline"]):
        run["equity_curve"][1]["nav"] = None
        run["metrics"].update(
            max_drawdown=None, sharpe=1.0, valuation_gaps=1, valued_sessions=2,
        )

    comparison = compare_discovery([invalid, valid])[0]
    entry = comparison["per_version"]["invalid"]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert entry["vs_baseline"] is None
    assert any("sharpe" in warning for warning in entry["basis_warnings"])


@pytest.mark.parametrize("evidence", ["curve", "valid_dates", "dates_without_calendar"])
def test_different_sharpe_return_windows_limit_only_the_sharpe_excess(
    evidence: str,
) -> None:
    subject = discovery_subject({"experiment_id": "different-windows"})
    dates = [f"2024-01-0{day}" for day in range(2, 8)]
    subject["interval"] = [dates[0], dates[-1]]
    subject["calendar"] = dates
    for run, missing in ((subject["candidate"], 3), (subject["baseline"], 1)):
        run["start_date"], run["end_date"] = dates[0], dates[-1]
        run["equity_curve"] = [
            {"date": day, "nav": None if index == missing else 1000.0 + index * 10}
            for index, day in enumerate(dates)
        ]
        run["metrics"].update(
            sessions=6, valued_sessions=5, valuation_gaps=1, max_drawdown=None,
            sharpe=1.2, turnover=0.4,
        )
        run["equity_curve"][-1]["nav"] = run["metrics"]["ending_equity"]
        if evidence != "curve":
            run["valid_valuation_dates"] = [
                point["date"] for point in run.pop("equity_curve") if point["nav"] is not None
            ]
    if evidence == "dates_without_calendar":
        subject.pop("calendar")
    subject["baseline"]["metrics"]["turnover"] = 0.3

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "limited_evidence"
    assert "sharpe coverage" in entry["unverified_dimensions"]
    assert any("sharpe coverage" in warning for warning in entry["basis_warnings"])
    assert entry["strict_ranking_eligible"] is False
    assert entry["vs_baseline"]["total_return"] == pytest.approx(0.05)
    assert entry["vs_baseline"]["ending_equity"] == pytest.approx(50.0)
    assert entry["vs_baseline"]["turnover"] == pytest.approx(0.1)
    assert "sharpe" not in entry["vs_baseline"]


def test_missing_baseline_sharpe_with_different_windows_limits_strict_ranking() -> None:
    subject = discovery_subject({"experiment_id": "missing-baseline-sharpe"})
    subject["candidate"]["metrics"]["sharpe"] = 1.2
    subject["baseline"]["equity_curve"][1]["nav"] = None
    subject["baseline"]["metrics"].update(
        valued_sessions=2, valuation_gaps=1, max_drawdown=None,
    )

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "limited_evidence"
    assert "sharpe coverage" in entry["unverified_dimensions"]
    assert entry["strict_ranking_eligible"] is False
    assert entry["vs_baseline"]["total_return"] == pytest.approx(0.05)
    assert "sharpe" not in entry["vs_baseline"]


@pytest.mark.parametrize("frozen_calendar", [True, False])
def test_different_valuation_dates_with_same_sharpe_windows_remain_comparable(
    frozen_calendar: bool,
) -> None:
    subject = discovery_subject({"experiment_id": "same-windows"})
    dates = [f"2024-01-0{day}" for day in range(2, 10)]
    subject["interval"] = [dates[0], dates[-1]]
    if frozen_calendar:
        subject["calendar"] = dates
    else:
        subject.pop("calendar")
    for run, missing in (
        (subject["candidate"], {3, 5, 6}),
        (subject["baseline"], {3, 4, 5, 6}),
    ):
        run["start_date"], run["end_date"] = dates[0], dates[-1]
        run["equity_curve"] = [
            {"date": day, "nav": None if index in missing else 1000.0 + index * 10}
            for index, day in enumerate(dates)
        ]
        run["equity_curve"][-1]["nav"] = run["metrics"]["ending_equity"]
        run["metrics"].update(
            sessions=8, valued_sessions=8 - len(missing), valuation_gaps=len(missing),
            max_drawdown=None, sharpe=1.2,
        )
    subject["baseline"]["metrics"]["sharpe"] = 0.9

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == ("verified" if frozen_calendar else "limited_evidence")
    assert "sharpe coverage" not in entry["unverified_dimensions"]
    assert entry["vs_baseline"]["sharpe"] == pytest.approx(0.3)


def test_different_frozen_calendars_block_cross_version_deltas() -> None:
    first = discovery_subject({"experiment_id": "first"})
    second = discovery_subject({"experiment_id": "second"})
    second["calendar"].pop(1)
    for run in (second["candidate"], second["baseline"]):
        run["equity_curve"].pop(1)
        run["metrics"].update(sessions=2, valued_sessions=2)

    comparison = compare_discovery([first, second])[0]

    assert comparison["comparable"] is False
    assert comparison["reason"] == "CALENDAR_MISMATCH"
    assert comparison["candidate_delta"] is None
    assert comparison["candidate_vs_baseline"] is None
    assert comparison["per_version"]["first"]["vs_baseline"]["total_return"] == pytest.approx(0.05)
    assert comparison["per_version"]["second"]["vs_baseline"]["total_return"] == pytest.approx(0.05)


@pytest.mark.parametrize("problem", ["valuation_outside_calendar", "duplicate_calendar_date"])
def test_frozen_calendar_rejects_contradictory_date_metadata(problem: str) -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    if problem == "duplicate_calendar_date":
        invalid["calendar"][1] = invalid["calendar"][0]
    for run in (invalid["candidate"], invalid["baseline"]):
        run.pop("equity_curve")
        run["valid_valuation_dates"] = list(invalid["calendar"])
        if problem == "valuation_outside_calendar":
            run["valid_valuation_dates"].append("2024-01-05")

    comparison = compare_discovery([invalid, valid])[0]
    entry = comparison["per_version"]["invalid"]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("calendar" in warning for warning in entry["basis_warnings"])


@pytest.mark.parametrize("outside_date", ["2024-01-01", "2024-01-05"])
def test_valuation_date_outside_frozen_interval_conflicts_without_calendar(
    outside_date: str,
) -> None:
    subject = discovery_subject({"experiment_id": "invalid"})
    subject.pop("calendar")
    subject["candidate"].pop("equity_curve")
    subject["candidate"]["valid_valuation_dates"] = [
        "2024-01-02", "2024-01-04", outside_date,
    ]

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("interval" in warning for warning in entry["basis_warnings"])


def test_known_drawdown_gap_is_a_conflict_even_when_calendar_is_missing() -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    invalid.pop("calendar")
    for run in (invalid["candidate"], invalid["baseline"]):
        run["equity_curve"][1]["nav"] = None
        run["metrics"].update(valuation_gaps=1, valued_sessions=2)

    comparison = compare_discovery([invalid, valid])[0]
    entry = comparison["per_version"]["invalid"]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("max_drawdown" in warning for warning in entry["basis_warnings"])


def test_recorded_session_count_cannot_hide_a_missing_curve_day() -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    invalid.pop("calendar")
    for run in (invalid["candidate"], invalid["baseline"]):
        run["equity_curve"].pop(1)

    comparison = compare_discovery([invalid, valid])[0]
    entry = comparison["per_version"]["invalid"]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("sessions" in warning for warning in entry["basis_warnings"])


def test_curve_and_explicit_valid_dates_must_not_contradict_each_other() -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    invalid["baseline"]["valid_valuation_dates"] = ["2024-01-02", "2024-01-04"]

    comparison = compare_discovery([invalid, valid])[0]
    entry = comparison["per_version"]["invalid"]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("valuation_dates" in warning for warning in entry["basis_warnings"])


@pytest.mark.parametrize("problem", ["empty", "nonnumeric_nav", "nonpositive_nav", "nonfinite_nav"])
def test_explicit_invalid_equity_curves_are_conflicts_not_missing_evidence(problem: str) -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    for run in (invalid["candidate"], invalid["baseline"]):
        if problem == "empty":
            run["equity_curve"] = []
        else:
            run["equity_curve"][1]["nav"] = {
                "nonnumeric_nav": "not-a-number",
                "nonpositive_nav": 0.0,
                "nonfinite_nav": float("nan"),
            }[problem]

    comparison = compare_discovery([invalid, valid])[0]
    entry = comparison["per_version"]["invalid"]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None


def test_invalid_trading_date_cannot_be_verified_even_if_curves_match() -> None:
    subject = discovery_subject({"experiment_id": "invalid"})
    subject["calendar"][1] = "2024-01-03x"
    for run in (subject["candidate"], subject["baseline"]):
        run["equity_curve"][1]["date"] = "2024-01-03x"

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("calendar" in warning for warning in entry["basis_warnings"])


def test_duplicate_subject_ids_are_rejected_instead_of_overwriting_evidence() -> None:
    release = discovery_subject({"release_id": "same-id"})
    experiment = discovery_subject({"experiment_id": "same-id"})

    with pytest.raises(ValueError, match="unique"):
        compare_discovery([release, experiment])


def test_experiment_receipt_data_kind_is_part_of_cross_version_scope() -> None:
    subjects = []
    for experiment_id, data_kind in (("synthetic", "synthetic"), ("real", "real")):
        source = discovery_subject({"experiment_id": experiment_id})
        candidate = source["candidate"]
        candidate["baseline_comparison"] = {"baseline": source["baseline"]}
        subjects.append({
            "experiment_id": experiment_id,
            "data_kind": data_kind,
            "discovery": candidate,
            "calendar": source["calendar"],
            "execution": {
                **source["costs"],
                "execution_rules": source["execution_rules"],
            },
        })

    comparison = compare_discovery(subjects)[0]

    assert comparison["versions"] == ["synthetic", "real"]
    assert comparison["reason"] == "DATA_SCOPE_MISMATCH"
    assert comparison["candidate_delta"] is None


def test_missing_scope_is_disclosed_and_not_eligible_for_strict_ranking() -> None:
    subject = discovery_subject({"experiment_id": "unscoped"})
    subject.pop("scope")

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "limited_evidence"
    assert "scope" in entry["unverified_dimensions"]
    assert entry["vs_baseline"]["total_return"] == pytest.approx(0.05)
    assert entry["strict_ranking_eligible"] is False


@pytest.mark.parametrize("explicit_kind", [False, True])
def test_baseline_data_kind_cannot_conflict_with_its_subject(explicit_kind: bool) -> None:
    subject = discovery_subject({"experiment_id": "invalid"})
    if explicit_kind:
        subject["data_kind"] = "synthetic"
        subject["candidate"]["data_kind"] = "synthetic"
    subject["baseline"]["data_kind"] = "real"

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("data_kind" in warning for warning in entry["basis_warnings"])


def test_baseline_calendar_cannot_contradict_the_frozen_subject_calendar() -> None:
    subject = discovery_subject({"experiment_id": "invalid"})
    subject["baseline"]["calendar"] = ["2024-01-02", "2024-01-04"]

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("calendar" in warning for warning in entry["basis_warnings"])


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("transaction_cost_bps", -1.0),
        ("transaction_cost_bps", True),
        ("slippage_bps", 10_000.0),
    ],
)
def test_invalid_frozen_costs_are_conflicts(name: str, value: object) -> None:
    subject = discovery_subject({"experiment_id": "invalid"})
    subject["costs"][name] = value

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any(name in warning for warning in entry["basis_warnings"])


@pytest.mark.parametrize("missing", ["baseline_interval", "costs"])
def test_missing_interval_or_costs_does_not_invent_a_same_basis_excess(missing: str) -> None:
    subject = discovery_subject({"experiment_id": "unverified"})
    if missing == "baseline_interval":
        subject["baseline"].pop("start_date")
    else:
        subject["costs"].pop("slippage_bps")

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "limited_evidence"
    assert entry["candidate"]["total_return"] == 0.1
    assert entry["baseline"]["total_return"] == 0.05
    assert entry["vs_baseline"] is None
    assert entry["strict_ranking_eligible"] is False


def test_two_frozen_cost_representations_cannot_disagree() -> None:
    subject = discovery_subject({"experiment_id": "invalid"})
    subject["execution"] = {
        **subject["costs"],
        "execution_rules": subject["execution_rules"],
        "slippage_bps": 10.0,
    }

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("slippage_bps" in warning for warning in entry["basis_warnings"])


def test_curve_interval_cannot_shrink_when_calendar_is_missing() -> None:
    subject = discovery_subject({"experiment_id": "invalid"})
    subject.pop("calendar")
    for run in (subject["candidate"], subject["baseline"]):
        run["equity_curve"].pop(0)
        run["metrics"].update(sessions=2, valued_sessions=2)

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("interval" in warning for warning in entry["basis_warnings"])


def test_verified_coverage_without_a_rankable_metric_is_not_ranking_eligible() -> None:
    subject = discovery_subject({"experiment_id": "unrankable"})
    for run in (subject["candidate"], subject["baseline"]):
        run["equity_curve"][-1]["nav"] = None
        run["metrics"].update(
            total_return=None, ending_equity=None, max_drawdown=None,
            valued_sessions=2, valuation_gaps=1,
        )

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "verified"
    assert entry["strict_ranking_eligible"] is False
    assert any("metric" in warning for warning in entry["basis_warnings"])


def test_optional_subject_kind_is_preserved_in_shared_comparisons() -> None:
    experiment = discovery_subject({"subject_id": "candidate", "subject_kind": "experiment"})
    release = discovery_subject({"release_id": "approved"})

    comparison = compare_discovery([experiment, release])[0]

    assert comparison["per_version"]["candidate"]["subject_kind"] == "experiment"


def test_recorded_run_calendars_still_block_a_known_cross_version_conflict() -> None:
    first = discovery_subject({"experiment_id": "first"})
    second = discovery_subject({"experiment_id": "second"})
    second["calendar"].pop(1)
    for subject in (first, second):
        calendar = subject.pop("calendar")
        for run in (subject["candidate"], subject["baseline"]):
            run["calendar"] = list(calendar)
            if subject is second:
                run["equity_curve"].pop(1)
                run["metrics"].update(sessions=2, valued_sessions=2)

    comparison = compare_discovery([first, second])[0]

    assert comparison["comparable"] is False
    assert comparison["reason"] == "CALENDAR_MISMATCH"
    assert comparison["candidate_delta"] is None


def test_frozen_operator_calendar_object_can_verify_a_baseline() -> None:
    subject = discovery_subject({"experiment_id": "experiment"})
    subject["calendar"] = {
        "schema_version": 1,
        "data_kind": "synthetic",
        "source": "synthetic calendar",
        "sessions": subject["calendar"],
    }

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "verified"
    assert entry["vs_baseline"]["total_return"] == pytest.approx(0.05)


def test_calendar_data_kind_cannot_conflict_with_frozen_scope() -> None:
    subject = discovery_subject({"experiment_id": "invalid"})
    subject["calendar"] = {
        "schema_version": 1,
        "data_kind": "real",
        "source": "synthetic test calendar",
        "sessions": subject["calendar"],
    }

    entry = assess_discovery(subject)

    assert entry["baseline_status"] == "conflict"
    assert entry["vs_baseline"] is None
    assert any("calendar" in warning for warning in entry["basis_warnings"])


def test_excess_omits_nonfinite_difference_from_finite_metrics() -> None:
    subject = discovery_subject({"experiment_id": "experiment"})
    subject["candidate"]["metrics"]["sharpe"] = 1e308
    subject["baseline"]["metrics"]["sharpe"] = -1e308

    entry = assess_discovery(subject)

    assert entry["vs_baseline"]["total_return"] == pytest.approx(0.05)
    assert "sharpe" not in entry["vs_baseline"]


@pytest.mark.parametrize("field", ["costs", "execution", "metrics"])
def test_malformed_baseline_metadata_does_not_hide_its_valid_partner(field: str) -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    invalid["baseline"][field] = "malformed"

    comparison = compare_discovery([invalid, valid])[0]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert comparison["per_version"]["invalid"]["baseline_status"] == "conflict"
    assert comparison["per_version"]["invalid"]["vs_baseline"] is None
    assert comparison["per_version"]["valid"]["vs_baseline"]["total_return"] == pytest.approx(0.05)


@pytest.mark.parametrize("side", ["candidate", "baseline"])
@pytest.mark.parametrize("shape", ["compact", "legacy"])
def test_malformed_run_is_a_conflict_without_hiding_its_valid_partner(
    side: str, shape: str,
) -> None:
    invalid = discovery_subject({"experiment_id": "invalid"})
    valid = discovery_subject({"experiment_id": "valid"})
    invalid[side] = "malformed"
    if shape == "legacy":
        candidate, baseline = invalid.pop("candidate"), invalid.pop("baseline")
        if isinstance(candidate, dict):
            candidate["baseline_comparison"] = {"baseline": baseline}
        invalid["discovery"] = {"discovery": candidate}

    comparison = compare_discovery([invalid, valid])[0]

    assert comparison["reason"] == "BASELINE_MISMATCH"
    assert comparison["per_version"]["invalid"]["baseline_status"] == "conflict"
    assert comparison["per_version"]["invalid"]["vs_baseline"] is None
    assert comparison["per_version"]["valid"]["vs_baseline"]["total_return"] == pytest.approx(0.05)
