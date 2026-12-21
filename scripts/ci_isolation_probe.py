"""Pytest observation only: read items/phases and optionally select planned IDs."""
import hashlib
import json
import os
import subprocess
import sys
import time
import weakref
from collections import defaultdict
from pathlib import Path

import pytest
from scripts import ci, ci_etf_stages
from scripts.ci import MISSING_ML4T, SKIP_REASONS
from scripts.ci_isolation import COLLECTION_SKIP_FILES, PUBLIC_ITEM


def command_kind(argv):
    if type(argv) not in (list, tuple) or not argv or not isinstance(argv[0], (str, Path)):
        return "unknown"
    program = Path(argv[0]).name
    pos = 1
    if program in {"python", "python3", "python3.12"} and len(argv) >= 3 and argv[1] == "-m":
        modules = {"prajna_core.workspace": "prajna-setup", "prajna_core.data": "prajna-data",
                   "prajna_core.discovery": "prajna-discovery"}
        program = modules.get(argv[2], "") if type(argv[2]) is str else ""
        pos = 3
    # Fixed-position enum comparisons only. Never interpret shell strings, options,
    # paths, names of datasets/strategies, or arbitrary exception messages.
    if pos >= len(argv) or type(argv[pos]) is not str:
        return "unknown"
    key = (program, argv[pos])
    if key == ("prajna-discovery", "etf") and len(argv) > pos + 1 and type(argv[pos + 1]) is str:
        # The installed CLI helpers place --workspace VALUE before the action.
        # Skip the value by position without ever inspecting it; do not scan options.
        action = pos + (3 if argv[pos + 1] == "--workspace" else 1)
        if action >= len(argv) or type(argv[action]) is not str:
            return "unknown"
        return {"run": "etf_run", "preview": "etf_preview", "resume": "etf_resume",
                "compare": "etf_compare"}.get(argv[action], "unknown")
    return {("prajna-setup", "init"): "setup_init", ("prajna-setup", "upgrade"): "setup_upgrade",
            ("prajna-setup", "verify"): "setup_verify", ("prajna-data", "etf-history"): "etf_history",
            ("prajna-data", "etf-dataset"): "etf_dataset"}.get(key, "unknown")


def bounded(value, maximum):
    return round(value) if type(value) in (float, int) and 0 <= value <= maximum else None


def cpu():
    # Worker + reaped children (not a per-child or whole-host measurement).
    values = os.times()
    return values.user + values.system + values.children_user + values.children_system


def _observe(callback, *args):
    """Only optional measurement/serialization goes here, never the command or pytest's hook chain."""
    try:
        return callback(*args)
    except Exception:
        return None


class NativeTiming:
    def __init__(self):
        self.start, self.cpu = _observe(time.monotonic), _observe(cpu)
        self.wall = {}
        self.timed_out = None
        self.etf_stages = None
        self.completed = {}

    def _completed_stage(self, command, start):
        phase = ci.NATIVE_PHASES.get(command)
        if phase is not None and start is not None:
            self.wall[phase] = self.wall.get(phase, 0) + (time.monotonic() - start)

    def _timeout(self, exc, argv, command, kwargs, start, start_cpu):
        if exc.cmd is not argv:
            return
        raw = kwargs.get("timeout")
        budget = None
        if type(raw) in (float, int) and 1 <= raw <= ci.RUN_TIMEOUT_SECONDS and raw == int(raw):
            budget = int(raw)
        self.timed_out = (weakref.ref(exc), command, budget,
                          _observe(lambda: bounded(time.monotonic() - start, ci.RUN_TIMEOUT_SECONDS)),
                          _observe(lambda: bounded(cpu() - start_cpu, ci.RUN_TIMEOUT_SECONDS * 16)))

    def run(self, original, args, kwargs):
        argv = args[0] if args else kwargs.get("args")
        command = _observe(command_kind, argv) or "unknown"
        channel = _observe(ci_etf_stages.channel, kwargs) if command in ci_etf_stages.COMMANDS else None
        if channel is not None:
            stream, kwargs = channel
        start, start_cpu = _observe(time.monotonic), _observe(cpu)
        try:
            result = original(*args, **kwargs)
            if channel:
                def record_success():
                    if result.returncode != 0:
                        return
                    info = ci_etf_stages.snapshot(os.pread(stream.fileno(), ci_etf_stages.SIZE, 0))
                    if info and info["active"] is None:
                        ms = int((time.monotonic() - start) * 1000)
                        ci_etf_stages.accumulate(self.completed, command, 1, ms, info["stages"])
                _observe(record_success)
            return result
        except subprocess.TimeoutExpired as exc:
            self.etf_stages = _observe(lambda: ci_etf_stages.snapshot(os.pread(stream.fileno(), ci_etf_stages.SIZE, 0))) if channel else None
            _observe(self._timeout, exc, argv, command, kwargs, start, start_cpu)
            raise
        finally:
            if channel:
                _observe(stream.close)
            _observe(self._completed_stage, command, start)

    def summary(self, exc):
        command, budget, exit_kind = "unknown", None, "unknown"
        cmd_wall_s = interval_cpu_s = None
        if isinstance(exc, subprocess.TimeoutExpired):
            command, exit_kind = _observe(command_kind, exc.cmd) or "unknown", "timeout"
            # communicate() can report time remaining, not the configured timeout.
            # Only an observation of this exact exception at the helper has the budget.
            if self.timed_out is not None and self.timed_out[0]() is exc:
                _, command, budget, cmd_wall_s, interval_cpu_s = self.timed_out
        extra = {}
        if command in ci_etf_stages.COMMANDS and budget is not None and self.etf_stages is not None:
            extra["etf_stages"] = self.etf_stages
        return {**extra, "command": command, "budget_s": budget, "exit": exit_kind,
                "cmd_wall_s": cmd_wall_s, "interval_cpu_s": interval_cpu_s,
                "wall_s": _observe(lambda: bounded(time.monotonic() - self.start, ci.RUN_TIMEOUT_SECONDS)),
                "cpu_s": _observe(lambda: bounded(cpu() - self.cpu, ci.RUN_TIMEOUT_SECONDS * 16)),
                "phase_wall_s": {phase: bounded(seconds, ci.RUN_TIMEOUT_SECONDS) for phase, seconds in self.wall.items()}}


