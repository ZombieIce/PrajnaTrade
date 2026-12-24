"""Opt-in installed #418 workflow on the actual synthetic #417 acceptance release.

Select this file explicitly in a dedicated native-isolation test environment.
It never opens the original market bodies after the admitted Validation pass.
"""
import json
import os
import subprocess
import time
from datetime import UTC, datetime, timedelta

import pytest
from acceptance_personal_thirteen_installed import named_fixture_workspace, output_metadata  # noqa: F401
from test_named_etf_validation_inspect import (
    test_installed_unstamped_discovery_must_not_be_back_signed as validation_acceptance,
)
from test_v2_observed_discovery import MACOS
from test_v2_shadow_named_accounts import assert_installed_named_cash_account
from test_workspace_setup import platform as platform

_TEST_CODE = """
import json, sys
from pathlib import Path
from prajna_core.workspace import resolve_workspace
from prajna_core.data.etf_personal_shadow import prepare_shadow_replay_fixture
r,c,a,recipe = sys.argv[1:]
print(json.dumps(prepare_shadow_replay_fixture(resolve_workspace(Path.cwd()), r,c,account_id=a,recipe=recipe,confirm=True)))
"""


def _environment(workspace):
    audit = workspace.parent / "operator-audit"
    env = {key: value for key, value in os.environ.items() if key in {"PATH", "LANG", "TMPDIR"}}
    env.update(PYTHONPATH=str(audit), HOME=str(audit), UV_OFFLINE="1", UV_NO_INDEX="1",
               PYTHONDONTWRITEBYTECODE="1", PRAJNA_TEST_DENIAL_LAKE=str(workspace / "PrajnaData" / "market_data"),
               PRAJNA_TEST_ALLOWED_PARTITIONS="", PRAJNA_TEST_ALLOWED_METADATA_WRITES="")
    return env


def _source(workspace, release, approved, recipe):
    args = (release["release_id"], release["candidate_digest"], approved[-1], recipe)
    result = subprocess.run([workspace / ".venv/bin/python", "-c", _TEST_CODE, *args], cwd=workspace,
                            env=_environment(workspace), capture_output=True, text=True, timeout=300, check=False)
    assert result.returncode == 0, result.stdout or result.stderr
    source = json.loads(result.stdout)
    assert source["data_kind"] == "synthetic" and source["account_id"] == approved[-1]
    return source


def _grant(console, approved, source, grant_id):
    # Independent fixture operator approval is distinct from the original
    # human synthetic release and from the explicit cash account opening.
    report = console("prajna-shadow", "account-report", *approved, allowed=set())
    expires_at = report["account_approval"]["expires_at"]
    grant = console("prajna-shadow", "authorize-replay-data", *approved, "--data-authorization-id", grant_id,
                    "--source-digest", source["source_digest"], "--approved-by", "Synthetic fixture data operator",
                    "--expires-at", expires_at, "--confirm", allowed=set())
    assert grant["source_digest"] == source["source_digest"] and grant["calendar"] == source["calendar"]
    return ("--data-authorization-id", grant_id)


def _step(console, approved, grant, advance_id, *, expect=0):
    start = time.monotonic()
    data = console("prajna-shadow", "step-account", *approved, *grant, "--advance-id", advance_id,
                   expect=expect, allowed=set(), timeout=900)
    print(f"synthetic Shadow advance {advance_id}: {time.monotonic()-start:.3f}s status={data['status']}",
          flush=True)
    return data


def _late_account(workspace, console, release):
    approved = ("--release", release["release_id"], "--candidate", release["candidate_digest"],
                "--mode", "replay", "--account-id", "late-query-account")
    expires = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    console("prajna-shadow", "open-account", *approved, "--approval-id", "late-query-opening",
            "--approved-by", "Synthetic fixture operator", "--expires-at", expires, "--confirm", allowed=set())
    source = _source(workspace, release, approved, "shadow-replay-late-query-v1")
    grant = _grant(console, approved, source, "late-query-data")
    for day in ("2025-03-28", "2025-03-31", "2025-04-01"):
        report = _step(console, approved, grant, f"late-prefix-{day}")
        assert report["as_of_session"] == day and report["actual_forward"] is False
    before = console("prajna-shadow", "account-report", *approved, allowed=set())
    blocked = _step(console, approved, grant, "late-2025-04-02", expect=2)
    assert "observations not ready" in blocked["error"]
    assert console("prajna-shadow", "account-report", *approved, allowed=set()) == before
    _step(console, approved, grant, "late-retry", expect=2)
    assert console("prajna-shadow", "pause-account", *approved, allowed=set())["status"] == "paused"
    console("prajna-shadow", "revoke-replay-data", *approved, *grant, "--revoked-by",
            "Synthetic fixture data operator", "--confirm", allowed=set())
    assert console("prajna-shadow", "resume-account", *approved, allowed=set())["status"] == "data_grant_revoked"
    denied = _step(console, approved, grant, "revoked-next", expect=2)
    assert "revoked" in denied["error"]
    assert console("prajna-shadow", "account-report", *approved, allowed=set())["sessions"] == 3


