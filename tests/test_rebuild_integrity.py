"""Synthetic Shadow history. Measure SQL payload, not file-system cache misses."""
import json
import shutil
from contextlib import closing
from datetime import date, timedelta

import pytest
from rebuild_fixture import prepare

from prajna import app
from prajna.engine import initial, step
from prajna.contracts.schema import canonical_json, digest


def _prefix(root, count):
    """Seed a valid history, leaving one real #472 open for the installed app."""
    next_open = prepare(root)[0]
    with closing(app._open(root)) as db:
        grant = json.loads(db.execute("SELECT body FROM grants").fetchone()[0])
        day = date.fromisoformat(grant["calendar"][0])
        earlier = []
        while len(earlier) < count:
            day -= timedelta(days=1)
            if day.weekday() < 5:
                earlier.append(day.isoformat())
        grant["calendar"] = earlier[::-1] + grant["calendar"][:grant["period"] + 1]
        app.provision(root, "prefix", grant)
        # Let production reserve usage and bind the strategy before any data read.
        lake = root / "lake"
        lake.rename(root / "offline")
        with pytest.raises(FileNotFoundError):
            app.execute(root, "prefix", mode="shadow")
        (root / "offline").rename(lake)
        head, = db.execute("SELECT head FROM runs WHERE name='prefix'").fetchone()
        marks = dict.fromkeys(grant["symbols"], 10)
        state = initial()
        with db:
            for i, session in enumerate(grant["calendar"][grant["period"]:-1]):
                for j, phase in enumerate(("open", "close")):
                    target = min(marks) if j else None
                    state = step(state, session, phase, marks, target)
                    book = app._phase_book(state, grant["account"])
                    row = dict(day=session, phase=phase, scores=dict.fromkeys(marks, 0.0) if j else {},
                               target=target, state=book, benchmark=book)
                    parent, head = head, digest([head, row])
                    db.execute("INSERT INTO phases VALUES ('prefix','shadow',?,?,?)",
                               (2*i+j, canonical_json(row), head))
            if count:
                db.execute("UPDATE runs SET head=?, checkpoint=? WHERE name='prefix'",
                           (head, canonical_json([2 * count, parent, row])))
    return next_open


def test_history_damage_blocks_resume_and_show(tmp_path):
    day = _prefix(tmp_path, 2)
    path = tmp_path / "state.sqlite"
    saved = shutil.copyfile(path, tmp_path / "saved")
    assert len(app.execute(tmp_path, "prefix", mode="shadow", show=True)["rows"]) == 4
    for statement in (
        "UPDATE phases SET body=replace(body,'10000.00','10001.00') WHERE seq=0",
        "DELETE FROM phases WHERE seq=1",
        "DELETE FROM phases WHERE seq=3",
    ):
        shutil.copyfile(saved, path)
        with closing(app._open(tmp_path)) as db, db:
            assert db.execute(statement).rowcount == 1
        for show in (False, True):
            with pytest.raises((ValueError, PermissionError)):
                app.execute(tmp_path, "prefix", mode="shadow", stop_after_open=day, show=show)


def test_shadow_open_history_payload(tmp_path, monkeypatch):
    day = _prefix(tmp_path, 5000)
    connect = app._open
    lengths = []

    def observe(cursor, row):
        for column, value in zip(cursor.description, row, strict=True):
            if column[0] == "body" and isinstance(value, str) and '"benchmark":' in value:
                lengths.append(len(value.encode()))
        return row

    def measured(root):
        db = connect(root)
        db.row_factory = observe
        return db

    monkeypatch.setattr(app, "_open", measured)
    report = app.execute(tmp_path, "prefix", mode="shadow", advance=(day, "open"))
    assert report["rows"][-1]["day"] == day
    assert report["rows"][-1]["state"]["nav"] == "9999.00"
    assert not lengths

    full = app.execute(tmp_path, "prefix", mode="shadow", stop_after_open=day)
    assert len(full["rows"]) == len(lengths) == 10001
    assert full["rows"][-1] == report["rows"][-1]
    assert full["head"] == report["head"]


def _exit_before_commit(root, day):
    import os

    connect = app._open

    def observe(root):
        db = connect(root)
        appended = False

        def trace(statement):
            nonlocal appended
            if statement.startswith("INSERT INTO main.phases"):
                appended = True
            if appended and statement == "COMMIT":
                os._exit(37)

        db.set_trace_callback(trace)
        return db

    app._open = observe
    app.execute(root, "prefix", mode="shadow", advance=(day, "open"))


def test_crash_before_commit_recovers_without_duplicate_fills(tmp_path):
    from multiprocessing import get_context

    day = _prefix(tmp_path, 2)
    process = get_context("spawn").Process(target=_exit_before_commit, args=(tmp_path, day))
    process.start()
    process.join(30)
    assert process.exitcode == 37
    assert app.execute(tmp_path, "prefix", mode="shadow", audit=True)["verified_phases"] == 4
    request = dict(mode="shadow", advance=(day, "open"))
    report = app.execute(tmp_path, "prefix", **request)
    assert report["phases"] == 5 and report["rows"][0]["state"]["nav"] == "9999.00"
    assert app.execute(tmp_path, "prefix", **request) == report
    assert app.execute(tmp_path, "prefix", mode="shadow", audit=True)["verified_phases"] == 5
