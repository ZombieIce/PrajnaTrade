"""Offline acquisition mechanics: invented provider bytes, never real-market acceptance."""

import hashlib
import io
import json
import struct
import threading
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from cli_helpers import cli_env, ok, write_json
from cli_helpers import subprocess_cli as run
from test_etf_pool_cli import (
    RULE_SOURCE,
    SSE_ETF,
    SZSE_ETF,
    Fixture,
    etf_pool,
    run_formal_trailing_validation,
    weekdays,
)

from prajnatrade import market_provider


def build_tdx_zip(day: str, market_rows: dict[str, list[dict]]) -> bytes:
    """Build a valid TDX g4day/{ymd}.zip archive with 150B .cod records and 512B .md1 blocks."""
    ymd_short = day.replace("-", "")[2:]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for market, rows in market_rows.items():
            cod = bytearray()
            md1 = bytearray()
            for seq, row in enumerate(rows):
                rec = bytearray(150)
                rec[0:6] = row["code"].encode("ascii")
                struct.pack_into("<H", rec, 32, seq)
                name_bytes = row.get("name", f"ETF{row['code']}").encode("gbk")[:31]
                rec[40 : 40 + len(name_bytes)] = name_bytes
                cod.extend(rec)

                blk = bytearray(512)
                struct.pack_into("<d", blk, 4, float(row["prev_close"]))
                struct.pack_into(
                    "<4d", blk, 12,
                    float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]),
                )
                struct.pack_into("<Q", blk, 56, int(row["volume"]))
                struct.pack_into("<d", blk, 72, float(row["amount"]))
                md1.extend(blk)
            cod_info = zipfile.ZipInfo(f"{market}{ymd_short}.cod", date_time=(2026, 1, 1, 0, 0, 0))
            md1_info = zipfile.ZipInfo(f"{market}{ymd_short}.md1", date_time=(2026, 1, 1, 0, 0, 0))
            archive.writestr(cod_info, bytes(cod))
            archive.writestr(md1_info, bytes(md1))
    return buf.getvalue()


def build_test_pdf(text: str) -> bytes:
    """Build a minimal FlateDecode PDF containing UTF-16BE text for offline parser tests."""
    payload = text.encode("utf-16-be").hex().upper()
    stream = zlib.compress(f"BT /F1 12 Tf <FEFF{payload}> Tj ET".encode("ascii"))
    return (
        b"%PDF-1.4\n1 0 obj << /Length "
        + str(len(stream)).encode("ascii")
        + b" >>\nstream\n"
        + stream
        + b"\nendstream\nendobj\n%%EOF\n"
    )


def _seed_route_a(tmp_path, sessions, pool, *, listings=None, root_name="data"):
    """Seed only low-frequency Route A prerequisites (SSE calendar + ETF security_profile)."""
    incoming = tmp_path / "seed-incoming"
    fixture = Fixture(incoming, sessions, pool)
    fixture.calendar("SSE")
    for sec in pool["securities"]:
        overrides = (listings or {}).get(sec["symbol"], {})
        fixture.add(
            f"listing-{sec['symbol']}",
            "security_profile",
            {
                "board": "etf",
                "listing_date": "2020-01-02",
                "price_limit_rate": "0.10",
                "rule_source": RULE_SOURCE,
                **overrides,
            },
            {"exchange": sec["exchange"], "symbol": sec["symbol"], "start": sessions[0], "end": sessions[-1]},
        )
    source = write_json(incoming / "sync.json", fixture.manifest)
    ok(run("data", "sync", "--data-root", str(tmp_path / root_name), "--input", str(source)))
    return fixture


