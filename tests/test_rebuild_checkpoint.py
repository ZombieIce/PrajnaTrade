"""Independent checks on synthetic accounts; SQL reads include subqueries."""
import shutil
import sqlite3
from contextlib import closing

import pytest
import test_rebuild_integrity

from prajna import app


def track_history(monkeypatch):
    connect = app._open
    reads = []

    def observe(root):
        db = connect(root)

        def record(action, table, column, schema, trigger):
            if action == sqlite3.SQLITE_PRAGMA and table == "integrity_check":
                reads.append(table)
            if action == sqlite3.SQLITE_READ and table == "phases":
                reads.append(column)
            return sqlite3.SQLITE_OK

        db.set_authorizer(record)
        return db

    monkeypatch.setattr(app, "_open", observe)
    return reads


def test_advance_never_reads_phases_but_audit_does(tmp_path, monkeypatch):
    day = test_rebuild_integrity._prefix(tmp_path, 4)
    reads = track_history(monkeypatch)
    request = dict(mode="shadow", advance=(day, "open"))
    report = app.execute(tmp_path, "prefix", **request)
    assert report["phases"] == 9 and report["rows"][0]["state"]["nav"] == "9999.00"
    assert app.execute(tmp_path, "prefix", **request) == report
    assert not reads
    assert app.execute(tmp_path, "prefix", mode="shadow", audit=True)["verified_phases"] == 9
    assert "body" in reads and "integrity_check" in reads


@pytest.mark.parametrize("damage", ["raw", "update", "delete"])
def test_first_phase_damage_detected_by_audit(tmp_path, damage):
    test_rebuild_integrity._prefix(tmp_path, 3)
    path = tmp_path / "state.sqlite"
    if damage == "raw":
        raw = path.read_bytes()
        with closing(sqlite3.connect(path)) as db:
            first = db.execute("SELECT body FROM phases WHERE seq=0").fetchone()[0].encode()
        assert raw.count(first) == 1
        altered = first.replace(b"10000.00", b"10001.00")
        assert altered != first
        path.write_bytes(raw.replace(first, altered))
    else:
        with closing(sqlite3.connect(path)) as db, db:
            statement = "DELETE FROM phases" if damage == "delete" else "UPDATE phases SET body='{}'"
            db.execute(statement + " WHERE seq=0")
    with pytest.raises(ValueError, match="phase"):
        app.execute(tmp_path, "prefix", mode="shadow", audit=True)


def test_restored_account_cannot_override_external_expected_head(tmp_path):
    day = test_rebuild_integrity._prefix(tmp_path, 2)
    path = tmp_path / "state.sqlite"
    saved = shutil.copyfile(path, path.with_suffix(".saved"))
    request = dict(mode="shadow", advance=(day, "open"))
    latest = app.execute(tmp_path, "prefix", **request)
    shutil.copyfile(saved, path)
    with pytest.raises(ValueError, match="prior head"):
        app.execute(tmp_path, "prefix", expected_head=latest["head"], **request)
    # A local audit cannot distinguish a complete old account from its original snapshot.
    assert app.execute(tmp_path, "prefix", audit=True, mode="shadow")["verified_phases"] == 4


def test_lost_checkpoint_replays_history_without_repeating_fills(tmp_path):
    day = test_rebuild_integrity._prefix(tmp_path, 2)
    request = dict(mode="shadow", advance=(day, "open"))
    report = app.execute(tmp_path, "prefix", **request)
    with closing(app._open(tmp_path)) as db, db:
        db.execute("UPDATE main.runs SET checkpoint=NULL WHERE name='prefix'")
    assert app.execute(tmp_path, "prefix", **request) == report
    assert app.execute(tmp_path, "prefix", mode="shadow", audit=True)["verified_phases"] == 5


@pytest.mark.isolation
def test_validation_resume_and_replay_keep_summary_only(tmp_path):
    from rebuild_fixture import prepare

    day = prepare(tmp_path)[0]
    partial = app.execute(tmp_path, "demo", mode="validation", stop_after_open=day)
    assert partial == dict(name="demo", mode="validation", data_kind="synthetic",
                           kind="unverified", complete=False, final_nav=None)
    complete = app.execute(tmp_path, "demo", mode="validation")
    assert complete == dict(partial, complete=True, final_nav="10047.01")
    assert app.execute(tmp_path, "demo", mode="validation", show=True) == complete
    assert app.execute(tmp_path, "demo", mode="validation") == complete
    assert app.execute(tmp_path, "demo", mode="validation", audit=True)["verified_phases"] == 6


@pytest.mark.isolation
@pytest.mark.parametrize("days", [500, 5000])
def test_interleaved_accounts_do_not_scan_history(tmp_path, days, monkeypatch):
    day = test_rebuild_integrity._prefix(tmp_path, days)
    request = dict(mode="shadow", advance=(day, "open"))
    reads = track_history(monkeypatch)
    first = app.execute(tmp_path, "prefix", **request)
    assert first["phases"] == 2 * days + 1
    other = app.execute(tmp_path, "demo", **request)
    assert other["phases"] == 1
    for name, prior in (("prefix", first), ("demo", other)):
        assert app.execute(tmp_path, name, **request) == prior
        report = app.execute(tmp_path, name, mode="shadow", advance=(day, "close"), expected_head=prior["head"])
        assert report["phases"] == prior["phases"] + 1
        assert report["rows"][0]["state"]["nav"] == ("10029.00" if name == "prefix" else "10000.00")
    assert not reads
