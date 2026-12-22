"""Opt-in installed #438 fixture; source preparation is not D1 acceptance.

Run with an offline non-editable test install, explicitly selecting this file.
The raw synthetic SDK's ordinary publication must not authorize research.
The separately bundled fixture uses the authorized, installed personal dataset
path. Its native trial case requires an actual successful isolation preflight.
"""
import json
import os
from datetime import date, timedelta
from hashlib import sha256
from stat import S_ISDIR

import pytest
from cli_helpers import PreviewLayoutHint, observed_native, observed_run, offline_env, repo_root
from test_v2_etf_basket_continuity import THIRTEEN
from test_v2_etf_research_bridge import DENIED_ACCESS_AUDIT
from test_v2_observed_discovery import MACOS
from test_workspace_setup import initialize, platform  # noqa: F401 - pytest fixture

from prajna_core.data.etf_personal_fixture import FIXTURE_END, FIXTURE_NAME, FIXTURE_START
from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt

DATES = [date(2024, 2, 12) + timedelta(days=n) for n in range(40)]
SESSIONS = [day.isoformat() for day in DATES if day.weekday() < 5]
START, END = DATES[0].isoformat(), DATES[-1].isoformat()
WARMUP = SESSIONS[:6]
SCORING = SESSIONS[6:24]
RESERVED = SESSIONS[24:]


