"""#226/#227: #355 supplies observations, not a same-session research grant."""

import json
import os
import sys
from datetime import datetime, time
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from cli_helpers import PreviewLayoutHint, observed_native, observed_run, offline_env, repo_root

FUNDS = ("511260", "513300", "518880")
FIRST, LAST = "2024-04-29", "2024-04-30"
FIELDS = ("etf_close", "suspended")
ARCHIVE = ("--archive-reference", "fixture-v1")
SHANGHAI = ZoneInfo("Asia/Shanghai")

# Applied only to the denial commands. Exit outside the product's exception
# handling so a read or write attempt cannot be mistaken for a normal refusal.
DENIED_ACCESS_AUDIT = """
from pathlib import Path

# Only parse list text, never cache an access decision, file contents or a grant.
_permission_text = {}
def permission_members(name):
    text = os.environ.get(name, "")
    previous = _permission_text.get(name)
    if previous is None or previous[0] != text:
        previous = _permission_text[name] = (text, frozenset(text.split(",")))
    return previous[1]

def audit_denial(event, args):
    if event not in {"open", "os.mkdir", "os.remove", "os.rename", "os.rmdir"}:
        return
    lake = os.environ.get("PRAJNA_TEST_DENIAL_LAKE")
    if not lake:
        return
    root = Path(lake)
    paths = args[:2] if event == "os.rename" else args[:1]
    for name in paths:
        if not isinstance(name, (str, bytes)):
            continue
        path = Path(os.fsdecode(name)).absolute()
        if os.environ.get("PRAJNA_TEST_DENY_CYCLE_AND_RESULT") and event == "open" and (
                path.parent == root / "daily_cycles" / "native-etf"
                or path.parent == root.parent / "factor_studies" / "receipts"):
            sys.stderr.write("Denied request attempted cycle or result open")
            os._exit(87)
        if not path.is_relative_to(root) or path == root:
            continue
        key = path.relative_to(root)
        protected = {"daily_sources", "daily_parquet", "daily_clocks", "daily_projections"}
        writes = event != "open" or args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)
        allowed = permission_members("PRAJNA_TEST_ALLOWED_PARTITIONS")
        references = permission_members("PRAJNA_TEST_ALLOWED_REFERENCES")
        metadata = permission_members("PRAJNA_TEST_ALLOWED_METADATA_WRITES")
        allowed_open = not writes and (
            (key.parts[0] == "daily_parquet" and path.name in allowed) or
            (key.parts[0] == "daily_projections" and (path.name in references or "daily_projections" in metadata))
        )
        allowed_write = key.parts == (".writer.lock",) or key.parts[0] in metadata
        if (key.parts[0] in protected and not allowed_open and not (writes and allowed_write)) or (writes and not allowed_write):
            sys.stderr.write("Denied request attempted market payload access or mutation: " + key.parts[0] + "\\n")
            os._exit(87)

sys.addaudithook(audit_denial)
"""


@pytest.fixture
def operator(tmp_path):
    return audited_operator(tmp_path)


@pytest.fixture
def raw_operator(tmp_path):
    """Capture a CompletedProcess under the same payload and offline audit."""
    return audited_operator(tmp_path, raw=True)


def audited_operator(tmp_path, *, raw=False):
    ws = tmp_path.resolve()
    env = {key: value for key, value in os.environ.items() if not key.startswith("PRAJNA_")}
    env.update(offline_env(ws, stage_observation=observed_native()))
    with (ws / "sitecustomize.py").open("a", encoding="utf-8") as script:
        script.write(DENIED_ACCESS_AUDIT)

    hint = PreviewLayoutHint() if observed_native() else None

    def invoke(*options, code=0, shanghai_day=None, allowed=None, references=(), metadata_writes=(),
               blocked_group=None, program="prajna-data", workspace=ws, forbid_cycle_and_result=False,
               timeout_seconds=60):
        entry = Path(sys.executable).with_name(program)
        lake = ws / "PrajnaData" / "market_data"
        current = dict(env)
        current.pop("PRAJNA_TEST_ETF_LAYOUT", None)
        if hint and program == "prajna-discovery" and options[:2] == ("etf", "run"):
            current.update(hint.for_run(options[2:]))
        if forbid_cycle_and_result:
            current["PRAJNA_TEST_DENY_CYCLE_AND_RESULT"] = "1"
        if code != 0 or allowed is not None:
            current["PRAJNA_TEST_DENIAL_LAKE"] = str(lake)
        if allowed is not None:
            current["PRAJNA_TEST_ALLOWED_PARTITIONS"] = ",".join(sorted(allowed))
        current["PRAJNA_TEST_ALLOWED_REFERENCES"] = ",".join(sorted(references))
        current["PRAJNA_TEST_ALLOWED_METADATA_WRITES"] = ",".join(sorted(metadata_writes))
        run = observed_run(
            [entry, options[0], "--workspace", str(workspace), *map(str, options[1:])],
            cwd=workspace, env=current, capture_output=True, text=True, timeout=timeout_seconds,
        )
        if raw:
            return run  # The caller owns exit-status and non-JSON output assertions.
        if shanghai_day is not None and datetime.now(SHANGHAI).date().isoformat() != shanghai_day:
            # The child may correctly accept yesterday after midnight.
            # Do not ignore an audit abort or other unexpected exit.
            assert run.returncode in (0, 2), run.stdout or run.stderr
            return None
        assert run.returncode == code, run.stdout or run.stderr
        if code == 87:  # Positive control: a permitted review opens protected bytes.
            assert "attempted market payload access or mutation" in run.stderr
            if blocked_group is not None:
                assert f"mutation: {blocked_group}" in run.stderr
            return None
        report = json.loads(run.stdout)
        if hint and code == 0 and program == "prajna-discovery" and options[:2] == ("etf", "preview"):
            hint.remember(report)
        if code == 2:
            if program == "prajna-data":
                assert report["status"] == "error" and report["stage"] == options[0]
            else:
                assert report["status"] == "blocked"
            assert not {"rows", "build_id", "cycle_id", "dev_snapshot_id", "validation"} & report.keys()
            assert str(ws) not in run.stdout
        return report

    return invoke