def _make_mock_server(sessions, base_prices=None):
    """Create a thread-safe loopback HTTP mock covering every #143 production endpoint."""
    base_prices = base_prices or {SSE_ETF: 135.123, SZSE_ETF: 1.234}
    responses: dict = {
        "disclosures": {"announceCount": 0, "data": []},
        "szse_ann_pages": {},
        "szse_1798": {},
        "em_ann": {},
        "pdfs": {},
        "sina": {},
        "tdx_overrides": {},
        "tdx_missing_days": set(),
        "month_sessions": {},
        "tencent_drop_host": None,
        "sse_listing": {"result": [], "pageHelp": {"total": 0}},
    }

    for exchange, code in (("SSE", SSE_ETF), ("SZSE", SZSE_ETF)):
        pref = ("sh" if exchange == "SSE" else "sz") + code
        base = base_prices[code]
        days = []
        for idx, day in enumerate(sessions):
            px = round(base + 0.001 * (idx % 3), 3)
            days.append([day, str(px), str(px), str(round(px + 0.002, 3)), str(round(px - 0.002, 3)), "1000"])
        responses[pref] = {"code": 0, "data": {pref: {"day": days}}}
        responses["sina"][pref] = {
            "qfq": {"total": 1, "data": [{"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.0000"}]},
            "hfq": {"total": 1, "data": [{"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.0000"}]},
        }

    observed: list[str] = []

    def _default_tdx_zip(day: str) -> bytes:
        if day in responses["tdx_missing_days"]:
            return b""
        market_rows = {"sh": [], "sz": []}
        for _exchange, market, code in (("SSE", "sh", SSE_ETF), ("SZSE", "sz", SZSE_ETF)):
            pref = market + code
            series = responses[pref]["data"][pref]["day"]
            row_map = {r[0]: r for r in series}
            override = responses["tdx_overrides"].get((code, day))
            if override is not None:
                market_rows[market].append({"code": code, **override})
                continue
            r = row_map.get(day)
            if r is None:
                continue
            idx = next(i for i, item in enumerate(series) if item[0] == day)
            prev_close = float(series[idx - 1][2]) if idx > 0 else float(r[1])
            vol_shares = int(float(r[5]) * 100)
            close = float(r[2])
            market_rows[market].append({
                "code": code,
                "prev_close": prev_close,
                "open": float(r[1]),
                "high": float(r[3]),
                "low": float(r[4]),
                "close": close,
                "volume": vol_shares,
                "amount": round(vol_shares * close, 2),
            })
        return build_tdx_zip(day, market_rows)

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            route = urlsplit(self.path)
            observed.append(self.path)
            query = parse_qs(route.query)
            if failure := responses.get("failure"):
                self._send(503 if failure == "http" else 200, b"not JSON", "text/plain")
                return

            if route.path.endswith("/fqkline/get"):
                drop_host = responses.get("tencent_drop_host")
                if drop_host and route.path.startswith(f"/{drop_host}/"):
                    self._send(503, b"host throttled", "text/plain")
                    return
                if (gate := responses.get("gate")) is not None and not gate["entered"].is_set():
                    gate["entered"].set()
                    gate["release"].wait(timeout=10)
                symbol, _, start, end, *_ = query["param"][0].split(",")
                payload = json.loads(json.dumps(responses[symbol]))
                payload["data"][symbol]["day"] = [
                    row for row in payload["data"][symbol]["day"] if start <= row[0] <= end
                ]
                self._send(200, json.dumps(payload, sort_keys=True).encode())
                return

            if "/products/data/data/g4day/" in route.path:
                ymd = route.path.rsplit("/", 1)[-1].replace(".zip", "")
                day = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"
                if day in responses["tdx_missing_days"]:
                    self._send(404, b"missing", "text/plain")
                    return
                self._send(200, _default_tdx_zip(day), "application/zip")
                return

            if route.path.endswith("/monthList"):
                ym = query["month"][0]
                year, month = map(int, ym.split("-"))
                if ym in responses["month_sessions"]:
                    custom = responses["month_sessions"][ym]
                    if custom is None:
                        self._send(200, json.dumps({"data": []}).encode())
                        return
                    open_set = set(custom)
                else:
                    open_set = set(sessions)
                days = 30 if month in (4, 6, 9, 11) else (28 if month == 2 else 31)
                payload = {
                    "data": [
                        {"jyrq": f"{year}-{month:02d}-{d:02d}", "jybz": "1" if f"{year}-{month:02d}-{d:02d}" in open_set else "0"}
                        for d in range(1, days + 1)
                    ]
                }
                self._send(200, json.dumps(payload).encode())
                return

            if route.path.endswith("/ShowReport/data"):
                cat = query.get("CATALOGID", [""])[0]
                if cat == "1798":
                    if not all(k in query for k in ("txtDmorjc", "txtKsrq", "txtZzrq")):
                        self._send(400, b"missing case-sensitive 1798 params", "text/plain")
                        return
                    sym = query["txtDmorjc"][0]
                    ksrq, zzrq = query["txtKsrq"][0], query["txtZzrq"][0]
                    page = int(query.get("PAGENO", ["1"])[0])
                    cfg = responses["szse_1798"].get(sym)
                    if callable(cfg):
                        payload = cfg(sym, ksrq, zzrq, page)
                    elif isinstance(cfg, dict) and "raw" in cfg:
                        payload = cfg["raw"]
                    else:
                        rows = [
                            r for r in (cfg or [])
                            if ksrq <= r["tpkssj"][:10] <= zzrq
                        ]
                        payload = [{
                            "metadata": {"catalogid": "1798", "tabkey": "tab1", "recordcount": len(rows), "pagecount": 1 if rows else 0},
                            "data": rows,
                            "error": None,
                        }]
                    self._send(200, json.dumps(payload).encode())
                    return
                payload = [{"metadata": {"catalogid": "1945", "tabkey": "tab1"}, "data": [], "error": None}]
                self._send(200, json.dumps(payload).encode())
                return

            if route.path.endswith("/api/security/ann"):
                if query.get("ann_type", [""])[0] != "FUND":
                    self._send(200, json.dumps({"success": 1, "error": "", "data": {"total_hits": 0, "list": []}}).encode())
                    return
                sym = query["stock_list"][0]
                page = int(query.get("page_index", ["1"])[0])
                cfg = responses["em_ann"].get(sym)
                if callable(cfg):
                    payload = cfg(sym, query, page)
                elif isinstance(cfg, list):
                    page_size = int(query.get("page_size", ["50"])[0])
                    start_i = (page - 1) * page_size
                    payload = {
                        "success": 1,
                        "error": "",
                        "data": {"total_hits": len(cfg), "list": cfg[start_i : start_i + page_size]},
                    }
                else:
                    payload = {"success": 1, "error": "", "data": {"total_hits": 0, "list": []}}
                self._send(200, json.dumps(payload).encode())
                return

            if route.path.endswith(".pdf"):
                key = route.path.rsplit("/", 1)[-1]
                pdf_bytes = responses["pdfs"].get(key) or responses["pdfs"].get(route.path)
                if pdf_bytes is None:
                    self._send(404, b"missing pdf", "text/plain")
                    return
                self._send(200, pdf_bytes, "application/pdf")
                return

            if route.path.endswith("/qfq.js") or route.path.endswith("/hfq.js"):
                parts = route.path.split("/")
                pref, kind_js = parts[-2], parts[-1]
                kind = kind_js.replace(".js", "")
                cfg = responses["sina"].get(pref, {}).get(kind)
                if isinstance(cfg, bytes):
                    self._send(200, cfg, "application/javascript")
                    return
                body = f"var {pref}{kind}={json.dumps(cfg)}/* mock-b64 */".encode()
                self._send(200, body, "application/javascript")
                return

            if route.path.endswith("/commonQuery.do"):
                self._send(200, json.dumps(responses["sse_listing"]).encode())
                return

            self._send(404, b"unknown route", "text/plain")

        def do_POST(self):
            observed.append(self.path)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "error" in responses.get("disclosures", {}):
                self._send(200, json.dumps(responses["disclosures"]).encode())
                return
            sym = body["stock"][0]
            page = body["pageNum"]
            page_size = body["pageSize"]
            cfg = responses["szse_ann_pages"].get(sym)
            if callable(cfg):
                payload = cfg(sym, body, page)
            elif isinstance(cfg, list):
                start_i = (page - 1) * page_size
                payload = {"announceCount": len(cfg), "data": cfg[start_i : start_i + page_size]}
            else:
                payload = responses["disclosures"]
            self._send(200, json.dumps(payload).encode())

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    return server, thread, responses, observed


@contextmanager
def _mock_server(sessions, base_prices=None):
    server, thread, responses, observed = _make_mock_server(sessions, base_prices=base_prices)
    try:
        yield server, responses, observed
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def acquisition(tmp_path):
    sessions = weekdays(8, "2026-11-19")
    fixture = Fixture(tmp_path / "incoming", sessions, etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE")))
    fixture.complete()
    server, thread, responses, observed = _make_mock_server(sessions)
    responses["month_sessions"]["2026-12"] = [d for d in [*sessions, "2026-12-01"] if d.startswith("2026-12")]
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

    env = cli_env(
        PRAJNATRADE_TEST_ISOLATED="1",
        PRAJNATRADE_TEST_NOW="2026-11-30T16:00:00+08:00",
        PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}",
    )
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
    assert any("/products/data/data/g4day/" in path for path in observed)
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


def test_missing_seed_fails_closed_and_query_failure_is_not_empty_evidence(tmp_path, acquisition):
    fixture, responses, _, env = acquisition
    fresh = tmp_path / "fresh"
    result = run(*sync_args(fresh, fixture), env=env)
    assert result.returncode == 2
    assert "independent SSE exchange calendar" in result.stderr
    assert "ETF historical listing and dated price-limit rule" in result.stderr
    assert not (fresh / "data" / "current").exists()

    # Omitting --start on an un-synced store also fails closed
    pool = write_json(tmp_path / "pool-no-start.json", fixture.manifest["stock_pool"])
    no_start = run("data", "sync-pool", "--data-root", str(tmp_path / "data"), "--pool", str(pool), env=env)
    assert no_start.returncode == 2 and "--start" in no_start.stderr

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


