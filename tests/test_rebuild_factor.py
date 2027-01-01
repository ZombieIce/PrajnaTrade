import pytest

from prajna.factor import momentum, select


def test_visible_window_and_pool_rerank():
    closes = {"A": [100] * 20 + [103], "B": [100] * 20 + [105]}
    scores = momentum(closes)
    assert scores == pytest.approx({"A": 0.03, "B": 0.05})
    assert list(scores) == ["B", "A"]
    assert select(scores) == "B"
    single = momentum({"A": closes["A"]})
    assert single == {"A": scores["A"]}
    assert select(single) == "A"


def test_decision_uses_visible_prefix_only():
    history = {"A": [80, 100, 103, 1], "B": [90, 100, 105, 200]}

    def decision(end):
        return select(momentum({k: v[:end] for k, v in history.items()}, period=1))

    assert decision(3) == decision(4) == "B"
    history["A"][3] = 500
    assert decision(3) == "B"
    assert decision(4) == "A"


def test_equal_returns_use_symbol_and_select_handles_unordered_scores():
    assert list(momentum({"B": [2, 1], "A": [4, 2]}, 1)) == ["A", "B"]
    assert select({"B": -0.5, "A": -0.5}) == "A"
    assert select({"A": 0, "B": 0.05}) == "B"


@pytest.mark.parametrize("bad", [None, 0, -1, True, float("nan"), float("inf")])
def test_missing_or_invalid_close_inside_window_rejects_entire_pool(bad):
    with pytest.raises(ValueError, match="B"):
        momentum({"A": [1, 2, 3], "B": [1, bad, 3]}, period=2)


def test_incomplete_inputs_rejected():
    with pytest.raises(ValueError, match="A"):
        momentum({"A": [100] * 20})
    with pytest.raises(ValueError):
        momentum({})
    with pytest.raises(ValueError):
        momentum({"A": [100]}, period=0)
    with pytest.raises(ValueError):
        select({})
    with pytest.raises(ValueError):
        select({"A": float("nan")})


