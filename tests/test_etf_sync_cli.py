"""Offline acquisition mechanics: invented provider bytes, never real-market acceptance."""

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from cli_helpers import cli_env, ok, write_json
from cli_helpers import subprocess_cli as run
from test_etf_pool_cli import (
    SSE_ETF,
    SZSE_ETF,
    Fixture,
    etf_pool,
    run_formal_trailing_validation,
    weekdays,
)


@pytest.fixture
def acquisition(tmp_path):
    sessions = weekdays(8, "2026-11-19")
    fixture = Fixture(tmp_path / "incoming", sessions, etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")))
    fixture.complete()
    responses = {}
    responses["disclosures"] = {"announceCount": 0, "data": []}
    for descriptor in fixture.evidence:
        descriptor.update(available_at="2026-11-30T15:31:00+08:00", collected_at="2026-11-30T15:31:00+08:00")
        if descriptor["kind"] == "price_archive":
            payload = json.loads((fixture.directory / descriptor["path"]).read_bytes())
            request = descriptor["request"]
            symbol = ("sh" if request["exchange"] == "SSE" else "sz") + request["symbol"]
            prices = [[row["date"], str(row["open"]), str(row["close"]), str(row["high"]),
                       str(row["low"]), str(row["volume"] // 100)] for row in payload["records"]]
            descriptor["provider"] = "tencent-day-v1"
            payload = {"code": 0, "data": {symbol: {"day": prices}}}
            write_json(fixture.directory / descriptor["path"], payload)
            responses[symbol] = payload
        if descriptor["kind"] == "exchange_calendar":
            descriptor["request"]["end"] = "2026-12-01"
            write_json(fixture.directory / descriptor["path"], {"sessions": [*sessions, "2026-12-01"]})
    ok(fixture.sync(tmp_path))
    observed = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route = urlsplit(self.path)
            observed.append(self.path)
            query = parse_qs(route.query)
            if failure := responses.get("failure"):
                self.send_response(503 if failure == "http" else 200)
                self.end_headers()
                self.wfile.write(b"not JSON")
                return
            if route.path.endswith("/fqkline/get"):
                if (gate := responses.get("gate")) is not None and not gate["entered"].is_set():
                    gate["entered"].set()
                    gate["release"].wait(timeout=10)
                symbol, _, start, end, *_ = query["param"][0].split(",")
                payload = json.loads(json.dumps(responses[symbol]))
                payload["data"][symbol]["day"] = [
                    row for row in payload["data"][symbol]["day"] if start <= row[0] <= end
                ]
            elif route.path.endswith("/monthList"):
                year, month = map(int, query["month"][0].split("-"))
                days = 30 if month == 11 else 31
                payload = {"data": [{"jyrq": f"{year}-{month:02d}-{day:02d}",
                                     "jybz": "1" if f"{year}-{month:02d}-{day:02d}" in [*sessions, "2026-12-01"] else "0"}
                                    for day in range(1, days + 1)]}
            else:
                payload = [{"metadata": {"catalogid": "1945", "tabkey": "tab1"}, "data": [], "error": None}]
            raw = json.dumps(payload, sort_keys=True).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            observed.append(self.path)
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(responses["disclosures"]).encode())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    env = cli_env(PRAJNATRADE_TEST_ISOLATED="1", PRAJNATRADE_TEST_NOW="2026-11-30T16:00:00+08:00",
                  PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}")
    try:
        yield fixture, responses, observed, env
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def sync_args(tmp_path, fixture):
    pool = write_json(tmp_path / "pool.json", fixture.manifest["stock_pool"])
    return ("data", "sync-pool", "--data-root", str(tmp_path / "data"), "--pool", str(pool),
            "--start", fixture.sessions[0], "--through", fixture.sessions[-1])


def test_http_sync_is_content_addressed_and_reuses_build_across_collection_times(tmp_path, acquisition):
    fixture, responses, observed, env = acquisition
    args = sync_args(tmp_path, fixture)
    first = ok(run(*args, env=env))
    env["PRAJNATRADE_TEST_NOW"] = "2026-11-30T17:00:00+08:00"
    second = ok(run(*args, env=env))
    assert second["build_id"] == first["build_id"]
    assert any("/fqkline/get?" in path for path in observed)
    build = ok(run("data", "verify", "--data-root", str(tmp_path / "data")))
    assert build["quality"]["market_export_blockers"] == []
    assert build["market_through"] == "2026-11-30"
    acquired = [item for item in build["evidence"] if item["source"].startswith("https://web.ifzq.gtimg.cn/")]
    assert len(acquired) == 2
    for item in acquired:
        raw = (tmp_path / "data" / item["archive_path"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == item["sha256"]
        assert json.loads(raw) in responses.values()
    snapshot, feed = tmp_path / "snapshot.json", tmp_path / "feed.json"
    exported = ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snapshot)))
    shadow = ok(run("data", "export-shadow-feed", "--data-root", str(tmp_path / "data"),
                    "--through-date", fixture.sessions[-1], "--output", str(feed)))
    assert exported["build_id"] == shadow["build_id"] == first["build_id"]
    assert json.loads(snapshot.read_bytes())["raw_bars"] == json.loads(feed.read_bytes())["raw_bars"]
    run_formal_trailing_validation(tmp_path, snapshot, fixture.sessions, signal_cutoff="15:31")


def test_build_identity_ignores_import_collection_times_without_rewriting_legacy_builds(tmp_path, acquisition):
    fixture, _, _, env = acquisition
    legacy_id = (tmp_path / "data" / "current").read_text().strip()
    legacy_manifest = (tmp_path / "data" / "builds" / legacy_id / "manifest.json").read_bytes()
    first = ok(run(*sync_args(tmp_path, fixture), env=env))
    for descriptor in fixture.evidence:
        descriptor["collected_at"] = "2026-11-30T15:45:00+08:00"
    other = tmp_path / "other"
    ok(fixture.sync(other))
    second = ok(run(*sync_args(other, fixture), env=env))
    assert second["build_id"] == first["build_id"]
    assert (tmp_path / "data" / "builds" / legacy_id / "manifest.json").read_bytes() == legacy_manifest


def test_revisions_remain_replayable_and_bad_quotes_preserve_the_good_current(tmp_path, acquisition):
    fixture, responses, _, env = acquisition
    args = sync_args(tmp_path, fixture)
    original = ok(run(*args, env=env))
    responses["sh" + SSE_ETF]["data"]["sh" + SSE_ETF]["day"][-1][5] = "1001"
    corrected = ok(run(*args, env=env))
    assert corrected["build_id"] != original["build_id"]
    for build_id, expected_volume in ((original["build_id"], 100000), (corrected["build_id"], 100100)):
        output = tmp_path / (build_id + ".json")
        ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"),
               "--build-id", build_id, "--output", str(output)))
        bars = json.loads(output.read_bytes())["raw_bars"]
        assert [row["volume"] for row in bars if row["symbol"] == SSE_ETF][-1] == expected_volume
    pointer = (tmp_path / "data" / "current").read_bytes()
    responses["sh" + SSE_ETF]["data"]["sh" + SSE_ETF]["day"][-1][2] = "135.1235"
    failed = run(*args, env=env)
    assert failed.returncode == 2 and "off_tick_daily_quote" in failed.stderr
    assert (tmp_path / "data" / "current").read_bytes() == pointer
    assert ok(run("data", "export-shadow-feed", "--data-root", str(tmp_path / "data"),
                  "--through-date", fixture.sessions[-1], "--output", str(tmp_path / "still-good.json")))["build_id"] == corrected["build_id"]