def test_route_a_seed_only_sync_pool_to_shadow_update_end_to_end(tmp_path):
    """Starting from only SSE calendar + security_profile seeds, sync-pool -> export-shadow-feed -> shadow update."""
    all_sessions = weekdays(22, "2026-10-12")
    pool = etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE"))
    _seed_route_a(tmp_path, all_sessions, pool, listings={SZSE_ETF: {"price_limit_rate": "0.20"}})
    pool_path = write_json(tmp_path / "pool.json", pool)

    server, thread, responses, _ = _make_mock_server(all_sessions)
    responses["month_sessions"]["2026-10"] = [d for d in all_sessions if d.startswith("2026-10")]
    responses["month_sessions"]["2026-11"] = [d for d in all_sessions if d.startswith("2026-11")]
    through = all_sessions[-2]
    next_day = all_sessions[-1]
    env = cli_env(
        PRAJNATRADE_TEST_ISOLATED="1",
        PRAJNATRADE_TEST_NOW=f"{through}T16:00:00+08:00",
        PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}",
    )
    try:
        # Omitting --start on a seed-only build (never synced yet) fails closed
        no_start = run("data", "sync-pool", "--data-root", str(tmp_path / "data"), "--pool", str(pool_path), env=env)
        assert no_start.returncode == 2 and "--start" in no_start.stderr

        synced = ok(run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", all_sessions[0], "--through", through, env=env,
        ))
        assert synced["through_date"] == through
        assert synced["pool_start"] == all_sessions[0]
        assert synced["backfilled_sessions"] == 21

        verified = ok(run("data", "verify", "--data-root", str(tmp_path / "data")))
        assert verified["quality"]["market_export_blockers"] == []

        snapshot = tmp_path / "snapshot.json"
        feed = tmp_path / "shadow-feed.json"
        ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snapshot)))
        shadow_export = ok(run(
            "data", "export-shadow-feed", "--data-root", str(tmp_path / "data"),
            "--through-date", through, "--output", str(feed),
        ))
        assert shadow_export["next_session"] == next_day
        feed_doc = json.loads(feed.read_bytes())
        assert feed_doc["schema_version"] == 3 and feed_doc["calendar"][-1]["date"] == next_day

        # Seal, run Formal trailing Validation, approve manual tracking, and run shadow update on feed!
        from test_version_review_cli import observation_input

        context = run_formal_trailing_validation(tmp_path, snapshot, all_sessions[:-1], signal_cutoff="15:31")
        trusted = ("--store", str(tmp_path / "trusted"))
        project = ("--project", str(tmp_path / "project"))
        cal_path = write_json(tmp_path / "cal.json", {
            "schema_version": 1, "data_kind": "real", "source": "invented acceptance calendar",
            "sessions": [through, next_day],
        })
        approved = ok(run(
            "round", "review", *project, *trusted,
            "--round-id", context["round_id"], "--version-id", context["version_id"],
            "--decision", "approve", "--reviewer", "op", "--reason", "e2e",
            "--calendar", str(cal_path), "--input", str(write_json(tmp_path / "observe.json", observation_input(sessions=3))),
            clock_at=f"{all_sessions[-3]}T18:00:00+08:00",
        ))
        release_id = approved["tracking"]["release_id"]
        opening = write_json(tmp_path / "opening.json", {
            "schema_version": 1, "scope": "real", "start_date": through,
            "cash": 100000, "cash_evidence": "invented cash statement",
        })
        account = ok(run(
            "shadow", "freeze-opening", *trusted, "--snapshot-store", str(tmp_path / "snapshots"),
            "--snapshot-id", context["snapshot_id"], "--input", str(opening),
        ))
        ledger = tmp_path / "ledger"
        ok(run(
            "shadow", "open", *trusted, "--ledger", str(ledger),
            "--release-id", release_id, "--opening-account-id", account["opening_account_id"],
        ))
        updated = ok(run(
            "shadow", "update", "--ledger", str(ledger), *trusted, "--data", str(feed),
            "--date", through, "--corrections-store", str(tmp_path / "snapshots"),
            "--plugin-config", str(context["plugin_config"]),
            clock_at=f"{through}T16:00:00+08:00",
        ))
        assert [item["status"] for item in updated["versions"]] == ["committed"]
        report_path = tmp_path / "shadow-report.json"
        ok(run("shadow", "report", "--ledger", str(ledger), "--version", release_id, "--output", str(report_path)))
        days = json.loads(report_path.read_bytes())["days"]
        assert len(days) == 1 and days[0]["date"] == through and days[0]["result"]["next_orders"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_tdx_binary_decode_ex_div_reference_and_full_day_suspension(tmp_path):
    """TDX exact share volume (+-50 shares vs Tencent), ex-div price_reference, and OHLC=0 suspension."""
    sessions = weekdays(6, "2026-09-14")
    pool = etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE"))
    _seed_route_a(tmp_path, sessions, pool)
    pool_path = write_json(tmp_path / "pool.json", pool)

    server, thread, responses, _ = _make_mock_server(sessions)
    responses["month_sessions"]["2026-09"] = sessions
    ex_day = sessions[2]
    susp_day = sessions[3]
    # SSE_ETF exact share volume 100035 vs Tencent 1000 lots (100000 shares); ex_day drops close by 1.275
    sse_pref = "sh" + SSE_ETF
    for idx, day in enumerate(sessions):
        px = 135.123 if idx < 2 else 133.848
        responses[sse_pref]["data"][sse_pref]["day"][idx] = [day, str(px), str(px), str(px), str(px), "1000"]
    responses["tdx_overrides"][(SSE_ETF, ex_day)] = {
        "prev_close": 133.848, "open": 133.848, "high": 133.848, "low": 133.848, "close": 133.848,
        "volume": 100035, "amount": round(100035 * 133.848, 2),
    }
    responses["sina"][sse_pref] = {
        "qfq": {"total": 2, "data": [
            {"d": ex_day, "f": "1", "s": "1.0000", "u": "0.0000"},
            {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "1.2750"},
        ]},
        "hfq": {"total": 2, "data": [
            {"d": ex_day, "f": "1", "s": "1.0000", "u": "1.2750"},
            {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.0000"},
        ]},
    }
    div_pdf = build_test_pdf(
        f"基金主代码 {SSE_ETF}\n本次分红方案（单位：元/10 份基金份额）\n12.75\n"
        f"权益登记日\n{sessions[1][:4]} 年 {int(sessions[1][5:7])} 月 {int(sessions[1][8:10])} 日（场内）\n"
        f"除息日\n{ex_day[:4]} 年 {int(ex_day[5:7])} 月 {int(ex_day[8:10])} 日\n"
        f"现金红利发放日\n{sessions[4][:4]} 年 {int(sessions[4][5:7])} 月 {int(sessions[4][8:10])} 日（场内）\n"
    )
    responses["em_ann"][SSE_ETF] = [{
        "art_code": "ANDIV001", "title": "国债ETF分红公告",
        "notice_date": f"{sessions[0]} 00:00:00", "display_time": f"{sessions[0]} 18:00:00",
    }]
    responses["pdfs"]["H2_ANDIV001_1.pdf"] = div_pdf

    # SZSE_ETF full-day suspension on susp_day: TDX has OHLC=0, vol=0, prev_close=1.236; Tencent omits day
    sz_pref = "sz" + SZSE_ETF
    responses[sz_pref]["data"][sz_pref]["day"] = [
        row for row in responses[sz_pref]["data"][sz_pref]["day"] if row[0] != susp_day
    ]
    responses["tdx_overrides"][(SZSE_ETF, susp_day)] = {
        "prev_close": 1.236, "open": 0.0, "high": 0.0, "low": 0.0, "close": 0.0, "volume": 0, "amount": 0.0,
    }
    responses["szse_1798"][SZSE_ETF] = [{
        "zqdm": SZSE_ETF, "zqjc": "豆粕ETF",
        "tpkssj": f"{susp_day} 开市", "fpkssj": f"{sessions[4]} 开市",
        "tpsj": "1天", "tpyy": "重大事项",
    }]

    env = cli_env(
        PRAJNATRADE_TEST_ISOLATED="1",
        PRAJNATRADE_TEST_NOW=f"{sessions[-1]}T16:00:00+08:00",
        PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}",
    )
    try:
        ok(run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[-1], env=env,
        ))
        snapshot = tmp_path / "snapshot.json"
        ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snapshot)))
        snap = json.loads(snapshot.read_bytes())
        bars = {(r["symbol"], r["date"]): r for r in snap["raw_bars"]}
        assert bars[SSE_ETF, ex_day]["volume"] == 100035
        assert bars[SSE_ETF, ex_day]["previous_close"] == 135.123
        assert bars[SSE_ETF, ex_day]["ex_right_reference"] == 133.848
        assert bars[SZSE_ETF, susp_day]["trading_status"] == "suspended"
        assert bars[SZSE_ETF, susp_day]["volume"] is None
        assert bars[SZSE_ETF, susp_day]["previous_close"] == 1.236
        assert len(snap["corporate_actions"]) == 1
        assert snap["corporate_actions"][0]["cash_per_share"] == 1.275
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_szse_1798_intraday_partial_halt_pagination_and_sse_halt_pdf(tmp_path):
    """Test SZSE 1798 paginated partial_halt + EastMoney paginated FUND halt PDF & failure modes."""
    sessions = weekdays(6, "2026-11-25")
    pool = etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE"))
    _seed_route_a(tmp_path, sessions, pool)
    pool_path = write_json(tmp_path / "pool.json", pool)

    server, thread, responses, _ = _make_mock_server(sessions)
    responses["month_sessions"]["2026-11"] = [d for d in sessions if d.startswith("2026-11")]
    responses["month_sessions"]["2026-12"] = [d for d in sessions if d.startswith("2026-12")]
    halt_day = sessions[3]  # 2026-11-30

    # SZSE 1798 multi-page (2 pages) with partial_halt on halt_day
    def szse_1798_paged(sym, ksrq, zzrq, page):
        if page == 1:
            return [{
                "metadata": {"catalogid": "1798", "tabkey": "tab1", "recordcount": 2, "pagecount": 2},
                "data": [{"zqdm": sym, "zqjc": "标普ETF", "tpkssj": f"{sessions[1]} 开市",
                          "fpkssj": f"{sessions[1]} 10:30:00", "tpsj": "1小时", "tpyy": "溢价"}],
                "error": None,
            }]
        return [{
            "metadata": {"catalogid": "1798", "tabkey": "tab1", "recordcount": 2, "pagecount": 2},
            "data": [{"zqdm": sym, "zqjc": "标普ETF", "tpkssj": f"{halt_day} 开市",
                      "fpkssj": f"{halt_day} 10:30:00", "tpsj": "1小时", "tpyy": "溢价"}],
            "error": None,
        }]

    responses["szse_1798"][SZSE_ETF] = szse_1798_paged
    # SZSE annList multi-page (returns 55 generic non-dividend notices across 2 pages; real SZSE uses list secCode)
    responses["szse_ann_pages"][SZSE_ETF] = [
        {"secCode": [SZSE_ETF], "publishTime": f"{halt_day} 12:00:00", "title": f"溢价风险提示 {i}", "attachPath": ""}
        for i in range(55)
    ]

    # SSE EastMoney multi-page (55 rows): includes boilerplate "调整长期停牌股票估值方法" (ignored) + real halt PDF
    em_rows = [
        {"art_code": f"ANBOILER{i}", "title": "调整长期停牌股票估值方法的公告",
         "notice_date": f"{halt_day} 00:00:00", "display_time": f"{halt_day} 08:00:00"}
        for i in range(54)
    ]
    em_rows.append({
        "art_code": "ANHALT01", "title": "纳指ETF二级市场交易价格溢价风险提示及临时停牌公告",
        "notice_date": f"{halt_day} 00:00:00", "display_time": f"{sessions[2]} 19:00:00",
    })
    responses["em_ann"][SSE_ETF] = em_rows
    responses["pdfs"]["H2_ANHALT01_1.pdf"] = build_test_pdf(
        f"交易代码：{SSE_ETF}，本基金将于 {halt_day[:4]} 年 {int(halt_day[5:7])} 月 {int(halt_day[8:10])} 日"
        "开市起至当日 10:30 停牌。"
    )

    env = cli_env(
        PRAJNATRADE_TEST_ISOLATED="1",
        PRAJNATRADE_TEST_NOW=f"{sessions[-1]}T16:00:00+08:00",
        PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}",
    )
    try:
        good = ok(run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[-1], env=env,
        ))
        snap_path = tmp_path / "snap.json"
        ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snap_path)))
        bars = {(r["symbol"], r["date"]): r for r in json.loads(snap_path.read_bytes())["raw_bars"]}
        for sym in (SSE_ETF, SZSE_ETF):
            assert bars[sym, halt_day]["trading_status"] == "partial_halt"
            assert bars[sym, halt_day]["halt"] == {
                "start": f"{halt_day}T09:30:00+08:00",
                "end": f"{halt_day}T10:30:00+08:00",
            }
            assert bars[sym, halt_day]["status_evidence_id"] != bars[sym, halt_day]["open_source"]["evidence_id"]

        # Unparseable SSE halt PDF must fail closed and preserve current build
        responses["pdfs"]["H2_ANHALT01_1.pdf"] = build_test_pdf(f"代码 {SSE_ETF} 停牌时间另行通知")
        bad = run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[-1], env=env,
        )
        assert bad.returncode == 2 and "halt window" in bad.stderr
        assert (tmp_path / "data" / "current").read_text().strip() == good["build_id"]

        # Unrelated secCode in SZSE annList must fail closed
        responses["pdfs"]["H2_ANHALT01_1.pdf"] = build_test_pdf(
            f"交易代码：{SSE_ETF}，本基金将于 {halt_day[:4]} 年 {int(halt_day[5:7])} 月 {int(halt_day[8:10])} 日"
            "开市起至当日 10:30 停牌。"
        )
        responses["szse_ann_pages"][SZSE_ETF] = [
            {"secCode": ["159999"], "publishTime": f"{halt_day} 12:00:00", "title": "unrelated", "attachPath": ""}
        ]
        bad_sec = run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[-1], env=env,
        )
        assert bad_sec.returncode == 2 and "unrelated security" in bad_sec.stderr
        assert (tmp_path / "data" / "current").read_text().strip() == good["build_id"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_sina_su_invariants_and_unverified_dividend_conflicts_fail_closed(tmp_path):
    """Broken Sina qfq/hfq invariants or unverified Sina dividend events must fail closed."""
    sessions = weekdays(5, "2026-09-14")
    pool = etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE"))
    _seed_route_a(tmp_path, sessions, pool)
    pool_path = write_json(tmp_path / "pool.json", pool)

    server, thread, responses, _ = _make_mock_server(sessions)
    responses["month_sessions"]["2026-09"] = sessions
    env = cli_env(
        PRAJNATRADE_TEST_ISOLATED="1",
        PRAJNATRADE_TEST_NOW=f"{sessions[-1]}T16:00:00+08:00",
        PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}",
    )
    try:
        # 1. Broken qfq.u + hfq.u invariant
        responses["sina"]["sh" + SSE_ETF] = {
            "qfq": {"total": 2, "data": [
                {"d": sessions[2], "f": "1", "s": "1.0000", "u": "0.0000"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.5000"},
            ]},
            "hfq": {"total": 2, "data": [
                {"d": sessions[2], "f": "1", "s": "1.0000", "u": "0.4000"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.0000"},
            ]},
        }
        bad_inv = run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[-1], env=env,
        )
        assert bad_inv.returncode == 2 and "invariant violated" in bad_inv.stderr

        # 2. Valid Sina cash dividend with NO official announcement PDF must fail closed (no fake no_events)
        responses["sina"]["sh" + SSE_ETF] = {
            "qfq": {"total": 2, "data": [
                {"d": sessions[2], "f": "1", "s": "1.0000", "u": "0.0000"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.5000"},
            ]},
            "hfq": {"total": 2, "data": [
                {"d": sessions[2], "f": "1", "s": "1.0000", "u": "0.5000"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.0000"},
            ]},
        }
        unverified = run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[-1], env=env,
        )
        assert unverified.returncode == 2 and "without official implementation terms" in unverified.stderr
        assert not (tmp_path / "data" / "current").read_text().strip() == ""  # seed build preserved
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_missed_days_automatic_backfill_and_skipped_session_guard(tmp_path):
    """Omitting --start automatically backfills missed days; skipping sessions or missing TDX fails closed."""
    sessions = weekdays(10, "2026-11-19")
    pool = etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE"))
    _seed_route_a(tmp_path, sessions, pool)
    pool_path = write_json(tmp_path / "pool.json", pool)

    server, thread, responses, _ = _make_mock_server(sessions)
    responses["month_sessions"]["2026-11"] = [d for d in sessions if d.startswith("2026-11")]
    responses["month_sessions"]["2026-12"] = [d for d in sessions if d.startswith("2026-12")]

    env = cli_env(
        PRAJNATRADE_TEST_ISOLATED="1",
        PRAJNATRADE_TEST_NOW=f"{sessions[4]}T16:00:00+08:00",
        PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}",
    )
    try:
        # Initial sync through sessions[4]
        initial = ok(run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[4], env=env,
        ))
        assert initial["through_date"] == sessions[4]

        # Advance clock across several missed trading days to sessions[-2] (16:00)
        env["PRAJNATRADE_TEST_NOW"] = f"{sessions[-2]}T16:00:00+08:00"

        # 1. Explicit --start that skips intermediate sessions fails closed
        skipped = run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[7], env=env,
        )
        assert skipped.returncode == 2 and "skips confirmed trading session" in skipped.stderr
        assert (tmp_path / "data" / "current").read_text().strip() == initial["build_id"]

        # 2. Missing intermediate TDX zip fails closed and preserves current
        responses["tdx_missing_days"].add(sessions[6])
        broken = run("data", "sync-pool", "--data-root", str(tmp_path / "data"), "--pool", str(pool_path), env=env)
        assert broken.returncode == 2
        assert (tmp_path / "data" / "current").read_text().strip() == initial["build_id"]
        responses["tdx_missing_days"].discard(sessions[6])

        # 3. Omitting --start and --through catches up sessions[5..8] atomically
        caught_up = ok(run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"), "--pool", str(pool_path), env=env,
        ))
        assert caught_up["pool_start"] == sessions[0]
        assert caught_up["fetch_start"] == sessions[5]
        assert caught_up["through_date"] == sessions[-2]
        assert caught_up["backfilled_sessions"] == 4

        feed = tmp_path / "shadow.json"
        shadow = ok(run(
            "data", "export-shadow-feed", "--data-root", str(tmp_path / "data"),
            "--through-date", sessions[-2], "--output", str(feed),
        ))
        assert shadow["next_session"] == sessions[-1]
        snap = json.loads(feed.read_bytes())
        assert sorted({r["date"] for r in snap["raw_bars"]}) == sessions[:-1]

        # 4. Unpublished SZSE next month (empty []) fails closed on sync-pool when no later session in month
        last_nov = "2026-11-30"
        responses["month_sessions"]["2026-12"] = None
        env["PRAJNATRADE_TEST_NOW"] = f"{last_nov}T16:00:00+08:00"
        new_root = tmp_path / "empty-next"
        _seed_route_a(tmp_path, sessions, pool, root_name="empty-next")
        unpub = run(
            "data", "sync-pool", "--data-root", str(new_root),
            "--pool", str(pool_path), "--start", sessions[0], "--through", last_nov, env=env,
        )
        assert unpub.returncode == 2 and "incomplete" in unpub.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_transport_hardening_tls_throttle_retries_and_tencent_rotation(monkeypatch):
    """Verify OP_IGNORE_UNEXPECTED_EOF, Connection: close, retry recovery, 3-host rotation, and EM throttle."""
    import ssl as _ssl

    ctx = market_provider.ssl_context()
    if hasattr(_ssl, "OP_IGNORE_UNEXPECTED_EOF"):
        assert ctx.options & _ssl.OP_IGNORE_UNEXPECTED_EOF

    attempts = {"tencent_host1": 0, "retry_503": 0, "em": 0}
    seen_headers: list[dict] = []

    class TransportHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen_headers.append(dict(self.headers))
            route = urlsplit(self.path)
            if route.path.startswith("/web.ifzq.gtimg.cn/"):
                attempts["tencent_host1"] += 1
                self.send_response(503)
                self.end_headers()
                self.wfile.write(b"busy")
                return
            if route.path.startswith("/proxy.finance.qq.com/"):
                payload = {"code": 0, "data": {"sh511260": {"day": [["2026-11-30", "135.1", "135.1", "135.2", "135.0", "100"]]}}}
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())
                return
            if route.path.startswith("/retry-test/"):
                attempts["retry_503"] += 1
                if attempts["retry_503"] == 1:
                    self.send_response(503)
                    self.end_headers()
                    self.wfile.write(b"transient")
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"ok")
                return
            if route.path.startswith("/404-test/"):
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"missing")
                return
            if route.path.startswith("/np-anotice-stock.eastmoney.com/"):
                attempts["em"] += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return
            self.send_response(302)
            self.send_header("Location", "https://evil.example/")
            self.end_headers()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), TransportHandler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        monkeypatch.setattr(market_provider, "_LAST_REQUEST_AT", {})
        monkeypatch.setattr(market_provider, "_HOST_LOCKS", {})
        monkeypatch.setenv("PRAJNATRADE_TEST_ISOLATED", "1")
        monkeypatch.setenv("PRAJNATRADE_TEST_PROVIDER_URL", f"http://127.0.0.1:{server.server_port}")

        # 1. Connection: close + retry recovery
        res = market_provider.fetch_provider_response("https://retry-test/ping", {}, "https://example.com/")
        assert res == b"ok" and attempts["retry_503"] == 2
        assert all(hdr.get("Connection") == "close" for hdr in seen_headers)

        # 2. Non-retryable 404 fails immediately with ProviderHTTPError
        with pytest.raises(market_provider.ProviderHTTPError) as exc_info:
            market_provider.fetch_provider_response("https://404-test/missing", {}, "https://example.com/")
        assert exc_info.value.status_code == 404

        # 3. Redirect refusal
        with pytest.raises(ValueError, match="redirects"):
            market_provider.fetch_provider_response("https://redir-test/go", {}, "https://example.com/")

        # 4. Tencent 3-host rotation falls back from web.ifzq.gtimg.cn to proxy.finance.qq.com
        host_used, raw = market_provider.fetch_tencent_daily("sh511260", "2026-11-30", "2026-11-30", etf=True)
        assert host_used.startswith("https://proxy.finance.qq.com/") and json.loads(raw)["code"] == 0

        # 5. EastMoney serialization + >= 1.5s interval
        monkeypatch.setenv("PRAJNATRADE_TEST_ENABLE_THROTTLE", "1")
        t0 = time.monotonic()
        market_provider.fetch_provider_response("https://np-anotice-stock.eastmoney.com/a", {}, "https://data.eastmoney.com/")
        t1 = time.monotonic()
        market_provider.fetch_provider_response("https://np-anotice-stock.eastmoney.com/b", {}, "https://data.eastmoney.com/")
        t2 = time.monotonic()
        assert attempts["em"] == 2 and (t2 - t1) >= 1.45 and (t2 - t0) >= 1.45
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_catchup_dividend_and_tdx_revision_within_reconcile_overlap(tmp_path):
    """Catch-up omits --start, refetches TDX in reconcile overlap, and supersedes revised dividend terms."""
    sessions = weekdays(7, "2026-09-14")
    pool = etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE"))
    _seed_route_a(tmp_path, sessions, pool)
    pool_path = write_json(tmp_path / "pool.json", pool)

    with _mock_server(sessions) as (server, responses, _observed):
        responses["month_sessions"]["2026-09"] = sessions
        ex_day = sessions[2]
        sse_pref = "sh" + SSE_ETF
        for idx, day in enumerate(sessions):
            px = 135.123 if idx < 2 else 133.848
            responses[sse_pref]["data"][sse_pref]["day"][idx] = [day, str(px), str(px), str(px), str(px), "1000"]
        responses["tdx_overrides"][(SSE_ETF, ex_day)] = {
            "prev_close": 133.848, "open": 133.848, "high": 133.848, "low": 133.848, "close": 133.848,
            "volume": 100035, "amount": round(100035 * 133.848, 2),
        }
        responses["sina"][sse_pref] = {
            "qfq": {"total": 2, "data": [
                {"d": ex_day, "f": "1", "s": "1.0000", "u": "0.0000"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "1.2750"},
            ]},
            "hfq": {"total": 2, "data": [
                {"d": ex_day, "f": "1", "s": "1.0000", "u": "1.2750"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.0000"},
            ]},
        }
        responses["em_ann"][SSE_ETF] = [{
            "art_code": "ANDIV001", "title": "国债ETF分红公告",
            "notice_date": f"{sessions[0]} 00:00:00", "display_time": f"{sessions[0]} 18:00:00",
        }]
        responses["pdfs"]["H2_ANDIV001_1.pdf"] = build_test_pdf(
            f"基金主代码 {SSE_ETF}\n本次分红方案（单位：元/10 份基金份额）\n12.75\n"
            f"权益登记日\n{sessions[1][:4]} 年 {int(sessions[1][5:7])} 月 {int(sessions[1][8:10])} 日（场内）\n"
            f"除息日\n{ex_day[:4]} 年 {int(ex_day[5:7])} 月 {int(ex_day[8:10])} 日\n"
            f"现金红利发放日\n{sessions[4][:4]} 年 {int(sessions[4][5:7])} 月 {int(sessions[4][8:10])} 日（场内）\n"
        )

        env = cli_env(
            PRAJNATRADE_TEST_ISOLATED="1",
            PRAJNATRADE_TEST_NOW=f"{sessions[4]}T16:00:00+08:00",
            PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}",
        )
        first = ok(run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[4], env=env,
        ))

        # Later correction notice (new art_code + updated Sina u + updated TDX price_reference in 5d overlap)
        responses["tdx_overrides"][(SSE_ETF, ex_day)] = {
            "prev_close": 133.823, "open": 133.823, "high": 133.823, "low": 133.823, "close": 133.823,
            "volume": 100040, "amount": round(100040 * 133.823, 2),
        }
        for idx in range(2, len(sessions)):
            responses[sse_pref]["data"][sse_pref]["day"][idx] = [
                sessions[idx], "133.823", "133.823", "133.823", "133.823", "1000",
            ]
        responses["sina"][sse_pref] = {
            "qfq": {"total": 2, "data": [
                {"d": ex_day, "f": "1", "s": "1.0000", "u": "0.0000"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "1.3000"},
            ]},
            "hfq": {"total": 2, "data": [
                {"d": ex_day, "f": "1", "s": "1.0000", "u": "1.3000"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.0000"},
            ]},
        }
        responses["em_ann"][SSE_ETF].append({
            "art_code": "ANDIV002", "title": "国债ETF分红更正公告",
            "notice_date": f"{sessions[1]} 00:00:00", "display_time": f"{sessions[1]} 19:00:00",
        })
        responses["pdfs"]["H2_ANDIV002_1.pdf"] = build_test_pdf(
            f"基金主代码 {SSE_ETF}\n本次分红方案（单位：元/10 份基金份额）\n13.00\n"
            f"权益登记日\n{sessions[1][:4]} 年 {int(sessions[1][5:7])} 月 {int(sessions[1][8:10])} 日（场内）\n"
            f"除息日\n{ex_day[:4]} 年 {int(ex_day[5:7])} 月 {int(ex_day[8:10])} 日\n"
            f"现金红利发放日\n{sessions[4][:4]} 年 {int(sessions[4][5:7])} 月 {int(sessions[4][8:10])} 日（场内）\n"
        )
        env["PRAJNATRADE_TEST_NOW"] = f"{sessions[5]}T16:00:00+08:00"
        revised = ok(run("data", "sync-pool", "--data-root", str(tmp_path / "data"), "--pool", str(pool_path), env=env))
        assert revised["build_id"] != first["build_id"]

        snap_revised = tmp_path / "snap-revised.json"
        snap_first = tmp_path / "snap-first.json"
        ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snap_revised)))
        ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"),
               "--build-id", first["build_id"], "--output", str(snap_first)))

        rev_doc = json.loads(snap_revised.read_bytes())
        assert len(rev_doc["corporate_actions"]) == 1
        assert rev_doc["corporate_actions"][0]["cash_per_share"] == 1.3
        rev_bar = next(r for r in rev_doc["raw_bars"] if r["symbol"] == SSE_ETF and r["date"] == ex_day)
        assert rev_bar["volume"] == 100040 and rev_bar["ex_right_reference"] == 133.823

        first_doc = json.loads(snap_first.read_bytes())
        assert first_doc["corporate_actions"][0]["cash_per_share"] == 1.275


