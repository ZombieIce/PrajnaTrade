"""Custom Chinese ETF pools through the offline Operator CLI with invented evidence."""

import hashlib
import json
from datetime import date, timedelta

import pytest
from cli_helpers import cli_env, ok, write_json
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


def test_real_etf_opening_freezes_cash_and_verified_lots_with_exact_scope(tmp_path):
    fixture, _ = synced(tmp_path)
    result, source = export(tmp_path)
    ok(result)
    sid = ok(run("snapshot", "seal", "--store", str(tmp_path / "snapshots"),
                 "--input", str(source)))["snapshot_id"]
    fields = {
        "schema_version": 1, "scope": "real", "start_date": fixture.sessions[2],
        "cash": 10000, "cash_evidence": "invented custodian statement",
    }
    args = ("shadow", "freeze-opening", "--store", str(tmp_path / "trusted"),
            "--snapshot-store", str(tmp_path / "snapshots"), "--snapshot-id", sid,
            "--input", str(tmp_path / "opening.json"))
    write_json(tmp_path / "opening.json", fields)
    cash = ok(run(*args))
    assert cash["scope"] == "real" and cash["cash"] == 10000 and cash["lots"] == []
    assert ok(run(*args)) == cash
    fields["lots"] = [{
        "symbol": SSE_ETF, "lot_id": "invented-slip", "position_purpose": "core",
        "quantity": 100, "acquired_on": fixture.sessions[0], "cost_per_share": 135,
        "evidence": "invented share statement",
    }]
    write_json(tmp_path / "opening.json", fields)
    funded = ok(run(*args))
    assert funded["lots"] == fields["lots"]
    assert funded["opening_account_id"] != cash["opening_account_id"]
    fields["scope"] = "synthetic"
    write_json(tmp_path / "opening.json", fields)
    mismatch = run(*args)
    assert mismatch.returncode == 2 and "scope" in mismatch.stderr


def test_real_a_share_opening_remains_rejected(tmp_path):
    from test_actual_open_cli import schema_v3_fixture

    source = schema_v3_fixture(8)
    mapping = {"511260": "600001", "518880": "000001"}
    source["stock_pool"] = {
        "version": "invented-a-share", "execution_policy": "actual-open-lot-v1",
        "securities": [
            {"symbol": "600001", "exchange": "SSE", "lot_size": 100},
            {"symbol": "000001", "exchange": "SZSE", "lot_size": 100},
        ],
    }
    source["symbol_coverage"] = {mapping[s]: v for s, v in source["symbol_coverage"].items() if s in mapping}
    for key in ("raw_bars", "derived"):
        source[key] = [{**row, "symbol": mapping[row["symbol"]]}
                       for row in source[key] if row["symbol"] in mapping]
    source["corporate_actions"] = []
    sid = ok(run("snapshot", "seal", "--store", str(tmp_path / "snapshots"), "--input",
                 str(write_json(tmp_path / "stock.json", source))))["snapshot_id"]
    opening = write_json(tmp_path / "opening.json", {
        "schema_version": 1, "scope": "real", "start_date": "2099-01-03",
        "cash": 1000, "cash_evidence": "invented statement",
    })
    refused = run("shadow", "freeze-opening", "--store", str(tmp_path / "trusted"),
                  "--snapshot-store", str(tmp_path / "snapshots"), "--snapshot-id", sid,
                  "--input", str(opening))
    assert refused.returncode == 2 and "cn_etf" in refused.stderr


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


def issuer_distribution(fixture, *, name="issuer-distribution", available_at=None, **terms):
    fixture.add(name, "dividend_announcement", {
        "symbol": SSE_ETF, "event_id": "etf-income", "stage": "implementation",
        "security_class": "ETF", "currency": "CNY", "amount": 0.2, "amount_unit": "per_share",
        "implementation_reference": "invented-etf-issuer-implementation",
        "record_date": fixture.sessions[2], "ex_date": fixture.sessions[3], "pay_date": fixture.sessions[4],
        **terms,
    })
    fixture.evidence[-1].update(
        source_role="issuer_announcement", available_at=available_at or fixture.sessions[1] + "T12:00:00+08:00",
    )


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


