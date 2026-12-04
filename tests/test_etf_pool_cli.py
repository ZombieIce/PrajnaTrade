"""Custom Chinese ETF pools through the offline Operator CLI with invented evidence."""

import json
from datetime import date, timedelta

import pytest
from cli_helpers import ok, write_json
from cli_helpers import subprocess_cli as run
from test_discovery_split_cli import v2_round_input
from test_research_loop_cli import version_input

SSE_ETF, SZSE_ETF = "511260", "159985"
RULE_SOURCE = "https://www.sse.com.cn/invented/etf-trading-rules"
STAMP = "2026-11-30T18:00:00+08:00"


def weekdays(count: int, first: str = "2026-10-12") -> list[str]:
    days, current = [], date.fromisoformat(first)
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current.isoformat())
        current += timedelta(days=1)
    return days


def etf_pool(*securities: tuple[str, str], **extra) -> dict:
    return {
        "version": "etf-pool-v1", "asset_class": "cn_etf", "execution_policy": "actual-open-lot-v1",
        "securities": [{"symbol": symbol, "exchange": exchange, "lot_size": 100} for symbol, exchange in securities],
        **extra,
    }


class Fixture:
    """Invented archived responses in the exchange-records formats for an ETF pool."""

    def __init__(self, directory, sessions, pool, *, data_kind="real"):
        self.directory, self.sessions, self.evidence = directory, sessions, []
        self.manifest = {"schema_version": 1, "data_kind": data_kind, "stock_pool": pool, "evidence": self.evidence}
        self.prices = {SSE_ETF: 135.123, SZSE_ETF: 1.234}

    def add(self, name, kind, payload, query=None, *, provider="exchange-records-v1"):
        path = write_json(self.directory / f"{name}.json", payload)
        row = {"path": path.name, "kind": kind, "source": f"fixture:{name}", "available_at": STAMP,
               "collected_at": STAMP}
        if query is not None:
            row.update(provider=provider, request={**query, "availability_policy": "session_close"})
        self.evidence.append(row)

    def query(self, exchange, symbol=None):
        base = {"exchange": exchange, "start": self.sessions[0], "end": self.sessions[-1]}
        return base if symbol is None else {**base, "symbol": symbol}

    def calendar(self, exchange):
        self.add(f"calendar-{exchange}", "exchange_calendar", {"sessions": self.sessions}, self.query(exchange))

    def listing(self, symbol, exchange, **overrides):
        self.add(f"listing-{symbol}", "security_profile", {
            "board": "etf", "listing_date": "2020-01-02", "price_limit_rate": "0.10",
            "rule_source": RULE_SOURCE, **overrides,
        }, self.query(exchange, symbol))

    def series(self, symbol, exchange, *, close=lambda base, index: base, status=None, volume=100000, halted=()):
        base = self.prices[symbol]
        closes = [round(close(base, index), 4) for index in range(len(self.sessions))]
        for index, day in enumerate(self.sessions):
            if day in halted:
                closes[index] = closes[index - 1]
        records, reference = [], []
        for index, day in enumerate(self.sessions):
            price = closes[index]
            if day not in halted:
                records.append({"date": day, "open": price, "high": round(price + 0.002, 4),
                                "low": round(price - 0.002, 4), "close": price, "volume": volume})
            reference.append({"date": day, "status": "suspended" if day in halted else "trading", "price_reference": closes[index - 1] if index else price,
                              "previous_close": closes[index - 1] if index else price, **(status or {}).get(day, {})})
        self.add(f"bars-{symbol}", "price_archive", {
            "price_basis": "unadjusted", "volume_unit": "shares", "records": records,
        }, self.query(exchange, symbol))
        self.add(f"status-{symbol}", "trading_status", {"records": reference}, self.query(exchange, symbol))

    def no_dividends(self, symbol, status="no_events"):
        self.add(f"dividends-{symbol}", "dividend_query", {
            "symbol": symbol, "start": self.sessions[0], "end": self.sessions[-1], "status": status, "events": [],
        })

    def complete(self, *, dividends=True, listing=None, series=None):
        for symbol, exchange in ((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")):
            self.listing(symbol, exchange, **(listing or {}).get(symbol, {}))
            self.series(symbol, exchange, **{"close": lambda base, index: base + 0.001 * (index % 3),
                                             **(series or {}).get(symbol, {})})
            if dividends:
                self.no_dividends(symbol)
        for exchange in ("SSE", "SZSE"):
            self.calendar(exchange)

    def sync(self, root):
        source = write_json(self.directory / "sync.json", self.manifest)
        return run("data", "sync", "--data-root", str(root / "data"), "--input", str(source))


def pool_error(tmp_path, pool):
    fixture = Fixture(tmp_path / "incoming", weekdays(3), pool)
    fixture.calendar("SSE")
    return fixture.sync(tmp_path).stderr


@pytest.mark.parametrize(("securities", "extra", "message"), [
    ([("600001", "SSE")], {}, "mixed ETF and stock"),
    ([(SSE_ETF, "SSE"), ("000001", "SZSE")], {}, "mixed ETF and stock"),
    ([("159985", "SSE")], {}, "SSE ETF"),
    ([("511260", "SZSE")], {}, "SZSE ETF"),
    ([("512345", "SSE"), ("560001", "SSE"), ("588000", "SSE"), ("158001", "SZSE"), ("159001", "SZSE"),
      ("523456", "SSE")], {}, "523456"),
    ([(SSE_ETF, "SSE")], {"dividend_tax_policy": "synthetic-a-share-disposal-v1"}, "dividend tax"),
    ([(SSE_ETF, "SSE")], {"asset_class": "cn_fund"}, "asset_class"),
])
def test_etf_pool_scope_is_enforced(tmp_path, securities, extra, message):
    assert message in pool_error(tmp_path, etf_pool(*securities, **extra))


def test_main_board_pool_rejects_etf_codes_and_defaults_asset_class(tmp_path):
    pool = {"version": "legacy-v1", "execution_policy": "actual-open-lot-v1",
            "securities": [{"symbol": "510300", "exchange": "SSE", "lot_size": 100}]}
    assert "mixed ETF and stock" in pool_error(tmp_path, pool)
    pool["securities"][0]["symbol"] = "600001"
    # An omitted asset_class stays a main-board A-share pool, so the existing error is unchanged.
    assert "mixed" not in pool_error(tmp_path / "again", pool)


def synced(tmp_path, **options):
    fixture = Fixture(tmp_path / "incoming", weekdays(8), etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")))
    fixture.complete(**options)
    return fixture, ok(fixture.sync(tmp_path))


def export(tmp_path):
    output = tmp_path / "snapshot.json"
    result = run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(output))
    return result, output


def verified(tmp_path):
    return ok(run("data", "verify", "--data-root", str(tmp_path / "data")))


def test_shadow_export_separates_verified_market_cutoff_from_next_session_calendar(tmp_path):
    fixture, synced_build = synced(tmp_path)
    through = fixture.sessions[-1]
    output = tmp_path / "shadow.json"
    args = ("data", "export-shadow-feed", "--data-root", str(tmp_path / "data"),
            "--through-date", through, "--output", str(output))
    missing = run(*args)
    assert missing.returncode == 2 and "next-session calendar" in missing.stderr
    assert not output.exists()

    next_session = weekdays(9)[-1]
    for descriptor in fixture.evidence:
        if descriptor["kind"] == "exchange_calendar":
            descriptor["request"]["end"] = next_session
            write_json(fixture.directory / descriptor["path"], {"sessions": [*fixture.sessions, next_session]})
    build = ok(fixture.sync(tmp_path))
    assert build["build_id"] != synced_build["build_id"]
    exported = ok(run(*args))
    feed = json.loads(output.read_bytes())
    assert exported["build_id"] == build["build_id"]
    assert feed["schema_version"] == 3 and feed["raw_price_basis"] == "unadjusted"
    assert feed["stock_pool"] == fixture.manifest["stock_pool"]
    assert feed["symbols"] == [SSE_ETF, SZSE_ETF]
    assert feed["calendar"][-1]["date"] == next_session
    assert max(row["date"] for row in feed["raw_bars"]) == through
    assert len(feed["raw_bars"]) == 16
    assert feed["corporate_actions"] == [] and feed["dividend_facts"] == []


def test_shadow_export_does_not_hide_market_gaps_before_cutoff(tmp_path):
    fixture = Fixture(tmp_path / "incoming", weekdays(9), etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")))
    fixture.complete(series={SZSE_ETF: {"close": lambda base, index: base + (0.0005 if index == 3 else 0)}})
    ok(fixture.sync(tmp_path))
    result = run("data", "export-shadow-feed", "--data-root", str(tmp_path / "data"),
                 "--through-date", fixture.sessions[-2], "--output", str(tmp_path / "shadow.json"))
    assert result.returncode == 2 and "off_tick_daily_quote" in result.stderr
    assert not (tmp_path / "shadow.json").exists()


def test_etf_replay_uses_three_decimal_quotes_dated_bands_and_documents_execution(tmp_path):
    fixture, _ = synced(
        tmp_path,
        listing={SZSE_ETF: {"price_limit_rate": "0.20"}},
        series={SSE_ETF: {"status": {fixture_day: {"price_reference": 133.123}
                                     for fixture_day in [weekdays(8)[4]]}, "halted": {weekdays(8)[2]}}},
    )
    build = verified(tmp_path)
    quality = build["quality"]
    assert build["rules"]["replay"] == "cn-etf-market-replay-v1" and quality["gaps"] == []
    assert quality["etf_replay"]["execution_convention"] == "actual-open-lot-v1: next-session open"
    assert quality["etf_replay"]["dividend_tax"] == "none"
    by_key = {(row["symbol"], row["date"]): row for row in quality["price_band_decisions"]}
    first = by_key[SSE_ETF, fixture.sessions[0]]
    assert (first["state"], first["tick"], first["rule_source"]) == ("bounded", 0.001, RULE_SOURCE)
    assert (first["lower"], first["upper"]) == (121.611, 148.635)
    szse = by_key[SZSE_ETF, fixture.sessions[0]]
    assert (szse["lower"], szse["upper"], szse["rate"]) == (0.987, 1.481, 0.2)

    result, output = export(tmp_path)
    assert result.returncode == 0, result.stderr
    snapshot = json.loads(output.read_bytes())
    assert snapshot["stock_pool"]["asset_class"] == "cn_etf" and snapshot["schema_version"] == 3
    bars = {(row["symbol"], row["date"]): row for row in snapshot["raw_bars"]}
    halted = bars[SSE_ETF, fixture.sessions[2]]
    assert halted["trading_status"] == "suspended" and halted["volume"] is None
    resumed = bars[SSE_ETF, fixture.sessions[3]]
    assert resumed["previous_close"] == 135.124 and resumed["open"] == 135.123
    ex_reference = bars[SSE_ETF, fixture.sessions[4]]
    assert ex_reference["ex_right_reference"] == 133.123
    assert (ex_reference["price_limits"]["lower"], ex_reference["price_limits"]["upper"]) == (119.811, 146.435)
    assert "tick=0.001" in ex_reference["price_limits"]["evidence"]


def test_off_tick_quote_blocks_export_with_a_specific_reason(tmp_path):
    synced(tmp_path, series={SZSE_ETF: {"close": lambda base, index: base + (0.0005 if index == 3 else 0)}})
    gap, *_ = verified(tmp_path)["quality"]["market_export_blockers"]
    assert (gap["symbol"], gap["reason"]) == (SZSE_ETF, "off_tick_daily_quote")
    result, _ = export(tmp_path)
    assert result.returncode == 2 and f"{SZSE_ETF}" in result.stderr and "off_tick_daily_quote" in result.stderr


def blockers_after(tmp_path, change):
    fixture = Fixture(tmp_path / "incoming", weekdays(8), etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")))
    fixture.complete()
    change(fixture)
    ok(fixture.sync(tmp_path))
    result, _ = export(tmp_path)
    return {(row["symbol"], row["reason"]) for row in verified(tmp_path)["quality"]["market_export_blockers"]}, result


def drop(*sources):
    def change(fixture):
        fixture.evidence[:] = [row for row in fixture.evidence if row["source"] not in {f"fixture:{name}" for name in sources}]
    return change


def alternate_bar(fixture):
    day = fixture.sessions[2]
    price = fixture.prices[SZSE_ETF]
    fixture.add("bars-alt", "price_archive", {"price_basis": "unadjusted", "volume_unit": "shares", "records": [
        {"date": day, "open": price + 0.01, "high": price + 0.02, "low": price, "close": price, "volume": 100000},
    ]}, fixture.query("SZSE", SZSE_ETF))


def disagreeing_calendar(fixture):
    fixture.add("calendar-SSE-alt", "exchange_calendar", {"sessions": fixture.sessions[:-1]}, fixture.query("SSE"))


def stale_query(status, *, start=None):
    def change(fixture):
        drop(f"dividends-{SSE_ETF}")(fixture)
        fixture.no_dividends(SSE_ETF, status)
        if start is not None:
            path = fixture.directory / f"dividends-{SSE_ETF}.json"
            payload = json.loads(path.read_text())
            write_json(path, {**payload, "start": fixture.sessions[start]})
    return change


def announced_dividend(fixture):
    fixture.add("announcement", "dividend_announcement", {"symbol": SSE_ETF, "event_id": "d1", "stage": "proposal"})


@pytest.mark.parametrize(("change", "blocked"), [
    (drop("calendar-SZSE"), ("SZSE", "exchange_calendar_evidence_missing")),
    (drop(f"listing-{SZSE_ETF}"), (SZSE_ETF, "etf_listing_profile_missing")),
    (drop(f"bars-{SZSE_ETF}"), (SZSE_ETF, "unadjusted_daily_bars_missing")),
    (drop(f"status-{SZSE_ETF}"), (SZSE_ETF, "trading_status_evidence_missing")),
    (alternate_bar, (SZSE_ETF, "conflicting_open")),
    (disagreeing_calendar, (SSE_ETF, "exchange_calendar_conflict")),
    (drop(f"dividends-{SSE_ETF}"), (SSE_ETF, "dividend_evidence_missing")),
    (stale_query("error"), (SSE_ETF, "dividend_query_failed")),
    (stale_query("no_events", start=2), (SSE_ETF, "dividend_query_coverage_incomplete")),
    (announced_dividend, (SSE_ETF, "dividend_query_conflicts_with_events")),
])
def test_missing_or_conflicting_evidence_blocks_export(tmp_path, change, blocked):
    reasons, exported = blockers_after(tmp_path, change)
    assert blocked in reasons
    assert exported.returncode == 2 and exported.stderr.startswith("error: Cannot export")


def test_confirmed_zero_dividend_query_is_not_blocking(tmp_path):
    synced(tmp_path)
    assert verified(tmp_path)["quality"]["market_export_blockers"] == []
    assert export(tmp_path)[0].returncode == 0


def test_custom_etf_pool_runs_sync_to_formal_trailing_validation_offline(tmp_path):
    sessions = weekdays(20)
    fixture = Fixture(tmp_path / "incoming", sessions, etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")))
    fixture.complete()
    ok(fixture.sync(tmp_path))
    snapshot_file = tmp_path / "snapshot.json"
    ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snapshot_file)))
    run_formal_trailing_validation(tmp_path, snapshot_file, sessions)


def run_formal_trailing_validation(tmp_path, snapshot_file, sessions, *, signal_cutoff="15:30"):
    snapshots = ("--store", str(tmp_path / "snapshots"))
    sealed = ok(run("snapshot", "seal", *snapshots, "--input", str(snapshot_file), "--full-history",
                    "--authorization-id", "etf-operator", "--authorized-start", sessions[0],
                    "--authorized-end", sessions[-1]))
    project, trusted = ("--project", str(tmp_path / "project")), ("--store", str(tmp_path / "trusted"))
    ok(run("project", "init", *project))
    (tmp_path / "candidate.py").write_text(
        "def make(params):\n"
        f"    return lambda history, state: {{'{SSE_ETF}': 0.5, '{SZSE_ETF}': 0.4, 'CASH': 0.1}}\n",
        encoding="utf-8",
    )
    config = write_json(tmp_path / "plugins.json", {"plugins": [
        {"family": "etf_rotation", "entrypoint": "candidate.py:make"},
    ]})
    ok(run("plugin", "register", *project, "--plugin-config", str(config)))
    baseline = write_json(tmp_path / "baseline.json", {"family": "etf_rotation"})
    campaign = ok(run(
        "campaign", "create", *project, *snapshots, "--snapshot-id", sealed["snapshot_id"],
        "--attempts", "2", "--max-seconds", "30", "--initial-cash", "100000",
        "--transaction-cost-bps", "5", "--discovery-split", "70/30", "--discovery-warmup-sessions", "1",
        "--decision-policy", "after-close-common-v1", "--signal-cutoff", signal_cutoff,
        "--dividend-baseline-strategy", str(baseline),
        "--plugin-config", str(config),
    ))
    experiment = ok(run("experiment", "submit", *project, "--input", str(write_json(tmp_path / "experiment.json", {
        "schema_version": 1, "campaign_id": campaign["campaign_id"], "submission_id": "etf-first",
        "hypothesis": "A fixed two-ETF allocation survives the frozen trailing interval.",
        "strategy": {"family": "etf_rotation"}, "parameters": {},
    })), agent=True))
    assert experiment["status"] == "succeeded", experiment
    opened = ok(run(
        "round", "open", *project, *trusted, "--authorization-id", "etf-operator",
        "--campaign-id", campaign["campaign_id"], "--direction-key", "etf-rotation", "--name", "ETF rotation",
        "--input", str(write_json(tmp_path / "round.json", v2_round_input(limit=1))),
    ))
    round_args = ("--round-id", opened["round_id"])
    version = ok(run("round", "submit", *project, *round_args, "--submission-id", "etf-first", "--input", str(
        write_json(tmp_path / "version.json", version_input(experiment["experiment_id"])),
    ), agent=True))
    validated = ok(run(
        "round", "validate", *project, *trusted, *round_args, "--version-id", version["version_id"],
        "--snapshot-store", snapshots[1], "--plugin-config", str(config),
    ))
    assert validated["outcome"] == "passed", validated["checks"]
    assert validated["provenance"]["execution_rules"]["stock_universe"]["stock_pool"]["asset_class"] == "cn_etf"
    assert validated["runs"]["candidate"]["initial_cash"] == validated["runs"]["benchmark"]["initial_cash"] == 100000
    assert validated["runs"]["candidate"]["fills"] and validated["scoring"]["sessions"] > 0
    assert validated["allowance"]["automatic_used"] == 1


def split_at(day_index, *, reference, ratio=2):
    days = weekdays(8)

    def change(fixture):
        drop(f"bars-{SSE_ETF}", f"status-{SSE_ETF}")(fixture)
        fixture.series(
            SSE_ETF, "SSE",
            close=lambda base, index: base + 0.001 * (index % 3) if index < day_index else 67.562 + 0.001 * (index % 3),
            status={days[day_index]: {"price_reference": reference}} if reference is not None else {},
        )
        fixture.add("split", "share_adjustment_announcement", {
            "symbol": SSE_ETF, "event_id": "split-1", "ex_date": days[day_index],
            "ratio": ratio, "ratio_unit": "new_shares_per_old_share",
        })
        fixture.evidence[-1]["available_at"] = "2026-10-01T10:00:00+08:00"
    return change


def test_share_split_with_a_matching_exchange_reference_is_accepted(tmp_path):
    reasons, exported = blockers_after(tmp_path, split_at(5, reference=67.562))
    assert reasons == set() and exported.returncode == 0
    actions = json.loads((tmp_path / "snapshot.json").read_bytes())["corporate_actions"]
    assert [(row["symbol"], row["type"], row["ratio"]) for row in actions] == [(SSE_ETF, "share_adjustment", 2.0)]


def test_share_split_with_a_mismatched_exchange_reference_is_blocked(tmp_path):
    reasons, exported = blockers_after(tmp_path, split_at(5, reference=70.0))
    assert (SSE_ETF, "share_adjustment_reference_mismatch") in reasons and exported.returncode == 2


def test_share_split_without_an_exchange_reference_is_rejected_at_sync(tmp_path):
    fixture = Fixture(tmp_path / "incoming", weekdays(8), etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")))
    fixture.complete()
    split_at(5, reference=None)(fixture)
    result = fixture.sync(tmp_path)
    assert result.returncode == 2 and "requires a trusted close" in result.stderr