def _window(start, end):
    return ("--start", start, "--end", end)


def _minimal_scope(start, end, fixture_sha256):
    symbols = [value for symbol in FUNDS for value in ("--symbol", symbol)]
    return (*_window(start, end), *symbols, "--synthetic-sha256", fixture_sha256)


def _acquire_day(ws, operator, day):
    capture = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
    for table in (capture["calendar"], *capture["bars"].values()):
        table["rows"] = [row for row in table["rows"] if row[0] == day]
    fixture = ws / "invented-sdk.json"
    fixture.write_text(json.dumps(capture), encoding="ascii")
    scope = _minimal_scope(day, day, sha256(fixture.read_bytes()).hexdigest())
    preview = operator("minimal-etf", *scope, "--preview")
    pins = (*scope, *ARCHIVE, "--confirm-private-archive", preview["plan_id"])
    first = operator("minimal-etf", *pins, "--execute", "--synthetic-sdk", fixture)
    fixture.unlink()
    replay = operator("minimal-etf", *pins, "--offline")
    assert first["status"] == replay["status"] == "recorded"
    assert first["requests"] == replay["requests"] == 0 and replay["reused"]
    assert first["version_id"] == replay["version_id"]
    return first


def _publish(operator, versions):
    args = ("--publish-etf", *(row["version_id"] for row in versions),
            *_window(FIRST, LAST), "--etf-symbols", *FUNDS, *ARCHIVE,
            "--expect-data-kind", "synthetic")
    preview = operator("init-packs", *args, "--preview")
    receipt = operator("init-packs", *args, "--execute", "--confirm-private-archive", preview["plan_id"])
    assert receipt["status"] == "recorded" and receipt["data_kind"] == "synthetic"
    assert receipt["requests"] == 0 and receipt["gaps"] == []
    assert not receipt["decision_ready"] and not receipt["formal_validation_eligible"]
    assert [shard["version_id"] for shard in receipt["shards"]] == [row["version_id"] for row in versions]
    return receipt


def _snapshot(lake):
    return {
        path.relative_to(lake): sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        for path in lake.rglob("*")
    }


def _assert_same_day_preview_refused(operator, fixture_sha256):
    for _ in range(2):
        day = datetime.now(SHANGHAI).date().isoformat()
        report = operator(
            "minimal-etf", "--preview", *_minimal_scope(day, day, fixture_sha256),
            code=2, shanghai_day=day,
        )
        if report is not None:
            assert report["error"] == "plan_rejected"
            return
    pytest.fail("Could not verify the preview on a stable Shanghai date")


