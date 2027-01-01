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


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
@pytest.mark.parametrize("accounting", [{}, {"pricing": "standard"}])
def test_compare_requires_prices_not_a_trading_account(tmp_path, sample, monkeypatch, accounting):
    from prajna import engine

    control(tmp_path, data_kind="synthetic", study=dict(period=1, time_basis="historical_replay", **accounting))
    root = tmp_path.parent / (tmp_path.name + "-reports")
    with monkeypatch.context() as scope:
        scope.setattr(engine, "initial", lambda **kw: pytest.fail("Trading-only setup"))
        result = app.execute(root, "three", workspace=tmp_path, compare=True, horizons=[1])
    assert result["time_basis"] == "historical_replay"
    assert result["scope"] == "development" and result["data_kind"] == "synthetic"
    assert result["pricing"] == "price_only"
    assert result["reports"][0]["rows"][0]["reason"] == "no_visible_observation"
    error, reason = (PermissionError, "reviewed bands") if accounting else (ValueError, "accounting basis")
    with pytest.raises(error, match=reason):
        app.execute(root, "three", workspace=tmp_path)


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_external_historical_study_retains_reviewed_terms(tmp_path, sample):
    import json
    from datetime import date

    from rebuild_fixture import STOCK_ACCOUNT

    from prajna.data.daily_lake import DailyLake
    from prajna.data.stock_terms import publish

    root = tmp_path.parent / (tmp_path.name + "-external")
    symbols = sample["symbols"]
    days = tuple(map(date.fromisoformat, sample["warmup"] + sample["development"]))
    lake = DailyLake(tmp_path / "PrajnaData", lambda *_: True)
    with lake.writer():
        terms = publish(lake, symbols, days, {s: "b"*64 for s in symbols}, [], lake.scope,
                        limits={(s, d): (9, 11) for s in symbols for d in days}, evidence="e"*64)
    path = control(tmp_path, data_kind="synthetic", stock_terms=terms["id"],
                   evidence="e"*64, snapshot=terms["snapshot"])
    declaration = json.loads(path.read_text())
    del declaration["study"]
    path.write_text(json.dumps(declaration))
    study = app._owner(root).with_name("three.json")
    study.write_text(json.dumps(dict(pricing="standard", time_basis="historical_replay", period=1,
                                     account=STOCK_ACCOUNT)))
    study.chmod(0o600)
    result = app.execute(root, "three", workspace=tmp_path)
    assert result["complete"] and result["pricing"] == "standard"
    assert app.execute(root, "three", workspace=tmp_path, show=True) == result
    assert app.execute(root, "three", workspace=tmp_path, audit=True)["verified_sessions"] == len(days)


