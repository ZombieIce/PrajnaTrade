"""Public data replay with invented observations in market provider formats."""

import json

from cli_helpers import ok, rejected, write_json
from cli_helpers import subprocess_cli as run
from test_discovery_split_cli import v2_round_input
from test_research_loop_cli import version_input


def request(directory, sessions):
    evidence = []

    def add(name, kind, provider, payload, query, *, available="2026-07-20T15:00:00+08:00"):
        path = write_json(directory / f"{name}.json", payload)
        evidence.append({
            "path": path.name, "kind": kind, "source": f"fixture:{name}", "provider": provider,
            "request": query, "available_at": available, "collected_at": "2026-07-21T10:00:00+08:00",
        })

    interval = {"exchange": "SSE", "start": sessions[0], "end": sessions[-1]}
    security = {"exchange": "SSE", "symbol": "600001", "lot_size": 100}
    query = {**interval, "symbol": security["symbol"]}
    add("calendar", "exchange_calendar", "exchange-records-v1", {"sessions": sessions}, interval)
    manifest = {
        "schema_version": 1, "data_kind": "synthetic", "evidence": evidence,
        "stock_pool": {
            "version": "market-replay-128", "execution_policy": "actual-open-lot-v1", "securities": [security],
        },
    }
    return add, query, manifest


def test_replay_unadjusted_tencent_lots_and_dated_exchange_bands(tmp_path):
    sessions = ["2026-07-02", "2026-07-03", "2026-07-06", "2026-07-07", "2026-07-08"]
    add, query, manifest = request(tmp_path / "incoming", sessions)
    add("quotes", "price_archive", "tencent-day-v1", {"code": 0, "data": {"sh600001": {"day": [
        [day, price, price, price, price, "123.45"]
        for day, price in zip(sessions, ("10.05", "10.05", "9.05", "9.05", "9.05"), strict=True)
    ]}}}, query)
    add("reference", "trading_status", "exchange-records-v1", {"records": [
        {"date": day, "status": "trading", "risk_warning": False, "price_reference": reference,
         "previous_close": prior}
        for day, reference, prior in zip(sessions, (10.05, 10.05, 9.05, 9.05, 9.05),
                                         (10.05, 10.05, 10.05, 9.05, 9.05), strict=True)
    ]}, query)
    add("listing", "security_profile", "exchange-records-v1", {
        "board": "main_board", "listing_date": "2003-01-02", "listing_type": "ipo",
    }, query)
    add("share-volume", "price_archive", "exchange-records-v1", {
        "price_basis": "unadjusted", "volume_unit": "shares", "records": [
            {"date": day, "open": price, "high": price, "low": price, "close": price, "volume": volume}
            for day, price, volume in ((sessions[1], 10.05, 12346), (sessions[3], 9.05, 100000))
        ],
    }, query)
    source = write_json(tmp_path / "incoming" / "sync.json", manifest)
    data = ("--data-root", str(tmp_path / "data"))
    sync = ("data", "sync", *data, "--input", str(source))
    built = ok(run(*sync))
    assert ok(run(*sync))["build_id"] == built["build_id"]
    quality = ok(run("data", "verify", *data))["quality"]
    gap, = quality["gaps"]
    assert (gap["date"], gap["symbol"], gap["reason"]) == (sessions[3], "600001", "conflicting_volume")
    decisions = quality["price_band_decisions"]
    assert decisions[1]["rule"] == "SSE-main-board-2023"
    assert decisions[2]["rule"] == "SSE-main-board-2026"
    assert decisions[2]["tick"] == 0.01 and decisions[2]["rounding"] == "half_up"
    output = tmp_path / "snapshot.json"
    ok(run("data", "export-snapshot", *data, "--output", str(output)))
    bars = json.loads(output.read_bytes())["raw_bars"]
    assert bars[0]["volume"] == 12345
    assert bars[1]["volume"] == 12346
    assert bars[3]["trading_status"] == "unknown"
    assert (bars[0]["price_limits"]["lower"], bars[0]["price_limits"]["upper"]) == (9.05, 11.06)
    assert bars[2]["previous_close"] == 10.05 and bars[2]["ex_right_reference"] == 9.05
    assert (bars[2]["price_limits"]["lower"], bars[2]["price_limits"]["upper"]) == (8.15, 9.96)


