import os
import shutil
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_rebuild_owner(request, monkeypatch, tmp_path_factory):
    if request.path.name.startswith("test_rebuild_"):
        monkeypatch.setenv("PRAJNA_DATA_DIR", str(tmp_path_factory.mktemp("owner")))


@pytest.fixture
def installed_cli_environment(tmp_path):
    if not (configured := os.environ.get("PRAJNA_BIN")):
        pytest.skip("Requires PRAJNA_BIN from the isolated wheel installation")
    command = Path(configured).resolve(strict=True)
    assert command.name == "prajna-discovery"
    assert not command.is_relative_to(Path(__file__).resolve().parents[1])
    # Provision only the two declared DuckDB binaries in the otherwise empty HOME.
    extensions = Path(".duckdb/extensions/v2.0.1")
    for plugin in ("ducklake", "sqlite_scanner"):
        source, = (Path.home() / extensions).glob(f"*/{plugin}.duckdb_extension")
        target = tmp_path / extensions / source.parent.name
        target.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target / source.name)
    vault = tmp_path / "data"
    vault.mkdir(mode=0o700)
    env = dict(PRAJNA_DATA_DIR=str(vault), HOME=str(tmp_path), PATH=str(command.parent), PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(tmp_path))
    return command, env