@pytest.mark.isolation
def test_installed_comparison_reopens_exact_scopes_without_market(tmp_path, installed_cli_environment, monkeypatch):
    import json
    import subprocess
    from datetime import date, timedelta
    from time import monotonic

    from test_rebuild_etf_window import shard_for, typed_window

    from prajna import etf_window
    from prajna.contracts.schema import canonical_json, digest
    from prajna.data.daily_lake import PriceLake
    from prajna.features import definition, expression, reports

    cmd, env = installed_cli_environment
    workspace, root = tmp_path / "prices", tmp_path / "reports"
    workspace.mkdir()
    days = [str(d) for i in range(43) if (d := date(2024, 11, 22) + timedelta(days=i)).weekday() < 5]
    window = typed_window(workspace, days)
    spec = dict(window, study=dict(pricing="income_trial", time_basis="historical_replay"))
    window.path.write_text(json.dumps(spec))
    monkeypatch.setenv("PRAJNA_DATA_DIR", env["PRAJNA_DATA_DIR"])
    specs = [definition("momentum", n, etf=True) for n in (10, 20)]
    custom = dict(name="custom", formula="etf_close - rolling_mean(etf_close, days)", parameters={"days": 3})

    def call(op, *args, ok=True):
        command = [cmd, "--root", root, op, "other", "--etf-workspace", workspace, *args]
        started = monotonic()
        result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
        print(op, *args, "seconds", round(monotonic()-started, 3), "rc", result.returncode)
        if not ok:
            assert result.returncode, result.stdout
            return result.stderr
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    assert "reviewed dividends" in call("run", "--strategy", "unavailable", ok=False)
    horizons = ["--horizons", "1", "5"]
    narrow = ["--symbols", "510500", "--start", days[-1]]
    whole = call("compare", "--definitions", json.dumps([*specs, custom]), *horizons)
    small = call("compare", "--definitions", json.dumps(specs), *horizons, *narrow)
    fid = whole["reports"][1]["id"]
    assert whole["reports"][0]["id"] != fid == small["reports"][1]["id"]
    assert whole["warmup"] == days[:-2] and whole["development"] == days[-2:]
    assert small["development"] == days[-1:] and small["symbols"] == ["510500"]
    assert whole["build"] == small["build"] and whole["time_basis"] == "historical_replay"
    assert whole["pricing"] == small["pricing"] == "price_only"
    assert whole["scope"] == small["scope"] == "development"
    assert whole["data_kind"] == small["data_kind"] == "synthetic"
    assert all(r["rows"] and all(row["reason"] == "no_visible_observation" for row in r["rows"]) for r in whole["reports"])
    assert all(r["horizons"][1]["immature"] == 4 for r in whole["reports"])
    assert len(whole["reports"]) == 3 and len(small["reports"]) == 2
    opts = ["--comparison", "--factor-id", fid, *horizons]
    sources = PriceLake(workspace/"PrajnaData", lambda *_: True)
    objects = [sources.object_path(sha) for sha in window["objects"]]

    def counts():
        from contextlib import closing

        with closing(app._open(root)) as db:
            return [db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                    for table in ("main.runs", "main.phases", "main.factor_reports", "owner.usage", "owner.requests")]

    before = counts()
    assert before[1] == before[-1] == 0
    from contextlib import closing

    with closing(app._open(root)) as db:
        rows = db.execute("SELECT scope,factor,body,seal FROM main.factor_reports").fetchall()
        for scope_key, factor, body, seal in rows:
            artifact = json.loads(body)
            assert artifact["scope"] == "development" and artifact["data_kind"] == "synthetic"
            assert artifact["pricing"] == "price_only" and artifact["requested_horizons"] == [1, 5]
            related = whole if artifact["symbols"] == whole["symbols"] else small
            report = next(r for r in related["reports"] if r["id"] == factor)
            assert artifact == dict({k: v for k, v in related.items() if k != "reports"},
                                    requested_horizons=[1, 5], report=report)
            assert seal == digest([scope_key, factor, body])
        scope_key, _, body, seal = next(r for r in rows if r[1] == fid and json.loads(r[2])["symbols"] == whole["symbols"])
        # Even a correctly re-sealed envelope is rejected if its explicit scope no longer matches current authority.
        altered = canonical_json(dict(json.loads(body), data_kind="real"))
        with db:
            db.execute("UPDATE main.factor_reports SET body=?,seal=? WHERE scope=? AND factor=?",
                       (altered, digest([scope_key, fid, altered]), scope_key, fid))
        assert "Changed saved comparison" in call("show", *opts, ok=False)
        with db:
            db.execute("UPDATE main.factor_reports SET body=?,seal=? WHERE scope=? AND factor=?",
                       (body, seal, scope_key, fid))
    for obj in objects:
        obj.rename(obj.with_suffix(".offline"))
    for related, scope in ((small, narrow), (whole, [])):
        reopened = call("show", *opts, *scope)
        assert reopened == dict(related, reports=[related["reports"][1]])
    assert "No saved comparison" in call("show", "--comparison", "--horizons", "7", ok=False)
    assert counts() == before
    for obj in objects:
        obj.with_suffix(".offline").rename(obj)
    with monkeypatch.context() as patch:
        patch.setattr(etf_window, "read_window", lambda *a, **kw: pytest.fail("reopened market"))
        patch.setattr(expression, "_calculate", lambda *a, **kw: pytest.fail("recomputed factor"))
        assert app.execute(root, "other", etf_workspace=workspace, show=True, compare=True,
                           factor_id=fid, horizons=[1, 5]) == dict(whole, reports=[whole["reports"][1]])
        patch.setattr(reports, "code_build", lambda: "other-build")
        with pytest.raises(ValueError, match="No saved comparison"):
            app.execute(root, "other", etf_workspace=workspace, show=True, compare=True,
                        factor_id=fid, horizons=[1, 5])
    new_version = sources.publish(*shard_for(workspace, days, "510800", False))
    assert new_version != whole["version"]
    window.path.write_text(json.dumps(dict(spec, snapshot=new_version)))
    assert "No saved comparison" in call("show", *opts, ok=False)
    fresh = call("compare", "--definitions", json.dumps([specs[1]]), *horizons)
    assert fresh["version"] == new_version and len(fresh["reports"]) == 1 and fresh["reports"][0]["id"] == fid
    window.path.write_text(json.dumps(dict(spec, active=False)))
    assert "Inactive" in call("show", *opts, ok=False)