def test_ipo_exemption_halts_and_contradictions_seal_through_schema_v3(tmp_path):
    # Invented observations use the real input shape to exercise its evidence checks.
    sessions = [
        "2023-04-10", "2023-04-11", "2023-04-12", "2023-04-13", "2023-04-14", "2023-04-17",
        "2023-04-18", "2023-04-19", "2023-04-20", "2023-04-21", "2023-04-24", "2023-04-25",
        "2023-04-26", "2023-04-27", "2023-04-28", "2023-05-04", "2023-05-05", "2023-05-08",
        "2023-05-09", "2023-05-10",
    ]
    add, query, manifest = request(tmp_path / "incoming", sessions)
    manifest["data_kind"] = "real"
    query = {**query, "availability_policy": "session_close"}
    add("listing", "security_profile", "exchange-records-v1", {
        "board": "main_board", "listing_date": sessions[0], "listing_type": "ipo",
    }, query)
    partial_halt, full_halt = sessions[7], sessions[14]
    missing, conflict, disputed_halt, no_reference = sessions[15:19]
    add("status", "trading_status", "exchange-records-v1", {"records": [
        {"date": day, "status": "suspended" if day in (full_halt, disputed_halt) else
         "partial_halt" if day == partial_halt else "trading", "risk_warning": False,
         **({"price_reference": 10, "previous_close": 10} if day != no_reference else {}),
         **({"available_at": f"{day}T08:30:00+08:00"} if day == full_halt else {}),
         **({"halt": {"start": f"{day}T09:20:00+08:00", "end": f"{day}T10:30:00+08:00"}}
            if day == partial_halt else {}),
        } for day in sessions
    ]}, query)
    add("prices", "price_archive", "tencent-day-v1", {"code": 0, "data": {"sh600001": {"day": [
        [day, "10", "10", "10", "10", "55"] for day in sessions if day not in (full_halt, missing)
    ]}}}, query)
    fields = ["date", "code", "open", "high", "low", "close", "volume", "preclose", "adjustflag", "tradestatus", "isST"]
    add("alternate", "price_archive", "baostock-day-v1", {
        "error_code": "0", "fields": fields, "rows": [
            [conflict, "sh.600001", "10.20", "10.20", "10", "10", "5500", "10", "3", "1", "0"],
        ],
    }, query)
    source = write_json(tmp_path / "incoming" / "sync.json", manifest)
    data = ("--data-root", str(tmp_path / "data"))
    ok(run("data", "sync", *data, "--input", str(source)))
    built = ok(run("data", "verify", *data))
    quality = built["quality"]
    assert [day["state"] for day in quality["price_band_decisions"][:6]] == ["unrestricted"] * 5 + ["bounded"]
    assert [day["listing_session"] for day in quality["price_band_decisions"][:5]] == list(range(1, 6))
    assert {gap["date"]: gap["reason"] for gap in quality["gaps"]} == {
        missing: "missing_price_archive", conflict: "conflicting_open",
        disputed_halt: "whole_day_halt_conflicts_with_prices", no_reference: "missing_exchange_price_reference",
    }
    output = tmp_path / "snapshot.json"
    ok(run("data", "export-snapshot", *data, "--output", str(output)))
    payload = json.loads(output.read_bytes())
    assert payload["schema_version"] == 3
    by_day = {bar["date"]: bar for bar in payload["raw_bars"]}
    ids = {evidence["source"]: evidence["id"] for evidence in built["evidence"]}
    assert by_day[full_halt]["trading_status"] == "suspended" and by_day[full_halt]["volume"] is None
    assert by_day[partial_halt]["open_source"]["evidence_id"] == ids["fixture:prices"]
    assert by_day[partial_halt]["status_evidence_id"] == ids["fixture:status"]
    assert by_day[partial_halt]["open"] == 10 and by_day[partial_halt]["trading_status"] == "partial_halt"
    assert all(by_day[day]["open"] is None and "price_limits" not in by_day[day] for day in (missing, conflict, disputed_halt, no_reference))
    snapshot_store = ("--store", str(tmp_path / "snapshots"))
    sealed = ok(run("snapshot", "seal", *snapshot_store, "--input", str(output), "--full-history",
                    "--authorization-id", "synthetic-workflow-128", "--authorized-start", sessions[0],
                    "--authorized-end", sessions[-1]))
    snapshot = ok(run("snapshot", "manifest", *snapshot_store, "--id", sealed["snapshot_id"]))
    details = {row["date"]: row for row in snapshot["execution_evidence"]["rows"]}
    assert {day: row["classification"] for day, row in details.items()} == {
        full_halt: "confirmed_no_trade", partial_halt: "actual_open_after_halt", missing: "unknown_status",
        conflict: "source_conflict", disputed_halt: "unknown_status", no_reference: "unknown_status",
    }
    assert {entry["evidence_id"] for entry in details[conflict]["conflict_sources"]} == {ids["fixture:prices"], ids["fixture:alternate"]}
    assert "open" not in details[partial_halt]
    assert_formal_market_gap(tmp_path, snapshot_store, sealed["snapshot_id"], missing, sessions[15:19])

    omitted = write_json(tmp_path / "omitted.json", {
        **payload, "raw_bars": [row for row in payload["raw_bars"] if row["date"] != missing],
    })
    invalid = run("snapshot", "seal", *snapshot_store, "--input", str(omitted), "--full-history",
                  "--authorization-id", "synthetic-workflow-128", "--authorized-start", sessions[0],
                  "--authorized-end", sessions[-1])
    assert invalid.returncode != 0 and f"600001 {missing}" in invalid.stdout + invalid.stderr


