"""Automatic-history ETF data through the public ``prajna_core.data`` operator CLI.

All prices, listings and statuses are invented; market responses come from a
loopback HTTP fixture in the Tencent/Sina formats, never from the network.
"""

import json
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

    def factor_response(self, code, kind):
        return f'var {code}{kind}={{"total":1,"data":[{{"d":"1900-01-01","f":"1","s":"1","u":"0"}}]}};'.encode()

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
        self.failing_windows = set()
        self.requests = 0
        provider = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                provider.requests += 1
                url = urlsplit(self.path)
                if url.path.endswith(".js"):
                    code, kind = url.path.split("/")[-2], url.path.rsplit("/", 1)[-1].removesuffix(".js")
                    return self.reply(200, provider.market.factor_response(code, kind))
                code, _, start, end, *_ = parse_qs(url.query)["param"][0].split(",")
                symbol = code[2:]
                provider.calls.append((symbol, start, end))
                if symbol in provider.failing or (symbol, start, end) in provider.failing_windows:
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
    defined = module_cli(DEFINE, "--strategies-root", strategies, "--pool", *EXCHANGES, "--frequency", "1d", "--date-axis", "authority",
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
    result = module_cli(DATA, command, "--strategies-root", root / "PrajnaStrategies",
                        "--data-root", root / data_root, *args, cwd=root,
                        env=provider.env() if provider else None, timeout=120)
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
    assert code == 2 and report["status"] == "valuation_incomplete", report
    assert server.calls == [("515080", SESSIONS[-1], SESSIONS[-1])]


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
    assert code == 2 and report["status"] == "valuation_incomplete", report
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
    # The zero-volume gap carries the last trusted close. The day with an
    # actual close and unknown status uses its own independently evidenced mark.
    assert report["valuation_marks"] == [
        {"symbol": "511260", "date": day, "price": market.closes["511260", SESSIONS[7]],
         "basis": "provisional_last_trusted_close", "source_date": SESSIONS[7],
         "source_available_at": f"{SESSIONS[7]}T15:31:00+08:00"}
        for day in SESSIONS[8:9]
    ]
    status = pq.read_table(workspace / "PrajnaData/dev_snapshots" / report["exploratory"]["dev_snapshot_id"] / "trading_status.parquet")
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
    from prajna_core.adapters.ml4t_research import ML4TResearchAdapter
    from prajna_core.contracts import TargetAllocationIntent
    from prajna_core.data.auto_history import strategy_snapshot

    market = Market()
    day = SESSIONS[9]
    market.status["511260", day] = {"status": "partial_halt",
                                    "halt": {"start": f"{day}T09:30:00+08:00", "end": f"{day}T10:30:00+08:00"}}
    market.suspend("513300", SESSIONS[11])
    market.quotes["511260", SESSIONS[12]] = {"lots": 0}
    source = market.supporting_archive(workspace / "incoming")
    code, report = sync(workspace, provider(market), source)
    assert code == 2 and report["status"] == "valuation_incomplete", report
    artifact = report["exploratory"]

    targets = {SESSIONS[7]: {"511260": 0.2, "513300": 0.2, "CASH": 0.6},
               SESSIONS[8]: {"511260": 0.3, "513300": 0.3, "CASH": 0.4}}

    def decide(context, state, *, history):
        weights = targets.get(context.signal_date)
        return (TargetAllocationIntent(weights=weights) if weights else TargetAllocationIntent()), state

    data = workspace / "PrajnaData"
    snapshot = strategy_snapshot(data, artifact["build_id"])
    projection = ML4TResearchAdapter(data / "dev_snapshots" / artifact["dev_snapshot_id"])
    authorized = set(projection.projection.dev_calendar)
    dev_data = {name: [row for row in snapshot[name] if row["date"] in authorized]
                for name in ("calendar", "raw_bars", "derived", "corporate_actions")}
    dev_data["valuation_marks"] = projection.tables["valuation_marks"]
    pool = snapshot["stock_pool"]
    replay = PrajnaTradeAShareAdapter(decide).run(
        dev_data, artifact["dev_snapshot_id"], artifact["dev_snapshot_id"], partition_name="discovery", data_kind="synthetic",
        initial_cash=100_000, transaction_cost_bps=0,
        # ETF closes settle at 15:31, so the after-close policy must observe them before signalling.
        decision_policy={"version": "after-close-common-v1", "signal_cutoff": "16:00"},
        execution_rule_version=legacy_v1.ACTUAL_OPEN_LOT_RULES,
        valuation_policy_version=legacy_v1.CARRY_FORWARD_SUSPENDED_VALUATION,
        stock_pool=pool, symbol_order=tuple(row["symbol"] for row in pool["securities"]),
        lot_sizes={row["symbol"]: row["lot_size"] for row in pool["securities"]},
    )
    assert replay.receipt["end_date"] == projection.projection.dev_as_of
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

    # The public replay receipt, not an out-of-band helper, discloses the mark.
    (point,) = [row for row in replay.receipt["equity_curve"] if row["date"] == SESSIONS[12]]
    assert replay.receipt["provisional_valuation"]["sessions"] == [SESSIONS[12]]
    held = point["holdings"]["511260"]
    price = market.closes["511260", SESSIONS[11]]
    assert held["valuation_basis"] == "provisional_last_trusted_close"
    assert held["provisional"] == {
        "source_date": SESSIONS[11], "source_available_at": f"{SESSIONS[11]}T15:31:00+08:00", "price": price,
    }
    assert held["market_value"] == pytest.approx(held["quantity"] * price)
    assert point["valuation_basis"] == "provisional"
    assert point["nav"] == pytest.approx(
        point["cash"] + sum(row["market_value"] for row in point["holdings"].values()))
    assert replay.receipt["scoring"]["status"] == "incomplete_valuation"
    assert SESSIONS[12] in replay.receipt["scoring"]["sessions"]
    assert all(replay.receipt["metrics"][name] is None for name in ("total_return", "max_drawdown", "sharpe"))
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
        "from __future__ import annotations\n"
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
    assert (run["scope"], run["data_kind"]) == ("development", "synthetic")
    receipt = json.loads((data / "research_receipts/etf-daily.json").read_bytes())
    assert receipt == {key: value for key, value in run.items() if key != "stdout"}
    assert json.loads(run["stdout"]) == {"rows": 45, "last": SESSIONS[14], "private_reads_denied": [True] * 3}


@pytest.mark.parametrize("slippage_bps", [0, 10])
@pytest.mark.parametrize("malformed_band", [False, True])
def test_authority_lots_require_band_evidence_and_preserve_queue_rules(workspace, provider, slippage_bps, malformed_band):
    from prajna_core.adapters import legacy_v1
    from prajna_core.adapters.a_share import PrajnaTradeAShareAdapter
    from prajna_core.contracts import TargetAllocationIntent
    from prajna_core.data.auto_history import strategy_snapshot

    market = Market()
    source = market.supporting_archive(workspace / "incoming")
    code, report = sync(workspace, provider(market), source)
    assert code == 0, report
    snapshot = strategy_snapshot(workspace / "PrajnaData", report["build_id"])
    pool = {**snapshot["stock_pool"], "version": "cn-etf-authority-v1"}
    days = SESSIONS[7:10]
    for row in snapshot["raw_bars"]:
        if row["date"] not in days or row["symbol"] not in ("511260", "513300"):
            continue
        if row["date"] == days[0] and row["symbol"] == "511260":
            if malformed_band:
                row["price_limits"]["evidence"] = ""
            else:
                row.pop("price_limits")  # no historical authority, even at zero slip
        if row["date"] == days[0] and row["symbol"] == "513300":
            row["price_limits"]["upper"] = row["open"]  # observed queue, demand unproven
        if row["date"] == days[2] and row["symbol"] == "511260":
            row["price_limits"]["lower"] = row["open"]  # observed sell queue

    def decide(context, state, *, history):
        if context.signal_date in SESSIONS[6:8]:
            intent = TargetAllocationIntent(weights={"511260": .2, "513300": .2, "CASH": .6})
        elif context.signal_date == SESSIONS[8]:
            intent = TargetAllocationIntent(weights={"511260": 0., "513300": .2, "CASH": .8})
        else:
            intent = TargetAllocationIntent()
        return intent, state

    replay = PrajnaTradeAShareAdapter(decide).run(
        snapshot, report["snapshot_id"], report["snapshot_id"], partition_name="discovery",
        transaction_cost_bps=0, slippage_bps=slippage_bps,
        decision_policy={"version": "after-close-common-v1", "signal_cutoff": "16:00"},
        execution_rule_version=legacy_v1.ACTUAL_OPEN_LOT_RULES, stock_pool=pool,
        symbol_order=tuple(row["symbol"] for row in pool["securities"]),
        lot_sizes={row["symbol"]: row["lot_size"] for row in pool["securities"]},
    ).receipt
    orders = {x["date"]: x for x in replay["order_attempts"]}
    first = {x["symbol"]:x for x in orders[days[0]]["lot_orders"]}
    assert first["511260"]["status"] == "unfilled"
    assert first["513300"]["reason"] == "limit_up_queue_unproven"
    assert {"symbol": "511260", "date": days[0], "reason": "unverified_price_band"} in replay["unverified_price_bands"]
    assert {(f["date"], f["symbol"]) for f in replay["fills"]} == {
        (days[1], "511260"), (days[1], "513300"),
    }
    assert {x["symbol"]:x["reason"] for x in orders[days[2]]["lot_orders"]}["511260"] == "limit_down_queue_unproven"


def test_read_only_plan_reuses_archive_and_retries_interior_omission(workspace, provider):
    missing = SESSIONS[10]
    market = Market()
    market.quotes["511260", missing] = None
    source = market.supporting_archive(workspace / "incoming")
    server = provider(market)
    code, before = sync(workspace, server, source)
    assert code == 2 and before["status"] == "valuation_incomplete", before
    assert before["symbols"]["511260"]["missing_dates"] == [missing]
    data = workspace / "PrajnaData"
    prior = {entry.relative_to(data): entry.read_bytes() for entry in data.rglob("*") if entry.is_file()}
    server.calls.clear()
    code, plan = data_cli(workspace, server, "--strategy", "etf_daily", "--collected-at", COLLECTED, command="plan")
    assert code == 0, plan
    assert plan["last_sync_status"] == "valuation_incomplete"
    assert plan["scope"] == "authority" and plan["data_kind"] == "synthetic"
    assert plan["exploratory"]["build_id"] == before["exploratory"]["build_id"]
    assert plan["symbols"]["511260"]["missing"] == [[missing, missing]]
    assert plan["symbols"]["159612"]["observed"] == [[SESSIONS[6], SESSIONS[-1]]]
    assert not server.calls
    assert prior == {entry.relative_to(data): entry.read_bytes() for entry in data.rglob("*") if entry.is_file()}

    del market.quotes["511260", missing]
    code, after = sync(workspace, server, source)
    assert code == 2 and after["status"] == "valuation_incomplete", after
    assert server.calls == [("511260", missing, missing)]
    assert after["symbols"]["511260"]["missing_dates"] == []
    assert before["exploratory"]["dev_snapshot_id"] != after["exploratory"]["dev_snapshot_id"]
    updated = data / "dev_snapshots" / after["exploratory"]["dev_snapshot_id"] / "bars.parquet"
    assert not any(row["date"] == missing and row["symbol"] == "511260"
                   for row in pq.read_table(updated).to_pylist())
    trusted = data / "market_data/auto_history/builds" / after["exploratory"]["build_id"] / "raw_bars.parquet"
    recovered = next(row for row in pq.read_table(trusted).to_pylist()
                     if row["date"] == missing and row["symbol"] == "511260")
    assert recovered["open"] is not None and recovered["available_at"] == COLLECTED


def test_discover_verifies_identity_and_tables_before_creating_run(workspace, provider):
    market = Market()
    source = market.supporting_archive(workspace / "incoming")
    code, report = sync(workspace, provider(market), source)
    assert code == 0, report
    data = workspace / "PrajnaData"
    dev_id = report["dev_snapshot_id"]
    selected = data / "dev_snapshots" / dev_id
    script = workspace / "research.py"
    script.write_text("raise AssertionError('must not execute')\n")
    command = ("--dev-snapshot", dev_id, "--run", "rejected", "--script", script)
    metadata = selected / "projection.json"
    saved = metadata.read_bytes()
    write_json(metadata, {**json.loads(saved), "dev_snapshot_id": "e" * 64})
    code, rejected = data_cli(workspace, None, *command, command="discover")
    assert code == 2 and "identity differs" in rejected["error"]
    metadata.write_bytes(saved)
    unrelated = selected / "unrelated-fixture.txt"
    unrelated.write_text("This is not part of the synthetic Development projection.")
    code, rejected = data_cli(workspace, None, *command, command="discover")
    assert code == 2 and "unexpected or missing files" in rejected["error"]
    assert not (data / "research_runs").exists()
    unrelated.unlink()
    table = selected / "bars.parquet"
    pq.write_table(pq.read_table(table).slice(1), table)
    code, rejected = data_cli(workspace, None, *command, command="discover")
    assert code == 2 and "digest does not match" in rejected["error"]
    assert not (data / "research_runs").exists()


def test_discover_will_not_reuse_a_prior_run_directory(workspace, provider):
    market = Market()
    source = market.supporting_archive(workspace / "incoming")
    code, report = sync(workspace, provider(market), source)
    assert code == 0, report
    data = workspace / "PrajnaData"
    previous = data / "research_runs" / "same-name"
    previous.mkdir(parents=True)
    sentinel = previous / "result"
    sentinel.write_text("synthetic previous run")
    script = workspace / "research.py"
    script.write_text("raise AssertionError('must not execute')\n")
    code, rejected = data_cli(workspace, None, "--dev-snapshot", report["dev_snapshot_id"],
                              "--run", "same-name", "--script", script, command="discover")
    assert code == 2 and "File exists" in rejected["error"]
    assert sentinel.read_text() == "synthetic previous run"


@pytest.mark.parametrize(("instant", "expected"), [
    ("2025-01-08T15:30:59+08:00", "2025-01-07"),
    ("2025-01-08T15:31:00+08:00", "2025-01-08"),
])
def test_phase_two_uses_shared_etf_finalization_boundary(workspace, provider, instant, expected):
    server = provider(Market())
    code, report = data_cli(workspace, server, "--strategy", "etf_daily", "--collected-at", instant, command="plan")
    assert code == 0 and report["settled_through"] == expected
    assert not server.calls



def test_plan_with_changed_explicit_halt_evidence_does_not_reuse_stale_absence(workspace, provider):
    day = SESSIONS[10]
    market = Market()
    market.suspend("511260", day)
    source = market.supporting_archive(workspace / "old_authority")
    server = provider(market)
    code, report = sync(workspace, server, source)
    assert code == 0, report
    assert report["symbols"]["511260"]["confirmed_absence"] == [[day, day]]

    changed = Market().supporting_archive(workspace / "new_authority")
    server.calls.clear()
    code, plan = data_cli(workspace, server, "--strategy", "etf_daily", "--supporting-archive", changed,
                          "--collected-at", COLLECTED, command="plan")
    assert code == 0, plan
    assert plan["symbols"]["511260"]["history"] == report["symbols"]["511260"]["history"]
    assert plan["symbols"]["511260"]["confirmed_absence"] == []
    assert any(start <= day <= end for start, end in plan["symbols"]["511260"]["missing"])
    assert not server.calls



def test_observation_recovered_after_two_missing_sessions_is_not_a_prior_mark(workspace, provider):
    market = Market()
    prior, first, following = SESSIONS[9:12]
    market.quotes["511260", first] = None
    market.quotes["511260", following] = None
    source = market.supporting_archive(workspace / "missing_authority")
    server = provider(market)
    code, initial = sync(workspace, server, source)
    assert code == 2 and initial["status"] == "valuation_incomplete", initial
    assert initial["symbols"]["511260"]["missing_dates"] == [first, following]

    del market.quotes["511260", first]
    recovered = "2026-12-01T18:00:00+08:00"
    code, latest = data_cli(workspace, server, "--strategy", "etf_daily", "--supporting-archive", source,
                            "--collected-at", recovered)
    assert code == 2 and latest["status"] == "valuation_incomplete", latest
    projected = workspace / "PrajnaData/dev_snapshots" / latest["exploratory"]["dev_snapshot_id"] / "valuation_marks.parquet"
    marks = [r for r in pq.read_table(projected).to_pylist()
             if r["symbol"] == "511260" and r["date"] in (first, following)]
    assert len(marks) == 2
    assert all(r["source_date"] == prior and r["price"] == market.closes["511260", prior] for r in marks)
    assert all(r["source_available_at"] == f"{prior}T15:31:00+08:00" for r in marks)


@pytest.mark.parametrize("retry", [False, True])
def test_targeted_three_of_eight_is_shared_coverage_only(workspace, provider, retry):
    symbols = [*EXCHANGES, "560001", "560002", "560003"]
    original = workspace / "PrajnaStrategies/etf_daily/manifest.yaml"
    # Create a new isolated package at the public Define seam, not by editing its manifest.
    roots = workspace / "other-strategies"
    roots.mkdir()
    defined = module_cli(DEFINE, "--strategies-root", roots, "--pool", *symbols, "--frequency", "1d", "--date-axis", "authority",
                         "--confirm", cwd=workspace)
    assert defined.returncode == 0, defined.stdout or defined.stderr
    package = roots / "etf_daily/manifest.yaml"
    manifest = package.read_bytes()
    before = original.read_bytes()
    selected = ("511260", "518880", "515080")
    server = provider(Market(selected))
    source = server.market.supporting_archive(workspace / "three")
    data = workspace / "PrajnaData"
    target = ("--symbols", *selected, "--supporting-archive", source,
              "--start", SESSIONS[2], "--end", SESSIONS[9])

    def run(command, *args):
        result = module_cli(DATA, command, "--strategies-root", roots, "--data-root", data,
                            "--strategy", "etf_daily", "--collected-at", COLLECTED, *args,
                            env=server.env(), cwd=workspace)
        return result.returncode, json.loads(result.stdout)

    def data_state():
        return {p.relative_to(data): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                for p in data.rglob("*")}

    code, initial = run("plan", *target)
    assert code == 0 and initial["request_scope"] == "shared_data_only", initial
    assert all(not row["observed"] for row in initial["symbols"].values())
    assert not server.requests and not data_state()

    failed = "518880"
    if retry:
        server.failing.add(failed)
        code, partial = run("sync", *target)
        assert code == 3 and partial["status"] == "retryable_failure", partial
        assert partial["request_scope"] == "shared_data_only" and "build_id" not in partial
        saved, requests = data_state(), server.requests
        code, preview = run("plan", *target)
        assert code == 0 and preview["last_sync_status"] == "retryable_failure", preview
        assert "prices" in preview["symbols"][failed]["failed_sources"]
        assert preview["symbols"][failed]["missing"] == [[SESSIONS[2], SESSIONS[9]]]
        assert preview["symbols"]["511260"]["observed"] == [[SESSIONS[2], SESSIONS[9]]]
        assert server.requests == requests and data_state() == saved
        server.failing.clear()
        server.calls.clear()

    code, receipt = run("sync", *target)
    assert code == 0, receipt
    assert receipt["status"] == "coverage_updated"
    assert receipt["request_scope"] == "shared_data_only"
    assert set(receipt["symbols"]) == set(selected)
    assert "build_id" not in receipt and "dev_snapshot_id" not in receipt
    assert sorted(server.calls) == sorted((symbol, SESSIONS[2], SESSIONS[9])
                                          for symbol in ([failed] if retry else selected))
    assert package.read_bytes() == manifest and original.read_bytes() == before
    assert not (data / "dev_snapshots").exists()

    saved, requests = data_state(), server.requests
    code, updated = run("plan", *target)
    assert code == 0 and updated["last_sync_status"] == "coverage_updated", updated
    assert updated["request_scope"] == "shared_data_only"
    assert set(updated["symbols"]) == set(selected)
    assert all(row["observed"] == [[SESSIONS[2], SESSIONS[9]]] and not row["missing"]
               for row in updated["symbols"].values())
    assert "build_id" not in updated and "dev_snapshot_id" not in updated
    code, local = run("plan", "--symbols", *selected, "--start", SESSIONS[2], "--end", SESSIONS[9])
    assert code == 0 and local["last_sync_status"] == "coverage_updated", local
    assert local["symbols"] == updated["symbols"]
    code, full = run("plan")
    assert code == 0 and full["common_interval"] is None and set(full["symbols"]) == set(symbols), full
    assert "last_sync_status" not in full and "build_id" not in full
    assert server.requests == requests and saved == data_state()


def test_preview_rejects_unarchived_provider_descriptors_without_fetching(workspace, provider):
    market = Market()
    server = provider(market)
    source = market.supporting_archive(workspace / "incoming")
    manifest = json.loads(source.read_bytes())
    market_descriptor = next(row for row in manifest["evidence"] if row["kind"] == "security_profile")
    del market_descriptor["path"]
    write_json(source, manifest)
    code, preview = sync(workspace, server, source, command="plan")
    assert code == 2 and preview["stage"] == "plan" and "archived path" in preview["error"], preview
    assert not server.requests and not list((workspace / "PrajnaData").iterdir())


def test_status_unknown_can_value_a_held_etf_without_filling(workspace, provider):
    from prajna_core.adapters import legacy_v1
    from prajna_core.adapters.a_share import PrajnaTradeAShareAdapter
    from prajna_core.contracts import TargetAllocationIntent
    from prajna_core.data.auto_history import strategy_snapshot

    market = Market()
    symbol, day = "511260", SESSIONS[10]
    market.status[symbol, day] = None
    source = market.supporting_archive(workspace / "incoming")
    code, report = sync(workspace, provider(market), source)
    assert code == 0, report
    assert any(row["symbol"] == symbol and row["date"] == day
               and row["valuation"] == "observed_close" and row["execution"] == "status_unverified"
               for row in report["evidence_quality"]["exceptions"])
    root = workspace / "PrajnaData"
    projection = root / "dev_snapshots" / report["dev_snapshot_id"]
    statuses = pq.read_table(projection / "trading_status.parquet").to_pylist()
    assert next(row for row in statuses if (row["symbol"], row["date"]) == (symbol, day))["trading_status"] == "unknown"
    prices = pq.read_table(projection / "bars.parquet").to_pylist()
    valuation_bar = next(row for row in prices if (row["symbol"], row["date"]) == (symbol, day))
    assert valuation_bar["close"] == market.closes[symbol, day] and valuation_bar["open"] is None
    snap = strategy_snapshot(root, report["build_id"])
    dev_calendar = json.loads((projection / "projection.json").read_bytes())["dev_calendar"]
    data = {name: [r for r in snap[name] if r["date"] in dev_calendar]
            for name in ("calendar", "raw_bars", "corporate_actions", "derived")}

    targets = {SESSIONS[7]: {symbol: 0.40, "CASH": 0.60}, SESSIONS[9]: {symbol: 0.80, "CASH": 0.20}}

    def decide(ctx, state, *, history):
        return TargetAllocationIntent(weights=targets.get(ctx.signal_date)), state

    pool = snap["stock_pool"]
    order = tuple(s["symbol"] for s in pool["securities"])
    receipt = PrajnaTradeAShareAdapter(decide).run(
        data, report["dev_snapshot_id"], report["dev_snapshot_id"], partition_name="discovery",
        data_kind="synthetic", execution_rule_version=legacy_v1.ACTUAL_OPEN_LOT_RULES,
        valuation_policy_version=legacy_v1.CARRY_FORWARD_SUSPENDED_VALUATION, stock_pool=pool,
        symbol_order=order, lot_sizes=dict.fromkeys(order, 100), transaction_cost_bps=0,
        decision_policy={"version": "after-close-common-v1", "signal_cutoff": "16:00"},
    ).receipt
    assert any(r["symbol"] == symbol and r["date"] == SESSIONS[8] for r in receipt["fills"])
    assert not any(r["symbol"] == symbol and r["date"] == day for r in receipt["fills"])
    point = next(r for r in receipt["equity_curve"] if r["date"] == day)
    held = point["holdings"][symbol]
    assert held["quantity"] > 0 and held["valuation_price"] == valuation_bar["close"]
    assert point["nav"] == pytest.approx(point["cash"] + held["quantity"] * valuation_bar["close"])
    assert held["trading_status"] == "unknown"
    assert receipt["observed_valuation_without_status"] == {"sessions": [day]}
    assert receipt["metrics"]["valued_sessions"] == len(dev_calendar)
    assert receipt["metrics"]["max_drawdown"] is not None
    assert "scoring" not in receipt


def test_automatic_etf_late_status_cannot_authorize_an_earlier_open(workspace, provider):
    from prajna_core.adapters import legacy_v1
    from prajna_core.adapters.a_share import PrajnaTradeAShareAdapter
    from prajna_core.contracts import TargetAllocationIntent
    from prajna_core.data.auto_history import strategy_snapshot

    market = Market()
    source = market.supporting_archive(workspace / "incoming")
    code, report = sync(workspace, provider(market), source)
    assert code == 0, report
    snapshot = strategy_snapshot(workspace / "PrajnaData", report["build_id"])
    pool = {**snapshot["stock_pool"], "version": "cn-etf-authority-v1"}
    day = SESSIONS[7]
    late = next(row for row in snapshot["raw_bars"] if (row["symbol"], row["date"]) == ("511260", day))
    late["status_available_at"] = f"{SESSIONS[8]}T10:00:00+08:00"

    def decide(context, state, *, history):
        weights = {"511260": .2, "513300": .2, "CASH": .6} if context.signal_date == SESSIONS[6] else None
        return TargetAllocationIntent(weights=weights), state

    # Exercise the synthetic authorization adapter only; no formal run, quota,
    # provider network, or private data. The PIT rule is the same in both slices.
    for partition in ("discovery", "trailing"):
        result = PrajnaTradeAShareAdapter(decide).run(
            snapshot, report["snapshot_id"], report["snapshot_id"], partition_name=partition,
            transaction_cost_bps=0, decision_policy={"version": "after-close-common-v1", "signal_cutoff": "16:00"},
            execution_rule_version=legacy_v1.ACTUAL_OPEN_LOT_RULES, stock_pool=pool,
            symbol_order=tuple(row["symbol"] for row in pool["securities"]),
            lot_sizes={row["symbol"]: row["lot_size"] for row in pool["securities"]},
        ).receipt
        attempted = next(attempt for attempt in result["order_attempts"] if attempt["date"] == day)
        assert any(order["symbol"] == "511260" and order["status"] == "unfilled"
                   for order in attempted["lot_orders"]), partition
        assert {fill["symbol"] for fill in result["fills"] if fill["date"] == day} == {"513300"}, partition
