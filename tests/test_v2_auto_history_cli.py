"""Automatic-history ETF data through the public ``prajna_core.data`` operator CLI.

All prices, listings and statuses are invented; market responses come from a
loopback HTTP fixture in the Tencent/Sina formats, never from the network.
"""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pyarrow.parquet as pq
import pytest
from cli_helpers import cli_env, module_cli, write_json
from test_etf_pool_cli import RULE_SOURCE, etf_pool, weekdays

DATA = "prajna_core.data"
DEFINE = "prajna_core.registry.define"
EXCHANGES = {"511260": "SSE", "518880": "SSE", "515080": "SSE", "513300": "SSE", "159612": "SZSE"}
SESSIONS = weekdays(20, "2026-10-12")
LATE = {"513300": SESSIONS[3], "159612": SESSIONS[6]}
COLLECTED = "2026-11-30T18:00:00+08:00"


def prefixed(symbol):
    return ("sz" if EXCHANGES[symbol] == "SZSE" else "sh") + symbol


class Market:
    """Invented unadjusted daily closes plus the exchange status records that explain them."""

    def __init__(self, symbols=tuple(EXCHANGES)):
        self.symbols = symbols
        self.status = {}  # (symbol, day) -> status record overrides, or None for no record
        self.quotes = {}  # (symbol, day) -> Tencent row overrides, or None for no bar
        self.closes = {}
        for number, symbol in enumerate(symbols):
            base = 1 + number
            for index, day in enumerate(self.sessions(symbol)):
                self.closes[symbol, day] = round(base + 0.001 * (index % 3), 3)

    def sessions(self, symbol):
        return [day for day in SESSIONS if day >= LATE.get(symbol, SESSIONS[0])]

    def suspend(self, symbol, day):
        days = self.sessions(symbol)
        self.closes[symbol, day] = self.closes[symbol, days[days.index(day) - 1]]
        self.status[symbol, day] = {"status": "suspended"}
        self.quotes[symbol, day] = None

    def bars(self, symbol, start, end):
        rows = []
        for day in self.sessions(symbol):
            override = self.quotes.get((symbol, day), {})
            if not start <= day <= end or override is None:
                continue
            close = self.closes[symbol, day]
            row = {"open": close, "close": close, "high": close + 0.002, "low": close - 0.002, "lots": 1000,
                   **override}
            rows.append([day, *(f"{row[key]:.3f}" for key in ("open", "close", "high", "low")), str(row["lots"])])
        return rows

    def status_records(self, symbol):
        records, previous = [], None
        for day in self.sessions(symbol):
            close = self.closes[symbol, day]
            reference = close if previous is None else previous
            override = self.status.get((symbol, day), {})
            if override is not None:
                records.append({"date": day, "status": "trading", "price_reference": reference,
                                "previous_close": reference, "available_at": f"{day}T09:00:00+08:00", **override})
            previous = close
        return records

    def supporting_archive(self, directory, *, data_kind="synthetic"):
        pool = etf_pool(*((symbol, EXCHANGES[symbol]) for symbol in self.symbols))
        evidence = []

        def add(name, kind, payload, request=None):
            write_json(directory / f"{name}.json", payload)
            row = {"path": f"{name}.json", "kind": kind, "source": f"fixture:{name}",
                   "available_at": "2026-11-09T18:00:00+08:00", "collected_at": "2026-11-09T18:00:00+08:00"}
            if request is not None:
                row.update(provider="exchange-records-v1",
                           request={"start": SESSIONS[0], "end": SESSIONS[-1], **request,
                                    "availability_policy": "session_close"})
            evidence.append(row)

        for exchange in sorted({EXCHANGES[symbol] for symbol in self.symbols}):
            add(f"calendar-{exchange}", "exchange_calendar", {"sessions": SESSIONS}, {"exchange": exchange})
        for symbol in self.symbols:
            query = {"exchange": EXCHANGES[symbol], "symbol": symbol}
            add(f"listing-{symbol}", "security_profile", {
                "board": "etf", "listing_date": LATE.get(symbol, "2020-01-02"), "price_limit_rate": "0.10",
                "rule_source": RULE_SOURCE,
            }, query)
            add(f"status-{symbol}", "trading_status", {"records": self.status_records(symbol)}, query)
            add(f"dividends-{symbol}", "dividend_query", {
                "symbol": symbol, "start": SESSIONS[0], "end": SESSIONS[-1], "status": "no_events", "events": [],
            })
        return write_json(directory / "supporting.json", {
            "schema_version": 1, "data_kind": data_kind, "stock_pool": pool, "evidence": evidence,
        })