@pytest.mark.parametrize(("status", "start", "reason"), [
    ("error", None, "dividend_query_failed"),
    ("no_events", 2, "dividend_query_coverage_incomplete"),
])
@pytest.mark.parametrize("announcement", [announced_dividend, issuer_distribution], ids=["proposal", "implementation"])
def test_announcement_cannot_clear_incomplete_dividend_range_query(tmp_path, status, start, reason, announcement):
    fixture, _ = synced(tmp_path)
    stale_query(status, start=start)(fixture)
    ok(fixture.sync(tmp_path))
    assert (SSE_ETF, reason) in {
        (row["symbol"], row["reason"]) for row in verified(tmp_path)["quality"]["market_export_blockers"]
    }
    announcement(fixture)
    ok(fixture.sync(tmp_path))
    assert (SSE_ETF, reason) in {
        (row["symbol"], row["reason"]) for row in verified(tmp_path)["quality"]["market_export_blockers"]
    }
    result, output = export(tmp_path)
    assert result.returncode == 2 and not output.exists()


def test_undated_proposal_is_not_event_only_dividend_evidence(tmp_path):
    def proposal_only(fixture):
        drop(f"dividends-{SSE_ETF}")(fixture)
        announced_dividend(fixture)

    reasons, result = blockers_after(tmp_path, proposal_only)
    assert (SSE_ETF, "dividend_evidence_missing") in reasons
    assert result.returncode == 2


@pytest.mark.parametrize("keep_reference", [False, True])
def test_each_etf_session_requires_explicit_status_before_export(tmp_path, keep_reference):
    fixture, _ = synced(tmp_path)
    path = fixture.directory / f"status-{SSE_ETF}.json"
    records = json.loads(path.read_bytes())["records"]
    if keep_reference:
        for row in records[1:]:
            row.pop("status")
    else:
        records = records[:1]
    write_json(path, {"records": records})
    ok(fixture.sync(tmp_path))
    gaps = verified(tmp_path)["quality"]["market_export_blockers"]
    missing = [row for row in gaps if row["symbol"] == SSE_ETF and row["reason"] == "trading_status_evidence_missing"]
    assert [row["date"] for row in missing] == fixture.sessions[1:]
    result, output = export(tmp_path)
    assert result.returncode == 2 and not output.exists()


@pytest.mark.parametrize("correction", [False, True], ids=["implementation", "late-correction"])
def test_issuer_etf_cash_distribution_exports_gross_action_and_total_return(tmp_path, correction):
    sessions = weekdays(8)
    fixture = Fixture(tmp_path / "incoming", sessions, etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")))
    fixture.complete(series={SSE_ETF: {
        "close": lambda base, index: base - (0.2 if index >= 3 else 0),
        "status": {sessions[3]: {"price_reference": 134.923}},
    }})
    drop(f"dividends-{SSE_ETF}")(fixture)
    issuer_distribution(fixture)
    if correction:
        issuer_distribution(
            fixture, name="issuer-correction", stage="correction", amount=0.3,
            available_at=sessions[5] + "T12:00:00+08:00",
        )
    ok(fixture.sync(tmp_path))
    assert verified(tmp_path)["quality"]["market_export_blockers"] == []
    result, output = export(tmp_path)
    ok(result)
    snapshot = json.loads(output.read_bytes())
    action, = snapshot["corporate_actions"]
    assert action["cash_per_share"] == 0.2
    assert action["settlement_basis"] == "ETF_gross_cny"
    assert action["record_date"] == sessions[2] and action["pay_date"] == sessions[4]
    expected = [135.123] * 5 + ([135.223] * 3 if correction else [135.123] * 3)
    assert [row["value"] for row in snapshot["derived"] if row["symbol"] == SSE_ETF] == expected
    ok(run("snapshot", "seal", "--store", str(tmp_path / "snapshots"), "--input", str(output)))
    assert verified(tmp_path)["stock_research_coverage"]["gaps"] == []


@pytest.mark.parametrize("terms", [
    {"security_class": "A_share"},
    {"currency": "USD"},
    {"pay_date": None},
])
def test_etf_distribution_does_not_infer_security_class_currency_or_payment(tmp_path, terms):
    fixture, _ = synced(tmp_path)
    drop(f"dividends-{SSE_ETF}")(fixture)
    issuer_distribution(fixture, **terms)
    ok(fixture.sync(tmp_path))
    blockers = verified(tmp_path)["quality"]["market_export_blockers"]
    assert any(row["event_id"] == "etf-income" for row in blockers)
    result, output = export(tmp_path)
    assert result.returncode == 2 and not output.exists()


def test_custom_etf_pool_runs_sync_to_formal_trailing_validation_offline(tmp_path):
    sessions = weekdays(20)
    fixture = Fixture(tmp_path / "incoming", sessions, etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")))
    fixture.complete()
    ok(fixture.sync(tmp_path))
    snapshot_file = tmp_path / "snapshot.json"
    ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snapshot_file)))
    run_formal_trailing_validation(tmp_path, snapshot_file, sessions)