def test_etf_share_adjustment_pdf_and_sina_cross_check(tmp_path):
    """Parse official ETF share conversion PDFs and verify Sina s/u ratio + TDX ex_right_reference."""
    sessions = weekdays(5, "2026-09-14")
    pool = etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE"))
    _seed_route_a(tmp_path, sessions, pool)
    pool_path = write_json(tmp_path / "pool.json", pool)

    with _mock_server(sessions) as (server, responses, _observed):
        responses["month_sessions"]["2026-09"] = sessions
        split_day = sessions[2]
        sz_pref = "sz" + SZSE_ETF
        for idx, day in enumerate(sessions):
            px = 2.400 if idx < 2 else 1.200
            responses[sz_pref]["data"][sz_pref]["day"][idx] = [day, str(px), str(px), str(px), str(px), "1000"]
        responses["tdx_overrides"][(SZSE_ETF, split_day)] = {
            "prev_close": 1.200, "open": 1.200, "high": 1.200, "low": 1.200, "close": 1.200,
            "volume": 100000, "amount": 120000.0,
        }
        responses["sina"][sz_pref] = {
            "qfq": {"total": 2, "data": [
                {"d": split_day, "f": "1", "s": "1.0000", "u": "0.0000"},
                {"d": "1900-01-01", "f": "1", "s": "2.0000", "u": "0.0000"},
            ]},
            "hfq": {"total": 2, "data": [
                {"d": split_day, "f": "1", "s": "2.0000", "u": "0.0000"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.0000"},
            ]},
        }
        responses["szse_ann_pages"][SZSE_ETF] = [{
            "secCode": [SZSE_ETF],
            "publishTime": f"{sessions[1]} 18:00:00",
            "title": "基金份额折算结果公告",
            "attachPath": "/split.pdf",
            "id": "SZSPLIT001",
        }]
        responses["pdfs"]["split.pdf"] = build_test_pdf(
            f"证券代码：{SZSE_ETF}\n基金份额折算日：{split_day[:4]}年{int(split_day[5:7])}月{int(split_day[8:10])}日\n"
            "基金份额折算比例：2.00000000\n"
        )
        env = cli_env(
            PRAJNATRADE_TEST_ISOLATED="1",
            PRAJNATRADE_TEST_NOW=f"{sessions[-1]}T16:00:00+08:00",
            PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}",
        )
        ok(run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[-1], env=env,
        ))
        snap_path = tmp_path / "snap-split.json"
        ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snap_path)))
        snap = json.loads(snap_path.read_bytes())
        assert snap["corporate_actions"] == [
            action for action in snap["corporate_actions"] if action["symbol"] == SZSE_ETF
        ]
        assert len(snap["corporate_actions"]) == 1
        assert snap["corporate_actions"][0]["type"] == "share_adjustment"
        assert snap["corporate_actions"][0]["ratio"] == 2.0
        assert snap["corporate_actions"][0]["date"] == split_day