_TIMING = pytest.StashKey[NativeTiming]()


def item_identity(nodeid):
    """Do not persist parameter values, which need not be public strings."""
    value = hashlib.sha256(nodeid.encode()).hexdigest()
    name = nodeid.partition("[")[0]
    label = name if PUBLIC_ITEM.fullmatch(name) else "redacted"
    return value, label


def pytest_addoption(parser):
    parser.addoption("--isolation-observer", type=Path)
    parser.addoption("--isolation-assignment", type=Path)


def pytest_configure(config):
    if config.option.isolation_observer:
        config.pluginmanager.register(Observer(config), "isolation-observer")


class Observer:
    def __init__(self, config):
        self.config = config
        self.inventory = []
        self.phases = defaultdict(list)
        self.worker_collections = []
        self.collect_skips = {}
        self.errors = 0
        self.assignment = None
        if source := config.option.isolation_assignment:
            self.assignment = set(json.loads(source.read_text()))

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(self, item, nextitem):
        # All fixture and teardown calls run unchanged. Only helpers already
        # present in this worker receive an optional timing observation.
        timing = _observe(NativeTiming)
        if timing is None:
            return (yield)
        item.stash[_TIMING] = timing
        hook = getattr(sys.modules.get("cli_helpers"), "native_command_observation", None)
        token = _observe(hook.set, timing.run) if hook is not None else None
        try:
            return (yield)
        finally:
            if token is not None:
                _observe(hook.reset, token)
            del item.stash[_TIMING]

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = yield
        if call.when == "call" and report.passed:
            def completed():
                if totals := ci_etf_stages.completed_rows(item.stash[_TIMING].completed):
                    item.user_properties.append(("etf_completed_v1", json.dumps(totals, separators=(",", ":"))))

            _observe(completed)
        if (call.when == "call" and report.failed and call.excinfo is not None
                and isinstance(call.excinfo.value, (TimeoutError, subprocess.TimeoutExpired))):
            def attach():
                summary = item.stash[_TIMING].summary(call.excinfo.value)
                # xdist forwards item properties in the final teardown report.
                item.user_properties.append(("native_timeout_v1", json.dumps(summary, separators=(",", ":"))))

            _observe(attach)
        return report

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_collection_modifyitems(self, config, items):
        result = yield  # Marker deselection runs first, even when stock options change order.
        if self.assignment is not None:
            keep, excluded = [], []
            for item in items:
                (keep if item_identity(item.nodeid)[0] in self.assignment else excluded).append(item)
            config.hook.pytest_deselected(items=excluded)
            items[:] = keep
        return result

    def pytest_collection_finish(self, session):
        self.inventory = [item_identity(item.nodeid) for item in session.items]

    def pytest_xdist_node_collection_finished(self, node, ids):
        self.worker_collections.append([item_identity(name)[0] for name in ids])

    def pytest_testnodedown(self, node, error):
        if error:
            self.errors += 1

    def pytest_collectreport(self, report):
        if report.failed:
            self.errors += 1
        if report.skipped:
            detail = report.longrepr
            reason = detail[-1] if isinstance(detail, tuple) else ""
            label = "missing_ml4t" if reason == MISSING_ML4T else "unknown"
            ident = report.nodeid
            if ident not in COLLECTION_SKIP_FILES:
                self.errors += 1
            elif ident in self.collect_skips:
                if self.collect_skips[ident] != label:
                    self.errors += 1
            else:
                self.collect_skips[ident] = label

    def pytest_runtest_logreport(self, report):
        ident, _ = item_identity(report.nodeid)
        detail = None
        if hasattr(report, "wasxfail"):
            detail = ["pytest.xfail", "unknown"]
        elif report.skipped:
            raw = report.longrepr
            reason = raw[-1].removeprefix("Skipped: ") if isinstance(raw, tuple) else ""
            detail = ["pytest.skip", SKIP_REASONS.get(reason, "unknown")]
        self.phases[ident].append([
            report.when, report.outcome, round(report.duration * 1_000_000), detail,
        ])

    def pytest_sessionfinish(self, session, exitstatus):
        if hasattr(self.config, "workerinput"):
            return  # xdist controller observes all serialized phase/collection reports.
        report = {
            "exit": int(exitstatus),
            "errors": self.errors,
            "inventory": self.inventory,
            "collection_skips": self.collect_skips,
            "worker_collections": self.worker_collections,
            "phases": self.phases,
        }
        output = self.config.option.isolation_observer
        temp = output.with_suffix(".tmp")
        temp.write_text(json.dumps(report, sort_keys=True) + "\n")
        os.replace(temp, output)
