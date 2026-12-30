"""Real stock entry. Check one-time preparation, projection, identity and eligibility."""

import json
from datetime import date

import pytest
from test_stock_year import annual_sample

from prajna_core.data.daily_lake import DailyLake
from prajna_core.data.stock_month import refresh_year
from prajna_core.discovery import main
from prajna_core.market.stock_discovery import bind_stocks
from prajna_core.workspace.roots import resolve_workspace


def test_named_window_updates_once_and_preserves_parent(tmp_path, monkeypatch, capsys):
    from prajna_core.data import stock_window

    roots = resolve_workspace(tmp_path)
    roots.state_path.parent.mkdir(mode=0o700)
    roots.strategies.mkdir(mode=0o700)
    args = annual_sample(tmp_path, more=True)
    refresh_year(*args, permit=lambda *_: True)
    args[0].root.rename(roots.data)
    a = "000001.XSHE"
    days = [date(2025, 1, 2), date(2025, 1, 3)]
    calls = []
    select = stock_window.select_stock

    def fill(lake, year, missing, **kw):
        calls.append(missing)
        return select(lake, year, missing, **kw)

    monkeypatch.setattr(stock_window, "select_stock", fill)

    def bind(name, lo, check=lambda: True):
        return bind_stocks(
            roots,
            name,
            [a],
            days[:1],
            days[1:],
            {(a, d): (lo, 11) for d in days},
            "a" * 64,
            permit=lambda *_: True,
            check=check,
            retain_limits=True,
        )

    with pytest.raises(PermissionError):
        bind("denied", 9, lambda: False)
    assert not calls
    for nontrading in (True, False):
        with pytest.raises(ValueError, match="normal"):
            bind("blocked", 10 if nontrading else 10.5)
        assert not (roots.state_path.parent / "stock-windows" / "blocked.json").exists()
    with DailyLake(roots.data, lambda *_: True).connect() as c:
        assert c.execute("select count(*) from stock_terms").fetchone()[0] == 2
    control = bind("pool", 9)
    frozen = json.loads(control.read_bytes())

    def preview(*options, ok=True):
        rc = main(
            [
                "stock",
                "--workspace",
                str(tmp_path),
                "preview",
                "--dataset",
                "pool",
                "--strategy",
                "momentum",
                "--parameters",
                '{"lookback":1}',
                *options,
            ]
        )
        output = capsys.readouterr()
        assert rc == (0 if ok else 2), output.err
        return json.loads(output.out) if ok else None

    for opts in [
        ["--symbols", "600002.XSHG"],
        ["--dataset-version", "wrong"],
        ["--score-start", str(days[0]), "--score-end", str(days[1])],
        ["--score-start", str(days[1]), "--score-end", "2025-01-06"],
    ]:
        preview(*opts, ok=False)
    w = preview()
    assert w["warmup"] == [str(days[0])] and w["development"] == [str(days[1])]
    assert preview("--symbols", a, "--dataset-version", w["version"]) == w
    assert w["snapshot"] == frozen["snapshot"]
    control.write_text(json.dumps(dict(frozen, evidence="f" * 64)))
    preview("--dataset-version", w["version"], ok=False)
    assert len(calls) == 1