def assert_formal_market_gap(root, snapshot_store, snapshot_id, first_gap, affected):
    project = ("--project", str(root / "project"))
    trusted = ("--store", str(root / "trusted"))
    (root / "candidate.py").write_text(
        "def make(params):\n    return lambda history, state: {'600001': 0.5, 'CASH': 0.5}\n",
        encoding="utf-8",
    )
    config = ("--plugin-config", str(write_json(root / "plugins.json", {"plugins": [
        {"family": "offline_market_128", "entrypoint": "candidate.py:make"},
    ]})))
    baseline = write_json(root / "baseline.json", {"family": "offline_market_128"})
    ok(run("project", "init", *project))
    ok(run("plugin", "register", *project, *config))
    campaign = ok(run(
        "campaign", "create", *project, *snapshot_store, "--snapshot-id", snapshot_id,
        "--attempts", "1", "--max-seconds", "30", "--initial-cash", "3000",
        "--transaction-cost-bps", "0", "--discovery-split", "70/30",
        "--decision-policy", "after-close-common-v1", "--discovery-warmup-sessions", "1",
        "--dividend-baseline-strategy", str(baseline), *config,
    ))
    experiment = ok(run("experiment", "submit", *project, "--input", str(write_json(root / "experiment.json", {
        "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": "offline-market128",
        "hypothesis": "Freeze a simple stock allocation before checking the trailing market coverage.",
        "strategy": {"family": "offline_market_128"}, "parameters": {},
    })), agent=True))
    assert experiment["status"] == "succeeded", experiment.get("error")
    opened = ok(run(
        "round", "open", *project, *trusted, "--authorization-id", "synthetic-workflow-128",
        "--campaign-id", campaign["campaign_id"], "--direction-key", "market-128", "--name", "Offline market 128",
        "--input", str(write_json(root / "round.json", v2_round_input(limit=1))),
    ))
    round_id = ("--round-id", opened["round_id"])
    version = ok(run(
        "round", "submit", *project, *round_id, "--submission-id", "offline-market128", "--input",
        str(write_json(root / "version.json", version_input(experiment["experiment_id"]))), agent=True,
    ))
    blocked = rejected(run(
        "round", "validate", *project, *trusted, *round_id, "--version-id", version["version_id"],
        "--snapshot-store", snapshot_store[1], *config,
    ), "VALIDATION_DATA_GAP", phase="validation")
    assert blocked["counted"] is False and blocked["allowance"]["automatic_used"] == 0
    assert first_gap in blocked["error"]["message"] and "600001" in blocked["error"]["message"]
    assert [(row["date"], row["symbol"]) for row in blocked["execution_evidence"]] == [(day, "600001") for day in affected]
    status = ok(run("round", "status", *project, *round_id, agent=True))
    assert status["validation_allowance"]["automatic_used"] == 0


