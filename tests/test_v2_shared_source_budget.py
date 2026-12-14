"""Offline oracles for one source budget, independent of prepared Standard."""

from types import SimpleNamespace

import pytest

from prajna_core.adapters import baostock_collector as collector
from prajna_core.adapters.baostock_worker import SingleStream
from prajna_core.contracts.acquisition_budget import SharedAcquisitionBudget
from prajna_core.workspace.roots import resolve_workspace


class Clock:
    def __init__(self, time=100):
        self.now = time

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def report(asset, max_queries, attempts=2):
    return {
        "plan": {"asset": asset, "source": "baostock-public-daily"}, "plan_id": "a" * 64, "requests": 0,
        "estimate": {"attempt_limit": attempts, "max_pages_per_attempt": max_queries},
    }


def run(roots, plan, budget):
    return collector.collect_sdk(roots, plan, shared_budget=budget, verify_capture=lambda *_: None)


def test_first_native_cap_reserved_before_launch_and_second_pack_only_uses_remainder(monkeypatch, tmp_path):
    clock = Clock()
    monkeypatch.setattr(collector.time, "monotonic", clock)
    launches = []

    def attempt(request, queries):
        launches.append((request["plan"]["asset"], request["deadline"], queries, request["data_query_limit"]))
        clock.sleep(61 if request["plan"]["asset"] == "stock" else 3)
        return None, (b"fixture", 1, None), 1, {}, False

    monkeypatch.setattr(collector, "_attempt", attempt)
    roots = resolve_workspace(tmp_path)
    budget = SharedAcquisitionBudget(45, 120, clock=clock)
    stock, fund = report("stock", 22), report("etf", 7)
    assert run(roots, stock, budget) == (b"fixture", 1, None)
    assert run(roots, fund, budget) == (b"fixture", 1, None)
    assert launches == [("stock", 220, 22, 22), ("etf", 196, 7, 7)]
    assert budget.reserved_queries == 29 and budget.remaining_queries == 16
    assert stock["requests"] == fund["requests"] == 1  # Not refunded against worst-case reservations.


def test_small_budget_refuses_oversized_package_but_not_eligible_sibling(monkeypatch, tmp_path):
    clock = Clock()
    monkeypatch.setattr(collector.time, "monotonic", clock)
    launches = []

    def attempt(request, queries):
        launches.append((request["plan"]["asset"], queries))
        return None, (b"fixture", 3, None), 3, {}, False

    monkeypatch.setattr(collector, "_attempt", attempt)
    roots = resolve_workspace(tmp_path)
    budget = SharedAcquisitionBudget(10, 120, clock=clock)
    stock = report("stock", 22)
    assert run(roots, stock, budget) is None
    assert stock["requests"] == 0 and stock["reason"] == "shared_query_budget_exhausted"
    assert run(roots, report("etf", 3), budget) is not None
    assert launches == [("etf", 3)] and budget.remaining_queries == 7


@pytest.mark.parametrize("reason", ["rate_limit", "source_policy_stop", "timeout", "socket_timeout", "cancelled"])
def test_shared_terminal_stop_never_starts_another_worker_or_refunds_counts(monkeypatch, tmp_path, reason):
    clock = Clock()
    monkeypatch.setattr(collector.time, "monotonic", clock)
    launches = []

    def attempt(request, queries):
        launches.append((request["plan"]["asset"], queries))
        if reason == "cancelled":
            raise KeyboardInterrupt
        return reason, None, None, {}, False

    monkeypatch.setattr(collector, "_attempt", attempt)
    roots = resolve_workspace(tmp_path)
    budget = SharedAcquisitionBudget(33, 100, clock=clock)
    failed = report("stock", 22)
    if reason == "cancelled":
        with pytest.raises(KeyboardInterrupt):
            run(roots, failed, budget)
    else:
        assert run(roots, failed, budget) is None
        assert failed["requests"] is None
    sibling = report("etf", 3)
    assert run(roots, sibling, budget) is None
    assert launches == [("stock", 22)]
    assert sibling["reason"] == reason and sibling["requests"] == 0
    assert budget.reserved_queries == 22 and budget.remaining_queries == 11


@pytest.mark.parametrize("remainder, expected", [(1, 1), (1.5, 2)])
def test_native_broken_stream_backoff_cannot_start_after_shared_cutoff(monkeypatch, tmp_path, remainder, expected):
    clock = Clock()
    monkeypatch.setattr(collector.time, "monotonic", clock)
    sleep = []
    launches = []

    def pause(seconds):
        sleep.append(seconds)
        clock.sleep(seconds)

    def attempt(request, queries):
        launches.append(request["deadline"])
        if len(launches) == 1:
            clock.sleep(10 - remainder)
            return "disconnected", None, 0, {}, True
        return None, (b"fixture", 1, None), 1, {}, False

    monkeypatch.setattr(collector.time, "sleep", pause)
    monkeypatch.setattr(collector, "_attempt", attempt)
    roots = resolve_workspace(tmp_path)
    budget = SharedAcquisitionBudget(45, 10, clock=clock)
    run(roots, report("stock", 20), budget)
    assert launches == [110] * expected
    assert sleep == ([1] if expected == 2 else [])
    assert budget.reserved_queries == 20 * expected


def test_absent_governance_preserves_native_worker_request_shape(monkeypatch, tmp_path):
    clock = Clock()
    monkeypatch.setattr(collector.time, "monotonic", clock)
    seen = []

    def attempt(request, queries):
        seen.append(request)
        return None, (b"fixture", 1, None), 1, {}, False

    monkeypatch.setattr(collector, "_attempt", attempt)
    roots = resolve_workspace(tmp_path)
    collector.collect_sdk(roots, report("etf", 3))
    collector.collect_sdk(roots, report("stock", 22))
    assert "data_query_limit" not in seen[0] and "data_query_limit" not in seen[1]
    assert "deadline" not in seen[0] and seen[1]["deadline"] == 280


