"""Installed synthetic Data preparation and named Discovery consumption."""

import json
from decimal import Decimal

import pytest
from acceptance_personal_thirteen_installed import freeze_named_fixture, output_metadata
from acceptance_personal_thirteen_installed import (
    named_fixture_workspace as named_fixture_workspace,
)
from test_named_etf_income import prepare_income
from test_v2_observed_discovery import MACOS
from test_workspace_setup import platform as platform

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_named_income_prepares_then_reopens_and_runs_without_manual_packet(tmp_path, named_fixture_workspace):
    workspace, console = named_fixture_workspace
    auth, frozen, warmup, scoring, reserved, allowed = freeze_named_fixture(workspace, console)
    name = auth[1]
    flags = (*auth, "--strategy", "auto_income", "--template", "permanent")

    def preview(*extra, expect=0):
        return console("prajna-discovery", "etf", "preview", *flags, *extra, expect=expect, allowed=set())

    before = output_metadata(workspace)
    price = preview()
    reviewed = preview("--dividends", "reviewed")
    blocked = preview("--dividends", "research", expect=2)
    assert blocked["status"] == "blocked" and "prepare the matching evidence" in blocked["error"]
    assert output_metadata(workspace) == before

    invalid = console("prajna-data", "etf-income", "--dataset", name, "--score-start", scoring[0],
                      expect=2, allowed=set())
    assert invalid["status"] == "blocked"
    assert output_metadata(workspace) == before
    data = console("prajna-data", "etf-income", "--dataset", name, allowed=set())
    assert data["status"] == "ready" and data["data_kind"] == "synthetic"
    assert data["assets_prepared"] == len(data["coverage"]) == 13 and data["assets_reused"] == 0
    assert {s for s, row in data["coverage"].items() if row["status"] == "events"} == {"511260", "515080"}
    assert all(row["zero_basis"] == "issuer_reports_with_factor_check" for row in data["coverage"].values()
               if row["status"] == "verified_zero")
    assert not data["formal_validation_eligible"] and not data["shadow_eligible"]
    assert not any(day in str(data) for day in reserved)
    store = workspace / "PrajnaData/trusted_store/etf-income-research"
    # No source bytes or later unannounced events are exposed in Discovery.
    witnesses = {}
    for filename in store.glob("*/*/.generation-*/snapshot.json"):
        body = json.loads(filename.read_bytes())
        if isinstance(body, dict):
            assert set(body) != {"bytes"}
            if body.get("originals_retained") is False:
                witnesses[filename.parents[1].name] = body
    assert set(witnesses) == {row["provenance_id"] for row in data["coverage"].values()}

    after = output_metadata(workspace)
    replay = console("prajna-data", "etf-income", "--dataset", name, allowed=set())
    assert replay["assets_prepared"] == 0 and replay["assets_reused"] == 13
    assert replay["prepared_version"] == data["prepared_version"]
    short_args = ("--score-start", scoring[-3], "--score-end", scoring[-1])
    short_data = console("prajna-data", "etf-income", "--dataset", name, *short_args, allowed=set())
    assert short_data["assets_prepared"] == 0 and short_data["assets_reused"] == 13
    assert short_data["prepared_version"] == data["prepared_version"]
    assert price == preview() and reviewed == preview("--dividends", "reviewed")
    research = ("--dividends", "research")
    plan = preview(*research)
    short = preview(*research, *short_args)
    quarterly = preview(*research, "--parameters", json.dumps({"frequency": "quarterly"}))
    assert plan["preview_id"] != short["preview_id"] != quarterly["preview_id"]
    for selected in (plan, short, quarterly):
        proof = selected["dividend_evidence"]
        assert proof["complete"] and proof["version"] == data["prepared_version"]
        assert selected["dataset_id"] == frozen["dataset_id"]
        assert "price_return_only" not in selected["limitations"] and not selected["formal_validation_eligible"]
        assert not any(day in str(selected) for day in reserved)
    assert output_metadata(workspace) == after

    # The explicit legacy packet still wins when supplied, not the prepared version.
    explicit = prepare_income(console, tmp_path / "manual.json", plan["symbols"], [*warmup, *scoring], "0.30")
    explicit_plan = preview(*research, "--income-version", explicit)
    assert explicit_plan["dividend_evidence"]["version"] == explicit != data["prepared_version"]
    assert preview(*research) == plan

    receipt = console("prajna-discovery", "etf", "run", *flags, *research, "--preview-id", plan["preview_id"],
                      "--run", "prepared", allowed=allowed)
    assert receipt["status"] == "completed" and receipt["data_kind"] == "synthetic"
    assert receipt["execution_policy"]["dividend_evidence_id"] == plan["dividend_evidence"]["evidence_id"]
    for label in ("candidate", "benchmark", "buy_hold"):
        points = {row["date"]: row for row in receipt[label]["equity_curve"]}
        earned = sum(Decimal(points["2024-02-29"]["shares"][symbol]) * Decimal(amount)
                     for symbol, amount in (("511260", "0.20"), ("515080", "0.15")))
        assert earned > 0
        assert points["2024-03-01"]["dividends"]["receivable"] == pytest.approx(float(earned))
        assert points["2024-03-04"]["dividends"]["paid"] == pytest.approx(float(earned))
    assert not any(day in str(receipt) for day in reserved)
    assert console("prajna-discovery", "etf", "resume", *auth, "--run", "prepared", allowed=set()) == receipt
    withdrawn = console("prajna-data", "etf-dataset", "--name", name, "--withdraw-source", allowed=set())
    assert withdrawn["status"] == "completed"
    assert preview(*research, expect=2)["status"] == "blocked"