def run_formal_trailing_validation(
    tmp_path, snapshot_file, sessions, *, signal_cutoff="15:30", version_limit=1, daily_rotation=False,
    valuation_policy="strict-close-v1", monthly=False, tracking_idle=False,
):
    snapshots = ("--store", str(tmp_path / "snapshots"))
    sealed = ok(run("snapshot", "seal", *snapshots, "--input", str(snapshot_file), "--full-history",
                    "--authorization-id", "etf-operator", "--authorized-start", sessions[0],
                    "--authorized-end", sessions[-1]))
    project, trusted = ("--project", str(tmp_path / "project")), ("--store", str(tmp_path / "trusted"))
    ok(run("project", "init", *project))
    source = (
        "def make(params):\n"
        f"    return lambda history, state: {{'{SSE_ETF}': 0.5, '{SZSE_ETF}': 0.4, 'CASH': 0.1}}\n"
    )
    if daily_rotation:
        source = (
            "def make(params):\n"
            "    def strategy(history, state):\n"
            "        even = int(state['signal_date'][-2:]) % 2 == 0\n"
            "        weight = (0.3 if even else 0.5) - (0.1 if params.get('variant') else 0)\n"
            f"        return {{'{SSE_ETF}': weight, '{SZSE_ETF}': 0.9 - weight, 'CASH': 0.1}}\n"
            "    return strategy\n"
        )
    if monthly:
        source = source.replace(
            f"return {{'{SSE_ETF}': weight, '{SZSE_ETF}': 0.9 - weight, 'CASH': 0.1}}",
            f"return {{'weights': {{'{SSE_ETF}': weight, '{SZSE_ETF}': 0.9 - weight, 'CASH': 0.1}}, "
            "'purpose': 'monthly', 'cycle': state['signal_date'][:7]}",
        )
    if tracking_idle:
        source = source.replace(
            "    def strategy(history, state):\n",
            "    def strategy(history, state):\n"
            "        if state['signal_date'] >= '2026-12-07':\n"
            "            return None\n",
        )
    (tmp_path / "candidate.py").write_text(source, encoding="utf-8")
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
        "--valuation-policy", valuation_policy,
        *(("--monthly-deferral",) if monthly else ()),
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
        "--input", str(write_json(tmp_path / "round.json", v2_round_input(limit=version_limit))),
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
    return {
        "snapshot_id": sealed["snapshot_id"], "campaign": campaign, "round_id": opened["round_id"],
        "version_id": version["version_id"], "plugin_config": config,
    }


