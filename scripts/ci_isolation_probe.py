"""Pytest observation only: read items/phases and optionally select planned IDs."""
import hashlib
import json
import os
import re
from collections import defaultdict
from pathlib import Path

import pytest
from scripts.ci import MISSING_ML4T, SKIP_REASONS

PHASES = ("setup", "call", "teardown")
PUBLIC_ITEM = re.compile(r"tests/(?:[a-z_0-9]+/)*test_[a-z_0-9]+\.py(?:::[A-Za-z_]\w*)+")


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
            if ident not in {"tests/test_ml4t_research_extra.py", "tests/test_ml4t_decision_runtime_extra.py"}:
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
