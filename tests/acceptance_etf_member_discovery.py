"""Opt-in installed comparison: the same new bundled freeze, two genuine Discovery CLIs.

Set PRAJNA_TEST_DAILY_PREFIX to the non-editable c264bc1 install when it is
not the pytest interpreter's prefix. No source overrides or switches in the product.
"""
import json
import os
import sys
from hashlib import sha256
from pathlib import Path

import pytest
from acceptance_personal_thirteen_installed import (
    freeze_named_fixture,
    installed_console,
    opening_allowlist,
)
from acceptance_personal_thirteen_installed import (
    named_fixture_workspace as named_fixture_workspace,
)
from test_v2_observed_discovery import MACOS
from test_workspace_setup import platform  # noqa: F401

from prajna_core.data.etf_personal_fixture import FIXTURE_SYMBOLS
from prajna_core.data.market_versions import read_pack_receipt
from prajna_core.registry.portfolio import create_portfolio_package
from prajna_core.workspace.roots import resolve_workspace


def _daily_bin():
    # Manifest of all 277 Python modules under both src packages in git archive
    # c264bc16278fe46ae167ca261daadec4a73aa261; fail rather than compare two member runs.
    prefix = Path(os.environ.get("PRAJNA_TEST_DAILY_PREFIX", sys.prefix)).resolve()
    site, = prefix.glob("lib/python*/site-packages")
    manifest = sha256()
    for path in sorted(p for pkg in ("prajna_core", "prajnatrade") for p in (site / pkg).rglob("*.py")):
        manifest.update(path.relative_to(site).as_posix().encode() + b"\0" + sha256(path.read_bytes()).digest())
    assert manifest.hexdigest() == "cdee8b894003d41121fd24b57f280ab3bd33ec645782b395c24def017057c46f", (
        "PRAJNA_TEST_DAILY_PREFIX must contain the exact c264bc1 non-editable install"
    )
    return prefix / "bin"


def _traced_console(ws, audit, *, bin_dir=None):
    invoke = installed_console(ws, audit, bin_dir=bin_dir)
    trace = audit / "market-opens"
    with (audit / "sitecustomize.py").open("a") as stream:
        stream.write(f"""
def trace_market_open(event, args):
    if event != "open" or not isinstance(args[0], (str, bytes)):
        return
    path = Path(os.fsdecode(args[0]))
    group = path.parent.parent.name
    if group in ("etf_members", "daily_parquet"):
        with open({str(trace)!r}, "a") as out:
            out.write(group + "/" + path.name + "\\n")
sys.addaudithook(trace_market_open)
original_pread = os.pread
def trace_pread(fd, size, offset):
    stat = os.fstat(fd)
    with open({str(audit / "ranges")!r}, "a") as out:
        print(stat.st_dev, stat.st_ino, offset, offset + size, file=out)
    return original_pread(fd, size, offset)
os.pread = trace_pread
""")
    return invoke, trace


