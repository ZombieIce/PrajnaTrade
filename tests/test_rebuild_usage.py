"""Measure the installed entry point with SQLite's own statement trace."""
import sys

from test_rebuild_integrity import _prefix

from prajna import app


def test_resume_checks_only_requested_usage(tmp_path, monkeypatch, capsys):
    day = _prefix(tmp_path, 100)
    calls = []
    connect = app._open

    def trace(root):
        db = connect(root)
        db.set_trace_callback(lambda sql: calls.append(sql) if "FROM OWNER.USAGE" in sql.upper() else None)
        return db

    monkeypatch.setattr(app, "_open", trace)
    monkeypatch.setattr(sys, "argv", ["prajna-discovery", "--root", str(tmp_path), "run", "prefix",
                                      "--mode", "shadow", "--stop-after-open", day])
    app.main()
    capsys.readouterr()
    assert len(calls) <= 8, f"One two-symbol opening issued {len(calls)} usage queries"
    assert all(day in sql for sql in calls)


def test_audit_rejects_missing_warmup_usage(tmp_path):
    from contextlib import closing

    import pytest

    _prefix(tmp_path, 2)
    with closing(app._open(tmp_path)) as db, db:
        db.execute("UPDATE owner.usage SET symbol='other'||symbol WHERE day=(SELECT min(day) FROM owner.usage)")
    with pytest.raises(ValueError, match="usage"):
        app.execute(tmp_path, "prefix", mode="shadow", audit=True, show=True)


def test_unknown_synthetic_source_cannot_reserve(tmp_path):
    from contextlib import closing

    import pytest
    from rebuild_fixture import prepare

    prepare(tmp_path)
    with closing(app._open(tmp_path)) as db:
        db.execute("UPDATE owner.grants SET body=replace(body,'invented-daily','unknown')")
        db.commit()
        with pytest.raises(PermissionError, match="scope"):
            app.execute(tmp_path, "demo")
        assert not db.execute("SELECT 1 FROM owner.usage").fetchone()
