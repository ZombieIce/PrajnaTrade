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
    return collector.collect_sdk(roots, plan, shared_budget=budget)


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
        from prajna_core.adapters.baostock_daily import COLUMNS

        method = request["role"]
        days = ("2024-04-29", "2024-04-30")
        if method == "login":
            return {"error_code": "0"}
        if method == "logout":
            return {"error_code": "10001011" if scenario == "logout_stop" else "0"}
        if method == "query_trade_dates":
            columns, rows = COLUMNS["calendar"], [[day, "1"] for day in days]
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
                    if method == "clock" or (method == "query_trade_dates" and scenario == "timeout"):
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
            return self.popen([sys.executable, "-I", "-B", self.worker_file, str(child.fileno()),
                               self.scenarios[index]], **options)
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


@pytest.mark.parametrize("scenario", ["timeout", "logout_stop"])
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
    else:
        assert stock["status"] == sibling["status"] == "paused"
        assert stock["reason"] == sibling["reason"] == "source_policy_stop"
        assert stock["requests"] == 4
        assert stock["source_progress"][-1]["terminal_observation"]["queries_started"] == 4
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
        with pytest.raises(OSError, match="test package archive gate"):
            acquire_daily(roots, stocks, shared_budget=budget)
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
