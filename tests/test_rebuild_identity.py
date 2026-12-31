"""Synthetic cross-account usage in one owner store."""
from contextlib import closing

import pytest
from rebuild_fixture import prepare

from prajna import app
from prajna.contracts.schema import digest


@pytest.mark.parametrize("symbol,expected", [("510300.XSHG", "revalidation"), ("510300.XSHE", "unverified")])
def test_etf_alias_and_exchange(tmp_path, symbol, expected):
    prepare(tmp_path)
    with closing(app._open(tmp_path)) as db:
        def reserve(name, mode, code):
            grant = dict(symbols=[code], calendar=["2025-01-01","2025-01-02"], period=1,
                         source="invented-etf", fields=["etf_open", "etf_close", "suspended"])
            db.execute("BEGIN IMMEDIATE")
            app._reserve(db, (name, mode), grant, digest(grant))
            db.commit()
            return db.execute("SELECT kind FROM main.runs WHERE name=?", (name,)).fetchone()[0]

        reserve("d", "discovery", "510300")
        assert reserve("v", "validation", symbol) == expected
        assert not app._registered(db, "discovery", "510300", "2025-01-01", ["etf_open"])
        assert app._registered(db, "discovery", "510300.XSHG", "2025-01-01", ["etf_close"])
        assert app._registered(db, "discovery", "510300.XSHG", "2025-01-02", ["etf_open"])


@pytest.mark.isolation
def test_validation_request_outlives_account(tmp_path):
    prepare(tmp_path)
    with closing(app._open(tmp_path)) as db:
        app.execute(tmp_path, "demo", mode="validation")
        app.execute(tmp_path, "demo", mode="validation", show=True)
        request = db.execute("SELECT binding,status FROM owner.requests WHERE name='demo'").fetchone()
        assert request[1] == "viewed"
        with db:
            db.execute("DELETE FROM main.phases")
            db.execute("DELETE FROM main.runs")
        assert app.execute(tmp_path, "demo", mode="validation")["kind"] == "revalidation"
        assert db.execute("SELECT binding,status FROM owner.requests WHERE name='demo'").fetchone() == request
