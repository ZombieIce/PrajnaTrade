"""Offline native continuation with a fixed artificial calendar, never an account release."""
from prajna_core.shadow import dashboard_replay as demo


def test_open_close_resume_and_next_day_without_repeat_or_future_close(tmp_path, monkeypatch):
    from prajna_core.shadow.dashboard_session import BoardSession

    board = BoardSession(tmp_path)
    view = board.read()
    assert view["day"] == "2026-11-30"
    assert view["rows"][0]["curve"][-1]["date"] == view["day"]
    calls = []
    real = demo.decide

    def spy(context, *args, **kwargs):
        calls.append(context.signal_date)
        return real(context, *args, **kwargs)

    monkeypatch.setattr(demo, "decide", spy)
    active = ["s01", "s02"]
    board.manage(board.head, dict.fromkeys(active, "active"))
    first = board.publish(view["stage"], active)
    assert not calls
    assert first["day"] == "2026-12-01" and first["intraday"]
    assert first["rows"][0]["curve"] == view["rows"][0]["curve"]
    assert first["quotes"]["511010"]["at"].startswith("2026-12-01T14:30")
    assert board.publish(view["stage"], active) == first == BoardSession(tmp_path).read()
    assert not calls
    close = board.publish(first["stage"], active)
    assert calls == ["2026-12-01"] * 4
    assert close["rows"][0]["pending"] and not close["intraday"]
    assert close["rows"][0]["curve"][-1]["date"] == "2026-12-01"
    assert close["rows"][2]["curve"] == view["rows"][2]["curve"]
    again = BoardSession(tmp_path)
    assert again.read() == close == again.publish(first["stage"], active)
    intraday = again.publish(close["stage"], active)
    row = intraday["rows"][0]
    assert row["opening"]["trades"] and row["opening"]["date"] == "2026-12-02"
    assert row["curve"] == close["rows"][0]["curve"]
    assert not any(f["date"] == "2026-12-02" for f in row["trades"])
    assert calls == ["2026-12-01"] * 4
    settled = BoardSession(tmp_path).publish(intraday["stage"], active)
    assert calls == ["2026-12-01"] * 4 + ["2026-12-02"] * 4
    assert settled == BoardSession(tmp_path).read()
    final = settled["rows"][0]
    assert [f for f in final["trades"] if f["date"] == "2026-12-02"] == row["opening"]["trades"]
    assert not final.get("opening")
    assert settled["rows"][1]["cash"] != final["cash"]
    full = demo.replay()
    assert final["curve"] == full["curve"][:len(final["curve"])]
    assert final["trades"] == full["trades"]
    assert final["backtest_trades"] == full["backtest_trades"]


def test_interrupted_pair_has_no_half_written_close_and_does_not_block_others(tmp_path, monkeypatch):
    from prajna_core.shadow.dashboard_session import BoardSession

    board = BoardSession(tmp_path)
    active = ["s01", "s02"]
    board.manage(board.head, dict.fromkeys(active, "active"))
    opening = board.publish(board.read()["stage"], active)
    decision = demo.decide

    def fail_one(ctx, state, params):
        if params["weights"]["511010"] == .30:
            raise ValueError("simulated broken row")
        return decision(ctx, state, params)

    with monkeypatch.context() as patch:
        patch.setattr(demo, "decide", fail_one)
        view = board.publish(opening["stage"], active)
        assert view["rows"][0].get("error")
        assert view["rows"][1]["curve"][-1]["date"] == view["day"]
    restored = BoardSession(tmp_path).read()
    assert restored["rows"][1] == view["rows"][1]
    assert restored["rows"][0]["curve"][-1]["date"] == view["day"]