def test_legacy_ipo_and_later_risk_warning_remain_unverified(tmp_path):
    sessions = ["2023-04-03", "2023-04-04", "2023-04-06", "2023-04-07", "2023-04-10"]
    add, query, manifest = request(tmp_path / "incoming", sessions)
    add("listing", "security_profile", "exchange-records-v1", {
        "board": "main_board", "listing_date": sessions[0], "listing_type": "ipo",
    }, query)
    add("status", "trading_status", "exchange-records-v1", {"records": [
        {"date": day, "status": "trading", "risk_warning": day == sessions[-1], "price_reference": 10,
         "previous_close": 10} for day in sessions
    ]}, query)
    add("price", "price_archive", "exchange-records-v1", {
        "price_basis": "unadjusted", "volume_unit": "shares", "records": [
            {"date": day, "open": 10, "high": 10, "low": 10, "close": 10, "volume": 12345} for day in sessions
        ],
    }, query)
    source = write_json(tmp_path / "incoming" / "sync.json", manifest)
    data = ("--data-root", str(tmp_path / "data"))
    ok(run("data", "sync", *data, "--input", str(source)))
    quality = ok(run("data", "verify", *data))["quality"]
    assert [(row["date"], row["state"]) for row in quality["price_band_decisions"]] == list(zip(
        sessions, ("unknown", "bounded", "bounded", "bounded", "unknown"), strict=True,
    ))
    assert [gap["reason"] for gap in quality["gaps"]] == [
        "legacy_ipo_opening_band_unresolved", "outside_ordinary_main_board",
    ]


def test_szse_archive_requires_its_own_exchange_and_complete_month(tmp_path):
    _, query, manifest = request(tmp_path / "incoming", ["2024-06-01", "2024-06-30"])
    rows = [{"jyrq": f"2024-06-{day:02d}", "jybz": "1" if day in {3, 4, 5, 6, 7} else "0"}
            for day in range(1, 31)]
    raw = write_json(tmp_path / "incoming" / "calendar.json", {"data": rows})
    descriptor, = manifest["evidence"]
    descriptor.update(provider="szse-calendar-month-v1", request={
        key: query[key] for key in ("exchange", "start", "end")
    })
    source = write_json(tmp_path / "incoming" / "sync.json", manifest)
    data = ("--data-root", str(tmp_path / "data"))
    synced = run("data", "sync", *data, "--input", str(source))
    assert synced.returncode == 2 and "Invalid exchange" in synced.stderr

    descriptor["request"]["exchange"] = "SZSE"
    security, = manifest["stock_pool"]["securities"]
    security.update(exchange="SZSE", symbol="000001")
    write_json(source, manifest)
    write_json(raw, {"data": rows[:-1]})
    synced = run("data", "sync", *data, "--input", str(source))
    assert synced.returncode == 2 and "calendar is incomplete" in synced.stderr

    write_json(raw, {"data": rows})
    ok(run("data", "sync", *data, "--input", str(source)))
    quality = ok(run("data", "verify", *data))["quality"]
    assert quality["sessions"] == 5
    assert quality["common_range"] == {"start": "2024-06-03", "end": "2024-06-07"}
    assert [row["reason"] for row in quality["gaps"]] == ["missing_price_archive"] * 5