def _revoke_during_final_commit(workspace, console, release, approved, grant):
    """Actual installed operator path, with a synchronization-only final-check hook."""
    barrier = workspace.parent / "operator-audit" / "shadow-barrier"
    barrier.mkdir()
    code = """
import sys,time
from pathlib import Path
from prajna_core.shadow.ledger import ShadowLedger
from prajna_core.shadow.cli import main
barrier=Path(sys.argv[1])
old=ShadowLedger.commit_named_session
def synchronized(self, prior, row, *, approval, checkpoint):
    def before_commit():
        checkpoint()
        (barrier/'ready').touch()
        limit=time.monotonic()+60
        while not (barrier/'continue').exists():
            if time.monotonic()>limit: raise ValueError('synchronized test barrier timed out')
            time.sleep(.02)
    return old(self,prior,row,approval=approval,checkpoint=before_commit)
ShadowLedger.commit_named_session=synchronized
raise SystemExit(main(sys.argv[2:]))
"""
    env = _environment(workspace)
    step_args = ("step-account", "--workspace", str(workspace), *approved, *grant,
                 "--advance-id", "governed-release-after-check")
    with subprocess.Popen([workspace / ".venv/bin/python", "-c", code, str(barrier), *step_args],
                          cwd=workspace, env=env, text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as advancing:
        deadline = time.monotonic() + 900
        while not (barrier / "ready").exists():
            assert advancing.poll() is None, advancing.communicate()
            if time.monotonic() > deadline:
                advancing.kill()
                pytest.fail("native staged Shadow account did not reach its final barrier")
            time.sleep(.1)
        revoke_code = """
import sys
from pathlib import Path
from contextlib import contextmanager
from prajna_core.governance import observed_store
from prajna_core.governance.cli import main
marker=Path(sys.argv[1])
original=observed_store.named_release_guard
@contextmanager
def barrier_guard(directory, *, exclusive=False):
    if exclusive:
        marker.touch()
    with original(directory, exclusive=exclusive):
        yield
observed_store.named_release_guard=barrier_guard
raise SystemExit(main(sys.argv[2:]))
"""
        revoke = [workspace / ".venv/bin/python", "-c", revoke_code, str(barrier / "revoker-ready"),
                  "revoke-release", "--workspace", str(workspace), "--release", release["release_id"]]
        with subprocess.Popen(revoke, cwd=workspace, env=env, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as revoker:
            try:
                deadline = time.monotonic() + 45
                while not (barrier / "revoker-ready").exists():
                    assert revoker.poll() is None, revoker.communicate()
                    if time.monotonic() > deadline:
                        pytest.fail("revocation writer did not enter the actual governance lock")
                    time.sleep(.05)
                with pytest.raises(subprocess.TimeoutExpired):
                    revoker.wait(timeout=.1)
            finally:
                (barrier / "continue").touch()
            output, errors = advancing.communicate(timeout=40)
            assert advancing.returncode == 0, output or errors
            committed = json.loads(output)
            assert committed["as_of_session"] == "2025-04-03"
            output, errors = revoker.communicate(timeout=40)
            assert revoker.returncode == 0, output or errors
            assert json.loads(output)["status"] == "revoked"
    before = output_metadata(workspace)
    assert console("prajna-shadow", "account-report", *approved, expect=2, allowed=set())["status"] == "error"
    assert _step(console, approved, grant, "after-release-revoke", expect=2)["status"] == "error"
    assert output_metadata(workspace) == before
    retired = console("prajna-shadow", "revoke-replay-data", *approved, *grant,
                      "--revoked-by", "Synthetic fixture data operator", "--confirm", allowed=set())
    assert retired["status"] == "revoked"
    # Retiring the historical data grant after R withdrawal never restores access.
    assert console("prajna-shadow", "account-report", *approved, expect=2, allowed=set())["status"] == "error"


def _flow(workspace, console, release):
    approved = assert_installed_named_cash_account(console, release, release["candidate_digest"])
    source = _source(workspace, release, approved, "shadow-replay-halt-v1")
    grant = _grant(console, approved, source, "halt-fixture-data")
    initial = _step(console, approved, grant, "first")
    assert initial["as_of_session"] == "2025-03-28" and initial["sessions"] == 1
    assert all(book["pending_orders"] and not book["fills"] for book in initial["accounts"].values())
    assert initial == _step(console, approved, grant, "first")  # no duplicate day, fee or order
    paused = console("prajna-shadow", "pause-account", *approved, allowed=set())
    assert paused["status"] == "paused"
    _step(console, approved, grant, "paused-step", expect=2)
    assert console("prajna-shadow", "resume-account", *approved, allowed=set()) == initial
    next_day = _step(console, approved, grant, "construction")
    assert next_day["as_of_session"] == "2025-03-31"
    assert all(book["fills"] and book["fees"] > 0 for book in next_day["accounts"].values())
    month = _step(console, approved, grant, "monthly-boundary")
    assert month["as_of_session"] == "2025-04-01"
    assert month["accounts"]["benchmark"]["pending_orders"]
    assert not month["accounts"]["buy_hold"]["pending_orders"]
    halted = _step(console, approved, grant, "halted-open")
    assert halted["as_of_session"] == "2025-04-02"
    assert halted["accounts"]["benchmark"]["order_attempt"]["expired"]
    assert halted["accounts"]["benchmark"]["pending_orders"]
    assert halted["actual_forward"] is False and set(halted["relative_to"]) == {"benchmark", "buy_hold"}
    _late_account(workspace, console, release)
    _revoke_during_final_commit(workspace, console, release, approved, grant)


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_exact_release_to_independent_shadow_replay(named_fixture_workspace):  # noqa: F811
    workspace, console = named_fixture_workspace
    state = {}

    def combined(program, command, *args, **kwargs):
        if (program, command) == ("prajna-validation", "revoke-release") and "release" in state:
            _flow(workspace, console, state.pop("release"))
        result = console(program, command, *args, **kwargs)
        if (program, command) == ("prajna-validation", "admit") and result.get("status") == "approved_tracking":
            state["release"] = result
        return result

    validation_acceptance((workspace, combined))
    assert not state


def assert_installed_personal_shadow_first_day(workspace, console, release):
    """Opt-in short liaison: genuine personal synthetic R, distinct account/grant, one business day.

    Invoked by the installed personal Validation fixture before its terminal
    release revocation; never manufactures a release or opens protected data.
    """
    assert release["data_kind"] == "synthetic"
    release_id, candidate_id = release["release_id"], release["candidate_digest"]
    request = ("--release", release_id, "--candidate", candidate_id, "--mode", "replay")
    inspected = console("prajna-shadow", "inspect-release", *request, allowed=set())
    assert inspected["status"] == "release_verified_not_started" and inspected["account_authorized"] is False
    assert inspected["validation_mode"] == "personal_validation"
    assert inspected["assessment_kind"] == "personal_historical_validation"
    assert inspected["validation_receipt_id"] == release["validation_receipt_id"]
    assert console("prajna-shadow", "inspect-release", "--release", release_id, "--candidate", "0" * 64,
                   "--mode", "replay", expect=2, allowed=set())["status"] == "error"
    assert console("prajna-shadow", "inspect-release", "--release", candidate_id, "--candidate", candidate_id,
                   "--mode", "replay", expect=2, allowed=set())["status"] == "error"
    assert console("prajna-shadow", "inspect-release", "--release", release_id, "--candidate", candidate_id,
                   "--mode", "forward", expect=2, allowed=set())["status"] == "error"
    approved = assert_installed_named_cash_account(console, release, candidate_id)
    opened = console("prajna-shadow", "account-report", *approved, allowed=set())
    assert opened["validation_mode"] == "personal_validation"
    assert opened["assessment_kind"] == "personal_historical_validation"
    source = _source(workspace, release, approved, "shadow-replay-timely-v1")
    grant = _grant(console, approved, source, "personal-liaison-data")
    first = _step(console, approved, grant, "personal-first-day")
    assert first["status"] == "replay_committed" and first["sessions"] == 1
    assert first["validation_mode"] == "personal_validation" and first["actual_forward"] is False
    assert first["last_observation_evidence"]["timing"]["actual_forward"] is False
    assert set(first["accounts"]) == {"candidate", "benchmark", "buy_hold"}
    assert all(book["pending_orders"] and not book["fills"] for book in first["accounts"].values())
    assert console("prajna-shadow", "account-report", *approved, allowed=set()) == first
    assert _step(console, approved, grant, "personal-first-day") == first
    # The owning fixture explicitly revokes this same independently approved
    # synthetic release next and then calls assert_personal_shadow_revoked.
    return approved, grant


def assert_personal_shadow_revoked(console, approved, grant):
    assert console("prajna-shadow", "account-report", *approved, expect=2, allowed=set())["status"] == "error"
    assert _step(console, approved, grant, "personal-after-revoke", expect=2)["status"] == "error"