@pytest.mark.isolation
def test_offline_comparison_page_and_named_favorite(tmp_path, installed_cli_environment, monkeypatch):
    """Two invented price histories with daily PIT receipts; the real installed CLI opens only local synthetic data."""
    import json
    import subprocess
    from contextlib import closing
    from dataclasses import replace
    from datetime import date, timedelta

    import pyarrow as pa
    import pyarrow.parquet as pq
    import test_rebuild_etf_window as fixtures

    from prajna import app, etf_window
    from prajna.contracts.schema import digest
    from prajna.data.daily_lake import PriceLake
    from prajna.data.daily_parquet import file_digest
    from prajna.data.price_columns import PRICE_FIELDS, PRICE_SCHEMA, decode, encode
    from prajna.features import comparison, definition

    cmd, env = installed_cli_environment
    workspace, root = tmp_path / "prices", tmp_path / "reports"
    workspace.mkdir()
    days = [str(d) for i in range(43) if (d := date(2024, 11, 22)+timedelta(days=i)).weekday() < 5]
    source = fixtures.shard_for

    def synthetic(path, days, symbol, halt):
        part, path = source(path, days, symbol, halt)
        records = pq.read_table(path).to_pylist()
        for i, row in enumerate(records):
            stamp = days[i]+("T16:00:00+08:00" if symbol == "510500" and i == 24 else "T15:30:00+08:00")
            for field in PRICE_FIELDS:
                cell = decode(row, field)
                value = False if field == "suspended" else str(100+(i if symbol == "510300" else -i))
                cell.update(value=value, value_sha256=digest(dict(value=value, unit=cell["unit"])),
                            system=dict(received_at=stamp, queryable_observed_by=stamp))
                row.update(encode(cell))
        pq.write_table(pa.Table.from_pylist(records, schema=PRICE_SCHEMA), path, row_group_size=1, write_statistics=False)
        return replace(part, size=path.stat().st_size, sha256=file_digest(path)), path

    monkeypatch.setattr(fixtures, "shard_for", synthetic)
    window = fixtures.typed_window(workspace, days)
    window.path.write_text(json.dumps(dict(window, study=dict(time_basis="historical_replay"), warmup=days[:10],
                                           development=days[10:])))
    monkeypatch.setenv("PRAJNA_DATA_DIR", env["PRAJNA_DATA_DIR"])

    def call(op, *opts, ok=True):
        from time import monotonic

        start = monotonic()
        process = subprocess.run([cmd, "--root", root, op, "other", "--etf-workspace", workspace, *opts],
                                 env=env, cwd=tmp_path, capture_output=True, text=True, timeout=60)
        print(op, [x for x in opts if len(x)<120], round(monotonic()-start, 3), process.returncode)
        if ok:
            assert process.returncode == 0, process.stderr
            return process.stdout if "--html" in opts else json.loads(process.stdout)
        assert process.returncode != 0
        return process.stderr

    defs = [definition("momentum", period, etf=True) for period in (10, 20)]
    horizons = ["--horizons", "1", "5"]
    show = ["--comparison", *horizons]
    whole = call("compare", "--definitions", json.dumps(defs), *horizons)
    narrow = ["--symbols", "510300", "--start", days[22]]
    smaller = call("compare", "--definitions", json.dumps(defs), *horizons, *narrow)
    ten, twenty = whole["reports"]
    assert ten["rows"][10]["value"] == pytest.approx(120/110-1)
    assert twenty["rows"][10]["value"] == pytest.approx(.2)
    assert smaller["symbols"] == ["510300"] and smaller["development"] == days[22:]
    assert twenty["rows"][0]["reason"] == "warmup"

    def counts():
        with closing(app._open(root)) as db:
            return [db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in
                    ("main.factor_reports", "main.runs", "main.phases", "owner.usage", "owner.requests")]

    unchanged = counts()
    for sha in window["objects"]:
        p = PriceLake(workspace/"PrajnaData", lambda *_:True).object_path(sha)
        p.rename(p.with_suffix(".offline"))
    alias = ["--favorite", "候选 <A>"]
    tagged = call("show", *show, *alias, "--factor-id", twenty["id"], "--rating", "4")
    assert tagged["favorite"] == dict(name="候选 <A>", factor_id=twenty["id"], rating=4)
    assert call("show", *show, *alias)["reports"] == [twenty]
    assert call("show", *show, *alias, "--rating", "2")["favorite"]["rating"] == 2
    assert "already refers" in call("show", *show, *alias, "--factor-id", ten["id"], ok=False)
    assert "Unknown favorite" in call("show", *show, *narrow, *alias, ok=False)
    assert "Unknown favorite" in call("show", "--comparison", "--horizons", "7", *alias, ok=False)
    assert "候选 &lt;A&gt;" in call("show", *show, *alias, "--html")
    page = call("show", *show, "--html")
    (tmp_path/"comparison.html").write_text(page)
    assert page.count("<svg ") == 2 and "synthetic" in page and "no_visible_observation" in page
    assert "warmup" in page and f'{120/110-1}' in page and "0.19999999999999996" in page
    # Hand-derived over i=20..30-h: symbol A always, B excludes late i=24 both as start and as endpoint.
    from statistics import fmean

    for h, expected_count in ((1, 18), (5, 11)):
        asc = [(100+i+h)/(100+i)-1 for i in range(20, len(days)-h)]
        desc = [(100-i-h)/(100-i)-1 for i in range(20, len(days)-h) if 24 not in (i, i+h)]
        assert len(asc+desc) == expected_count
        assert f"<td>{expected_count}</td><td>{fmean(asc+desc):.4%}</td><td>{len(asc)} / {fmean(asc):.4%}</td>" in page
    assert call("show", *show, *alias, "--clear-favorite")["favorite"]["cleared"]
    assert "Unknown favorite" in call("show", *show, *alias, ok=False)
    assert call("show", *show, "--factor-id", twenty["id"])["reports"] == [twenty]
    assert counts() == unchanged
    with monkeypatch.context() as guard:
        guard.setattr(etf_window, "read_window", lambda *a, **kw: pytest.fail("market reread"))
        guard.setattr(comparison, "_calculate", lambda *a, **kw: pytest.fail("factor recomputed"))
        assert app.execute(root, "other", etf_workspace=workspace, compare=True, show=True, horizons=[1, 5]) == whole
