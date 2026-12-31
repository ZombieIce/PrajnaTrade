"""Compare three independent accounts against the same hand-calculated trades."""

import pytest

import json
import sqlite3
from contextlib import closing
from decimal import Decimal

from rebuild_fixture import prepare

from prajna.app import execute


@pytest.mark.isolation
def test_three_modes_and_repeat_reads_match_hand_ledger(tmp_path):
    days = tuple(prepare(tmp_path))
    assert len(days) == 3
    first, second = "000002.XSHE", "000001.XSHE"
    results = {}
    for mode in ("discovery", "validation", "shadow"):
        report = execute(tmp_path, "demo", mode=mode)
        if mode == "validation":
            assert report == dict(name="demo", mode=mode, kind="revalidation", data_kind="synthetic", complete=True, final_nav="10047.01")
            with closing(sqlite3.connect(tmp_path / "state.sqlite")) as db:
                rows = [json.loads(body) for body, in db.execute(
                    "SELECT body FROM phases WHERE name='demo' AND mode='validation' ORDER BY seq")]
        else:
            rows = report["rows"]
        assert [(row["day"], row["phase"]) for row in rows] == [
            (day, phase) for day in days for phase in ("open", "close")
        ]
        for row in rows:
            state = row["state"]
            assert (state["day"], state["phase"]) == (row["day"], row["phase"])
            assert row["benchmark"] and state["pending"] == row["target"]
            if row["phase"] == "open":
                assert row["target"] is None
            else:
                assert not state["fills"]
        for row, winner, loser in ((rows[1], first, second), (rows[3], second, first)):
            assert row["scores"][winner] > row["scores"][loser]
            assert row["target"] == winner

        assert not rows[0]["state"]["fills"]
        for row, cash, positions in zip(
            rows,
            ["10000.00"] * 2 + ["8999.00"] * 2 + ["8987.01"] * 2,
            [{}, {}, {first: 100}, {first: 100}, {second: 100}, {second: 100}],
            strict=True,
        ):
            assert row["state"]["cash"] == cash
            assert row["state"]["positions"] == positions
        assert [row["state"]["nav"] for row in rows[::2]] == ["10000.00", "9999.00", "9987.01"]
        assert [
            (row["day"], fill["symbol"], fill["quantity"], Decimal(fill["price"]), fill["fee"])
            for row in rows for fill in row["state"]["fills"]
        ] == [
            (days[1], first, 100, Decimal("10"), "1.00"),
            (days[2], first, -100, Decimal("9.90"), "0.99"),
            (days[2], second, 100, Decimal("10"), "1.00"),
        ]
        results[mode] = rows

    assert results["discovery"] == results["validation"] == results["shadow"]
    for mode, rows in results.items():
        repeated = execute(tmp_path, "demo", mode=mode)
        assert repeated == execute(tmp_path, "demo", mode=mode, show=True)
        if mode != "validation":
            assert repeated["rows"] == rows


@pytest.mark.isolation
def test_weighted_rule_all_modes_share_flat_and_negative_target(tmp_path):
    from prajna import app
    from rebuild_fixture import STOCK_ACCOUNT

    prepare(tmp_path)
    with closing(app._open(tmp_path)) as db:
        grant = app._grant(db, "demo", "validation")
    app.provision(tmp_path, "weighted", dict(grant, strategy="reversal", account=STOCK_ACCOUNT))
    ledgers = []
    for mode in ("discovery", "validation", "shadow"):
        execute(tmp_path, "weighted", mode=mode)
        with closing(app._open(tmp_path)) as db:
            ledgers.append([json.loads(body) for body, in db.execute(
                "SELECT body FROM phases WHERE name='weighted' AND mode=? ORDER BY seq", (mode,))])
    assert ledgers[0] == ledgers[1] == ledgers[2]
    first_close = ledgers[0][1]
    assert max(first_close["scores"].values()) < 0
    assert first_close["target"] == {} and not ledgers[0][2]["state"]["fills"]
    assert first_close["benchmark"]["nav"] == "100000"
    assert len(first_close["benchmark"]["base"]) == 2
