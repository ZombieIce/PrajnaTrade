"""A historical wall-clock run settles each phase without backfilling decisions."""

import cProfile
import json
from contextlib import closing

from rebuild_fixture import prepare

from prajna.app import _open, execute, provision
from prajna.worker import decide


def test_elapsed_shadow_sessions_only_settle_and_reopen(tmp_path):
    days = prepare(tmp_path)
    with closing(_open(tmp_path)) as db:
        body, = db.execute("SELECT body FROM owner.grants WHERE name='demo'").fetchone()
    provision(tmp_path, "delayed", {**json.loads(body), "clock": "wall"})

    with cProfile.Profile() as calls:
        report = execute(tmp_path, "delayed", mode="shadow")
        assert execute(tmp_path, "delayed", mode="shadow") == report
    assert all(call.code is not decide.__code__ for call in calls.getstats())
    assert report["complete"]
    assert [(row["day"], row["phase"]) for row in report["rows"]] == [
        (day, phase) for day in days for phase in ("open", "close")
    ]
    for row in report["rows"]:
        assert row["target"] is None and row["scores"] == {}
        for account in (row["state"], row["benchmark"]):
            assert account["pending"] is None and not account["fills"]
            assert not account["positions"] and account["cash"] == account["nav"] == "10000.00"
            if row["phase"] == "close":
                assert account["no_decision"] is True
