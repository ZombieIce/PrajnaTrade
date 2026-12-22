"""Offline managed releases, no research data or provider."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from cli_helpers import repo_root
from test_workspace_setup import command, initialize, publish_skills
from test_workspace_setup import platform as platform

from prajna_core.workspace.roots import resolve_workspace

COMPONENT = Path("src/prajna_core/data/etf_layout_component.py")


def test_old_revision_stays_active_after_omitted_component(tmp_path, platform):
    ws = tmp_path / "legacy"
    repo, _, env = platform
    assert initialize(ws, platform).returncode == 0
    assert command("verify", cwd=ws, env=env).returncode == 0
    roots = resolve_workspace(ws)
    before = roots.state_path.read_bytes()
    # The target commit contains the validator, but its wheel silently omits it.
    target = repo / COMPONENT
    target.parent.mkdir(parents=True)
    shutil.copyfile(repo_root() / COMPONENT, target)
    (repo / "scripts.json").write_text("{}")
    backend = repo / "backend.py"
    backend.write_text(backend.read_text().replace('src.rglob("*.py")', 'src.rglob("absent.py")'))
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    upgrade = ("upgrade", "--workspace", ws, "--revision", release[1])
    assert command(*upgrade, env=env).returncode == 0
    failed = command(*upgrade, "--confirm", env=env)
    assert failed.returncode != 0, failed.stdout
    assert "etf_layout_component" in failed.stdout
    assert roots.state_path.read_bytes() == before
    assert command("verify", cwd=ws, env=env).returncode == 0
    assert subprocess.check_output([roots.python.with_name("synthetic-operator")], cwd=ws,
                                   env=env, text=True).strip() == "synthetic installed command"


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_validator_matches_target_before_import(tmp_path, platform):
    ws = tmp_path / "current"
    assert initialize(ws, platform).returncode == 0
    roots = resolve_workspace(ws)
    installed, = roots.environment.glob("lib/python*/site-packages/prajna_core/data/etf_layout_component.py")
    assert installed.read_bytes() == (platform[0] / COMPONENT).read_bytes()
    good = tmp_path / "saved.py"
    installed.rename(good)
    for replacement in (None, "def supported_target(): return False\ndef verified_component(): pass\n"):
        if replacement is not None:
            installed.write_text(replacement)
        check = command("verify", cwd=ws, env=platform[2])
        assert check.returncode != 0, check.stdout
        assert "etf_layout_component" in json.loads(check.stdout)["checks"]["python"]["error"]
    good.replace(installed)
    assert command("verify", cwd=ws, env=platform[2]).returncode == 0