class LoopbackProvider:
    """Serve Tencent daily bars and Sina factors for a ``Market`` on 127.0.0.1."""

    def __init__(self, market):
        self.market, self.calls, self.failing = market, [], set()
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path.endswith(".js"):
                    code, kind = url.path.split("/")[-2], url.path.rsplit("/", 1)[-1].removesuffix(".js")
                    body = f'var {code}{kind}={{"total":1,"data":[{{"d":"1900-01-01","f":"1","s":"1","u":"0"}}]}};'
                    return self.reply(200, body.encode())
                code, _, start, end, *_ = parse_qs(url.query)["param"][0].split(",")
                symbol = code[2:]
                provider.calls.append((symbol, start, end))
                if symbol in provider.failing:
                    return self.reply(404, b"not found")
                payload = {"code": 0, "data": {code: {"day": provider.market.bars(symbol, start, end)}}}
                return self.reply(200, json.dumps(payload).encode())

            def reply(self, status, body):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def env(self):
        return cli_env(PRAJNATRADE_TEST_ISOLATED="1",
                       PRAJNATRADE_TEST_PROVIDER_URL=f"http://127.0.0.1:{self.server.server_port}")

    def close(self):
        self.server.shutdown()
        self.thread.join()


@pytest.fixture
def workspace(tmp_path):
    strategies, data = tmp_path / "PrajnaStrategies", tmp_path / "PrajnaData"
    strategies.mkdir()
    data.mkdir()
    defined = module_cli(DEFINE, "--strategies-root", strategies, "--pool", *EXCHANGES, "--frequency", "1d",
                         "--confirm", cwd=tmp_path)
    assert defined.returncode == 0, defined.stderr
    return tmp_path


@pytest.fixture
def provider():
    servers = []

    def start(market):
        servers.append(LoopbackProvider(market))
        return servers[-1]

    yield start
    for server in servers:
        server.close()


def data_cli(root, provider, *args, command="sync", data_root="PrajnaData"):
    argv = [sys.executable, "-m", DATA, command, "--strategies-root", str(root / "PrajnaStrategies"),
            "--data-root", str(root / data_root), *map(str, args)]
    result = subprocess.run(argv, check=False, cwd=root, env=provider.env() if provider else cli_env(),
                            capture_output=True, text=True, timeout=120)
    assert result.stdout, result.stderr
    return result.returncode, json.loads(result.stdout)


def sync(root, provider, source, **options):
    args = ["--strategy", "etf_daily", "--supporting-archive", source, "--collected-at", COLLECTED]
    return data_cli(root, provider, *args, **options)


def test_defined_strategy_keeps_each_symbol_history_and_cuts_the_common_interval_once(workspace, provider):
    market = Market()
    source = market.supporting_archive(workspace / "incoming")
    server = provider(market)

    code, plan = data_cli(workspace, None, "--strategy", "etf_daily", "--supporting-archive", source,
                          "--collected-at", COLLECTED, command="plan")
    assert code == 0, plan
    assert plan["status"] == "planned"
    assert plan["symbols"]["511260"]["history"] == {"start": SESSIONS[0], "end": SESSIONS[-1], "sessions": 20}
    assert plan["symbols"]["159612"]["history"] == {"start": SESSIONS[6], "end": SESSIONS[-1], "sessions": 14}
    assert plan["common_interval"] == {"start": SESSIONS[6], "end": SESSIONS[-1], "sessions": 14}
    assert not any((workspace / "PrajnaData").iterdir())
    assert server.calls == []

    code, report = sync(workspace, server, source)
    assert code == 0, report
    assert report["status"] == "ready"
    assert sorted(server.calls) == sorted(
        (symbol, LATE.get(symbol, SESSIONS[0]), SESSIONS[-1]) for symbol in EXCHANGES
    )
    assert report["symbols"]["513300"]["history"] == {"start": SESSIONS[3], "end": SESSIONS[-1], "sessions": 17}
    assert {row["acquisition"] for row in report["symbols"].values()} == {"acquired"}
    assert report["common_interval"] == plan["common_interval"]
    assert report["quality"]["counts"] == {"valid": 20 * 3 + 17 + 14}
    assert report["blockers"] == []
    # 14 common sessions -> one 70% cut after the ninth session.
    assert report["development"] == {"start": SESSIONS[6], "end": SESSIONS[14], "sessions": 9}

    projection = workspace / "PrajnaData/dev_snapshots" / report["dev_snapshot_id"]
    manifest = (projection / "projection.json").read_text()
    assert report["build_id"] not in manifest and report["snapshot_id"] not in manifest
    bars = pq.read_table(projection / "bars.parquet").to_pylist()
    assert {row["date"] for row in bars} == set(SESSIONS[6:15])
    assert {row["symbol"] for row in bars} == set(EXCHANGES)
    assert len(bars) == 9 * 5


