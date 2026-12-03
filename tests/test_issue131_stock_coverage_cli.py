"""Operator coverage of a pinned build from offline synthetic stock evidence."""

import json
from datetime import date, timedelta

import pytest
from cli_helpers import cli, ok, write_json
from test_discovery_split_cli import v2_round_input
from test_research_loop_cli import version_input

CORE, OTHER = "600001", "000001"


def write_build_input(directory, *, data_kind="synthetic"):
    start = date(2024, 6, 3)
    sessions = [
        day.isoformat() for day in (start + timedelta(days=offset) for offset in range(28))
        if day.weekday() < 5
    ]
    evidence = []

    def add(name, kind, body, request=None, *, available="2024-06-28T17:00:00+08:00"):
        source = write_json(directory / f"{name}.json", body)
        evidence.append({
            "path": source.name, "source": f"fixture:{name}", "kind": kind,
            "available_at": available, "collected_at": "2024-07-01T10:00:00+08:00",
            **({"provider": "exchange-records-v1", "request": request} if request else {}),
        })

    securities = []
    for symbol, exchange, listing in ((CORE, "SSE", 0), (OTHER, "SZSE", 2)):
        interval = {"exchange": exchange, "start": sessions[0], "end": sessions[-1]}
        request = {**interval, "symbol": symbol}
        add(f"{exchange}-calendar", "exchange_calendar", {"sessions": sessions}, interval)
        add(f"{symbol}-profile", "security_profile", {
            "board": "main_board", "listing_date": sessions[listing], "listing_type": "ipo",
        }, request)
        add(f"{symbol}-status", "trading_status", {"records": [
            {"date": day, "status": "trading", "risk_warning": False,
             "price_reference": 9 if symbol == OTHER and index >= 16 or symbol == CORE and index >= 18 else 10,
             "previous_close": 9 if symbol == OTHER and index > 16 or symbol == CORE and index > 18 else 10}
            for index, day in enumerate(sessions) if index >= listing
        ]}, request)
        add(f"{symbol}-prices", "price_archive", {
            "price_basis": "unadjusted", "volume_unit": "shares", "records": [
                {"date": day, "open": price, "high": price, "low": price, "close": price, "volume": 10000,
                 **({"close_available_at": sessions[5] + "T16:00:00+08:00"} if symbol == OTHER and index == 4 else {})}
                for index, day in enumerate(sessions) if index >= listing and (symbol, index) != (CORE, 14)
                for price in [9 if symbol == OTHER and index >= 16 or symbol == CORE and index >= 18 else 10]
            ],
        }, {**request, "availability_policy": "session_close"})
        securities.append({"symbol": symbol, "exchange": exchange, "lot_size": 100})
    add("unverified-payment", "dividend_announcement", {
        "symbol": CORE, "event_id": "synthetic-no-pay", "stage": "implementation",
        "security_class": "A_share", "currency": "CNY", "amount_unit": "per_10_shares",
        "amount": 10, "record_date": sessions[17], "ex_date": sessions[18],
    }, available=sessions[16] + "T12:00:00+08:00")
    return write_json(directory / "input.json", {
        "schema_version": 1, "data_kind": data_kind, "evidence": evidence,
        "stock_pool": {
            "version": "synthetic-stock-coverage-131", "execution_policy": "actual-open-lot-v1",
            "securities": securities,
        },
    }), sessions


def test_pinned_report_distinguishes_research_intervals_and_gap_impacts(tmp_path):
    source, days = write_build_input(tmp_path / "incoming")
    root = ("--data-root", str(tmp_path / "data"))
    build_id = ok(cli("data", "sync", *root, "--input", str(source)))["build_id"]
    report = ok(cli("data", "verify", *root, "--build-id", build_id, "--warmup-sessions", "2"))
    assert report["data_kind"] == "synthetic" and report["build_id"] == build_id
    coverage = report["stock_research_coverage"]

    def interval(first, last):
        return {"start": days[first], "end": days[last], "sessions": last - first + 1}

    assert coverage["calendar_export_blocked"] is False
    assert coverage["warmup_sessions"] == 2
    assert coverage["symbols"][CORE]["research_ranges"] == [interval(0, 13), interval(15, 17), interval(19, 19)]
    assert coverage["symbols"][OTHER]["research_ranges"] == [interval(2, 3), interval(6, 15), interval(17, 19)]
    assert coverage["common_research_ranges"] == [
        interval(2, 3), interval(6, 13), interval(15, 15), interval(17, 17), interval(19, 19),
    ]
    assert coverage["common_scoring_ranges"] == [{
        "research": interval(6, 13), "scoring": interval(8, 13), "warmup": interval(6, 7),
        "available_prior_history": {
            "common": interval(6, 7), "symbols": {CORE: interval(0, 7), OTHER: interval(6, 7)},
        },
    }]

    gaps = {(gap["symbol"], gap["date"], gap["reason"]): gap for gap in coverage["gaps"]}
    for symbol, index, reason, impacts, source_name in (
        (OTHER, 5, "derived_after_cutoff", {"feature"}, f"{OTHER}-prices"),
        (CORE, 14, "missing_price_archive", {"feature", "execution", "valuation"}, f"{CORE}-status"),
        (OTHER, 16, "unexplained_ex_right_reference", {"feature", "cash", "valuation"}, f"{OTHER}-status"),
        (CORE, 18, "dividend_pay_date_unverified", {"cash", "valuation"}, "unverified-payment"),
    ):
        gap = gaps[symbol, days[index], reason]
        assert set(gap["impacts"]) == impacts
        assert f"fixture:{source_name}" in {item["source"] for item in gap["sources"]}
        assert set(gap["evidence_ids"]) == {item["id"] for item in gap["sources"]}
    assert gaps[OTHER, days[5], "derived_after_cutoff"]["available_at"] == days[5] + "T16:00:00+08:00"

    too_long = ok(cli("data", "verify", *root, "--build-id", build_id, "--warmup-sessions", "8"))
    too_long_coverage = too_long["stock_research_coverage"]
    assert too_long_coverage["common_research_ranges"] == coverage["common_research_ranges"]
    assert too_long_coverage["common_scoring_ranges"] == []


