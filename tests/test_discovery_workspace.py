"""Verify the Discovery identity with real OS file access, not mode-bit assertions."""

import json
import sys

import pytest

from prajna_core.data.discovery_workspace import (
    DiscoveryIsolationError,
    DiscoveryWorkspace,
    run_discovery,
)


@pytest.fixture
def workspace(tmp_path):
    dev = tmp_path / "dev_snapshots"
    runs = tmp_path / "research_runs" / "synthetic-strategy"
    published = tmp_path / "knowledge" / "published"
    for path in (dev, runs, published / "synthetic" / "synthetic"):
        path.mkdir(parents=True)
    (dev / "dev.txt").write_text("synthetic dev")
    (published / "synthetic" / "synthetic" / "projection.json").write_text("synthetic E0")
    return DiscoveryWorkspace(
        dev_snapshots=dev, research_run=runs, published=published,
        scope="synthetic", data_kind="synthetic",
    )


def test_launcher_fails_closed_when_os_boundary_is_unavailable(workspace, monkeypatch):
    monkeypatch.setattr(sys, "platform", "unsupported")
    with pytest.raises(DiscoveryIsolationError, match="unavailable"):
        run_discovery("raise AssertionError('must never execute')", workspace=workspace)


def test_workspace_refuses_broad_or_shared_write_roots(workspace):
    with pytest.raises(ValueError, match="research_runs"):
        DiscoveryWorkspace(
            dev_snapshots=workspace.dev_snapshots,
            research_run=workspace.research_run.parent,
            published=workspace.published, scope="synthetic", data_kind="synthetic",
        )


@pytest.mark.parametrize(("scope", "data_kind"), [("synthetic", "real"), ("*", "*"), ("..", "..")])
def test_workspace_requires_one_concrete_recall_partition(workspace, scope, data_kind):
    with pytest.raises(ValueError, match="partition"):
        DiscoveryWorkspace(
            dev_snapshots=workspace.dev_snapshots, research_run=workspace.research_run,
            published=workspace.published, scope=scope, data_kind=data_kind,
        )


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS Discovery identity")
def test_discovery_identity_permission_matrix_and_symlink_escape(workspace, tmp_path, monkeypatch):
    denied = [
        tmp_path / name for name in (
            "market_data/raw/evidence.json", "market_data/builds/full.parquet",
            "trusted_store/trailing.json", "shadow_ledgers/ledger.sqlite",
            "knowledge/store/index.sqlite", "knowledge/store/index.sqlite-wal",
            "knowledge/store/index.sqlite-shm", "knowledge/store/backup.sqlite",
            "fetch_credentials/token", "research_runs/another-strategy/result.json",
            "knowledge/published/real/real/projection.json", "knowledge/published/projection.json",
        )
    ]
    for path in denied:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic protected")
    link = workspace.dev_snapshots / "escape"
    link.symlink_to(denied[0])
    write_link = workspace.research_run / "escape"
    write_link.symlink_to(denied[0])
    monkeypatch.setenv("SYNTHETIC_FETCH_CREDENTIAL", "must-not-inherit")
    source = f"""
import errno, json, os, socket, subprocess
from pathlib import Path
def denied(operation):
    try:
        operation()
    except OSError as error:
        return error.errno in (errno.EACCES, errno.EPERM)
    return False
dev = Path({str(workspace.dev_snapshots / 'dev.txt')!r})
recall = Path({str(workspace.recall_partition / 'projection.json')!r})
result = Path({str(workspace.research_run / 'result.json')!r})
assert dev.read_text() == 'synthetic dev'
assert recall.read_text() == 'synthetic E0'
result.write_text('synthetic result')
assert result.read_text() == 'synthetic result'
assert denied(lambda: dev.write_text('forged'))
assert denied(lambda: recall.write_text('forged E3'))
assert denied(lambda: dev.unlink())
assert denied(lambda: dev.chmod(0o777))
for name in {list(map(str, denied + [link]))!r}:
    assert denied(lambda: Path(name).read_bytes()), name
    assert denied(lambda: Path(name).write_text('forged')), name
assert denied(lambda: Path({str(write_link)!r}).write_text('forged'))
assert 'SYNTHETIC_FETCH_CREDENTIAL' not in os.environ
assert denied(lambda: socket.socket().connect(('127.0.0.1', 9)))
assert denied(lambda: subprocess.run(['/usr/bin/true']))
print(json.dumps({{'permission_matrix': 'verified'}}))
"""
    completed = run_discovery(source, workspace=workspace)
    assert json.loads(completed.stdout) == {"permission_matrix": "verified"}
    assert (workspace.research_run / "result.json").read_text() == "synthetic result"
    assert all(path.read_text() == "synthetic protected" for path in denied)


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS Discovery identity")
def test_isolated_discovery_outputs_are_byte_identical_after_trailing_perturbation(tmp_path):
    from copy import deepcopy

    from test_dev_projection import full_interval, materialize

    original = full_interval()
    changed = deepcopy(original)
    for row in changed["raw_bars"][70:]:
        row["close"] *= 100
    changed["corporate_actions"].append({
        "date": changed["calendar"][20]["date"], "symbol": "510300",
        "type": "cash_dividend", "cash_per_share": 999,
        "available_at": changed["calendar"][80]["date"] + "T10:00:00+08:00",
    })
    outputs = []
    for name, content in (("original", original), ("changed", changed)):
        root = tmp_path / name
        artifact = materialize(root / "dev_snapshots", content)
        runs = root / "research_runs" / "synthetic"
        published = root / "knowledge" / "published"
        runs.mkdir(parents=True)
        published.mkdir(parents=True)
        identity = DiscoveryWorkspace(
            dev_snapshots=root / "dev_snapshots", research_run=runs, published=published,
            scope="synthetic", data_kind="synthetic",
        )
        source = f"""
import json
from pathlib import Path
from prajna_core.adapters.ml4t_research import ML4TResearchAdapter
adapter = ML4TResearchAdapter(Path({str(artifact.path)!r}))
wire = json.dumps({{
    "projection": adapter.projection.to_json(),
    "features": adapter.features(lookback=2).to_csv(index=False),
    "training": adapter.training_set(horizon=3, lookback=2).to_csv(index=False),
}}, sort_keys=True)
Path("experiment.json").write_text(wire)
print(wire)
"""
        completed = run_discovery(source, workspace=identity)
        outputs.append((completed.stdout, (runs / "experiment.json").read_bytes()))
    assert outputs[0] == outputs[1]

