"""ADR 0007 T4. Synthetic recovery through the existing Shadow and portfolio entries."""
import json
from contextlib import closing
from datetime import datetime

import pytest
from rebuild_fixture import prepare

from prajna import app, data, engine, worker
from prajna.shadow.dashboard import snapshot
from prajna.shadow.update import advance


@pytest.fixture
def shadow(tmp_path, tmp_path_factory, monkeypatch):
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(tmp_path_factory.mktemp("owner")))
    days = prepare(tmp_path)
    with closing(app._open(tmp_path)) as db:
        grant = json.loads(db.execute("SELECT body FROM owner.grants WHERE name='demo'").fetchone()[0])
    app.provision(tmp_path, "track", dict(grant, clock="wall"))
    clock = [datetime.fromisoformat(days[0] + "T15:31:00+08:00")]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz)

    monkeypatch.setattr(app, "datetime", Clock)
    return days, clock


def _phase(root, day, phase):
    return app.execute(root, "track", mode="shadow", advance=(day, phase))


def _show(root):
    return app.execute(root, "track", mode="shadow", show=True)


def _has_status(value, status):
    """Allow the public decision receipt in the row or alongside the economic rows."""
    if isinstance(value, dict):
        return any(_has_status(item, status) for item in value.values())
    if isinstance(value, list):
        return any(_has_status(item, status) for item in value)
    return value == status


def test_late_first_settlement_has_terminal_receipt_and_can_advance(tmp_path, shadow, monkeypatch):
    days, clock = shadow
    _phase(tmp_path, days[0], "open")
    clock[0] = datetime.fromisoformat(days[1] + "T15:31:00+08:00")
    monkeypatch.setattr(worker, "decide", lambda *_: pytest.fail("Historical decision was backfilled"))
    closed = _phase(tmp_path, days[0], "close")
    assert _phase(tmp_path, days[0], "close") == closed
    opened = _phase(tmp_path, days[1], "open")
    assert opened["rows"][0]["state"]["fills"] == []
    assert closed["rows"][0]["state"]["nav"] == opened["rows"][0]["state"]["nav"]
    assert _has_status(closed, "skipped_late"), "Missing terminal late decision evidence"


class InterruptedDecision(BaseException):
    """Model a process interruption at the first callback, after close valuation."""


def _interrupt(error):
    def callback(*_args):
        raise error("Synthetic interruption at decision")

    return callback


@pytest.mark.parametrize("error", [RuntimeError, InterruptedDecision], ids=["failed", "pending"])
def test_ontime_unresolved_close_blocks_next_open_after_midnight(tmp_path, shadow, monkeypatch, error):
    days, clock = shadow
    _phase(tmp_path, days[0], "open")
    with monkeypatch.context() as fault:
        fault.setattr(worker, "decide", _interrupt(error))
        with pytest.raises(error, match="Synthetic interruption"):
            _phase(tmp_path, days[0], "close")

    before = _show(tmp_path)
    clock[0] = datetime.fromisoformat(days[1] + "T15:31:00+08:00")
    # Resume at the same close. A retry can report a block or return the unresolved receipt.
    try:
        _phase(tmp_path, days[0], "close")
    except (ValueError, RuntimeError, PermissionError):
        pass
    try:
        _phase(tmp_path, days[1], "open")
    except (ValueError, RuntimeError, PermissionError):
        pass
    # The public operation may raise or return a blocked status. The journal is authoritative.
    after = _show(tmp_path)
    assert (days[1], "open") not in [(r["day"], r["phase"]) for r in after["rows"]]
    assert before["rows"][-1]["phase"] == after["rows"][-1]["phase"] == "close"
    assert before["rows"][-1]["state"]["nav"] == after["rows"][-1]["state"]["nav"]
    status = "failed" if error is RuntimeError else "pending"
    assert _has_status(before, status) and _has_status(after, status)
    assert not _has_status(after, "skipped_late")


def test_ontime_retry_uses_first_close_without_another_economic_read(tmp_path, shadow, monkeypatch):
    days, clock = shadow
    _phase(tmp_path, days[0], "open")
    monkeypatch.setattr(worker, "decide", _interrupt(RuntimeError))
    with pytest.raises(RuntimeError, match="Synthetic interruption"):
        _phase(tmp_path, days[0], "close")
    frozen = _show(tmp_path)
    clock[0] = datetime.fromisoformat(days[0] + "T23:59:59+08:00")
    monkeypatch.setattr(data, "prices", lambda *_: pytest.fail("Decision retry prepared prices again"))
    with pytest.raises(RuntimeError, match="Synthetic interruption"):
        _phase(tmp_path, days[0], "close")
    assert frozen["rows"][-1]["phase"] == "close"
    assert _show(tmp_path)["rows"][-1]["state"] == frozen["rows"][-1]["state"]


def test_one_sided_close_and_dashboard_cannot_advance_the_pair(tmp_path, shadow):
    days, clock = shadow
    clock[0] = datetime.fromisoformat(days[1] + "T15:31:00+08:00")
    names = ("track", "demo")
    advance(tmp_path, names, days[0], "open", paired=True)
    closed = _phase(tmp_path, days[0], "close")
    with pytest.raises(ValueError, match="incomplete pair"):
        advance(tmp_path, names, days[1], "open", paired=True)
    before = {}
    for name in names:
        before[name] = app.execute(tmp_path, name, mode="shadow", show=True)
    view = snapshot(tmp_path, names, paired=True, estimates=False)["rows"][0]
    assert view["waiting"] and view["curve"] == []
    for name in names:
        assert app.execute(tmp_path, name, mode="shadow", show=True) == before[name]
    assert closed["head"] == before["track"]["head"]


