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
                          cwd=project, capture_output=True, text=True, env=environ, check=False, timeout=60)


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
