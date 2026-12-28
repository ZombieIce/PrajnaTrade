"""Personal stock history must not back-sign a later archive as market evidence."""
from cli_helpers import cli, ok, write_json
from test_issue128_market_cli import request


def _build(tmp_path, *, next_open="10", known_late=False, suspension=False, missing=False, known_status_late=False):
    days = ["2024-07-08", "2024-07-09", "2024-07-10", "2024-07-11", "2024-07-12"]
    add, query, manifest = request(tmp_path / "incoming", days)
    # The local record is invented. BaoStock date-only fields match the real
    # adapter's schema; there is no original publication timestamp.
    manifest["data_kind"] = "real"
    add("profile", "security_profile", "exchange-records-v1", {
        "board": "main_board", "listing_date": "2003-01-02", "listing_type": "ipo",
    }, query)
    add("status", "trading_status", "exchange-records-v1", {"records": [
        ({"date": day, "status": "suspended", **({"available_at": "2026-07-21T10:00:00+08:00"} if known_status_late else {})}
         if suspension and i == 1 else
         {"date": day, "status": "trading", "risk_warning": False,
          "price_reference": 10, "previous_close": 10}) for i, day in enumerate(days)
    ]}, query, available="2026-07-21T10:00:00+08:00" if suspension else "2026-07-20T15:00:00+08:00")
    fields = ["date", "code", "open", "high", "low", "close", "volume", "preclose", "adjustflag", "tradestatus", "isST"]
    add("quotes", "price_archive", "baostock-day-v1", {
        "error_code": "0", "fields": fields, "rows": [
            [day, "sh.600001", next_open if i == 1 else "10", next_open if i == 1 else "10",
             "10", "10", "10000", "10", "3", "1", "0"] for i, day in enumerate(days)
            if not ((suspension or missing) and i == 1)
        ],
    }, query, available="2026-07-21T10:00:00+08:00")
    if known_late:
        add("late_original", "price_archive", "exchange-records-v1", {
            "price_basis": "unadjusted", "volume_unit": "shares", "records": [{
                "date": days[1], "open": 10, "high": 10, "low": 10, "close": 10, "volume": 10000,
                "close_available_at": days[1] + "T16:00:00+08:00",
            }],
        }, query)
    source = write_json(tmp_path / "incoming" / "sync.json", manifest)
    store = ("--data-root", str(tmp_path / "data"))
    build = ok(cli("data", "sync", *store, "--input", str(source)))["build_id"]
    return build, days, store


def test_verified_build_personal_history_is_separate_from_strict(tmp_path):
    build, days, store = _build(tmp_path)
    command = ("data", "verify", *store, "--build-id", build)
    strict = ok(cli(*command))
    assert not strict["stock_research_coverage"]["common_research_ranges"]
    result = ok(cli(*command, "--personal-history"))
    # Existing strict result and immutable archive identity remain unchanged.
    assert result["stock_research_coverage"] == strict["stock_research_coverage"]
    assert result["build_id"] == build
    personal = result["personal_stock_research_coverage"]
    assert personal["common_research_ranges"] == [{"start": days[0], "end": days[-1], "sessions": 5}]
    assert personal["historical_availability_verified"] is False
    assert personal["assumed_price_sessions"] == 5
    assert ok(cli(*command)) == strict


def test_personal_replay_uses_prior_close_not_future_open(tmp_path):
    from prajnatrade.stock_personal_history import replay_personal_stock_history

    def run(folder, opening):
        build, days, _ = _build(folder, next_open=opening)
        seen = []

        def strategy(history, state):
            seen.append(history.to_dict("records"))
            return {"600001": 0.5, "CASH": 0.5} if len(seen) == 1 else None

        report = replay_personal_stock_history(folder / "data", build, strategy,
            symbols=["600001"], start=days[0], end=days[-1])
        assert report["partition_name"] == "personal-history"
        assert report["formal_validation_eligible"] is False and "snapshot_id" not in report
        assert report["signals"][0]["date"] == days[0]
        assert report["signals"][0]["execution_date"] == days[1]
        assert report["fills"][0]["date"] == days[1]
        assert all(row["nav"] is not None for row in report["equity_curve"])
        return report, seen

    left, left_seen = run(tmp_path / "base", "10")
    right, right_seen = run(tmp_path / "future-open", "10.10")
    assert left_seen[0] == right_seen[0]
    assert left["signals"][0]["target_weights"] == right["signals"][0]["target_weights"]
    assert left["fills"][0]["price"] != right["fills"][0]["price"]


