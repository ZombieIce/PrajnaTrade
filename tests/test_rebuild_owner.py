"""Synthetic controls shared across disposable accounts, never across tests."""
import json
import shutil
import sqlite3
from contextlib import closing

import pytest
from rebuild_fixture import prepare

from prajna import app


def grant_for(root):
    with closing(app._open(root)) as db:
        return json.loads(db.execute("SELECT body FROM owner.grants WHERE name='demo'").fetchone()[0])


@pytest.mark.isolation
def test_shared_exposure_and_revocation_survive_account_restore(tmp_path):
    first, other = tmp_path / "one", tmp_path / "two"
    days = prepare(first)
    assert prepare(other) == days
    grant = grant_for(first)
    app.provision(other, "reverse", dict(grant, strategy="reversal"))
    saved = shutil.copytree(other, tmp_path / "backup")
    app.execute(first, "demo", stop_after_open=days[0])
    for name in ("demo", "reverse"):
        report = app.execute(other, name, mode="validation")
        assert report["complete"] and report["kind"] == "revalidation" and "rows" not in report
        assert app.execute(other, name, mode="validation", show=True) == report
    assert report["final_nav"] != app.execute(other, "demo", mode="validation", show=True)["final_nav"]
    app.revoke(first, "demo")
    restored = shutil.copytree(saved, tmp_path / "restored")
    with pytest.raises(PermissionError, match="revoked"):
        app.execute(restored, "demo")
    with pytest.raises(PermissionError, match="revoked"):
        app.provision(restored, "demo", grant)
    assert app.execute(restored, "reverse", mode="validation")["kind"] == "revalidation"
    with closing(app._open(restored)) as db:
        assert db.execute("SELECT mode,count(*) FROM owner.usage GROUP BY mode ORDER BY mode").fetchall() == [
            ("discovery", 46), ("validation", 46)]
    assert not (restored / "owner.sqlite").exists()


@pytest.mark.isolation
def test_interruption_after_exposure_cannot_reset_use(tmp_path):
    prepare(tmp_path)
    with closing(app._open(tmp_path)) as db, db:
        db.execute("""CREATE TRIGGER interrupt BEFORE INSERT ON main.runs
                      BEGIN SELECT RAISE(ABORT, 'account interrupted'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="account interrupted"):
        app.execute(tmp_path, "demo", mode="validation")
    with closing(app._open(tmp_path)) as db, db:
        assert db.execute("SELECT count(*) FROM owner.usage").fetchone() == (46,)
        assert not db.execute("SELECT 1 FROM main.runs").fetchone()
        assert not db.execute("SELECT 1 FROM main.phases").fetchone()
        db.execute("DROP TRIGGER interrupt")
    assert app.execute(tmp_path, "demo", mode="validation")["kind"] == "revalidation"
    with closing(app._open(tmp_path)) as db:
        assert db.execute("SELECT count(*) FROM owner.usage").fetchone() == (46,)
        assert db.execute("SELECT count(*) FROM main.phases").fetchone() == (6,)


def test_missing_or_overlapping_owner_never_falls_back(tmp_path, monkeypatch):
    prepare(tmp_path)
    owner = app._owner(tmp_path)
    owner.rename(owner.with_name("offline"))
    with pytest.raises(FileNotFoundError):
        app.execute(tmp_path, "demo", show=True)
    assert not owner.exists()
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(tmp_path))
    with pytest.raises(PermissionError, match="Separate"):
        app.execute(tmp_path, "demo")
    monkeypatch.delenv("PRAJNA_DATA_DIR")
    with pytest.raises(PermissionError, match="PRAJNA_DATA_DIR"):
        app.execute(tmp_path, "demo")


@pytest.mark.isolation
def test_shadow_strategies_resume_independently_without_duplicate_exposure(tmp_path):
    first, second, _ = prepare(tmp_path)
    app.provision(tmp_path, "reverse", dict(grant_for(tmp_path), strategy="reversal"))
    positions = {}
    for name in ("demo", "reverse"):
        opened = app.execute(tmp_path, name, mode="shadow", advance=(first, "open"))
        closed = app.execute(tmp_path, name, mode="shadow", advance=(first, "close"), expected_head=opened["head"])
        request = dict(mode="shadow", advance=(second, "open"), expected_head=closed["head"])
        filled = app.execute(tmp_path, name, **request)
        assert app.execute(tmp_path, name, **request) == filled
        assert filled["phases"] == 3
        positions[name] = filled["rows"][0]["state"]["positions"]
    assert positions == {"demo": {"000002.XSHE": 100}, "reverse": {"000001.XSHE": 100}}
    with closing(app._open(tmp_path)) as db:
        assert db.execute("SELECT count(*) FROM owner.usage WHERE mode='shadow'").fetchone() == (46,)
        assert db.execute("SELECT count(*) FROM main.phases WHERE mode='shadow'").fetchone() == (6,)


@pytest.mark.isolation
def test_online_backup_restores_early_state_without_rewinding_rights(tmp_path):
    from prajna.data.daily_lake import DailyLake

    original, recovered = tmp_path / "original", tmp_path / "recovered"
    day, *_ = prepare(original)

    def scope(source, *_):
        return source == "invented-daily"

    recovered.mkdir(mode=0o700)
    saved = recovered / "state.sqlite"
    saved.touch(mode=0o600)
    with closing(app._open(original)) as live, closing(sqlite3.connect(saved)) as target:
        first = app.execute(original, "demo", mode="shadow", advance=(day, "open"))
        live.backup(target)
    DailyLake(original / "lake", scope).backup(tmp_path / "data-backup")
    DailyLake.restore(tmp_path / "data-backup", recovered / "lake", scope)
    assert app.execute(recovered, "demo", mode="shadow", audit=True)["verified_phases"] == 1
    opts = dict(mode="shadow", advance=(day, "close"), expected_head=first["head"])
    expected = app.execute(original, "demo", **opts)
    assert app.execute(recovered, "demo", **opts) == expected
    assert app.execute(recovered, "demo", **opts) == expected
    app.revoke(original, "demo")
    with pytest.raises(PermissionError, match="revoked"):
        app.execute(recovered, "demo", mode="shadow", show=True)
