"""Synthetic owner grants across real offline workspace upgrades."""

import json
import shutil
from hashlib import sha256
from pathlib import Path

import pytest
from cli_helpers import data_report
from test_v2_etf_field_evidence import claim
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_etf_research_build import create, issue, source
from test_workspace_setup import command, initialize, platform, publish_skills  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def upgrade(ws, release):
    result = command("upgrade", "--revision", release[1], "--confirm", cwd=ws, env=release[2])
    assert result.returncode == 0, result.stderr
    return Path(json.loads(result.stdout)["previous_state"])


def test_revoke_etf_grant_after_workspace_upgrade(tmp_path, platform, capsys, operator):
    assert initialize(tmp_path, platform).returncode == 0
    publication = source(tmp_path, capsys, [claim()])
    grant = issue(tmp_path, capsys, publication)
    build = create(tmp_path, capsys, grant)["build_id"]
    read = ("read-build", "--build", build, "--research-grant", grant)
    assert data_report(tmp_path, capsys, *read)["observations"]
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    initial = upgrade(tmp_path, release)
    upgrade(tmp_path, publish_skills(release))
    active = tmp_path / ".prajna/workspace.json"
    current = active.read_bytes()
    fresh = issue(tmp_path, capsys, publication)
    request = ("revoke-etf-research", "--research-grant", grant)
    assert "another workspace" in operator(*read, code=2)["error"]
    create(tmp_path, capsys, grant, code=2)
    for _ in range(2):
        assert operator(*request, allowed=set()) == {
            "grant_id": grant, "status": "completed", "scope": "etf_research_grant_revocation",
            "data_kind": "synthetic",
        }
    assert active.read_bytes() == current
    operator(*read, code=2)
    assert create(tmp_path, capsys, fresh)["build_id"] != build
    # Simulate restoring the original synthetic setup: the old grant stays revoked.
    active.write_bytes(initial.read_bytes())
    assert "expired or revoked" in operator(*read, code=2)["error"]


def test_wrong_or_missing_direct_snapshot_never_revokes_prior_grant(tmp_path, platform, capsys):
    assert initialize(tmp_path, platform).returncode == 0
    publication = source(tmp_path, capsys, [claim()])
    grant = issue(tmp_path, capsys, publication)
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    initial = upgrade(tmp_path, release)
    previous = upgrade(tmp_path, publish_skills(release))
    fresh = issue(tmp_path, capsys, publication)
    original = previous.read_bytes()
    active = tmp_path / ".prajna/workspace.json"
    request = ("revoke-etf-research", "--research-grant")
    previous.rename(tmp_path / "missing.json")
    data_report(tmp_path, capsys, *request, grant, code=2)
    assert data_report(tmp_path, capsys, *request, fresh)["status"] == "completed"
    wrong = (initial.read_bytes(), b"not json", active.read_bytes(), original + b" ")
    for damaged in wrong:
        previous.write_bytes(damaged)
        refused = data_report(tmp_path, capsys, *request, grant, code=2)
        assert "grant_id" not in refused and str(tmp_path) not in str(refused)
        assert "revocation was not confirmed" in refused["error"]
    previous.unlink()
    previous.symlink_to(tmp_path / "missing.json")
    data_report(tmp_path, capsys, *request, grant, code=2)
    previous.unlink()
    previous.write_bytes(original)
    # Verify that the earlier refusals did not write a tombstone.
    active.write_bytes(initial.read_bytes())
    assert create(tmp_path, capsys, grant)["build_id"]


def test_new_upgrade_stops_at_verified_grant_without_accepting_legacy_link(tmp_path, platform, capsys):
    assert initialize(tmp_path, platform).returncode == 0
    publication = source(tmp_path, capsys, [claim()])
    grant_a = issue(tmp_path, capsys, publication)
    release_b = publish_skills(platform, "prajna-validation", "prajna-shadow")
    upgrade(tmp_path, release_b)
    active = tmp_path / ".prajna/workspace.json"
    # Model the exact setup record format written by an older upgrade runner.
    legacy_b = json.loads(active.read_bytes())
    legacy_b.pop("previous_state_sha256", None)
    active.write_text(json.dumps(legacy_b))
    checked = command("verify", cwd=tmp_path, env=release_b[2])
    assert checked.returncode == 0, checked.stderr
    assert json.loads(checked.stdout)["grant_revocation"]["direct_predecessor"] == "unbound"
    grant_b = issue(tmp_path, capsys, publication)

    release_c = publish_skills(release_b)
    args = ("upgrade", "--revision", release_c[1])
    preview = command(*args, cwd=tmp_path, env=release_c[2])
    notice = json.loads(preview.stdout)["grant_revocation"]
    assert preview.returncode == 0 and notice["direct_predecessor"] == "unbound"
    assert "runner" in notice["guidance"] and "does not backfill" in notice["guidance"]
    before_c = active.read_bytes()
    previous = upgrade(tmp_path, release_c)
    assert previous.read_bytes() == before_c
    binding = sha256(before_c).hexdigest()
    assert json.loads(active.read_bytes())["previous_state_sha256"] == binding

    repeated = command("init", "--workspace", tmp_path, env=release_c[2])
    assert repeated.returncode == 0, repeated.stderr
    assert json.loads(active.read_bytes())["previous_state_sha256"] == binding
    assert previous.read_bytes() == before_c
    verified_c = command("verify", cwd=tmp_path, env=release_c[2])
    assert verified_c.returncode == 0, verified_c.stderr
    assert json.loads(verified_c.stdout)["grant_revocation"]["direct_predecessor"] == "recorded"
    request = ("revoke-etf-research", "--research-grant")
    denied = data_report(tmp_path, capsys, *request, grant_a, code=2)
    assert "revocation was not confirmed" in denied["error"]
    assert "remains unusable" in denied["error"]
    assert data_report(tmp_path, capsys, *request, grant_b)["status"] == "completed"