def test_only_after_close_and_no_promotion_of_explicit_late_price(tmp_path):
    build, days, store = _build(tmp_path, known_late=True)
    command = ("data", "verify", *store, "--build-id", build, "--personal-history")
    result = ok(cli(*command))["personal_stock_research_coverage"]
    assert result["assumed_price_sessions"] == 4
    assert all(not (span["start"] <= days[1] <= span["end"]) for span in result["common_research_ranges"])
    assert any(gap["date"] == days[1] and gap["reason"] == "close_after_cutoff" for gap in result["gaps"])
    before_close = ok(cli(*command, "--signal-cutoff", "14:59"))["personal_stock_research_coverage"]
    assert not before_close["common_research_ranges"]


def test_personal_view_keeps_suspension_and_missing_price_not_tradable(tmp_path):
    for kind in ("suspension", "missing"):
        build, days, store = _build(tmp_path / kind, **{kind: True})
        result = ok(cli("data", "verify", *store, "--build-id", build, "--personal-history"))
        coverage = result["personal_stock_research_coverage"]
        assert coverage["assumed_price_sessions"] <= 4
        assert all(not (span["start"] <= days[1] <= span["end"]) for span in coverage["common_research_ranges"])
        assert any(gap["date"] == days[1] and gap["reason"] in ("confirmed_suspension", "missing_price_archive")
                   for gap in coverage["gaps"])


def test_personal_view_is_not_a_sealable_snapshot(tmp_path):
    from prajnatrade.data_replay import snapshot_payload
    from prajnatrade.local_data import read_verified_build
    from prajnatrade.stock_personal_history import personal_history_rows

    build, _, _ = _build(tmp_path)
    market_evidence = {}
    manifest, rows = read_verified_build(tmp_path / "data", build, market_evidence=market_evidence)
    view, assumed = personal_history_rows(manifest, rows, market_evidence)
    assert assumed == len(rows["raw_bars"])
    assert all(raw["available_at"] == projected["available_at"]
               and raw["close_available_at"] == projected["close_available_at"]
               and raw["collected_at"] == projected["collected_at"]
               for raw, projected in zip(rows["raw_bars"], view["raw_bars"], strict=True))
    path = write_json(tmp_path / "personal.json", snapshot_payload(manifest, view))
    result = cli("snapshot", "seal", "--input", str(path), "--store", str(tmp_path / "snapshots"))
    assert result.returncode != 0 and "personal stock history projection" in result.stderr


def test_historical_suspension_bridge_only_recovers_following_sessions(tmp_path):
    for known in (False, True):
        build, days, store = _build(tmp_path / str(known), suspension=True, known_status_late=known)
        report = ok(cli("data", "verify", *store, "--build-id", build, "--personal-history"))
        coverage = report["personal_stock_research_coverage"]
        assert coverage["assumed_suspension_bridges"] == (0 if known else 1)
        assert any(gap["date"] == days[1] and gap["reason"] == "confirmed_suspension" for gap in coverage["gaps"])
        if known:
            assert any(gap["date"] == days[2] and gap["reason"] == "derived_after_cutoff" for gap in coverage["gaps"])
        else:
            assert coverage["common_research_ranges"] == [
                {"start": days[0], "end": days[0], "sessions": 1},
                {"start": days[2], "end": days[-1], "sessions": 3},
            ]