def test_failed_symbol_retries_alone_and_settled_history_reproduces_one_snapshot(workspace, provider):
    market = Market()
    source = market.supporting_archive(workspace / "incoming")
    server = provider(market)
    server.failing.add("518880")

    code, report = sync(workspace, server, source)
    assert code == 3, report
    assert report["status"] == "retryable_failure"
    assert report["symbols"]["518880"]["acquisition"] == "retryable_failure"
    assert "snapshot_id" not in report and not (workspace / "PrajnaData/dev_snapshots").exists()

    server.failing.clear()
    server.calls.clear()
    code, report = sync(workspace, server, source)
    assert code == 0, report
    assert server.calls == [("518880", SESSIONS[0], SESSIONS[-1])]
    assert report["symbols"]["511260"]["acquisition"] == "reused"

    server.calls.clear()
    code, again = sync(workspace, server, source)
    assert code == 0 and server.calls == []
    assert (again["build_id"], again["snapshot_id"], again["dev_snapshot_id"]) == (
        report["build_id"], report["snapshot_id"], report["dev_snapshot_id"])

    (workspace / "OtherData").mkdir()
    code, elsewhere = sync(workspace, server, source, data_root="OtherData")
    assert code == 0, elsewhere
    assert (elsewhere["build_id"], elsewhere["snapshot_id"]) == (report["build_id"], report["snapshot_id"])


def test_missing_latest_bar_waits_for_publication_without_a_snapshot(workspace, provider):
    market = Market()
    market.quotes["515080", SESSIONS[-1]] = None
    source = market.supporting_archive(workspace / "incoming")
    server = provider(market)

    code, report = sync(workspace, server, source)
    assert code == 3, report
    assert report["status"] == "pending_publication"
    assert report["symbols"]["515080"]["pending_dates"] == [SESSIONS[-1]]
    assert "snapshot_id" not in report

    del market.quotes["515080", SESSIONS[-1]]
    server.calls.clear()
    code, report = sync(workspace, server, source)
    assert code == 0, report
    assert server.calls == [("515080", SESSIONS[0], SESSIONS[-1])]


def test_quality_retains_unknown_sessions_with_disclosed_provisional_marks(workspace, provider):
    market = Market()
    market.quotes["511260", SESSIONS[8]] = {"lots": 0}
    market.status["511260", SESSIONS[9]] = None
    stale = market.closes["518880", SESSIONS[9]]
    market.closes["518880", SESSIONS[10]] = stale
    market.quotes["518880", SESSIONS[10]] = {"open": stale, "high": stale, "low": stale}
    for day in SESSIONS[11:]:
        market.closes["515080", day] = round(market.closes["515080", day] * 1.08, 3)
    market.suspend("513300", SESSIONS[12])
    source = market.supporting_archive(workspace / "incoming")

    code, report = sync(workspace, provider(market), source)
    assert code == 0, report
    assert report["quality"]["counts"] == {
        "valid": 86, "zero_volume": 1, "missing": 1, "stale": 1, "unusual_jump": 1, "suspended": 1,
    }
    flagged = {(row["symbol"], row["date"]): (row["category"], row["blocking"])
               for row in report["quality"]["observations"]}
    assert flagged == {
        ("511260", SESSIONS[8]): ("zero_volume", False),
        ("511260", SESSIONS[9]): ("missing", False),
        ("518880", SESSIONS[10]): ("stale", False),
        ("515080", SESSIONS[11]): ("unusual_jump", False),
        ("513300", SESSIONS[12]): ("suspended", False),
    }
    # Both unknown sessions are valued at the last trusted close, with that basis disclosed.
    assert report["valuation_marks"] == [
        {"symbol": "511260", "date": day, "price": market.closes["511260", SESSIONS[7]],
         "basis": "provisional_last_trusted_close", "source_date": SESSIONS[7]}
        for day in SESSIONS[8:10]
    ]
    status = pq.read_table(workspace / "PrajnaData/dev_snapshots" / report["dev_snapshot_id"] / "trading_status.parquet")
    statuses = {(row["symbol"], row["date"]): row["trading_status"] for row in status.to_pylist()}
    assert statuses["511260", SESSIONS[8]] == statuses["511260", SESSIONS[9]] == "unknown"
    assert statuses["513300", SESSIONS[12]] == "suspended"