def test_post_close_cutoff_and_default_latest_session_use_isolated_clock(tmp_path, acquisition):
    fixture, _, observed, env = acquisition
    args = sync_args(tmp_path, fixture)
    for clock in ("14:59:59", "15:00:00", "15:29:59", "15:30:59"):
        env["PRAJNATRADE_TEST_NOW"] = f"2026-11-30T{clock}+08:00"
        rejected = run(*args, env=env)
        assert rejected.returncode == 2 and "15:31 Asia/Shanghai" in rejected.stderr
        assert observed == []
    env["PRAJNATRADE_TEST_NOW"] = "2026-11-30T15:31:00+08:00"
    ok(run(*args, env=env))
    snapshot = tmp_path / "snapshot.json"
    ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snapshot)))
    last = [row for row in json.loads(snapshot.read_bytes())["raw_bars"] if row["date"] == "2026-11-30"]
    assert {row["close_available_at"] for row in last} == {"2026-11-30T15:31:00+08:00"}
    env["PRAJNATRADE_TEST_NOW"] = "2026-11-30T15:30:00+08:00"
    previous = ok(run(*args[:-2], env=env))
    assert previous["through_date"] == "2026-11-27"


def test_fresh_store_stays_blocked_and_query_failure_is_not_empty_evidence(tmp_path, acquisition):
    fixture, responses, _, env = acquisition
    fresh = tmp_path / "fresh"
    result = run(*sync_args(fresh, fixture), env=env)
    assert result.returncode == 2 and "independent SSE exchange calendar" in result.stderr
    assert "dividend" in result.stderr and not (fresh / "data" / "current").exists()
    assert list((fresh / "data" / "raw").glob("*/*"))
    assert list((fresh / "data" / "acquisitions").glob("*.json"))
    args = sync_args(tmp_path, fixture)
    good = ok(run(*args, env=env))
    responses["disclosures"] = {"error": "query unavailable", "data": []}
    failed = run(*args, env=env)
    assert failed.returncode == 2 and "disclosure query" in failed.stderr
    assert (tmp_path / "data" / "current").read_text().strip() == good["build_id"]