def test_governed_etf_socket_ceiling_does_not_borrow_mainboard_io_window(monkeypatch):
    from prajna_core.adapters import baostock_worker

    clock = Clock()
    monkeypatch.setattr(baostock_worker.time, "monotonic", clock)
    timeouts = []
    socket = SimpleNamespace(settimeout=timeouts.append, sendall=lambda _: None)
    fund = SingleStream(socket, deadline=135, io_limit=5)
    fund.send(b"fixture")
    clock.sleep(32)
    fund.send(b"fixture2")
    assert timeouts == [5, 3]


def test_worker_data_query_cap_checks_before_sdk_continuation(monkeypatch):
    from prajna_core.adapters import baostock_worker as worker

    clock = Clock()
    monkeypatch.setattr(worker.time, "monotonic", clock)
    monkeypatch.setattr(worker.time, "sleep", clock.sleep)
    sent, markers = [], []

    def sdk():
        sent.append("first")
        return SimpleNamespace(cur_page_num=1, data=["synthetic"], next=lambda: sent.append("continuation"))

    def requires_page(result, _columns, *, advance, **_kwargs):
        advance(result)  # A full current directory page would normally start the next real call.

    monkeypatch.setattr(worker, "capture_result_set", requires_page)
    count = {"requests": 0}
    progress = SimpleNamespace(emit=lambda *args: markers.append(args))
    with pytest.raises(Exception, match="^source_query_bound$") as exc:
        worker._query(count, progress, "security_directory", sdk, "code", paged_stream=object(), permit=(110, 1))
    assert type(exc.value).__name__ == "_Blocked"
    assert sent == ["first"] and count == {"requests": 1}
    assert markers == [("security_directory", 1, 1)]


def test_worker_pacing_does_not_start_query_after_absolute_cutoff(monkeypatch):
    from prajna_core.adapters import baostock_worker as worker

    clock = Clock()
    monkeypatch.setattr(worker.time, "monotonic", clock)
    monkeypatch.setattr(worker.time, "sleep", clock.sleep)
    sent, marks = [], []
    count = {"requests": 0}
    progress = SimpleNamespace(emit=lambda *args: marks.append(args))
    with pytest.raises(Exception, match="^timeout$") as exc:
        worker._query(count, progress, "calendar", lambda: sent.append("query"), "dummy", permit=(100.1, 1))
    assert type(exc.value).__name__ == "_Blocked"
    assert not sent and not marks and count == {"requests": 0}


def test_expired_or_cancelled_budget_remains_unavailable_across_package_reads(monkeypatch, tmp_path):
    clock = Clock()
    monkeypatch.setattr(collector.time, "monotonic", clock)

    def prohibited(*_args):
        pytest.fail("Do not start a worker after cancellation or the shared deadline")

    monkeypatch.setattr(collector, "_attempt", prohibited)
    roots = resolve_workspace(tmp_path)
    clock_closed = SharedAcquisitionBudget(20, 10, clock=clock)
    clock.sleep(10)
    next_funds = report("etf", 5)
    assert run(roots, next_funds, clock_closed) is None
    assert next_funds["reason"] == "shared_source_deadline" and next_funds["requests"] == 0
    active = SharedAcquisitionBudget(30, 60, clock=clock)
    active.stop("cancelled")
    active.stop("timeout")
    command = report("stock", 22)
    assert run(roots, command, active) is None
    assert command["reason"] == "cancelled" and active.reserved_queries == 0


class FixtureLoopback:
    """Substitute only worker startup/SDK transport with a child on an inherited socketpair."""

    def __init__(self, monkeypatch, scenarios):
        import socket
        import subprocess
        from pathlib import Path

        self.scenarios = tuple(scenarios)
        self.worker_file = Path(__file__).parent / "fixtures" / "shared_source_worker.py"
        self.socketpair = socket.socketpair
        self.popen = subprocess.Popen
        self.transcripts = []
        self.threads = []
        self.errors = []
        monkeypatch.setattr(subprocess, "Popen", self.start)

    def reply(self, request, scenario):
        from datetime import date, timedelta

        from prajna_core.adapters.baostock_daily import COLUMNS

        method = request["role"]
        days = ("2024-04-29", "2024-04-30")
        if method == "login":
            return {"error_code": "0"}
        if method == "logout":
            return {"error_code": "10001011" if scenario == "logout_stop" else "0"}
        if method == "query_trade_dates":
            left, right = [date.fromisoformat(request[key]) for key in ("start_date", "end_date")]
            # Fixture-only calendar: two known sessions, three closed May weekdays,
            # a weekend, then three more open sessions.
            sessions = (*days, "2024-05-06", "2024-05-07", "2024-05-08")
            interval = [(left + timedelta(days=i)).isoformat() for i in range((right - left).days + 1)]
            columns, rows = COLUMNS["calendar"], [[day, str(int(day in sessions))] for day in interval]
        elif method == "query_stock_basic":
            code = request["code"]
            columns = COLUMNS["directory"]
            rows = [[code or "sh.600083", "Invented", "2010-01-05", "", "5" if code else "1", "1"]]
        elif method == "query_daily_history_k_AStock":
            columns = COLUMNS["stock"]
            rows = [[request["date"], "sh.600083", "10", "11", "8", "9", "9", "100", "950", "3", "0.25",
                     "1", "", "", "", "", "", "0"]]
        elif method == "query_history_k_data_plus":
            columns = COLUMNS["etf"]
            rows = [[day, request["code"], "10", "11", "8", "9", "9", "100", "950", "3", "1"] for day in days]
        else:
            raise AssertionError(f"Unplanned fixture role: {method}")
        return {"error_code": "0", "fields": columns.split(","), "data": rows,
                "per_page_count": "20000" if method == "query_daily_history_k_AStock" else "2000"}

    def serve(self, sock, scenario, transcript):
        import json

        try:
            with sock, sock.makefile("rb") as stream:
                sock.settimeout(15)
                for line in stream:
                    request = json.loads(line)
                    transcript.append(request)
                    method = request["role"]
                    if method == "login" and scenario == "login_broken":
                        return
                    if method == "clock" or (
                        method == "query_trade_dates"
                        and scenario in {"timeout", "wire_overrun", "swallowed_query_timeout"}
                    ) or (
                        method == "logout" and scenario == "swallowed_logout_timeout"
                    ):
                        continue
                    response = json.dumps(self.reply(request, scenario)).encode("ascii")
                    sock.sendall(response + b"\n")
        except (OSError, AssertionError, ValueError) as error:
            self.errors.append(error)

    def start(self, argv, **kwargs):
        import sys
        from threading import Thread

        index = len(self.transcripts)
        assert index < len(self.scenarios), "unexpected second or wider source session"
        assert argv[-1].endswith("/baostock_worker.py")
        local, child = self.socketpair()
        transcript = []
        self.transcripts.append(transcript)
        thread = Thread(target=self.serve, args=(local, self.scenarios[index], transcript), daemon=True)
        self.threads.append(thread)
        thread.start()
        try:
            options = {**kwargs, "pass_fds": (*kwargs.get("pass_fds", ()), child.fileno())}
            return self.popen([sys.executable, "-I", "-S", "-B", self.worker_file, str(child.fileno()),
                               self.scenarios[index], argv[-1]], **options)
        finally:
            child.close()

    def finish(self):
        for thread in self.threads:
            thread.join(timeout=4)
            assert not thread.is_alive(), "local fixture transport leaked"
        assert not self.errors
        return [[frame["role"] for frame in script] for script in self.transcripts]


