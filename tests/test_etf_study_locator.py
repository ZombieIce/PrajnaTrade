"""Cross-session routing using owner registrations, without sourcing a strategy or export."""

import json
import os
import subprocess
import sys
from pathlib import Path

from test_v2_factor_fixed import record_workspace


def installed_locate(project, scope, *args, env=None, executable=None):
    environ = {k: v for k, v in os.environ.items() if not k.startswith("PRAJNA_") and k != "PYTHONPATH"}
    environ.update(HOME=str(project), PRAJNA_ETF_WORKSPACES_DIR=str(scope), **(env or {}))
    return subprocess.run([executable or Path(sys.executable).with_name("prajna-setup"), "locate-etf", *args],
                          cwd=project, capture_output=True, text=True, env=environ, check=False, timeout=120)


def test_new_project_ambiguity_missing_permission_and_scope(tmp_path):
    collection = tmp_path / "allowed"
    collection.mkdir(mode=0o700)
    project = tmp_path / "ordinary-project"
    project.mkdir()
    for label in ("one", "two"):
        root = collection / label
        root.mkdir(mode=0o700)
        record_workspace(root)
    (collection / "not-evidence.csv").write_text("name,return\nfive,0.3549")
    (collection / "shortcut").symlink_to(collection / "one", target_is_directory=True)
    choice = installed_locate(project, collection)
    found = json.loads(choice.stdout)
    assert choice.returncode != 0 and found["status"] == "choose"
    assert {r["workspace"] for r in found["candidates"]} == {str(collection / n) for n in ("one", "two")}
    blocked = installed_locate(project, collection, "--asset-count", "5")
    assert blocked.returncode != 0 and "permission" in json.loads(blocked.stdout)["error"]
    # Never silently fall back if an explicit workspace is missing.
    blocked = installed_locate(project, collection, env={"PRAJNA_WORKSPACE_DIR": str(project)})
    assert blocked.returncode != 0 and json.loads(blocked.stdout)["status"] == "failed"
    assert not (project / ".prajna").exists()


def check_registered_basket(workspace, project, collection, capsys):
    """Use the installed generation and a synthetic historical grant; no manual ID at recovery."""
    from cli_helpers import data_report
    from test_v2_native_etf_cycle_plan import synthetic_release
    from test_v2_native_etf_cycles import cycle_args, grant_args, registration

    fields = ("etf_close", "etf_open", "suspended")
    publication, _ = synthetic_release(workspace, capsys, fields=fields)
    key = data_report(workspace, capsys, *grant_args(publication, fields=fields))["grant_id"]
    build = data_report(workspace, capsys, *registration(key, fields))["build_id"]
    frozen = data_report(workspace, capsys, *cycle_args(build, key))
    # An unusable historical hint must not prevent discovery of the exact
    # installed route and grant; the corrupt-only case is covered separately.
    corrupt = workspace / ".prajna/etf-research" / ("a" * 64)
    corrupt.touch(mode=0o600)
    corrupt.write_text('{"revoked": false}')
    found = installed_locate(project, collection, "--asset-count", "3")
    assert found.returncode == 0, found.stdout or found.stderr
    route = json.loads(found.stdout)
    assert route["symbols"] == ["511260", "513300", "518880"]
    assert key not in str(route) and frozen["cycle_id"] not in str(route)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PRAJNA_") and k != "PYTHONPATH"}
    result = subprocess.run(route["resume_argv"], cwd=project, env={**env, "HOME": str(project)},
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout or result.stderr
    history = json.loads(result.stdout)
    assert history["cycle_id"] == frozen["cycle_id"] and history["history_status"] == "no_recorded_trials"
    data_report(workspace, capsys, "revoke-etf-research", "--research-grant", key)
    assert installed_locate(project, collection, "--asset-count", "3").returncode != 0


def test_paths_aliasing_forbidden_collection_are_rejected_before_candidates(tmp_path):
    home = tmp_path / "ordinary-project"
    home.mkdir()
    child = home / "child"
    child.mkdir()
    private = home / "private"
    private.mkdir(mode=0o700)
    record_workspace(private)
    other = tmp_path / "alias-to-home"
    other.symlink_to(home, target_is_directory=True)
    alias = home.with_name(home.name.upper())
    aliases = [child / "..", other]
    if alias.exists() and alias.samefile(home):
        aliases.append(alias)
    for scope in aliases:
        refused = installed_locate(home, scope)
        state = json.loads(refused.stdout)
        assert refused.returncode == 1 and state["status"] == "failed"
        assert "candidates" not in state and "resume_argv" not in state
        assert "dedicated" in state["error"] or "symlinks" in state["error"]


def test_malformed_registered_grant_refuses_without_private_detail(tmp_path):
    workspace = tmp_path / "research"
    workspace.mkdir(mode=0o700)
    record_workspace(workspace)
    grants = workspace / ".prajna/etf-research"
    grants.mkdir(mode=0o700)
    grant = grants / ("a" * 64)
    grant.touch(mode=0o600)
    grant.write_text('{"revoked":false,"private_marker":"private-grant-not-operator-output"}')
    project = tmp_path / "ordinary-project"
    project.mkdir()
    result = installed_locate(project, tmp_path, "--asset-count", "3")
    assert result.returncode == 1
    refusal = json.loads(result.stdout)
    assert refusal["status"] == "failed" and "Incomplete" in refusal["error"]
    output = result.stdout + result.stderr
    assert str(grant) not in output and "private-grant-not-operator-output" not in output
    assert "Traceback" not in output and "resume_argv" not in refusal