def source_packet(root, *, tail_shift=0):
    """Invent raw SDK input, not a field or access claim."""
    sample = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
    packet = {
        "calendar": {**sample["calendar"],
                     "rows": [[day.isoformat(), str(int(day.weekday() < 5))] for day in DATES]},
        "directory": {}, "bars": {},
    }
    for i, symbol in enumerate(THIRTEEN):
        code = "sh." + symbol
        identity = sample["directory"]["sh.511260"]
        bars = sample["bars"]["sh.511260"]
        rows = []
        previous = 9 + i
        for j, day in enumerate(SESSIONS):
            value = 9 + i + (i % 3 + 1) * (j // 5)
            if day in RESERVED:
                value += tail_shift
            rows.append([day, code, str(value), str(value), str(value), str(value), str(previous),
                         "100", str(value * 100), "3", "1"])
            previous = value
        packet["directory"][code] = {**identity, "rows": [[code, "invented", START, "", "5", "1"]]}
        packet["bars"][code] = {**bars, "rows": rows}
    raw = json.dumps(packet).encode()
    key = sha256(raw).hexdigest()
    path = root / f"{key}.json"
    path.write_bytes(raw)
    selection = ("--start", START, "--end", END, *(arg for s in THIRTEEN for arg in ("--symbol", s)))
    return ("minimal-etf", *selection, "--synthetic-sha256", key), path


def installed_console(workspace, audit, *, bin_dir=None):
    """Invoke this workspace's installed programs with no sandbox bypass."""
    audit.mkdir()
    env = {key: value for key, value in os.environ.items()
           if key in {"PATH", "LANG", "TMPDIR"}}
    env.update(offline_env(audit, stage_observation=observed_native()), HOME=str(audit), UV_OFFLINE="1", UV_NO_INDEX="1")
    with (audit / "sitecustomize.py").open("a", encoding="utf-8") as script:
        script.write(DENIED_ACCESS_AUDIT)

    hint = PreviewLayoutHint() if observed_native() else None

    def invoke(program, command, *args, expect=0, allowed=None, metadata_writes=(), timeout=180):
        configured = dict(env)
        if hint and (program, command, args[:1]) == ("prajna-discovery", "etf", ("run",)):
            configured.update(hint.for_run(args[1:]))
        if allowed is not None:
            configured.update(PRAJNA_TEST_DENIAL_LAKE=str(workspace / "PrajnaData" / "market_data"),
                              PRAJNA_TEST_ALLOWED_PARTITIONS=",".join(sorted(allowed)),
                              PRAJNA_TEST_ALLOWED_METADATA_WRITES=",".join(metadata_writes))
        call = observed_run([(bin_dir or workspace / ".venv/bin") / program, command, "--workspace", workspace, *map(str, args)],
                              cwd=workspace, env=configured, capture_output=True, text=True,
                              timeout=timeout, check=False)
        assert call.returncode == expect, call.stdout or call.stderr
        reply = json.loads(call.stdout)
        if hint and expect == 0 and (program, command, args[:1]) == ("prajna-discovery", "etf", ("preview",)):
            hint.remember(reply)
        return reply

    return invoke


def publish_source(input_root, console, **changes):
    args, packet = source_packet(input_root, **changes)
    planned = console("prajna-data", *args, "--preview")
    acquired = console("prajna-data", *args, "--execute", "--archive-reference", "fixture-v1",
                       "--confirm-private-archive", planned["plan_id"], "--synthetic-sdk", packet)
    assert acquired["data_kind"] == "synthetic" and acquired["requests"] == 0
    assert set(acquired["securities"]) == set(THIRTEEN)
    publish = ("init-packs", "--publish-etf", acquired["version_id"], "--etf-symbols", *THIRTEEN,
               "--expect-data-kind", "synthetic", "--archive-reference", "fixture-v1", "--start", START, "--end", END)
    proposal = console("prajna-data", *publish, "--preview")
    release = console("prajna-data", *publish, "--execute", "--confirm-private-archive", proposal["plan_id"])
    assert release["data_kind"] == "synthetic" and release["requests"] == 0
    assert release["formal_validation_eligible"] is False
    # A raw publication carries no positive decision or Shadow authority.
    assert "shadow_eligible" not in release and not release.get("field_evidence")
    return release


def opening_allowlist(data_root, source_version, *, visible=(*WARMUP, *SCORING), reserved=RESERVED):
    """Allow only development+warmup market object IDs in audited subprocesses.

    Uses pinned partition headers, not market bodies. The Python audit is
    additional evidence, not a substitute for native isolation preflight.
    """
    handoff = read_pack_receipt(data_root, source_version)
    allowed, protected = set(), set()
    for version in handoff["plan"]["versions"]:
        for row in read_daily_version_header(data_root, version)["partitions"]:
            if row["table"] in {"daily", "status"}:
                if row["date"] in visible:
                    allowed.add(row["sha256"])
                elif row["date"] in reserved:
                    protected.add(row["sha256"])
    assert allowed and protected and not allowed & protected
    return allowed


def output_metadata(workspace):
    """Observe state and artifact creation without opening any existing payload."""
    observed = {}
    for dirname in (".prajna", "PrajnaData", "PrajnaStrategies"):
        for path in (workspace / dirname).rglob("*"):
            if path.name == ".writer.lock":
                continue
            status = path.lstat()
            observed[path.relative_to(workspace)] = (
                (status.st_mode,) if S_ISDIR(status.st_mode)
                else (status.st_mode, status.st_size, status.st_mtime_ns)
            )
    return observed


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_thirteen_raw_source_is_not_personal_dataset_authority(tmp_path, platform):  # noqa: F811
    workspace = tmp_path / "new-research"
    bootstrap = initialize(workspace, platform)
    assert bootstrap.returncode == 0, bootstrap.stderr
    console = installed_console(workspace, tmp_path / "operator-audit")
    release = publish_source(tmp_path, console)
    version = release["etf_handoff_version"]
    allowed = opening_allowlist(workspace / "PrajnaData", version)
    assert len(allowed) == 2 * (len(WARMUP) + len(SCORING))
    before = output_metadata(workspace)

    def blocked(program, *options, stage, message=None):
        reply = console(program, *options, expect=2, allowed=set())
        assert set(reply) == {"status", "stage", "error"}
        assert reply["stage"] == stage
        assert reply["status"] == ("blocked" if program == "prajna-discovery" else "error")
        if message is not None:
            assert reply["error"] == message
        assert str(workspace) not in reply["error"]
        assert not any(day in reply["error"] for day in RESERVED)
        assert output_metadata(workspace) == before

    blocked("prajna-data", "etf-history", "--start", START, "--end", END, "--execute", "--personal-research",
            "--symbols", *THIRTEEN, "--dataset", "fixture-v1", stage="etf-history",
            message="Use a fresh managed workspace with its own private ETF data root")
    cut = ("etf-dataset", "--name", "fixture-v1", "--source-version", version,
           "--warmup", "6", "--discovery-end", SCORING[-1])
    blocked("prajna-data", *cut, stage="etf-dataset", message="Use a fresh managed workspace with its own private ETF data root")
    blocked("prajna-data", *cut, "--confirm", version, stage="etf-dataset",
            message="Use a fresh managed workspace with its own private ETF data root")
    blocked("prajna-data", "etf-dataset", "--name", "fixture-v1", "--source-version", version, "--withdraw-source",
            stage="etf-dataset", message="Use a fresh managed workspace with its own private ETF data root")
    for action, values in {
        "preview": ("--strategy", "allocation", "--template", "fixed"),
        "run": ("--strategy", "allocation", "--preview-id", version, "--run", "first"),
        "resume": ("--run", "first"),
        "compare": ("--run", "first", "second"),
    }.items():
        blocked("prajna-discovery", "etf", action, "--dataset", "fixture-v1", *values, stage=action,
                message="Check the portfolio parameters, private workspace, frozen ETF permissions and integrity.")
    for path in (".prajna/etf-research", ".prajna/etf-datasets", ".prajna/etf-portfolio-reports",
                 ".prajna/etf-personal-dataset-reports"):
        assert not (workspace / path).exists()


@pytest.fixture
def named_fixture_workspace(tmp_path, platform):  # noqa: F811
    workspace = tmp_path / "named-fixture-workspace"
    bootstrap = initialize(workspace, platform)
    assert bootstrap.returncode == 0, bootstrap.stderr
    return workspace, installed_console(workspace, tmp_path / "operator-audit")


def freeze_named_fixture(workspace, console):
    name = "thirteen-rehearsal"
    before = output_metadata(workspace)
    adopted = console("prajna-data", "etf-dataset", "--name", name, "--fixture", FIXTURE_NAME)
    assert adopted["status"] == "recorded" and adopted["data_kind"] == "synthetic" and adopted["requests"] == 0
    assert adopted["formal_validation_eligible"] is False and adopted["shadow_eligible"] is False
    assert adopted["dataset_source"]["symbols"] == sorted(THIRTEEN)
    assert not (workspace / ".prajna/etf-research").exists()
    assert output_metadata(workspace) != before

    start, end = date.fromisoformat(FIXTURE_START), date.fromisoformat(FIXTURE_END)
    dates = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    sessions = tuple(day.isoformat() for day in dates if day.weekday() < 5)
    warmup, scoring, reserved = sessions[:6], sessions[6:20], sessions[20:]
    args = ("etf-dataset", "--name", name, "--warmup", len(warmup), "--discovery-end", scoring[-1])
    before = output_metadata(workspace)
    proposed = console("prajna-data", *args, allowed=set())
    assert proposed["status"] == "planned"
    assert proposed["warmup"] == {"start": warmup[0], "sessions": len(warmup)}
    assert proposed["development"] == {"start": scoring[0], "end": scoring[-1], "sessions": len(scoring)}
    assert output_metadata(workspace) == before
    frozen = console("prajna-data", *args, "--confirm", proposed["preview_id"], allowed=set(),
                     metadata_writes=("daily_builds", "daily_cycles"))
    assert frozen["status"] == "recorded" and frozen["data_kind"] == "synthetic"
    assert frozen["dataset_id"] == proposed["dataset_id"]
    assert frozen["source_version_id"] == proposed["source_version_id"] == adopted["source_version_id"]
    assert frozen["validation_overlap_count"] is None and frozen["validation_overlap_status"] == "unknown"
    assert "preview_id" not in frozen and not any(day in str(frozen) for day in reserved)
    before = output_metadata(workspace)
    assert console("prajna-data", *args, "--confirm", proposed["preview_id"], allowed=set()) == frozen
    assert output_metadata(workspace) == before
    partitions = opening_allowlist(workspace / "PrajnaData", adopted["source_version_id"],
                                   visible=warmup + scoring, reserved=reserved)
    assert len(partitions) == 2 * (len(warmup) + len(scoring))
    authority = ("--dataset", name, "--dataset-version", frozen["dataset_id"])
    return authority, frozen, warmup, scoring, reserved, partitions


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_bundled_thirteen_freeze_and_preview(named_fixture_workspace):
    workspace, console = named_fixture_workspace
    authority, frozen, warmup, scoring, reserved, _ = freeze_named_fixture(workspace, console)
    before = output_metadata(workspace)
    plan = console("prajna-discovery", "etf", "preview", *authority, "--strategy", "allocation",
                   "--template", "permanent", allowed=set())
    assert plan["status"] == "planned" and plan["data_kind"] == "synthetic"
    assert plan["dataset_id"] == frozen["dataset_id"] and plan["symbols"] == sorted(THIRTEEN)
    assert plan["warmup"] == list(warmup) and plan["development"] == list(scoring)
    assert plan["validation_overlap_count"] is None and plan["validation_overlap_status"] == "unknown"
    assert not any(day in str(plan) for day in reserved)
    assert output_metadata(workspace) == before

    # A synthetic workspace cannot turn into a live-source workspace, even with a valid live acquisition shape.
    blocked = console("prajna-data", "etf-history", "--start", FIXTURE_START, "--end", FIXTURE_END,
                      "--execute", "--personal-research", "--symbols", *THIRTEEN, "--dataset", authority[1],
                      expect=2, allowed=set())
    assert blocked["status"] == "error" and blocked["stage"] == "etf-history"
    assert not any(day in blocked["error"] for day in reserved)
    assert output_metadata(workspace) == before


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_bundled_thirteen_trials_restore_and_compare(named_fixture_workspace):
    workspace, console = named_fixture_workspace
    preflight = console("prajna-setup", "verify", "--require-isolation")
    assert preflight["status"] == "ready" and preflight["discovery_ready"] is True
    assert preflight["checks"]["isolation"]["status"] == "passed"

    authority, frozen, warmup, scoring, reserved, allowed = freeze_named_fixture(workspace, console)
    completed = []
    for name, mode in (("study_monthly", "monthly"), ("study_hold", "hold")):
        creation = () if completed else ("--template", "permanent")
        options = (*authority, "--strategy", "allocation", *creation,
                   "--parameters", json.dumps({"frequency": mode}))
        plan = console("prajna-discovery", "etf", "preview", *options, allowed=set())
        assert plan["status"] == "planned" and plan["dataset_id"] == frozen["dataset_id"]
        report = console("prajna-discovery", "etf", "run", *options, "--preview-id", plan["preview_id"],
                         "--run", name, allowed=allowed)
        assert report["status"] == "completed" and report["data_kind"] == "synthetic"
        assert report["parameters"]["frequency"] == mode and report["dataset_id"] == frozen["dataset_id"]
        assert report["dev_calendar"] == list(scoring) and report["warmup"] == list(warmup)
        assert report["validation_overlap_count"] is None and report["validation_overlap_status"] == "unknown"
        for ledger in (report["candidate"], report["benchmark"], report["buy_hold"]):
            assert ledger["settled"] and ledger["fills"]
            assert [row["date"] for row in ledger["equity_curve"]] == list(scoring)
            assert all(row["date"] in scoring for table in ("fills", "signals", "order_attempts") for row in ledger[table])
        assert not any(day in str(report) for day in reserved)
        completed.append(report)
    first, second = completed
    assert first["research_identity"] != second["research_identity"]
    assert first["frozen_id"] == second["frozen_id"] and first["cycle_id"] == second["cycle_id"]
    assert first["benchmark"] == second["benchmark"] and first["buy_hold"] == second["buy_hold"]
    before = output_metadata(workspace)
    for report in completed:
        assert console("prajna-discovery", "etf", "resume", *authority, "--run", report["run_name"],
                       allowed=set()) == report
    compared = console("prajna-discovery", "etf", "compare", *authority, "--run", first["run_name"], second["run_name"],
                       allowed=set())
    assert compared["status"] == "completed" and compared["data_kind"] == "synthetic"
    assert compared["formal_validation_eligible"] is False and compared["shadow_eligible"] is False
    assert [row["run_name"] for row in compared["trials"]] == [first["run_name"], second["run_name"]]
    assert not any(day in str(compared) for day in reserved)
    assert output_metadata(workspace) == before
    assert not (workspace / ".prajna/etf-research").exists()