def etf_tracking_operator(
    tmp_path, funded=False, *, monthly=False, tracking_idle=False,
    future=None, review_reason="Invented fixture verifies mechanisms, not real forward evidence",
):
    from test_version_review_cli import observation_input

    sessions = weekdays(20)
    fixture = Fixture(tmp_path / "incoming", sessions, etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")))
    fixture.complete()
    ok(fixture.sync(tmp_path))
    ok(export(tmp_path)[0])
    context = run_formal_trailing_validation(
        tmp_path, tmp_path / "snapshot.json", sessions, version_limit=2, daily_rotation=True,
        valuation_policy="carry-forward-suspended-v1" if funded else "strict-close-v1",
        monthly=monthly,
        tracking_idle=tracking_idle,
    )
    project = ("--project", str(tmp_path / "project"))
    store = ("--store", str(tmp_path / "trusted"))
    round_args = ("--round-id", context["round_id"])
    experiment = ok(run("experiment", "submit", *project, "--input", str(write_json(
        tmp_path / "benchmark.json", {
            "schema_version": 1, "campaign_id": context["campaign"]["campaign_id"],
            "submission_id": "benchmark", "hypothesis": "Independent synthetic mechanism control",
            "strategy": {"family": "etf_rotation"}, "parameters": {"variant": "benchmark"},
        },
    )), agent=True))
    version = ok(run("round", "submit", *project, *round_args, "--submission-id", "benchmark",
                     "--input", str(write_json(tmp_path / "benchmark-version.json",
                                             version_input(experiment["experiment_id"]))), agent=True))
    ok(run("round", "validate", *project, *store, *round_args, "--version-id", version["version_id"],
           "--snapshot-store", str(tmp_path / "snapshots"), "--plugin-config", str(context["plugin_config"])))
    future = future or weekdays(5, "2026-12-07")
    calendar = write_json(tmp_path / "calendar.json", {
        "schema_version": 1, "data_kind": "real", "source": "invented acceptance calendar", "sessions": future,
    })
    observation = write_json(tmp_path / "observe.json", observation_input(sessions=3))
    releases = []
    for vid in (context["version_id"], version["version_id"]):
        approved = ok(run(
            "round", "review", *project, *store, *round_args, "--version-id", vid,
            "--decision", "approve", "--reviewer", "synthetic-operator",
            "--reason", review_reason,
            "--calendar", str(calendar), "--input", str(observation), clock_at="2026-12-06T18:00:00+08:00",
        ))
        releases.append(approved["tracking"]["release_id"])
    opening = write_json(tmp_path / "opening.json", {
        "schema_version": 1, "scope": "real", "start_date": future[0],
        "cash": 100000, "cash_evidence": "invented cash statement",
        **({"lots": [{
            "symbol": SSE_ETF, "lot_id": "invented-holding", "position_purpose": "core",
            "quantity": 100, "acquired_on": "2026-12-04", "cost_per_share": 135,
            "evidence": "invented custodian slip",
        }]} if funded else {}),
    })
    account = ok(run("shadow", "freeze-opening", *store, "--snapshot-store", str(tmp_path / "snapshots"),
                     "--snapshot-id", context["snapshot_id"], "--input", str(opening)))
    ledger = ("--ledger", str(tmp_path / "ledger"))
    for rid in releases:
        ok(run("shadow", "open", *store, *ledger, "--release-id", rid,
               "--opening-account-id", account["opening_account_id"]))
    ok(run("shadow", "export-feed", "--store", str(tmp_path / "snapshots"),
           "--snapshot-id", context["snapshot_id"], "--through-date", sessions[-1],
           "--output", str(tmp_path / "historical-feed.json")))
    feed = json.loads((tmp_path / "historical-feed.json").read_bytes())
    date_map = dict(zip(sessions, [*future, *weekdays(15, "2027-01-04")], strict=True))
    feed = json.loads(json.dumps(feed))
    for key in ("raw_bars", "derived", "calendar"):
        feed[key] = [
            {**row, "date": date_map[row["date"]]} for row in feed[key] if row["date"] in sessions[:5]
        ]
    for key in ("raw_bars", "derived"):
        for row in feed[key]:
            for field in ("available_at", "open_available_at", "close_available_at"):
                if field in row:
                    row[field] = row["date"] + "T15:00:00+08:00"
    if funded:
        feed["dividend_facts"] = [{
            "symbol": SSE_ETF, "event_id": "invented-etf-dividend", "stage": "implementation",
            "date": future[0], "available_at": future[0] + "T14:00:00+08:00",
            "collected_at": future[0] + "T14:01:00+08:00",
            "availability_evidence": "invented fund distribution notice", "source": "invented-fund",
            "security_class": "ETF", "currency": "CNY", "amount_unit": "per_share", "amount": 0.2,
            "record_date": future[0], "ex_date": future[1], "pay_date": future[2],
        }]
        notice = write_json(tmp_path / "invented-suspension.json", {"symbol": SSE_ETF, "date": future[3]})
        feed["evidence"]["items"].append({
            "id": "invented-suspension", "kind": "suspension_notice", "reference": str(notice),
            "sha256": hashlib.sha256(notice.read_bytes()).hexdigest(),
            "available_at": future[3] + "T15:00:00+08:00",
        })
        for row in feed["raw_bars"]:
            if row["date"] == future[3] and row["symbol"] == SSE_ETF:
                row.update(trading_status="suspended", open=None, high=None, low=None, close=None, volume=None)
                row.pop("open_source", None)
                row["status_evidence_id"] = "invented-suspension"
        for row in feed["derived"]:
            if row["date"] == future[3] and row["symbol"] == SSE_ETF:
                row["value"] = None
    feed_path = write_json(tmp_path / "feed.json", feed)
    update_args = ("shadow", "update", *store, *ledger, "--data", str(feed_path),
                   "--corrections-store", str(tmp_path / "snapshots"), "--plugin-config", str(context["plugin_config"]))
    return context, future, calendar, account, releases, feed, update_args


@pytest.mark.parametrize("funded", [False, True], ids=["cash", "verified-lots-carry"])
def test_real_etf_manual_tracking_runs_independent_daily_ledgers(tmp_path, funded):
    context, future, calendar, account, releases, feed, update_args = etf_tracking_operator(tmp_path, funded)
    store = ("--store", str(tmp_path / "trusted"))
    ledger = ("--ledger", str(tmp_path / "ledger"))
    feed_path = tmp_path / "feed.json"
    empty_report = tmp_path / "empty-report.json"
    empty = ok(run("shadow", "report", *ledger, "--version", releases[0], "--output", str(empty_report)))
    assert empty["scope"] == "real"
    assert json.loads(empty_report.read_bytes())["days"] == []
    for overrides, reason in (
        ({"schema_version": 2}, "schema 3"),
        ({"raw_price_basis": "adjusted"}, "unadjusted"),
        ({"data_kind": "synthetic"}, "FEED_SCOPE_MISMATCH"),
        ({"stock_pool": {
            "version": "invented-a-share", "execution_policy": "actual-open-lot-v1",
            "securities": [
                {"symbol": "600001", "exchange": "SSE", "lot_size": 100},
                {"symbol": "000001", "exchange": "SZSE", "lot_size": 100},
            ],
        }}, "cn_etf"),
    ):
        write_json(feed_path, {**feed, **overrides})
        invalid = run(*update_args, "--date", future[0], clock_at=future[0] + "T16:00:00+08:00")
        assert invalid.returncode == 2 and reason in invalid.stdout
    write_json(feed_path, feed)
    future_feed = json.loads(json.dumps(feed).replace("2026", "2099"))
    write_json(feed_path, future_feed)
    production_clock = run(
        *update_args, "--date", future[0].replace("2026", "2099"),
        env=cli_env(PRAJNATRADE_TEST_NOW="2099-12-31T23:00:00+08:00"),
    )
    assert production_clock.returncode == 2 and "SESSION_NOT_CLOSED" in production_clock.stdout
    write_json(feed_path, feed)
    before = run(*update_args, "--date", future[0], clock_at=future[0] + "T14:59:59+08:00")
    assert before.returncode == 2 and "SESSION_NOT_CLOSED" in before.stdout
    first = ok(run(*update_args, "--date", future[0], clock_at=future[0] + "T16:00:00+08:00"))
    assert [item["status"] for item in first["versions"]] == ["committed", "committed"]

    def report(rid):
        path = tmp_path / f"report-{rid}.json"
        result = ok(run("shadow", "report", *ledger, "--version", rid, "--output", str(path)))
        assert result["integrity"]["verified"] is True
        return json.loads(path.read_bytes())["days"]

    originals = {rid: report(rid) for rid in releases}
    for days in originals.values():
        assert len(days) == 1 and days[0]["result"]["fills"] == []
        assert days[0]["committed_at"] == "2026-12-07T08:00:00+00:00"
        assert days[0]["result"]["opening_account"]["opening_account_id"] == account["opening_account_id"]
        assert days[0]["result"]["next_orders"]
        assert days[0]["period_kind"] == "postapproval_forward_observation"
        assert all(order["deadline"] == future[1] + "T09:30:00+08:00"
                   for order in days[0]["result"]["next_orders"])
    retried = ok(run(*update_args, "--date", future[0], clock_at=future[0] + "T17:00:00+08:00"))
    assert all(item["status"] == "already_committed" for item in retried["versions"])
    assert {rid: report(rid) for rid in releases} == originals
    interrupted = run(
        *update_args, "--release-id", releases[0], "--date", future[1],
        clock_at=future[1] + "T16:00:00+08:00",
        env=cli_env(PRAJNATRADE_TEST_FAILPOINT="shadow_after_compute_before_commit"),
    )
    assert interrupted.returncode != 0
    assert report(releases[0]) == originals[releases[0]]
    ok(run(*update_args, "--release-id", releases[1], "--date", future[1],
           clock_at=future[1] + "T16:00:00+08:00"))
    assert report(releases[0]) == originals[releases[0]]
    ok(run(*update_args, "--release-id", releases[0], "--date", future[1],
           clock_at=future[1] + "T16:01:00+08:00"))
    for rid in releases:
        filled = report(rid)[1]["result"]
        assert filled["fills"] and all(fill["quantity"] % 100 == 0 for fill in filled["fills"])
        assert all(fill["raw_open"] in (135.124, 1.235) for fill in filled["fills"])
        assert filled["strategy_state"]["rebalance_anchor_date"] == future[0]
    # The next day is not processed until its following open: no catch-up fill.
    tick = ok(run("shadow", "tick", *store, *ledger, "--calendar", str(calendar),
                  "--data", str(feed_path), "--corrections-store", str(tmp_path / "snapshots"),
                  "--plugin-config", str(context["plugin_config"]), clock_at=future[3] + "T16:00:00+08:00"))
    assert tick["update"]["versions"]
    for rid in releases:
        days = report(rid)
        assert [day["date"] for day in days] == future[:4]
        assert days[2]["result"]["fills"]  # Previously persisted timely orders still fill.
        assert days[3]["result"]["fills"] == []
        assert any(order["status"] == "missed_deadline" for order in days[3]["result"]["orders"])
        assert days[2]["period_kind"] == "historical_reconciliation"
        if funded:
            paid = days[2]["result"]["dividends"]
            assert paid["payments"][0]["amount"] == 20
            assert paid["payments"][0]["quantity"] == 100
            assert all(fill.get("dividend_tax_withheld", 0) == 0
                       for day in days for fill in day["result"]["fills"])
            position = days[3]["result"]["positions"][SSE_ETF]
            assert position["close"] is None and position["valuation_price"] == 135.125
            assert position["valuation_basis"] == "carried_forward_prior_close"
    alerts = ok(run("shadow", "alerts", *ledger))
    assert "MISSED_SIGNAL_DEADLINE" in json.dumps(alerts)
    compared = ok(run("shadow", "compare", *ledger, "--data", str(feed_path),
                      "--versions", ",".join(releases)))
    assert compared["scope"] == "real"
    assert compared["period_kind"] == "mixed_forward_and_historical_reconciliation"


def test_real_etf_monthly_pause_defers_to_recovered_after_close(tmp_path):
    context, future, _, _, releases, feed, update_args = etf_tracking_operator(tmp_path, monthly=True)
    # Prior-month warmup is not an observed/accounted opening session.
    for key in ("calendar", "raw_bars", "derived"):
        prior = [{**row, "date": "2026-11-30"} for row in feed[key] if row["date"] == future[0]]
        for row in prior:
            for field in ("available_at", "open_available_at", "close_available_at"):
                if field in row:
                    row[field] = "2026-11-30T15:00:00+08:00"
        feed[key] = [*prior, *feed[key]]
    for row in feed["raw_bars"]:
        if row["date"] == future[0]:
            row["close_available_at"] = future[0] + "T16:00:00+08:00"
    for row in feed["derived"]:
        if row["date"] == future[0]:
            row["available_at"] = future[0] + "T16:00:00+08:00"
    write_json(tmp_path / "feed.json", feed)
    for index in range(3):
        ok(run(*update_args, "--date", future[index], clock_at=future[index] + "T16:01:00+08:00"))
    for rid in releases:
        path = tmp_path / f"monthly-{rid}.json"
        ok(run("shadow", "report", "--ledger", str(tmp_path / "ledger"), "--version", rid, "--output", str(path)))
        first, recovered, filled = [day["result"] for day in json.loads(path.read_bytes())["days"]]
        assert first["decision_policy"]["monthly_deferral"] is True
        assert first["next_orders"] == [] and first["signal_status"] == "paused"
        assert first["strategy_state"]["active_deferral"]["scheduled_date"] == future[0]
        assert recovered["signal"]["scheduled_date"] == future[0]
        assert recovered["signal"]["actual_signal_date"] == future[1]
        assert filled["fills"] and filled["strategy_state"]["rebalance_anchor_date"] == future[1]
        assert filled["strategy_state"]["last_monthly_filled_target"] is not None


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