def test_native_etf_receipt_never_becomes_same_session_research_authority(tmp_path, operator):
    ws = tmp_path.resolve()
    native = [_acquire_day(ws, operator, day) for day in (FIRST, LAST)]
    receipt = _publish(operator, native)
    handoff = receipt["etf_handoff_version"]
    stamps = [datetime.fromisoformat(row["collected_at"]) for row in native]
    for day, shard, original, stamp in zip((FIRST, LAST), receipt["shards"], native, stamps, strict=True):
        assert shard["clock_basis"] == "actual_receipt_only"
        assert shard["collected_at"] == original["collected_at"]
        # No input clock is injected. Even the latest allowed same-date
        # decision time is earlier than this original product receipt.
        assert stamp > datetime.combine(datetime.fromisoformat(day).date(), time(23, 59), SHANGHAI)

    cutoff = max(stamps).isoformat()
    grant = ("--etf-handoff-version", handoff, "--expect-data-kind", "synthetic",
             "--grant-start", FIRST, "--grant-end", LAST, "--grant-as-of", cutoff,
             "--grant-symbols", *FUNDS, "--grant-fields", *FIELDS)
    ask = ("build-daily", *_window(FIRST, LAST), "--symbols", *FUNDS, "--fields", *FIELDS)
    review = operator(*ask, "--as-of", cutoff, *grant, *ARCHIVE, "--purpose", "review")
    build = review["build_id"]
    assert review["version_id"] == handoff and review["purpose"] == "review"
    assert review["data_kind"] == "synthetic"
    assert not review["decision_ready"] and not review["formal_validation_eligible"]
    review_read = ("read-build", "--build", build, *grant, *ARCHIVE, "--purpose", "review")
    rows = operator(*review_read)["rows"]["daily"]
    assert {(row["date"], row["symbol"]) for row in rows} == {(day, symbol) for day in (FIRST, LAST) for symbol in FUNDS}
    assert {row["available_at"] for row in rows} == {shard["collected_at"] for shard in receipt["shards"]}

    lake = ws / "PrajnaData" / "market_data"
    before = _snapshot(lake)
    _assert_same_day_preview_refused(operator, native[0]["capture_sha256"])
    assert _snapshot(lake) == before
    rejects = (
        (*ask, "--as-of", cutoff, *grant, *ARCHIVE, "--purpose", "decision"),
        (*ask, "--as-of", f"{LAST}T15:31:00+08:00", *grant, *ARCHIVE, "--purpose", "review"),
        ("read-build", "--build", build, *grant, "--archive-reference", "other-private-license",
         "--purpose", "review"),
        ("cycle-daily", "--name", "same-version", "--build", build),
        ("project-daily", "--name", "same-version", "--cycle", handoff),
        ("project-daily", "--name", "same-version", "--cycle", lake / "daily_builds" / build[:2] / build),
    )
    operator(*review_read, code=87)
    assert _snapshot(lake) == before
    for request in rejects:
        operator(*request, code=2)
        assert _snapshot(lake) == before

    # Same ID with changed bytes must fail BEFORE reopening any market objects.
    pinned = lake / "pack_receipts" / handoff[:2] / handoff
    original = pinned.read_bytes()
    try:
        pinned.write_bytes(original + b"\n")
        damaged = _snapshot(lake)
        assert before != damaged
        operator(*review_read, code=2)
        assert _snapshot(lake) == damaged
    finally:
        pinned.write_bytes(original)
    assert _snapshot(lake) == before and operator(*review_read)["rows"]["daily"] == rows


def test_installed_research_grant_only_opens_selected_partition(tmp_path, capsys, operator):
    from test_v2_etf_field_evidence import DAY, claim
    from test_v2_etf_research_build import CUT, source
    from test_v2_factor_fixed import record_workspace

    from prajna_core.data.market_versions import read_daily_version_header

    record_workspace(tmp_path)
    handoff = source(tmp_path, capsys, [claim()])
    version = next(s["version_id"] for s in handoff["shards"] if tuple(s["securities"]) == ("511260",))
    header = read_daily_version_header(tmp_path / "PrajnaData", version)
    wanted = {p["sha256"] for p in header["partitions"] if p["date"] == DAY and p["table"] == "daily"}
    assert len(wanted) == 1
    selection = ("--symbols", "511260", "--fields", "etf_close", "--start", DAY, "--end", DAY, "--as-of", CUT)
    grant = operator(
        "authorize-etf-research", "--etf-handoff-version", handoff["etf_handoff_version"],
        "--research-purpose", "historical_discovery", "--expires-at", "2099-01-01T00:00:00+08:00",
        *selection, allowed=set(),
    )["grant_id"]
    build = operator("build-daily", "--research-grant", grant, *selection)["build_id"]
    read = ("read-build", "--build", build, "--research-grant", grant)
    operator(*read, code=87)
    result = operator(*read, allowed=wanted)
    assert [(item["value"], item["field"], item["session"]) for item in result["observations"]] == [
        ("9", "etf_close", DAY),
    ]
    operator("revoke-etf-research", "--research-grant", grant, allowed=set())
    operator(*read, code=2)


