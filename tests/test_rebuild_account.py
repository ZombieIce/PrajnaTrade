"""A named grant sets the same explicit costs for strategy and benchmark."""

import pytest

import json
import sqlite3
from contextlib import closing

from rebuild_fixture import prepare

from prajna.app import _open, execute, provision


@pytest.mark.isolation
def test_named_account_costs_in_all_modes(tmp_path):
    days = prepare(tmp_path)
    with closing(_open(tmp_path)) as db:
        body, = db.execute("SELECT body FROM owner.grants WHERE name='demo'").fetchone()
    rules = dict(units=200, fee_rate="0.0025", min_commission="4.98", sell_tax_rate="0.0005")
    provision(tmp_path, "costs", {**json.loads(body), "account": dict(cash="5000", **rules)})
    a, b = "000001.XSHE", "000002.XSHE"
    ledgers = []
    for mode in ("discovery", "validation", "shadow"):
        report = execute(tmp_path, "costs", mode=mode)
        assert report["complete"]
        if mode == "validation":
            assert report["final_nav"] == "5084.03"
            assert report["kind"] == "revalidation" and "rows" not in report
        with closing(sqlite3.connect(tmp_path / "state.sqlite")) as db:
            rows = [json.loads(body) for body, in db.execute(
                "SELECT body FROM phases WHERE name='costs' AND mode=? ORDER BY seq", (mode,))]
        if mode != "validation":
            assert report["rows"] == rows
            assert report["account"] == dict(cash="5000.00", **rules)
        assert [(row["day"], row["phase"]) for row in rows] == [
            (day, phase) for day in days for phase in ("open", "close")
        ]
        for role in ("state", "benchmark"):
            assert all("rules" not in row[role] for row in rows)
            assert rows[0][role]["cash"] == "5000.00"
            assert rows[-1][role]["positions"] == {a: 200}
            fills = [(row["day"], fill["symbol"], fill["quantity"], fill["commission"],
                      fill["tax"], fill["fee"]) for row in rows for fill in row[role]["fills"]]
            if role == "state":
                # 2,000 x 0.0025 = 5.00. Sale commission 4.95 hits the 4.98 floor.
                assert fills == [
                    (days[1], b, 200, "5.00", "0.00", "5.00"),
                    (days[2], b, -200, "4.98", "0.99", "5.97"),
                    (days[2], a, 200, "5.00", "0.00", "5.00"),
                ]
                assert rows[-1][role]["cash"] == "2964.03"
                assert rows[-1][role]["nav"] == "5084.03"
            else:
                assert fills == [(days[1], a, 200, "5.00", "0.00", "5.00")]
                assert rows[-1][role]["cash"] == "2995.00"
                assert rows[-1][role]["nav"] == "5115.00"
        ledgers.append(rows)
    assert ledgers[0] == ledgers[1] == ledgers[2]