@pytest.mark.parametrize("data_kind", ["synthetic", "real"], ids=["schema-1", "schema-3"])
def test_pin_reexports_and_seals_reported_subrange_for_public_research(tmp_path, data_kind):
    # Both cases use invented observations. The real input shape exercises
    # the sealed market-execution gate on a subrange of the original build.
    source, days = write_build_input(tmp_path / "incoming", data_kind=data_kind)
    data = ("--data-root", str(tmp_path / "data"))
    sync = ("data", "sync", *data, "--input", str(source))
    pin = ("--build-id", ok(cli(*sync))["build_id"])
    verify = ("data", "verify", *data, *pin, "--warmup-sessions", "2")
    report = ok(cli(*verify))
    qualified, = report["stock_research_coverage"]["common_scoring_ranges"]
    selected = qualified["research"]
    output = tmp_path / "snapshot.json"
    export = ("data", "export-snapshot", *data, *pin, "--output", str(output))
    exported = ok(cli(*export))
    original = output.read_bytes()
    snapshots = ("--store", str(tmp_path / "snapshots"))
    auth = ("--authorization-id", "synthetic-stock-coverage-131")
    seal = (
        "snapshot", "seal", *snapshots, "--input", str(output), "--full-history", *auth,
        "--authorized-start", selected["start"], "--authorized-end", selected["end"],
    )
    sealed = ok(cli(*seal))

    # Publish a new build and show that a report and export still replay the
    # same evidence, authorization range and Snapshot from the pinned build.
    request = json.loads(source.read_bytes())
    request["evidence"][0]["source"] = "fixture:SSE-calendar-checked"
    write_json(source, request)
    assert ok(cli(*sync))["build_id"] != report["build_id"]
    assert ok(cli(*verify)) == report
    assert ok(cli(*export)) == exported and output.read_bytes() == original
    assert ok(cli(*seal))["snapshot_id"] == sealed["snapshot_id"]

    project = ("--project", str(tmp_path / "project"))
    trusted = ("--store", str(tmp_path / "trusted"))
    ok(cli("project", "init", *project))
    (tmp_path / "hold.py").write_text(
        "def make(params):\n    return lambda history, state: {'600001': 0.5, '000001': 0.5}\n",
        encoding="utf-8",
    )
    config = ("--plugin-config", str(write_json(tmp_path / "plugins.json", {"plugins": [
        {"family": "synthetic131_hold", "entrypoint": "hold.py:make"},
    ]})))
    ok(cli("plugin", "register", *project, *config))
    baseline = write_json(tmp_path / "baseline.json", {"family": "synthetic131_hold"})
    campaign = ok(cli(
        "campaign", "create", *project, *snapshots, "--snapshot-id", sealed["snapshot_id"],
        "--attempts", "1", "--max-seconds", "30", "--initial-cash", "3000",
        "--transaction-cost-bps", "0", "--discovery-split", "70/30",
        "--decision-policy", "after-close-common-v1", "--discovery-warmup-sessions", "2",
        "--dividend-baseline-strategy", str(baseline), *config,
    ))
    campaign_id = ("--campaign-id", campaign["campaign_id"])
    experiment = ok(cli(
        "experiment", "submit", *project, "--input", str(write_json(tmp_path / "experiment.json", {
            "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": "coverage-131",
            "hypothesis": "Compare equal stock weights within the reported common range.",
            "strategy": {"family": "synthetic131_hold"}, "parameters": {},
        })), agent=True,
    ))
    assert experiment["status"] == "succeeded", experiment.get("error")
    assert experiment["discovery"]["start_date"] == qualified["scoring"]["start"] == days[8]
    assert experiment["discovery"]["end_date"] == days[10]
    opened = ok(cli(
        "round", "open", *project, *trusted, *auth, *campaign_id, "--direction-key", "coverage-131",
        "--name", "Synthetic coverage", "--input", str(write_json(tmp_path / "round.json", v2_round_input(limit=1))),
    ))
    round_id = ("--round-id", opened["round_id"])
    locked = ok(cli(
        "round", "submit", *project, *round_id, "--submission-id", "coverage-131",
        "--input", str(write_json(tmp_path / "version.json", version_input(experiment["experiment_id"]))),
        agent=True,
    ))
    status = ("round", "status", *project, *round_id)
    validation = (
        "round", "validate", *project, *trusted, *round_id, "--version-id", locked["version_id"],
        "--snapshot-store", snapshots[1], *config,
    )
    for command in (verify, export, seal, validation):
        assert cli(*command, agent=True).returncode == 2
    assert ok(cli(*verify)) == report
    assert ok(cli(*status, agent=True))["validation_allowance"]["automatic_used"] == 0

    formal = ok(cli(*validation))
    assert formal["outcome"] == "passed", formal["checks"]
    assert formal["scoring"]["start"] == days[11] and formal["trailing"]["end"] == days[13]
    assert formal["allowance"]["automatic_used"] == 1
    published = ok(cli(*status, agent=True))["submissions"][0]["validation"]
    assert published["validation_id"] == formal["validation_id"]
    assert not {"stock_research_coverage", "curves", "runs", "signals"} & published.keys()