def test_installed_grant_cannot_open_mixed_same_day_object(tmp_path, capsys, operator):
    from test_v2_etf_field_evidence import DAY, claim
    from test_v2_etf_research_build import CUT, source
    from test_v2_factor_fixed import record_workspace

    record_workspace(tmp_path)
    publication = source(tmp_path, capsys, [claim()], split=False)
    selection = ("--symbols", "511260", "--fields", "etf_close", "--start", DAY, "--end", DAY, "--as-of", CUT)
    grant = operator(
        "authorize-etf-research", "--etf-handoff-version", publication["etf_handoff_version"],
        "--research-purpose", "historical_discovery", "--expires-at", "2099-01-01T00:00:00+08:00",
        *selection, allowed=set(),
    )["grant_id"]
    refusal = operator("build-daily", "--research-grant", grant, *selection, code=2)
    assert "complete native partition" in refusal["error"]


def test_installed_native_cycle_uses_only_discovery_partition_opens(tmp_path, capsys, operator):
    from test_v2_factor_fixed import record_workspace
    from test_v2_native_etf_cycle_plan import END, SESSIONS, START, synthetic_release
    from test_v2_native_etf_cycles import (
        cycle_args,
        grant_args,
        legacy_fixture,
        project_args,
        registration,
    )

    from prajna_core.data.market_versions import read_daily_version_header

    record_workspace(tmp_path)
    # Native synthetic production/initial publication is a separate phase from
    # authorized research I/O, before any protected boundary is chosen.
    legacy = legacy_fixture(tmp_path, capsys, START, END)
    other = tmp_path / "legacy-owner"
    other.mkdir(mode=0o700)
    shared_data = tmp_path / "PrajnaData"
    record_workspace(other, data=shared_data)
    scope = ("--data-root", shared_data)
    universe = operator("create", "--universe", "one", "--symbols", "511260", *scope,
                        program="prajna-universe", workspace=other)["version"]
    release, acquisitions = synthetic_release(tmp_path, capsys)
    approved_days = set(SESSIONS[1:10])
    wanted, protected = set(), set()
    for source in acquisitions:
        header = read_daily_version_header(tmp_path / "PrajnaData", source["version_id"])
        for part in header["partitions"]:
            if part["date"] in approved_days and part["table"] in ("daily", "status"):
                wanted.add(part["sha256"])
            elif part["date"] in SESSIONS[10:]:
                protected.add(part["sha256"])
    assert wanted and protected and not wanted.intersection(protected)
    grant = operator(*grant_args(release), allowed=set())["grant_id"]
    build = operator(*registration(grant), allowed=set(), metadata_writes={"daily_builds"})["build_id"]
    freeze = cycle_args(build, grant)
    cycle = operator(*freeze, allowed=set(), metadata_writes={"daily_cycles"})
    assert operator(*freeze, allowed=set()) == cycle
    # A refusal based on someone else's protected range is not distinguishable
    # from a normal, non-secret scope error, even at an installed entry point.
    refused = operator(*cycle_args(build, grant, name="reverse"), "--end", SESSIONS[7], code=2)
    ordinary = operator(*cycle_args(build, grant, name="ordinary"), "--end", "2024-04-30", code=2)
    assert refused == ordinary == {"status": "error", "stage": "cycle-daily", "error": "Invalid ETF research scope or evidence"}
    legacy_args = ("cycle-daily", "--build", legacy, "--name", "legacy-after-native", *scope)
    refused = operator(*legacy_args, "--end", SESSIONS[5], code=2, workspace=other)
    assert refused == operator(*legacy_args, "--start", "2024-03-29", code=2, workspace=other)
    assert refused == {"status": "error", "stage": "cycle-daily", "error": "Selection outside daily Build"}
    bind = ("bind", "--universe", "one", "--version", universe, "--name", "legacy-membership", *scope)
    refused = operator(*bind, "--build", legacy, code=2, program="prajna-universe", workspace=other)
    ordinary = operator(*bind, "--build", build, code=2, program="prajna-universe", workspace=other)
    assert refused == ordinary == {"status": "blocked", "error": "Membership outside authorized Build"}
    command = project_args(cycle, grant)
    operator(*command, code=87, blocked_group="daily_parquet")
    got = operator(*command, allowed=wanted)
    assert set(row["session"] for row in got["observations"]) == approved_days
    assert got["dev_calendar"] == SESSIONS[3:10] and "validation_boundary" not in got
    day = SESSIONS[3]
    narrow = operator(*command, "--symbols", "511260", "--fields", "etf_close",
                      "--start", day, "--end", day, allowed=wanted)
    assert [(row["session"], row["symbol"], row["field"]) for row in narrow["observations"]] == [(day, "511260", "etf_close")]
    operator(*command, "--start", SESSIONS[10], code=2)
    operator("revoke-etf-research", "--research-grant", grant, allowed=set())
    operator(*command, code=2)