def test_expiry_and_shared_data_do_not_transfer_revocation(tmp_path, platform, capsys, monkeypatch):
    from datetime import UTC, datetime

    from test_v2_etf_builds import no_payload

    from prajna_core.data import etf_evidence_refs, etf_research_grants

    owner, other = tmp_path / "owner", tmp_path / "other"
    assert initialize(owner, platform).returncode == 0
    assert initialize(other, platform, "--data-root", owner / "PrajnaData").returncode == 0
    expiry = "2050-01-01T00:00:00+08:00"
    publication = source(owner, capsys, [claim(expires_at=expiry)])
    grant = issue(owner, capsys, publication, until=expiry)
    folder = ".prajna/etf-research"
    shutil.copytree(owner / folder, other / folder)
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    upgrade(owner, release)
    upgrade(other, release)

    class Expired:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 2, tzinfo=UTC).astimezone(zone)

    monkeypatch.setattr(etf_evidence_refs, "datetime", Expired)
    monkeypatch.setattr(etf_research_grants, "datetime", Expired)
    request = ("revoke-etf-research", "--research-grant", grant)
    with no_payload(monkeypatch):
        data_report(other, capsys, *request, code=2)
        assert data_report(owner, capsys, *request)["status"] == "completed"


@pytest.mark.parametrize("upgrade_first", [True, False])
def test_activation_and_revocation_serialize(tmp_path, platform, capsys, monkeypatch, upgrade_first):
    import fcntl
    import os
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from prajna_core.data.cli import main as data
    from prajna_core.workspace.setup import main as setup

    ws = tmp_path / "research"
    assert initialize(ws, platform).returncode == 0
    grant = issue(ws, capsys, source(ws, capsys, [claim()]))
    _, revision, env = publish_skills(platform, "prajna-validation", "prajna-shadow")
    for key in ("UV_CACHE_DIR", "UV_OFFLINE", "UV_PYTHON_INSTALL_DIR"):
        monkeypatch.setenv(key, env[key])

    def activate():
        return setup(["upgrade", "--workspace", str(ws), "--confirm", "--revision", revision])

    def revoke():
        return data(["revoke-etf-research", "--workspace", str(ws), "--research-grant", grant])

    first, second = (activate, revoke) if upgrade_first else (revoke, activate)
    publishing, waiting, resume = Event(), Event(), Event()
    replace, flock = os.replace, fcntl.flock
    metadata = ws / ".prajna"

    def pause(source, destination):
        if Path(destination).name == ("workspace.json" if upgrade_first else grant):
            publishing.set()
            assert resume.wait(60)
        return replace(source, destination)

    def observe(fd, flags):
        if publishing.is_set() and os.path.samestat(os.fstat(fd), metadata.stat()):
            with pytest.raises(BlockingIOError):
                flock(fd, flags | fcntl.LOCK_NB)
            waiting.set()
        return flock(fd, flags)

    with ThreadPoolExecutor(max_workers=2) as pool, monkeypatch.context() as patch:
        patch.setattr(os, "replace", pause)
        patch.setattr(fcntl, "flock", observe)
        one = pool.submit(first)
        try:
            assert publishing.wait(60)
            two = pool.submit(second)
            assert waiting.wait(60) and not two.done()
        finally:
            resume.set()
        assert one.result(timeout=30) == 0
        assert two.result(timeout=30) == (2 if upgrade_first else 0)
    capsys.readouterr()
    assert data_report(ws, capsys, "revoke-etf-research", "--research-grant", grant)["status"] == "completed"