def _assert_member_reads(index, visible, reads):
    # Each pread must be the footer or a union of whole, adjacent admitted cell ranges.
    fields = {"open", "close", "suspended", "available_at", "status_available_at"}
    spans = {a: b for day in visible for name, (a, b, _) in index["locations"][day].items() if name in fields}
    covered = set()
    footer = (index["footer"], index["size"])
    assert footer in reads
    for start, stop in reads:
        if (start, stop) == footer:
            continue
        assert start < stop
        while start < stop:
            assert start in spans
            covered.add(start)
            start = spans[start]
        assert start == stop
    assert covered == set(spans)


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_named_discovery_adopts_member_layout_without_changing_trial_identity(named_fixture_workspace):
    ws, console = named_fixture_workspace
    roots = resolve_workspace(ws)
    gold_console, old_trace = _traced_console(ws, ws.parent / "pinned-daily-audit", bin_dir=_daily_bin())
    member_console, new_trace = _traced_console(ws, ws.parent / "member-audit")
    assert console("prajna-setup", "verify", "--require-isolation")["discovery_ready"]
    access, frozen, warmup, scoring, reserved, _ = freeze_named_fixture(ws, console)
    version = frozen["source_version_id"]
    original = read_pack_receipt(roots.data, version)
    pins = original["member_indexes"]
    assert original["coverage_status"] == "complete" and set(pins) == set(FIXTURE_SYMBOLS)
    create_portfolio_package(roots.strategies, "allocation", list(FIXTURE_SYMBOLS), template="permanent")
    args = (*access, "--strategy", "allocation", "--score-start", scoring[-3], "--score-end", scoring[-1])
    daily_preview = gold_console("prajna-discovery", "etf", "preview", *args, allowed=set())
    preview = member_console("prajna-discovery", "etf", "preview", *args, allowed=set())
    assert "data_layout" not in daily_preview  # c264 predates the layout field; actual daily opens are checked below.
    assert daily_preview["preview_id"] != preview["preview_id"]
    assert preview["data_kind"] == "synthetic"
    assert preview == {**daily_preview, "data_layout": "member_file", "preview_id": preview["preview_id"]}
    daily_run = (*args, "--preview-id", daily_preview["preview_id"])
    member_run = (*args, "--preview-id", preview["preview_id"])
    for invoke, wrong in ((member_console, daily_run), (gold_console, member_run)):
        blocked = invoke("prajna-discovery", "etf", "run", *wrong, "--run", "wrong_plan", expect=2, allowed=set())
        assert blocked == {"status": "blocked", "stage": "run",
                           "error": "Plan, package or assumptions changed. Preview the current request again."}
    assert not old_trace.exists() and not new_trace.exists()
    visible = scoring[-(3 + len(warmup)):]
    assert tuple(preview["warmup"] + preview["development"]) == visible
    allowed = opening_allowlist(roots.data, version, visible=visible, reserved=reserved)
    gold = gold_console("prajna-discovery", "etf", "run", *daily_run, "--run", "daily", allowed=allowed)
    assert gold["status"] == "completed"
    assert set(old_trace.read_text().splitlines()) == {"daily_parquet/" + key for key in allowed}

    member = member_console("prajna-discovery", "etf", "run", *member_run, "--run", "member", allowed=set())
    assert member["status"] == "completed"
    lake = roots.data / "market_data"
    indexes = [json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes()) for pin in pins.values()]
    member_files = {index["file"] for index in indexes}
    reads = [tuple(map(int, row.split())) for row in (new_trace.parent / "ranges").read_text().splitlines()]
    for index in indexes:
        key = index["file"]
        stat = (lake / "etf_members" / key[:2] / (key + ".parquet")).stat()
        _assert_member_reads(index, visible, [(a, b) for dev, ino, a, b in reads
                                              if (dev, ino) == (stat.st_dev, stat.st_ino)])
    assert set(new_trace.read_text().splitlines()) == {"etf_members/" + key + ".parquet" for key in member_files}
    assert read_pack_receipt(roots.data, version) == original
    for key in ("candidate", "benchmark", "buy_hold", "research_identity", "gaps", "warmup", "dev_calendar",
                "frozen_id", "build_id", "dataset_id", "execution_policy"):
        assert member[key] == gold[key]
    assert gold["run_name"] == "daily" and gold["preview_id"] == daily_preview["preview_id"]
    assert member == {**gold, "run_name": "member", "preview_id": preview["preview_id"], "data_layout": "member_file"}
    assert console("prajna-discovery", "etf", "resume", *access, "--run", "daily", allowed=set()) == gold
    assert console("prajna-discovery", "etf", "resume", *access, "--run", "member", allowed=set()) == member

    # A damaged bound index must never fall through to the still-valid old data.
    pin = pins[FIXTURE_SYMBOLS[0]]
    index = lake / "etf_indexes" / pin[:2] / pin
    raw = index.read_bytes()
    try:
        index.write_bytes(raw[:-1])
        refused = console("prajna-discovery", "etf", "run", *member_run, "--run", "damaged", expect=2, allowed=set())
        assert refused["status"] == "blocked"
    finally:
        index.write_bytes(raw)
    print(json.dumps({"scope": "synthetic_installed_short_window", "data_kind": member["data_kind"],
                      "daily_objects": len(allowed), "member_files": len(member_files), "warmup": len(warmup),
                      "scoring_days": len(member["dev_calendar"]), "identity": member["research_identity"][:12],
                      "all_three_ledgers_equal": True}))