def fixture_source(monkeypatch):
    """Mark every possible archived result invented; only this harness routes it to the test worker."""
    from prajna_core.contracts.schema import digest
    from prajna_core.data import acquisition

    original = acquisition._plan

    def fixture_plan(args):
        result = original(args)
        plan = {**result["plan"], "source": "synthetic-baostock-sdk", "data_kind": "synthetic",
                "endpoint": "local_invented"}
        return {**result, "plan": plan, "plan_id": digest(plan), "data_kind": "synthetic"}

    monkeypatch.setattr(acquisition, "_plan", fixture_plan)


def scoped_options(roots, asset):
    from prajna_core.data.acquisition import acquire_daily

    stock = asset == "stock"
    args = SimpleNamespace(
        asset=asset, profile="standard" if stock else "minimal", market="cn_main_board" if stock else None,
        symbols=None if stock else ["511260"], start="2024-04-29", end="2024-04-30", mode="preview",
        synthetic_sdk=None, synthetic_sha256=None, archive_reference=None, confirm_private_archive=None,
    )
    preview = acquire_daily(roots, args)
    args.mode, args.archive_reference = "execute", "fixture-v1"
    args.confirm_private_archive = preview["plan_id"]
    return args


def lake_files(root):
    from hashlib import sha256

    return {str(path.relative_to(root)): (path.stat().st_mtime_ns, sha256(path.read_bytes()).hexdigest())
            for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("scenario", [
    "timeout", "logout_stop", "wire_overrun", "swallowed_query_timeout", "swallowed_logout_timeout",
])
def test_installed_inherited_loopback_stops_shared_source_without_publishing(monkeypatch, tmp_path, scenario):
    import time

    from prajna_core.data.acquisition import acquire_daily

    fixture_source(monkeypatch)
    transport = FixtureLoopback(monkeypatch, [scenario])
    roots = resolve_workspace(tmp_path)
    stocks, fund = scoped_options(roots, "stock"), scoped_options(roots, "etf")
    seconds = 3 if scenario == "timeout" else 12
    inside = time.monotonic()
    budget = SharedAcquisitionBudget(31, seconds)
    before = lake_files(roots.data)
    stock = acquire_daily(roots, stocks, shared_budget=budget)
    sibling = acquire_daily(roots, fund, shared_budget=budget)
    roles = transport.finish()
    if scenario == "timeout":
        assert stock["reason"] == sibling["reason"] == "timeout"
        assert stock["requests"] is None  # Diagnostic progress is not a verified count.
        assert stock["source_progress"][-1]["last_observation"]["role"] == "calendar"
        assert "terminal_observation" not in stock["source_progress"][-1]
        assert roles == [["clock", "login", "query_trade_dates"]]
    elif scenario == "logout_stop":
        assert stock["status"] == sibling["status"] == "paused"
        assert stock["reason"] == sibling["reason"] == "source_policy_stop"
        assert stock["requests"] == 4
        assert stock["source_progress"][-1]["terminal_observation"]["queries_started"] == 4
        assert roles == [["clock", "login", "query_trade_dates", "query_stock_basic",
                          "query_daily_history_k_AStock", "query_daily_history_k_AStock", "logout"]]
    elif scenario == "wire_overrun":
        assert stock["status"] == sibling["status"] == "partial"
        assert stock["reason"] == sibling["reason"] == "source_query_bound"
        assert stock["requests"] == 1
        assert roles == [["clock", "login", "query_trade_dates"]]
    else:
        assert stock["status"] == sibling["status"] == "partial"
        assert stock["reason"] == sibling["reason"] == "socket_timeout"
        if scenario == "swallowed_query_timeout":
            assert stock["requests"] == 1 and roles == [["clock", "login", "query_trade_dates"]]
        else:
            assert stock["requests"] == 4
            assert roles == [["clock", "login", "query_trade_dates", "query_stock_basic",
                              "query_daily_history_k_AStock", "query_daily_history_k_AStock", "logout"]]
    assert not {"version_id", "coverage", "receipt_id", "capture_sha256"} & stock.keys()
    assert stock["attempts"] == 1 and sibling["attempts"] == 0 and sibling["requests"] == 0
    assert budget.reserved_queries == 19 and budget.remaining_queries == 12
    assert lake_files(roots.data) == before
    frame = transport.transcripts[0][0]
    assert frame["deadline"] == budget.deadline and budget.deadline - inside >= seconds
    assert inside <= frame["worker_monotonic"] < budget.deadline


def test_installed_inherited_loopback_package_write_fault_is_not_a_shared_source_stop(monkeypatch, tmp_path):
    from prajna_core.adapters import legacy_v1
    from prajna_core.data.acquisition import acquire_daily, read_acquired_daily
    from prajna_core.data.market_versions import MarketObjectIOError

    fixture_source(monkeypatch)
    transport = FixtureLoopback(monkeypatch, ["success", "success"])
    roots = resolve_workspace(tmp_path)
    stocks, fund = scoped_options(roots, "stock"), scoped_options(roots, "etf")
    budget = SharedAcquisitionBudget(31, 15)
    writer = legacy_v1.archive_raw

    def unavailable(lake, contents, path):
        if path.startswith("daily_sources/"):
            raise OSError("test package archive gate")
        return writer(lake, contents, path)

    with monkeypatch.context() as archive_fault:
        archive_fault.setattr(legacy_v1, "archive_raw", unavailable)
        with pytest.raises(MarketObjectIOError) as exc:
            acquire_daily(roots, stocks, shared_budget=budget)
        assert str(exc.value.__cause__) == "test package archive gate"
    assert budget.stop_reason is None and budget.reserved_queries == 19
    held = lake_files(roots.data)
    assert any("daily_acquisition_commits/" in key for key in held)
    result = acquire_daily(roots, fund, shared_budget=budget)
    assert result["status"] == "recorded" and result["data_kind"] == "synthetic"
    assert result["source_assurance"] == "synthetic_capture" and result["requests"] == 3
    assert budget.reserved_queries == 22 and budget.remaining_queries == 9
    roles = transport.finish()
    assert roles == [
        ["clock", "login", "query_trade_dates", "query_stock_basic", "query_daily_history_k_AStock",
         "query_daily_history_k_AStock", "logout"],
        ["clock", "login", "query_trade_dates", "query_stock_basic", "query_history_k_data_plus", "logout"],
    ]
    assert all(transcript[0]["deadline"] == budget.deadline for transcript in transport.transcripts)
    healthy = lake_files(roots.data)
    assert all(healthy[key] == value for key, value in held.items())
    fund.mode = "offline"
    assert read_acquired_daily(roots, fund)["version_id"] == result["version_id"]
    assert lake_files(roots.data) == healthy and budget.reserved_queries == 22


def test_wrong_exact_archive_plan_consumes_no_budget_or_connection(monkeypatch, tmp_path):
    from prajna_core.contracts.acquisition import AcquisitionRejected
    from prajna_core.data.acquisition import acquire_daily

    fixture_source(monkeypatch)
    transport = FixtureLoopback(monkeypatch, [])
    roots = resolve_workspace(tmp_path)
    stock = scoped_options(roots, "stock")
    fund = scoped_options(roots, "etf")
    stock.confirm_private_archive = fund.confirm_private_archive
    budget = SharedAcquisitionBudget(31, 15)
    with pytest.raises(AcquisitionRejected, match="permission_rejected"):
        acquire_daily(roots, stock, shared_budget=budget)
    assert budget.reserved_queries == 0 and budget.stop_reason is None
    assert transport.finish() == [] and not lake_files(roots.data)


@pytest.mark.parametrize("response", [
    b'{"error":"disconnected","requests":4}\n',
    b'{"error":"disconnected","requests":4,"requests":1}\n',
    b'{"error":"disconnected","requests":true}\n',
    b'{"error":"source_policy_stop","error":"disconnected","requests":1}\n',
])
def test_governed_worker_cannot_overclaim_its_reservation_or_start_the_sibling(
        monkeypatch, tmp_path, response):
    import subprocess

    launches = []

    def forged(request):
        launches.append(request["data_query_limit"])
        return subprocess.CompletedProcess([], 0, response, b"")

    monkeypatch.setattr(collector, "_launch", forged)
    budget = SharedAcquisitionBudget(8, 15)
    roots = resolve_workspace(tmp_path)
    first, sibling = report("etf", 3), report("stock", 4)
    assert run(roots, first, budget) is None and run(roots, sibling, budget) is None
    assert first["requests"] is None and sibling["requests"] == 0
    assert first["reason"] == sibling["reason"] == "source_budget_protocol_invalid"
    assert launches == [3] and budget.reserved_queries == 3
    assert not lake_files(roots.data)


def test_governed_valid_shape_success_over_budget_cannot_return_raw(monkeypatch):
    import subprocess
    from hashlib import sha256
    from json import dumps

    from prajna_core.contracts.acquisition import AcquisitionRejected

    raw = b'{"fixture":"looks good"}'
    request = {"plan": {}, "data_query_limit": 3, "plan_id": "a" * 64}
    frame = dumps({"requests": 4, "size": len(raw), "sha256": sha256(raw).hexdigest(), "plan_id": request["plan_id"]})
    monkeypatch.setattr(collector, "_launch",
                        lambda _request: subprocess.CompletedProcess([], 0, frame.encode() + b"\n" + raw, b""))
    with pytest.raises(AcquisitionRejected, match="worker_count_invalid"):
        collector._attempt(request, 3)


def test_governed_send_rejects_unarmed_and_extra_sdk_send(monkeypatch):
    from prajna_core.adapters import baostock_worker as worker

    monkeypatch.setattr(worker.time, "monotonic", Clock())
    wire = []
    transport = SingleStream(SimpleNamespace(settimeout=lambda _: None, sendall=wire.append),
                             deadline=110, governed=True)
    with pytest.raises(worker._Blocked, match="source_query_bound"):
        transport.send(b"unexpected")
    transport.authorize_send()
    assert transport.send(b"approved") == 8
    with pytest.raises(worker._Blocked, match="source_query_bound"):
        transport.send(b"repeat")
    transport.authorize_send()
    transport.send(b"approved_control_exchange")
    assert wire == [b"approved", b"approved_control_exchange"] and transport.exchanges == 2


def test_guarded_execution_requires_exact_package_grant_before_source(monkeypatch, tmp_path):
    from prajna_core.data.acquisition import acquire_daily

    fixture_source(monkeypatch)
    transport = FixtureLoopback(monkeypatch, [])
    roots = resolve_workspace(tmp_path)
    stock = scoped_options(roots, "stock")
    stock.archive_reference = stock.confirm_private_archive = None
    budget = SharedAcquisitionBudget(31, 15)
    result = acquire_daily(roots, stock, shared_budget=budget)
    assert result["status"] == "partial" and result["reason"] == "archive_permission_required"
    assert result["requests"] == 0 and budget.reserved_queries == 0
    assert transport.finish() == [] and not lake_files(roots.data)


@pytest.mark.parametrize("case,max_queries,scenarios", [
    ("all", 47, ("success", "success", "success")),
    ("pack_does_not_fit", 25, ("success", "success")),
    ("later_provider_stop", 47, ("success", "logout_stop")),
])
def test_installed_stock_range_and_minimal_etf_use_one_shared_budget_without_public_enablement(
        monkeypatch, tmp_path, capsys, case, max_queries, scenarios):
    from cli_helpers import data_report

    from prajna_core.data import acquisition, sourced_packs

    fixture_source(monkeypatch)
    transport = FixtureLoopback(monkeypatch, scenarios)
    roots = resolve_workspace(tmp_path)
    budget = SharedAcquisitionBudget(max_queries, 20)
    stock_native = sourced_packs.initialize_sourced_daily
    etf_native = acquisition.acquire_selected_etfs

    # Supply the trusted budget at the two existing producer seams only in
    # this harness. No CLI flag can install it or run coordinated real Standard.
    monkeypatch.setattr(sourced_packs, "initialize_sourced_daily",
                        lambda roots, args, emit: stock_native(roots, args, emit, shared_budget=budget))
    monkeypatch.setattr(acquisition, "acquire_selected_etfs",
                        lambda roots, args: etf_native(roots, args, shared_budget=budget))
    stock = ("--source", "baostock-public-daily", "--market", "cn_main_board", "--pack", "daily",
             "--start", "2024-04-29", "--end", "2024-05-08")
    etf = ("--symbol", "511260", "--no-retry", "--start", "2024-04-29", "--end", "2024-04-30")

    def options(command, args):
        preview = data_report(tmp_path, capsys, command, *args, "--preview")
        assert preview["status"] == "planned" and preview["requests"] == 0
        assert preview["data_kind"] == "synthetic"
        return (*args, "--archive-reference", "fixture-v1", "--confirm-private-archive", preview["plan_id"])

    stocks, fund = options("init-packs", stock), options("minimal-etf", etf)
    assert not transport.transcripts and budget.reserved_queries == 0 and not lake_files(roots.data)

    market = data_report(tmp_path, capsys, "init-packs", *stocks, "--execute", code=0 if case == "all" else 3)
    prices = data_report(tmp_path, capsys, "minimal-etf", *fund, "--execute",
                         code=3 if case == "later_provider_stop" else 0)
    assert {market["data_kind"], prices["data_kind"]} == {"synthetic"}
    daily = market["packs"]["daily"]
    assert daily[0]["status"] == "recorded" and daily[0]["requests"] == 4
    assert all(frame[0]["deadline"] == budget.deadline for frame in transport.transcripts)
    roles = transport.finish()
    assert roles[0] == ["clock", "login", "query_trade_dates", "query_stock_basic",
                        "query_daily_history_k_AStock", "query_daily_history_k_AStock", "logout"]
    if case == "all":
        assert market["status"] == "completed" and market["requests"] == 9 and budget.reserved_queries == 47
        assert [shard["requests"] for shard in daily] == [4, 5]
        assert [row["date"] for row in transport.transcripts[1] if row["role"] == "query_daily_history_k_AStock"
                ] == ["2024-05-06", "2024-05-07", "2024-05-08"]
        assert prices["requests"] == 3 and prices["attempts"] == 1 and budget.stop_reason is None
        assert all(item["source_assurance"] == "synthetic_capture" for item in [*daily, prices])
        before = lake_files(roots.data)
        repeated = data_report(tmp_path, capsys, "init-packs", *stocks, "--execute")
        repeated_etf = data_report(tmp_path, capsys, "minimal-etf", *fund, "--execute")
        assert repeated["requests"] == repeated_etf["requests"] == 0
        assert repeated["collection_id"] == market["collection_id"]
        assert repeated_etf["version_id"] == prices["version_id"]
        replayed_range = sourced_packs.read_daily_range(roots, market["collection_id"])
        assert replayed_range["plan_id"] == market["plan_id"] and "requests" not in replayed_range
        assert acquisition.read_minimal_etf_handoff(roots, prices["version_id"])["requests"] == 0
        assert budget.reserved_queries == 47 and lake_files(roots.data) == before
    elif case == "pack_does_not_fit":
        assert market["status"] == "partial" and market["reason"] == "shared_query_budget_exhausted"
        assert daily[1]["attempts"] == daily[1]["requests"] == 0
        assert prices["requests"] == 3 and prices["attempts"] == 1 and budget.reserved_queries == 25
        assert "collection_id" not in market and budget.stop_reason is None
        assert roles[1] == ["clock", "login", "query_trade_dates", "query_stock_basic",
                            "query_history_k_data_plus", "logout"]
    else:
        assert market["status"] == prices["status"] == "paused"
        assert market["reason"] == prices["reason"] == "source_policy_stop"
        assert "collection_id" not in market and "version_id" not in daily[1] and "version_id" not in prices
        assert daily[1]["requests"] == 5 and prices["requests"] == prices["attempts"] == 0
        assert market["requests"] == 9 and budget.reserved_queries == 44
        assert roles[1][-2:] == ["query_daily_history_k_AStock", "logout"]


def test_busy_same_budget_refuses_overlap_without_charging_or_stealing_source_slot(monkeypatch, tmp_path):
    roots = resolve_workspace(tmp_path)
    budget = SharedAcquisitionBudget(40, 30)
    rival = report("etf", 3)
    launches = []

    def attempt(request, query_limit):
        launches.append(request["plan"]["asset"])
        if request["plan"]["asset"] == "stock":
            assert run(roots, rival, budget) is None
            assert rival["requests"] == rival["attempts"] == 0
            assert rival["reason"] == "shared_source_busy"
            assert budget.remaining_queries == 18
        return None, (b"fixture", 1, None), 1, {}, False

    monkeypatch.setattr(collector, "_attempt", attempt)
    assert run(roots, report("stock", 22), budget) is not None
    assert run(roots, report("etf", 3), budget) is not None
    assert launches == ["stock", "etf"] and budget.reserved_queries == 25


def calendar_progress(count=1):
    steps = [
        ("resolve_connect", 0, 0), ("login", 0, 0), ("calendar", 1, 1),
        ("security_directory", 1, 2), ("all_a_date_slice", 1, 3), ("all_a_date_slice", 1, 4),
    ][:count + 2]
    steps.append(("terminal", 0, count))
    return b"".join(f"prajna-acquire-progress-v1 {role} {page} {number}\n".encode()
                    for role, page, number in steps)


@pytest.mark.parametrize("header,count", [
    ({"error": "invalid_calendar", "requests": 1, "unexpected": True}, 1),
    ({"error": "invalid_calendar", "requests": 1, "page_issue": "page_capacity_mismatch"}, 1),
    ({"error": "disconnected", "requests": 1, "transport_disconnected": 1}, 1),
    ({"error": "invalid_page", "requests": 1, "page_issue": "page_not_advanced"}, 1),
    ({"error": "invalid_page", "requests": 1}, 1),
    ({"error": "invalid_calendar", "requests": 0}, 0),
    ({"error": "invalid_calendar", "requests": 2}, 2),
    ({"error": "invalid_calendar", "requests": 1}, 2),
    ({"error": "sdk_pin_required", "requests": 1}, 1),
    ({"error": "source_policy_stop"}, 0),
    ({"error": "unexpected_block", "requests": 1}, 1),
])
def test_malformed_governed_error_is_not_a_package_local_failure(monkeypatch, tmp_path, header, count):
    import json
    import subprocess

    from prajna_core.data.acquisition import acquire_daily

    launches = []
    fixture_source(monkeypatch)
    roots = resolve_workspace(tmp_path)
    stock, fund = scoped_options(roots, "stock"), scoped_options(roots, "etf")

    def launch(request):
        launches.append(request["plan"]["asset"])
        return subprocess.CompletedProcess([], 0, json.dumps(header).encode() + b"\n", calendar_progress(count))

    monkeypatch.setattr(collector, "_launch", launch)
    budget = SharedAcquisitionBudget(31, 12)
    result = acquire_daily(roots, stock, shared_budget=budget)
    sibling = acquire_daily(roots, fund, shared_budget=budget)
    assert result["reason"] == sibling["reason"] == "source_budget_protocol_invalid"
    assert result["requests"] is None and sibling["attempts"] == sibling["requests"] == 0
    assert launches == ["stock"] and budget.reserved_queries == 19 and not lake_files(roots.data)


@pytest.mark.parametrize("frame,count,reason", [
    (b'{"error":"invalid_calendar","requests":1}\n', 1, "invalid_calendar"),
    (b'{"error":"invalid_page","requests":2,"page_issue":"page_capacity_mismatch"}\n', 2, "invalid_page"),
])
def test_verified_governed_package_failure_leaves_budgets_for_healthy_sibling(monkeypatch, tmp_path,
                                                                            frame, count, reason):
    import subprocess

    from prajna_core.data.acquisition import acquire_daily

    fixture_source(monkeypatch)
    roots = resolve_workspace(tmp_path)
    stock, fund = scoped_options(roots, "stock"), scoped_options(roots, "etf")
    calls = []
    local_worker = collector._launch
    transport = FixtureLoopback(monkeypatch, ["success"])

    def launch(request):
        calls.append(request["plan"]["asset"])
        if calls == ["stock"]:
            return subprocess.CompletedProcess([], 0, frame, calendar_progress(count))
        return local_worker(request)

    monkeypatch.setattr(collector, "_launch", launch)
    budget = SharedAcquisitionBudget(31, 12)
    result = acquire_daily(roots, stock, shared_budget=budget)
    sibling = acquire_daily(roots, fund, shared_budget=budget)
    assert result["reason"] == reason and result["requests"] == count
    if reason == "invalid_page":
        assert result["source_progress"][-1]["page_issue"] == "page_capacity_mismatch"
        assert result["source_progress"][-1]["failure_site"] == {"role": "security_directory", "page": 1}
    assert sibling["status"] == "recorded" and sibling["requests"] == 3
    assert calls == ["stock", "etf"] and budget.stop_reason is None and len(transport.finish()) == 1


def test_semantic_capture_count_is_finalized_inside_shared_source_slot(monkeypatch, tmp_path):
    import json
    import subprocess
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from prajna_core.data import acquisition

    fixture_source(monkeypatch)
    roots = resolve_workspace(tmp_path)
    stock, fund = scoped_options(roots, "stock"), scoped_options(roots, "etf")
    # A correct body with 4 data query starts, forged in-range header and
    # individually plausible count=1 progress. Only native semantic validation
    # can detect the disagreement.
    attempts = []
    entered_verification, release_verification = Event(), Event()
    native_launch = collector._launch
    transport = FixtureLoopback(monkeypatch, ["success"])

    def launch(request):
        attempts.append(request["plan"]["asset"])
        previous = native_launch(request)
        encoded, raw = previous.stdout.split(b"\n", 1)
        header = json.loads(encoded)
        assert header["requests"] == 4 and raw
        header["requests"] = 1
        return subprocess.CompletedProcess([], 0, json.dumps(header).encode() + b"\n" + raw, calendar_progress())

    inspect = acquisition._inspect

    def try_overlap(plan, evidence, collected, **kwargs):
        assert plan["asset"] == "stock"
        entered_verification.set()
        assert release_verification.wait(4), "sibling test did not release the pending verification"
        return inspect(plan, evidence, collected, **kwargs)

    monkeypatch.setattr(collector, "_launch", launch)
    monkeypatch.setattr(acquisition, "_inspect", try_overlap)
    budget = SharedAcquisitionBudget(31, 12)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(acquisition.acquire_daily, roots, stock, shared_budget=budget)
        try:
            assert entered_verification.wait(5), "validated native body did not reach exact count verification"
            during = acquisition.acquire_daily(roots, fund, shared_budget=budget)
            assert during["reason"] == "shared_source_busy"
            assert during["attempts"] == during["requests"] == 0
        finally:
            release_verification.set()
        result = first.result(timeout=5)
    sibling = acquisition.acquire_daily(roots, fund, shared_budget=budget)
    assert result["reason"] == sibling["reason"] == "source_budget_protocol_invalid"
    assert result["requests"] is None and sibling["attempts"] == sibling["requests"] == 0
    assert "version_id" not in result and not lake_files(roots.data)
    assert attempts == ["stock"] and budget.reserved_queries == 19
    assert len(transport.finish()) == 1


def test_shared_lease_refuses_missing_semantic_checker_before_starting_worker(monkeypatch, tmp_path):
    roots = resolve_workspace(tmp_path)
    budget = SharedAcquisitionBudget(22, 12)
    transport = FixtureLoopback(monkeypatch, [])
    with pytest.raises(ValueError, match="requires semantic capture verification"):
        collector.collect_sdk(roots, report("stock", 19), shared_budget=budget)
    assert budget.reserved_queries == 0 and transport.finish() == []


@pytest.mark.parametrize("fault,shared,reason", [
    (TimeoutError, True, "socket_timeout"),
    (TimeoutError, False, "disconnected"),
    (ConnectionRefusedError, True, "disconnected"),
])
def test_physical_connect_timeout_stops_only_the_governed_source(monkeypatch, tmp_path, fault, shared, reason):
    import io
    import json
    import socket
    import subprocess
    import sys

    from prajna_core.adapters import baostock_worker as worker
    from prajna_core.data.acquisition import acquire_daily

    fixture_source(monkeypatch)
    roots = resolve_workspace(tmp_path)
    stock, fund = scoped_options(roots, "stock"), scoped_options(roots, "etf")
    budget = SharedAcquisitionBudget(31, 15) if shared else None
    native_launch = collector._launch
    transport = FixtureLoopback(monkeypatch, ["success"] if fault is ConnectionRefusedError else [])
    launches, connects = [], []

    def connect(endpoint, timeout):
        assert 0 < timeout <= 5 and endpoint[1] == 10030
        connects.append(endpoint)
        raise fault("simulated offline connect failure")

    def deny(*_a, **_k):
        raise AssertionError("No SDK or socket may be accessed after synthetic connect failure")

    def launch(request):
        launches.append(request["plan"]["asset"])
        if request["plan"]["asset"] != "stock":
            return native_launch(request)
        output, progress = io.BytesIO(), io.BytesIO()
        with monkeypatch.context() as fixture:
            fixture.setattr(worker, "_bootstrap", lambda: None)
            fixture.setattr(worker, "_provider", deny)
            fixture.setattr(socket, "socket", deny)
            fixture.setattr(socket, "gethostbyname", lambda _hostname: "8.8.4.4")
            fixture.setattr(socket, "create_connection", connect)
            fixture.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
            worker._main(output, worker._Progress(progress))
        assert json.loads(output.getvalue()) == {"error": reason, "requests": 0}
        return subprocess.CompletedProcess([], 0, output.getvalue(), progress.getvalue())

    monkeypatch.setattr(collector, "_launch", launch)
    result = acquire_daily(roots, stock, shared_budget=budget)
    assert result["reason"] == reason and result["requests"] == 0 and result["attempts"] == 1
    assert result["source_progress"][-1]["last_observation"]["role"] == "resolve_connect"
    assert not lake_files(roots.data)
    assert connects and len(connects) == 1
    if shared:
        sibling = acquire_daily(roots, fund, shared_budget=budget)
        if fault is TimeoutError:
            assert sibling["reason"] == budget.stop_reason == "socket_timeout"
            assert sibling["attempts"] == sibling["requests"] == 0 and budget.reserved_queries == 19
            assert launches == ["stock"] and transport.finish() == []
            return
        assert budget.stop_reason is None and sibling["status"] == "recorded" and sibling["requests"] == 3
        assert launches == ["stock", "etf"] and len(transport.finish()) == 1
    else:
        assert launches == ["stock"] and transport.finish() == []


def zero_phase(*roles):
    return b"".join(f"prajna-acquire-progress-v1 {role} 0 0\n".encode("ascii") for role in roles)


_STARTING = ("resolve_connect",)
_LOGIN = (*_STARTING, "login")
_TERMINAL = (*_LOGIN, "terminal")


@pytest.mark.parametrize("reason,phases,wire,valid", [
    ("disconnected", (), True, False),
    ("disconnected", ("login",), True, False),
    ("disconnected", ("login", "resolve_connect"), True, False),
    ("disconnected", ("resolve_connect", "login", "login"), True, False),
    ("disconnected", _STARTING, True, False),
    ("disconnected", _TERMINAL, True, False),
    ("disconnected", _LOGIN, True, True),
    ("disconnected", _STARTING, False, True),
    ("disconnected", (), False, False),
    ("disconnected", _LOGIN, False, True),
    ("non_public_resolution", _STARTING, False, True),
    ("non_public_resolution", _LOGIN, False, False),
    ("sdk_pin_required", _STARTING, False, True),
    ("sdk_pin_required", (), False, False),
    ("isolation_unavailable", (), False, True),
    ("isolation_unavailable", _STARTING, False, True),
    ("isolation_unavailable", _LOGIN, False, False),
    ("worker_failure", (), False, True),
    ("timeout", (), False, False),
    ("timeout", _STARTING, False, True),
    ("timeout", _TERMINAL, False, True),
    ("socket_timeout", _STARTING, False, True),
    ("socket_timeout", _LOGIN, False, True),
    ("rate_limit", _STARTING, False, False),
    ("rate_limit", _LOGIN, False, True),
    ("source_policy_stop", _TERMINAL, False, True),
    ("source_policy_stop", ("resolve_connect", "terminal"), False, False),
    ("source_query_bound", _LOGIN, False, True),
    ("source_query_bound", (), False, False),
])
def test_zero_count_worker_envelope_requires_matching_startup_phase(
        monkeypatch, tmp_path, reason, phases, wire, valid):
    import json
    import subprocess

    from prajna_core.contracts.acquisition import AcquisitionRejected
    from prajna_core.data.acquisition import acquire_daily

    roots = resolve_workspace(tmp_path)
    args = scoped_options(roots, "stock")
    args.mode = "preview"
    args.archive_reference = args.confirm_private_archive = None
    report = acquire_daily(roots, args)
    request = {"plan": report["plan"], "plan_id": report["plan_id"], "data_query_limit": 19}
    payload = {"error": reason, "requests": 0}
    if wire:
        payload["transport_disconnected"] = True

    def launch(_request):
        return subprocess.CompletedProcess([], 0, json.dumps(payload).encode() + b"\n", zero_phase(*phases))

    monkeypatch.setattr(collector, "_launch", launch)
    if not valid:
        with pytest.raises(AcquisitionRejected, match="worker_count_invalid"):
            collector._attempt(request, 19)
    else:
        error, raw, count, _progress, may_retry = collector._attempt(request, 19)
        assert (error, raw, count, may_retry) == (reason, None, 0, wire)


@pytest.mark.parametrize("stderr", [
    zero_phase(*_LOGIN)[:-1],
    zero_phase(*_STARTING) + b"unexpected line\n" + zero_phase("login"),
    b"garbage bytes\n" + zero_phase(*_LOGIN),
    b"",
])
def test_impossible_broken_stream_progress_does_not_refund_or_start_sibling(monkeypatch, tmp_path, stderr):
    import subprocess

    from prajna_core.data.acquisition import acquire_daily

    fixture_source(monkeypatch)
    roots = resolve_workspace(tmp_path)
    stock, fund = scoped_options(roots, "stock"), scoped_options(roots, "etf")
    launches = []

    def launch(request):
        launches.append(request["plan"]["asset"])
        payload = b'{"error":"disconnected","requests":0,"transport_disconnected":true}\n'
        return subprocess.CompletedProcess([], 0, payload, stderr)

    monkeypatch.setattr(collector, "_launch", launch)
    budget = SharedAcquisitionBudget(45, 12)
    result = acquire_daily(roots, stock, shared_budget=budget)
    sibling = acquire_daily(roots, fund, shared_budget=budget)
    assert result["reason"] == sibling["reason"] == "source_budget_protocol_invalid"
    assert result["requests"] is None and result["attempts"] == 1
    assert sibling["attempts"] == sibling["requests"] == 0 and budget.reserved_queries == 19
    assert launches == ["stock"] and not lake_files(roots.data)


def test_real_local_login_break_can_retry_exact_stock_then_use_remainder(monkeypatch, tmp_path):
    from prajna_core.data.acquisition import acquire_daily

    fixture_source(monkeypatch)
    transport = FixtureLoopback(monkeypatch, ["login_broken", "success", "success"])
    roots = resolve_workspace(tmp_path)
    stock, fund = scoped_options(roots, "stock"), scoped_options(roots, "etf")
    budget = SharedAcquisitionBudget(41, 15)
    result = acquire_daily(roots, stock, shared_budget=budget)
    sibling = acquire_daily(roots, fund, shared_budget=budget)
    assert result["status"] == sibling["status"] == "recorded"
    assert result["attempts"] == 2 and result["requests"] == 4
    assert result["source_progress"][0] == {
        "attempt": 1, "outcome": "disconnected",
        "last_observation": {"role": "login", "page": 0, "queries_started": 0},
    }
    assert sibling["attempts"] == 1 and sibling["requests"] == 3
    assert budget.reserved_queries == 41 and budget.stop_reason is None
    roles = transport.finish()
    assert roles[0] == ["clock", "login"]
    assert all(frame[0]["deadline"] == budget.deadline for frame in transport.transcripts)