def test_concurrent_writer_merges_from_the_build_published_while_it_waited(tmp_path, acquisition):
    fixture, responses, _, env = acquisition
    args = sync_args(tmp_path, fixture)
    responses["sh" + SSE_ETF]["data"]["sh" + SSE_ETF]["day"][0][5] = "1001"
    gate = responses["gate"] = {"entered": threading.Event(), "release": threading.Event()}
    later_args = list(args)
    later_args[later_args.index("--start") + 1] = fixture.sessions[-1]
    with ThreadPoolExecutor(max_workers=2) as writers:
        first = writers.submit(run, *args, env=env)
        try:
            assert gate["entered"].wait(timeout=10)
            second = writers.submit(run, *later_args, env=env)
        finally:
            gate["release"].set()
        ok(first.result(timeout=30))
        latest = ok(second.result(timeout=30))
    snapshot = tmp_path / "snapshot.json"
    exported = ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snapshot)))
    assert exported["build_id"] == latest["build_id"]
    first_day = [row for row in json.loads(snapshot.read_bytes())["raw_bars"]
                 if row["date"] == fixture.sessions[0] and row["symbol"] == SSE_ETF]
    assert first_day[0]["volume"] == 100100


def test_missing_leading_calendar_cannot_silently_shorten_requested_history(tmp_path, acquisition):
    fixture, _, _, env = acquisition
    args = list(sync_args(tmp_path, fixture))
    original = ok(run(*args, env=env))
    args[args.index("--start") + 1] = "2026-11-18"
    failed = run(*args, env=env)
    assert failed.returncode == 2 and "independent calendar coverage on 2026-11-18" in failed.stderr
    assert (tmp_path / "data" / "current").read_text().strip() == original["build_id"]


def test_transport_parse_and_publication_failures_leave_previous_good_build_current(tmp_path, acquisition):
    fixture, responses, _, env = acquisition
    args = sync_args(tmp_path, fixture)
    original = ok(run(*args, env=env))
    for failure in ("http", "malformed"):
        responses["failure"] = failure
        assert run(*args, env=env).returncode == 2
        assert (tmp_path / "data" / "current").read_text().strip() == original["build_id"]
    responses.pop("failure")
    responses["sh" + SSE_ETF]["data"]["sh" + SSE_ETF]["day"][-1][5] = "1002"
    env["PRAJNATRADE_TEST_FAILPOINT"] = "data_before_publish"
    rejected = run(*args, env=env)
    assert rejected.returncode == 2 and "data_before_publish" in rejected.stderr
    assert ok(run("data", "verify", "--data-root", str(tmp_path / "data")))["build_id"] == original["build_id"]


def test_clock_override_requires_timezone_and_isolated_numeric_loopback(tmp_path, acquisition):
    fixture, _, observed, env = acquisition
    args = sync_args(tmp_path, fixture)
    env["PRAJNATRADE_TEST_NOW"] = "2026-11-30T16:00:00"
    result = run(*args, env=env)
    assert result.returncode == 2 and "explicit timezone" in result.stderr
    env.update(PRAJNATRADE_TEST_NOW="2026-11-30T16:00:00+08:00", PRAJNATRADE_TEST_ISOLATED="0")
    result = run(*args, env=env)
    assert result.returncode == 2 and "isolated process" in result.stderr
    env.update(PRAJNATRADE_TEST_ISOLATED="1", PRAJNATRADE_TEST_PROVIDER_URL="http://example.com")
    result = run(*args, env=env)
    assert result.returncode == 2 and "numeric loopback" in result.stderr
    assert observed == []