def _conflict(market):
    market.status["518880", SESSIONS[10]] = {"status": "suspended"}


def _late_first_bar_missing(market):
    market.quotes["159612", SESSIONS[6]] = None


def _intraday_halt(market):
    day = SESSIONS[10]
    market.status["511260", day] = {"status": "partial_halt",
                                    "halt": {"start": f"{day}T10:00:00+08:00", "end": f"{day}T11:00:00+08:00"}}


@pytest.mark.parametrize(("change", "blocker"), [
    (_conflict, ("518880", SESSIONS[10], "evidence_conflict", "whole_day_halt_conflicts_with_prices")),
    (_late_first_bar_missing, ("159612", SESSIONS[6], "unsafe_valuation", "unsafe_provisional_valuation")),
    (_intraday_halt, ("511260", SESSIONS[10], "unsupported_gap", "intraday_halt_requires_first_trade_timing")),
])
def test_unrepresentable_sessions_block_with_symbol_date_and_reason(workspace, provider, change, blocker):
    market = Market()
    change(market)
    source = market.supporting_archive(workspace / "incoming")

    code, report = sync(workspace, provider(market), source)
    assert code == 2, report
    assert report["status"] == "blocked"
    assert [(row["symbol"], row["date"], row["category"], row["reason"]) for row in report["blockers"]] == [blocker]
    assert "snapshot_id" not in report and not (workspace / "PrajnaData/dev_snapshots").exists()


def test_strategy_snapshot_replays_open_fills_opening_halts_and_suspensions_in_the_a_share_engine(
    workspace, provider,
):
    from prajna_core.adapters import legacy_v1
    from prajna_core.adapters.a_share import PrajnaTradeAShareAdapter
    from prajna_core.contracts import TargetAllocationIntent
    from prajna_core.data.auto_history import strategy_snapshot, value_unknown_sessions

    market = Market()
    day = SESSIONS[9]
    market.status["511260", day] = {"status": "partial_halt",
                                    "halt": {"start": f"{day}T09:30:00+08:00", "end": f"{day}T10:30:00+08:00"}}
    market.suspend("513300", SESSIONS[11])
    market.quotes["511260", SESSIONS[12]] = {"lots": 0}
    source = market.supporting_archive(workspace / "incoming")
    code, report = sync(workspace, provider(market), source)
    assert code == 0, report

    targets = {SESSIONS[7]: {"511260": 0.2, "513300": 0.2, "CASH": 0.6},
               SESSIONS[8]: {"511260": 0.3, "513300": 0.3, "CASH": 0.4}}

    def decide(context, state, *, history):
        weights = targets.get(context.signal_date)
        return (TargetAllocationIntent(weights=weights) if weights else TargetAllocationIntent()), state

    snapshot = strategy_snapshot(workspace / "PrajnaData", report["build_id"])
    pool = snapshot["stock_pool"]
    replay = PrajnaTradeAShareAdapter(decide).run(
        {name: snapshot[name] for name in ("calendar", "raw_bars", "derived", "corporate_actions")},
        report["snapshot_id"], report["snapshot_id"], partition_name="discovery", data_kind="synthetic",
        initial_cash=100_000, transaction_cost_bps=0,
        # ETF closes settle at 15:31, so the after-close policy must observe them before signalling.
        decision_policy={"version": "after-close-common-v1", "signal_cutoff": "16:00"},
        execution_rule_version=legacy_v1.ACTUAL_OPEN_LOT_RULES,
        valuation_policy_version=legacy_v1.CARRY_FORWARD_SUSPENDED_VALUATION,
        stock_pool=pool, symbol_order=tuple(row["symbol"] for row in pool["securities"]),
        lot_sizes={row["symbol"]: row["lot_size"] for row in pool["securities"]},
    )
    fills = {(fill["date"], fill["symbol"]): fill["price"] for fill in replay.receipt["fills"]}
    assert fills == {
        (session, symbol): market.closes[symbol, session]  # Invented bars open at their close.
        for session in SESSIONS[8:10] for symbol in ("511260", "513300")
    }
    (attempt,) = [row for row in replay.receipt["order_attempts"] if row["date"] == day]
    halted = {order["symbol"]: order["price_evidence"] for order in attempt["lot_orders"]}["511260"]
    assert halted["trading_status"] == "partial_halt" and halted["price_basis"] == "unadjusted_open"

    (point,) = [row for row in replay.receipt["equity_curve"] if row["date"] == SESSIONS[11]]
    assert point["valuation_basis"] == "carried_forward"
    carried = point["holdings"]["513300"]
    assert carried["valuation_basis"] == "carried_forward_prior_close"
    assert carried["carry_forward"]["source_close_date"] == SESSIONS[10]

    # The engine cannot mark the held zero-volume session; the disclosed provisional mark values it.
    (unknown,) = [row for row in replay.receipt["equity_curve"] if row["date"] == SESSIONS[12]]
    assert unknown["nav"] is None
    (point,) = [row for row in value_unknown_sessions(replay.receipt["equity_curve"], snapshot["valuation_marks"])
                if row["date"] == SESSIONS[12]]
    held = point["holdings"]["511260"]
    price = market.closes["511260", SESSIONS[11]]
    assert held["valuation_basis"] == "provisional_last_trusted_close"
    assert held["provisional"] == {"source_date": SESSIONS[11], "price": price}
    assert held["market_value"] == pytest.approx(held["quantity"] * price)
    assert point["valuation_basis"] == "provisional"
    assert point["nav"] == pytest.approx(
        point["cash"] + sum(row["market_value"] for row in point["holdings"].values()))
    assert [fill["date"] for fill in replay.receipt["fills"] if fill["date"] >= SESSIONS[12]] == []