def test_paused_example_never_receives_a_retroactive_order(tmp_path):
    from prajna_core.shadow.dashboard_session import BoardSession

    board = BoardSession(tmp_path)
    both = ["s01", "s02"]
    board.manage(board.head, dict.fromkeys(both, "active"))
    board.publish(0, both)
    closing = board.publish(1, both)
    assert closing["rows"][0]["pending"]
    board.manage(board.head, {"s01": "paused", "s02": "active"})
    board.publish(2, ["s02"])
    paused = board.publish(3, ["s02"])
    assert paused["rows"][0]["curve"] == closing["rows"][0]["curve"]
    board.manage(board.head, dict.fromkeys(both, "active"))
    resumed = board.publish(4, both)
    first, second = resumed["rows"][:2]
    assert first["opening"]["date"] == "2026-12-03" and not first["opening"]["trades"]
    assert not any(f["date"] == "2026-12-02" for f in first["trades"])
    assert first["trades"] == closing["rows"][0]["trades"]
    assert first["curve"][-1]["date"] == "2026-12-02"
    assert first["curve"][-1]["paused"]
    assert any(f["date"] == "2026-12-02" for f in second["trades"])


def test_serve_exercise_uses_only_the_private_example_directory(tmp_path, monkeypatch):
    from prajna_core.shadow import cli, dashboard

    calls = []
    monkeypatch.setattr(dashboard, "_serve", lambda *args, **kwargs: calls.append(kwargs))
    assert cli.main(["dashboard", "--demo", "--serve", "--exercise", str(tmp_path)]) == 0
    assert calls[0]["session"].read()["stage"] == 0
    assert not list(tmp_path.glob("shadow_ledgers"))


def test_persistent_selection_rejects_stale_browser_and_archived_reactivation(tmp_path):
    import pytest

    from prajna_core.shadow.dashboard_session import BoardSession

    board = BoardSession(tmp_path)
    first = board.read()
    assert first["selection"] == {"s01": "active"}
    board.manage(first["head"], {"s01": "paused", "s02": "active"})
    with pytest.raises(ValueError):
        board.manage(first["head"], {"s01": "active"})
    after = BoardSession(tmp_path)
    assert after.read()["selection"] == {"s01": "paused", "s02": "active"}
    with pytest.raises(ValueError):
        after.publish(0, ["s01"])
    after.manage(after.head, {"s01": "archived", "s02": "active"})
    with pytest.raises(ValueError):
        after.manage(after.head, {"s01": "active", "s02": "active"})
    assert after.publish(0, ["s02"])["rows"][0]["interrupted"]
    assert BoardSession(tmp_path).read()["selection"]["s01"] == "archived"


def test_missing_or_rolled_back_publication_never_exposes_future_rows(tmp_path):
    import pytest

    from prajna_core.shadow.dashboard_session import BoardSession

    board = BoardSession(tmp_path)
    feed = board.feed.path
    original = feed.read_bytes()
    board.publish(0, ["s01"])
    feed.write_bytes(original)
    assert BoardSession(tmp_path).read()["rows"][0].get("error")
    feed.unlink()
    with pytest.raises(ValueError, match="journal"):
        BoardSession(tmp_path)


def test_prohibit_exercise_inside_observation_workspace(tmp_path, monkeypatch):
    from prajna_core.shadow import cli, dashboard

    child = tmp_path / "exercise"
    child.mkdir(mode=0o700)
    monkeypatch.setattr(dashboard, "_serve", lambda *a, **k: None)
    assert cli.main(["dashboard", "--tracking", "--serve", "--workspace", str(tmp_path),
                     "--version", "v", "--receipt", "r", "--archive-reference", "ref",
                     "--exercise", str(child)]) == 2
    assert not list(child.iterdir())


def test_same_dates_from_another_participation_list_are_not_a_valid_prefix(tmp_path):
    from prajna_core.shadow.dashboard_session import BoardSession

    left, right = tmp_path / "left", tmp_path / "right"
    for root in (left, right):
        root.mkdir(mode=0o700)
    one, two = BoardSession(left), BoardSession(right)
    one.publish(0, ["s01"])
    two.manage(two.head, {"s01": "active", "s02": "active"})
    two.publish(0, ["s01", "s02"])
    one.feed.path.write_bytes(two.feed.path.read_bytes())
    assert BoardSession(left).read()["rows"][0].get("error")
