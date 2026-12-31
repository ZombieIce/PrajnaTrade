"""Only built-in arithmetic runs directly on admitted Development slices."""
import pytest
from test_rebuild_stock_window import control
from test_rebuild_stock_window import sample as sample

from prajna import app, worker


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_named_development_uses_builtin_arithmetic(tmp_path, sample, monkeypatch):
    control(tmp_path, data_kind="synthetic")
    output = tmp_path.parent / (tmp_path.name + "-result")
    monkeypatch.setattr(worker, "session", lambda: pytest.fail("unexpected worker"))
    for strategy, sign in (("momentum", 1), ("reversal", -1)):
        result = app.execute(output, "three", workspace=tmp_path, period=1, strategy=strategy)
        close = result["rows"][1]
        assert close["scores"] == {sample["symbols"][0]: sign * (100003 / 100002 - 1)}
        assert close["target"] == ({sample["symbols"][0]: "1"} if sign > 0 else {})
    with pytest.raises(ValueError, match="strategy"):
        app.execute(output, "three", workspace=tmp_path, period=1, strategy="plugin")


def test_parameters_require_a_declared_strategy_package(tmp_path):
    with pytest.raises(ValueError, match="parameters"):
        app.execute(tmp_path, "demo", parameters={"window": 5})
    with pytest.raises(ValueError, match="parameters"):
        app.execute(tmp_path, "demo", etf_workspace=tmp_path, parameters=["window"])


def test_wider_stock_coverage_does_not_change_default_period(tmp_path, sample, monkeypatch):
    from datetime import date, timedelta

    from prajna import stock_window

    days = [str(date(2024, 1, 1) + timedelta(days=i)) for i in range(62)]
    control(tmp_path, data_kind="synthetic", symbols=["A", "B"], warmup=days[:60],
            development=days[60:], sources={"2024": sample["sources"]["2025"]})
    prices = {"A": [100]*40 + [200]*20 + [110]*2, "B": [100]*40 + [95]*20 + [101]*2}
    requested = []

    def panel(workspace, window, grant, *args):
        requested.append(len(grant["calendar"]))
        return {(s, d): (value, value) for s, history in prices.items()
                for d, value in zip(days, history, strict=True) if d in grant["calendar"]}

    monkeypatch.setattr(app, "_stock_panel", panel)
    output = tmp_path.parent / (tmp_path.name + "-result")
    def run(**args):
        return app.execute(output, "three", workspace=tmp_path, **args)

    assert stock_window.load_window(tmp_path, "three")["warmup"] == days[:60]
    default = run()
    assert default["rows"][1]["target"] == {"B": "1"}
    assert run(period=60)["rows"][1]["target"] == {"A": "1"}
    assert run(period=20, show=True) == default
    assert requested == [22, 62]


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_other_account_reserving_usage_does_not_interrupt_stock(tmp_path, sample, monkeypatch):
    import sqlite3
    from contextlib import closing

    from prajna import stock_window

    output = tmp_path.parent / (tmp_path.name + "-result")
    control(tmp_path, data_kind="synthetic")
    read = stock_window.read_window

    def interleaved(*args, **kwargs):
        with closing(sqlite3.connect(app._owner(output))) as db, db:
            db.execute("INSERT OR IGNORE INTO usage VALUES ('shadow','other','2025-01-02',3)")
        return read(*args, **kwargs)

    monkeypatch.setattr(stock_window, "read_window", interleaved)
    assert app.execute(output, "three", period=1, workspace=tmp_path)["complete"]


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_same_window_favorites_are_fixed_and_rechecked(tmp_path, sample):
    import json

    from prajna.features import definition

    output = tmp_path.parent / (tmp_path.name + "-reports")
    control(tmp_path, data_kind="synthetic")
    specs = [definition("momentum", 1), definition("momentum", 2), definition("reversal", 1)]
    options = dict(workspace=tmp_path, period=1, compare=True)
    first = app.execute(output, "three", definitions=specs, **options)
    assert len({r["id"] for r in first["reports"]}) == 3
    assert first["data_kind"] == "synthetic"
    assert all(row["value"] is None for r in first["reports"] for row in r["rows"])
    specs[0]["parameters"]["days"] = 7
    assert json.loads(json.dumps(first)) == app.execute(output, "three", **options)
    assert app.execute(output, "three", workspace=tmp_path, period=1)["complete"]
    control(tmp_path, active=False)
    with pytest.raises(PermissionError):
        app.execute(output, "three", **options)


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_favorites_append_by_definition_not_display_name(tmp_path, sample):
    from prajna.features import definition

    control(tmp_path, data_kind="synthetic")
    root = tmp_path.parent / (tmp_path.name + "-account")
    opts = dict(workspace=tmp_path, period=1, compare=True)
    for period in (1, 2, 1):
        app.execute(root, "three", definitions=[definition("momentum", period)], **opts)
    reports = app.execute(root, "three", **opts)["reports"]
    assert [r["definition"]["parameters"]["days"] for r in reports] == [1, 2]