def test_segmented_dated_price_limit_rules_and_uncovered_gap_rejection(tmp_path):
    """Contiguous multi-segment dated security_profile spans work; uncovered gaps fail closed."""
    sessions = weekdays(6, "2026-09-14")
    pool = etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE"))
    incoming = tmp_path / "seed-segmented"
    fixture = Fixture(incoming, sessions, pool)
    fixture.calendar("SSE")
    split = 3
    for sec in pool["securities"]:
        for idx, (seg_start, seg_end, rate) in enumerate((
            (sessions[0], sessions[split - 1], "0.10"),
            (sessions[split], sessions[-1], "0.20" if sec["symbol"] == SSE_ETF else "0.10"),
        )):
            fixture.add(
                f"listing-{sec['symbol']}-seg{idx}",
                "security_profile",
                {
                    "board": "etf",
                    "listing_date": "2020-01-02",
                    "price_limit_rate": rate,
                    "rule_source": RULE_SOURCE,
                },
                {"exchange": sec["exchange"], "symbol": sec["symbol"], "start": seg_start, "end": seg_end},
            )
    source = write_json(incoming / "sync.json", fixture.manifest)
    ok(run("data", "sync", "--data-root", str(tmp_path / "data"), "--input", str(source)))
    pool_path = write_json(tmp_path / "pool.json", pool)

    with _mock_server(sessions) as (server, responses, _observed):
        responses["month_sessions"]["2026-09"] = sessions
        env = cli_env(
            PRAJNATRADE_TEST_ISOLATED="1",
            PRAJNATRADE_TEST_NOW=f"{sessions[-1]}T16:00:00+08:00",
            PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}",
        )
        ok(run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[-1], env=env,
        ))
        snap = tmp_path / "snap-seg.json"
        ok(run("data", "export-snapshot", "--data-root", str(tmp_path / "data"), "--output", str(snap)))
        bars = json.loads(snap.read_bytes())["raw_bars"]
        sse_uppers = {r["date"]: r["price_limits"]["upper"] for r in bars if r["symbol"] == SSE_ETF}
        assert sse_uppers[sessions[0]] == round(135.123 * 1.10, 3)
        assert sse_uppers[sessions[split]] == round(135.125 * 1.20, 3)

        # Uncovered session gap between segments fails closed
        gap_incoming = tmp_path / "seed-gapped"
        gap_fixture = Fixture(gap_incoming, sessions, pool)
        gap_fixture.calendar("SSE")
        for sec in pool["securities"]:
            spans = (
                ((sessions[0], sessions[1], "0.10"), (sessions[3], sessions[-1], "0.20"))
                if sec["symbol"] == SSE_ETF
                else ((sessions[0], sessions[-1], "0.10"),)
            )
            for idx, (seg_start, seg_end, rate) in enumerate(spans):
                gap_fixture.add(
                    f"gap-{sec['symbol']}-seg{idx}",
                    "security_profile",
                    {
                        "board": "etf", "listing_date": "2020-01-02",
                        "price_limit_rate": rate, "rule_source": RULE_SOURCE,
                    },
                    {"exchange": sec["exchange"], "symbol": sec["symbol"], "start": seg_start, "end": seg_end},
                )
        gap_source = write_json(gap_incoming / "sync.json", gap_fixture.manifest)
        ok(run("data", "sync", "--data-root", str(tmp_path / "data-gap"), "--input", str(gap_source)))
        bad = run(
            "data", "sync-pool", "--data-root", str(tmp_path / "data-gap"),
            "--pool", str(pool_path), "--start", sessions[0], "--through", sessions[-1], env=env,
        )
        assert bad.returncode == 2 and sessions[2] in bad.stderr


