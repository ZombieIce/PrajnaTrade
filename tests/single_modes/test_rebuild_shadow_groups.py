"""Independent synthetic tracker/replay pairs use only common settled rows."""
import pytest
from test_rebuild_named import paired

from prajna import app
from prajna.shadow.dashboard import snapshot
from prajna.shadow.update import advance


@pytest.mark.isolation
def test_board_pairs_isolate_missing_reference_and_unsettled_day(tmp_path):
    day, grant = paired(tmp_path)
    for name in ("second", "third"):
        app.provision(tmp_path, name, dict(grant, clock="wall"))
        app.provision(tmp_path, name + "ref", grant)
    ready = ("track", "demo")
    partial = ("second", "secondref")
    for pair in (ready, partial):
        advance(tmp_path, pair, day, "open", paired=True)
    advance(tmp_path, ready, day, "close", paired=True)
    advance(tmp_path, partial[:1], day, "close")
    names = [*partial, "third", "missing", *ready]
    model = snapshot(tmp_path, names, paired=True)
    assert model["unavailable"] == ["third"]
    pending, done = model["rows"]
    assert (pending["name"], pending["comparison"], pending["curve"], pending["waiting"]) == (*partial, [], True)
    assert (done["name"], done["comparison"], done["waiting"]) == (*ready, False)
    point, = done["curve"]
    assert point["date"] == day and point["tracking"] == point["backtest"]
    assert snapshot(tmp_path, names, paired=True) == model
    # A single bad pair still refuses (existing contract), not a fabricated benchmark.
    with pytest.raises(PermissionError):
        snapshot(tmp_path, ["third", "missing"], paired=True)


@pytest.mark.parametrize("names", [[], ["a", "b", "c"], ["a", "b", "c", "a"]])
def test_board_checks_pair_shape_before_access(tmp_path, names):
    with pytest.raises(ValueError, match="distinct"):
        snapshot(tmp_path, names, paired=True)


def test_explicit_estimate_never_substitutes_settled_nav(monkeypatch, tmp_path):
    from prajna.shadow import dashboard

    calls = []

    def view(root, names, *, paired, workspace, etf_workspace):
        calls.append((root, names, paired, workspace, etf_workspace))
        return {"rows": [
            {"name": "a", "data_kind": "synthetic", "estimate_day": "2025-01-06", "estimate": "102.50",
             "oldest_mark": "2025-01-06T09:31:00+08:00"},
            {"name": "b", "data_kind": "synthetic", "estimate_day": "2025-01-06"},
            {"name": "c", "data_kind": "synthetic", "curve": [{"tracking": 100}]},
        ], "unavailable": ["d"]}

    monkeypatch.setattr(dashboard, "snapshot", view)
    names = ("a", "ar", "b", "br", "c", "cr", "d", "dr")
    result = dashboard.valuation(tmp_path, names, paired=True, etf_workspace=tmp_path)
    assert calls == [(tmp_path, names, True, None, tmp_path)]
    assert result["operation"] == "local_minute_estimate" and result["settlement"] is False
    assert [r["status"] for r in result["rows"]] == [
        "estimated", "awaiting_approved_marks", "not_open", "unavailable"]
    assert [r.get("amount") for r in result["rows"]] == ["102.50", None, None, None]


@pytest.mark.parametrize("options", [{}, {"workspace": "x", "etf_workspace": "y"}])
def test_explicit_estimate_requires_one_named_workspace(tmp_path, options):
    from prajna.shadow.dashboard import valuation

    with pytest.raises(ValueError, match="one named"):
        valuation(tmp_path, ["track"], **options)
