"""Real wheel, generated #472 shards and private disposable accounts only."""
import json
from contextlib import closing

import pytest
from rebuild_fixture import prepare

from prajna.app import _open, execute, provision


def test_usage_precedes_data_and_survives_denial(tmp_path):
    first, *_ = prepare(tmp_path)
    with closing(_open(tmp_path)) as db:
        grant = json.loads(db.execute("SELECT body FROM grants").fetchone()[0])
        provision(tmp_path, "other", {**grant, "origin": "a" * 64})
        facts = tmp_path / "lake/facts"
        facts.rename(tmp_path / "offline")
        with pytest.raises(ValueError, match="origin"):
            execute(tmp_path, "other", mode="validation")
        assert db.execute("SELECT count(*) FROM usage WHERE mode='validation'").fetchone() == (46,)
        assert not db.execute("SELECT 1 FROM phases").fetchone()
        with pytest.raises(ValueError, match="Outside"):
            execute(tmp_path, "demo", stop_after_open="2025-01-01")
        assert not db.execute("SELECT 1 FROM usage WHERE mode='discovery'").fetchone()
        (tmp_path / "offline").rename(facts)
        execute(tmp_path, "demo", stop_after_open=first)
        db.execute("DELETE FROM usage WHERE mode='discovery'")
        db.commit()
        with pytest.raises(ValueError, match="usage"):
            execute(tmp_path, "demo", audit=True)


@pytest.mark.isolation
def test_rank_change_no_future_leak_and_view_without_lake(tmp_path):
    first, second, _ = prepare(tmp_path, first_b=101000)
    report = execute(tmp_path, "demo", stop_after_open=second)
    assert report["rows"][1]["target"] == "000001.XSHE"
    assert report["rows"][2]["state"]["positions"] == {"000001.XSHE": 100}
    (tmp_path / "lake").rename(tmp_path / "absent")
    assert execute(tmp_path, "demo", show=True) == report
    with pytest.raises(ValueError, match="cutoff"):
        execute(tmp_path, "demo", stop_after_open=first)
    with closing(_open(tmp_path)) as db:
        db.execute("UPDATE grants SET active=0")
        db.commit()
        with pytest.raises(PermissionError):
            execute(tmp_path, "demo", show=True)
        db.execute("UPDATE grants SET active=1")
        db.execute("UPDATE phases SET body='{}' WHERE seq=0")
        db.commit()
        with pytest.raises((ValueError, KeyError)):
            execute(tmp_path, "demo", show=True)


@pytest.mark.isolation
def test_named_discovery_can_narrow_without_new_grant_or_new_snapshot(tmp_path):
    first, second, third = prepare(tmp_path)
    symbol = "000001.XSHE"
    options = dict(start=second, end=third, symbols=[symbol], period=1)
    with pytest.raises(PermissionError):
        execute(tmp_path, "demo", mode="validation", **options)
    with pytest.raises(ValueError):
        execute(tmp_path, "demo", symbols=["000003.XSHE"])
    report = execute(tmp_path, "demo", **options)
    assert report["rows"][1]["scores"] == {symbol: pytest.approx(10.6 / 10.3 - 1)}
    assert report["rows"][2]["state"]["positions"] == {symbol: 100}
    assert execute(tmp_path, "demo", show=True, **options) == report
    with closing(_open(tmp_path)) as db:
        assert db.execute("SELECT count(*) FROM owner.grants").fetchone() == (1,)
        assert db.execute("SELECT symbol,day FROM owner.usage ORDER BY day").fetchall() == [
            (symbol, d) for d in (first, second, third)]
    full = execute(tmp_path, "demo")
    assert full["version"] == report["version"] and full["head"] != report["head"]
    assert execute(tmp_path, "demo", show=True, **options) == report