@pytest.mark.parametrize(("exchange", "symbol"), [("SSE", SSE_ETF), ("SZSE", SZSE_ETF)])
def test_identified_unparsed_cash_notice_preserves_old_build_and_cannot_publish_no_events(tmp_path, exchange, symbol):
    """The frozen V1 sync must not interpret unresolved issuer terms as zero dividends."""
    sessions = weekdays(6, "2026-09-14")
    pool = etf_pool((SSE_ETF, "SSE"), (SZSE_ETF, "SZSE"))
    root = tmp_path / "data"
    _seed_route_a(tmp_path, sessions, pool)
    pool_path = write_json(tmp_path / "pool.json", pool)
    with _mock_server(sessions) as (server, responses, observed):
        responses["month_sessions"]["2026-09"] = sessions
        env = cli_env(
            PRAJNATRADE_TEST_ISOLATED="1",
            PRAJNATRADE_TEST_NOW=f"{sessions[-1]}T16:00:00+08:00",
            PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{server.server_port}",
        )
        args = ("data", "sync-pool", "--data-root", str(root), "--pool", str(pool_path),
                "--start", sessions[0], "--through", sessions[-1])
        baseline = ok(run(*args, env=env))["build_id"]
        old = root / "builds" / baseline
        old_files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in old.iterdir() if p.is_file()}
        old_builds = sorted(p.name for p in (root / "builds").iterdir())
        manifest = json.loads((old / "manifest.json").read_bytes())
        queries = [json.loads((root / item["archive_path"]).read_bytes())
                   for item in manifest["evidence"] if item["kind"] == "dividend_query"]
        assert {(row["symbol"], row["status"]) for row in queries} == {
            (SSE_ETF, "no_events"), (SZSE_ETF, "no_events"),
        }
        old_snapshot = tmp_path / "before.json"
        ok(run("data", "export-snapshot", "--data-root", str(root), "--build-id", baseline,
               "--output", str(old_snapshot)))

        if exchange == "SSE":
            responses["em_ann"][symbol] = [{
                "art_code": "ANCASHFAIL", "title": "合成ETF分红公告",
                "notice_date": f"{sessions[0]} 00:00:00", "display_time": f"{sessions[0]} 18:00:00",
            }]
            pdf_key = "H2_ANCASHFAIL_1.pdf"
        else:
            responses["szse_ann_pages"][symbol] = [{
                "title": "合成ETF分红公告", "secCode": [symbol], "id": "SZCASHFAIL",
                "publishTime": f"{sessions[0]} 18:00:00", "attachPath": "/cash-fail.pdf",
            }]
            pdf_key = "cash-fail.pdf"

        def terms(code, amount, venue):
            def zh(day):
                return f"{day[:4]}年{int(day[5:7])}月{int(day[8:10])}日"
            return (
                f"合成基金代码：{code}\n本次分红方案（单位：元/10份）\n{amount}\n"
                f"权益登记日：{zh(sessions[1])}\n除息日：{zh(sessions[2])}\n"
                f"现金红利发放日：{zh(sessions[4])}（{venue}）"
            )

        # Sina has no cash event in all these cases: the issuer notice must
        # prevent a false no-events result even without a Sina discrepancy.
        for text in (
            terms(symbol, "0", "场内"),
            terms(symbol, "", "场内"),
            terms(symbol, "0.5", "场外"),
            terms("999999", "0.5", "场内"),
        ):
            responses["pdfs"][pdf_key] = build_test_pdf(text)
            requests_before = len(observed)
            blocked = run(*args, env=env)
            assert any(pdf_key in request for request in observed[requests_before:])
            assert blocked.returncode == 2 and "Unverified dividend announcement" in blocked.stderr, blocked.stdout
            assert symbol in blocked.stderr
            assert (root / "current").read_text().strip() == baseline
            assert sorted(p.name for p in (root / "builds").iterdir()) == old_builds
            assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in old.iterdir() if p.is_file()} == old_files

        after_failure = tmp_path / "after-failure.json"
        ok(run("data", "export-snapshot", "--data-root", str(root), "--build-id", baseline,
               "--output", str(after_failure)))
        assert after_failure.read_bytes() == old_snapshot.read_bytes()

        # A valid, on-exchange dividend and matching Sina cash event still
        # work on both routes. The existing frozen historical build remains.
        responses["pdfs"][pdf_key] = build_test_pdf(terms(symbol, "0.5", "场内"))
        pref = ("sh" if exchange == "SSE" else "sz") + symbol
        ex_day = sessions[2]
        responses["sina"][pref] = {
            "qfq": {"total": 2, "data": [
                {"d": ex_day, "f": "1", "s": "1.0000", "u": "0.0000"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.0500"},
            ]},
            "hfq": {"total": 2, "data": [
                {"d": ex_day, "f": "1", "s": "1.0000", "u": "0.0500"},
                {"d": "1900-01-01", "f": "1", "s": "1.0000", "u": "0.0000"},
            ]},
        }
        prices = responses[pref]["data"][pref]["day"]
        prev_close = round(float(prices[1][2]) - 0.05, 3)
        for price in prices[2:]:
            price[1:5] = [str(round(float(value) - 0.05, 3)) for value in price[1:5]]
        price = prices[2]
        responses["tdx_overrides"][(symbol, ex_day)] = {
            "prev_close": prev_close, "open": float(price[1]), "close": float(price[2]),
            "high": float(price[3]), "low": float(price[4]), "volume": 100000,
            "amount": round(float(price[2]) * 100000, 2),
        }
        updated = ok(run(*args, env=env))["build_id"]
        assert updated != baseline
        new_snapshot = tmp_path / "after-valid.json"
        ok(run("data", "export-snapshot", "--data-root", str(root), "--build-id", updated,
               "--output", str(new_snapshot)))
        actions = json.loads(new_snapshot.read_bytes())["corporate_actions"]
        action, = actions
        assert action["symbol"] == symbol
        assert action["cash_per_share"] == 0.05
        assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in old.iterdir() if p.is_file()} == old_files