def test_discover_refuses_an_unknown_development_snapshot_before_running_research(workspace):
    script = workspace / "research.py"
    script.write_text("raise AssertionError('must never execute')\n")
    code, report = data_cli(workspace, None, "--dev-snapshot", "0" * 64, "--run", "etf-daily", "--script", script,
                            command="discover")
    assert code == 2, report
    assert report["status"] == "error" and "Unknown Development snapshot" in report["error"]
    assert not (workspace / "PrajnaData/research_runs").exists()


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS Discovery identity")
def test_discover_reads_only_the_development_projection_in_isolation(workspace, provider):
    market = Market()
    source = market.supporting_archive(workspace / "incoming")
    code, report = sync(workspace, provider(market), source)
    assert code == 0, report
    data = workspace / "PrajnaData"
    private_paths = [
        data / "market_data" / "raw" / "synthetic-raw-canary",
        data / "trusted_store" / "synthetic-trailing-canary",
        data / "dev_snapshots" / ("a" * 64) / "other-projection-canary",
    ]
    for target in private_paths:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("synthetic isolation test marker")
    script = workspace / "research.py"
    relative = [str(path.relative_to(data)) for path in private_paths]
    script.write_text(
        "import errno, json\n"
        "from pathlib import Path\n"
        "from prajna_core.adapters.ml4t_research import ML4TResearchAdapter\n"
        "bars = ML4TResearchAdapter(Path(DEV_SNAPSHOT)).frame('bars')\n"
        "denied = []\n"
        f"for relative in {relative!r}:\n"
        "    try:\n"
        "        (Path(DEV_SNAPSHOT).parents[1] / relative).read_text()\n"
        "        denied.append(False)\n"
        "    except OSError as error:\n"
        "        denied.append(error.errno in (errno.EACCES, errno.EPERM))\n"
        "print(json.dumps({'rows': len(bars), 'last': max(bars['date']), 'private_reads_denied': denied}))\n"
    )
    code, run = data_cli(workspace, None, "--dev-snapshot", report["dev_snapshot_id"], "--run", "etf-daily",
                         "--script", script, command="discover")
    assert code == 0, run
    assert json.loads(run["stdout"]) == {"rows": 45, "last": SESSIONS[14], "private_reads_denied": [True] * 3}


def test_automatic_authority_does_not_simulate_slippage_without_dated_bands():
    from prajna_core.adapters.a_share import PrajnaTradeAShareAdapter

    def decide(*_):
        raise AssertionError("unsupported hypothetical fill must fail before calling strategy")

    adapter = PrajnaTradeAShareAdapter(decide)
    with pytest.raises(ValueError, match="no dated price band"):
        adapter.run({"raw_bars": [{"date": "2025-01-03", "trading_status": "trading", "open": 1.001}]},
                    "build", "snapshot", partition_name="discovery", slippage_bps=10,
                    stock_pool={"version": "cn-etf-authority-v1"})