def test_concurrent_open_commits_one_economic_phase(tmp_path, shadow, monkeypatch):
    days, _ = shadow
    read = data.prices
    other = []

    def overlap(*args):
        values = read(*args)
        monkeypatch.setattr(data, "prices", read)
        other.append(_phase(tmp_path, days[0], "open"))
        return values

    monkeypatch.setattr(data, "prices", overlap)
    settled = _phase(tmp_path, days[0], "open")
    assert other == [settled]
    assert _show(tmp_path)["rows"] == settled["rows"]


def _partial_exit():
    prices = {"A": 10}
    state = engine.initial("10000", lot=100, fee_rate=0, precision="exact")
    state = engine.step(state, "2025-01-02", "close", prices, {"A": 1})
    state = engine.step(state, "2025-01-03", "open", prices)
    state = engine.step(state, "2025-01-03", "close", prices, {"A": ".6"})
    state = engine.step(state, "2025-01-06", "open", prices, fill_limits={"A": 0})
    assert state["positions"] == {"A": 1000} and state["remaining"] == {"A": -400}
    return state


@pytest.mark.parametrize(("decision", "retry", "expected"), [(False, False, -400), (True, False, 0),
                                                              (True, True, -400)],
                         ids=["unscheduled", "legacy-hold-cancel", "legacy-explicit-retry"])
def test_legacy_partial_exit_close_controls(decision, retry, expected):
    partial = _partial_exit()
    close = engine.step(partial, "2025-01-06", "close", {"A": 10}, decide=decision, retry=retry)
    final = engine.step(json.loads(json.dumps(close)), "2025-01-07", "open", {"A": 10})
    assert sum(fill["quantity"] for fill in final["fills"]) == expected
    assert final["positions"] == {"A": 1000 + expected}


@pytest.mark.parametrize(("target", "quantity"), [({}, -1000), ({"A": ".8"}, -200)],
                         ids=["liquidate-replaces-400", "new-target-replaces-400"])
def test_new_intent_replaces_outstanding_sell_without_stacking(target, quantity):
    partial = _partial_exit()
    close = engine.portfolio_step(partial, "2025-01-06", "close", {"A": 10}, target, {})
    opened = engine.portfolio_step(close, "2025-01-07", "open", {"A": 10}, None, {})
    assert [fill["quantity"] for fill in opened["fills"]] == [quantity]
    assert opened["positions"].get("A", 0) == 1000 + quantity


def test_partial_exit_across_split_resumes_from_immutable_close():
    partial = _partial_exit()
    close = engine.step(partial, "2025-01-06", "close", {"A": 10}, retry=True)
    first = engine.step(close, "2025-01-07", "open", {"A": 10}, fill_limits={"A": 200})
    assert first["remaining"] == {"A": -200} and first["fills"][0]["quantity"] == -200
    close = engine.step(first, "2025-01-07", "close", {"A": 10}, retry=True)
    checkpoint = json.dumps(close, sort_keys=True)

    def resume(state):
        return engine.step(state, "2025-01-08", "open", {"A": 5}, splits={"A": (2, 1)})

    result = resume(close)
    assert resume(json.loads(checkpoint)) == result
    assert json.dumps(close, sort_keys=True) == checkpoint
    assert [(f["quantity"], f["price"]) for f in result["fills"]] == [(-400, "5")]
    assert result["positions"] == {"A": 1200} and result["nav"] == close["nav"]


def test_simulated_fill_replay_has_a_durable_id():
    partial = _partial_exit()
    close = engine.step(partial, "2025-01-06", "close", {"A": 10}, retry=True)
    first = engine.step(close, "2025-01-07", "open", {"A": 10})
    replay = engine.step(json.loads(json.dumps(close)), "2025-01-07", "open", {"A": 10})
    assert first == replay
    fill, = first["fills"]
    assert fill.get("fill_id"), "Cannot identify a repeated external receipt independently of its payload"
    assert fill["fill_id"] == replay["fills"][0]["fill_id"]


@pytest.mark.isolation
def test_reference_completes_missing_side_without_replaying_tracking_close(tmp_path, shadow):
    # The real reference decision runs in the native restricted worker on macOS CI.
    days, clock = shadow
    clock[0] = datetime.fromisoformat(days[1] + "T15:31:00+08:00")
    names = ("track", "demo")
    advance(tmp_path, names, days[0], "open", paired=True)
    first = _phase(tmp_path, days[0], "close")
    repaired = app.after_close(tmp_path, names, days[0], paired=True)
    assert repaired["track"] == first
    assert repaired["demo"]["rows"][-1]["target"] is not None
    assert app.after_close(tmp_path, names, days[0], paired=True) == repaired
    common = snapshot(tmp_path, names, paired=True, estimates=False)["rows"][0]
    assert not common["waiting"] and [r["date"] for r in common["curve"]] == [days[0]]
    next_open = advance(tmp_path, names, days[1], "open", paired=True)
    assert next_open["track"]["rows"][0]["state"]["fills"] == []
    assert next_open["demo"]["rows"][0]["state"]["fills"]
