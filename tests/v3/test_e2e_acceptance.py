"""T1 and integration. Distinguish scoring arithmetic, package admission and actual named runs."""
import json
from contextlib import closing
from datetime import date, datetime, timedelta

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from rebuild_fixture import STOCK_ACCOUNT
from test_rebuild_basic438 import prepare
from test_rebuild_stock_window import control
from test_rebuild_stock_window import sample as sample

from prajna import app, engine
from prajna.data.daily_lake import DailyLake, Shard
from prajna.data.daily_parquet import SCHEMA, file_digest
from prajna.decision import stock_target
from prajna.factor import momentum, select
from prajna.features import compare, definition

STOCK = tuple(f"00000{i}.XSHE" for i in range(1, 7))
ETF = ("510300", "510500", "511260", "512100", "513300", "518880")
MIXED = (*STOCK[:3], *ETF[:3])
DAYS = [d.isoformat() for i in range(40)
        if (d := date(2024, 1, 2) + timedelta(days=i)).weekday() < 5][:23]

# These are two synthetic, warehouse-external strategies. Both use the original
# registry protocol so the native ETF route can be exercised on its supported host.
RANK_RECIPE = """from prajna.contracts import TargetAllocationIntent

def decide(context, state, params):
    bars = context.warmup_windows['bars']
    today = context.calendar_cursors['observed_inputs']['same_session_bars']
    scores = {}
    for symbol in context.shares:
        history = [row['close'] for group in bars for row in group['rows'] if row['symbol'] == symbol]
        if len(history) != 20 or symbol not in today:
            raise ValueError('21 valid closes required')
        scores[symbol] = today[symbol]['close'] / history[0] - 1
    selected = sorted(scores, key=lambda symbol: (-scores[symbol], symbol))[:params['top']]
    return TargetAllocationIntent(weights={s: 1 / len(selected) for s in selected}), state

def score(view, params):
    symbols = list(view.universe)
    values = dict.fromkeys(symbols, 1.0)
    values[symbols[0]] = None
    case = params.get('score_case', 'valid')
    if case == 'omitted':
        del values[symbols[-1]]
    elif case == 'extra':
        values['outside'] = 1.0
    elif case == 'nan':
        values[symbols[-1]] = float('nan')
    return values
"""
CASH_RECIPE = """from prajna.contracts import TargetAllocationIntent

def decide(context, state, params):
    return TargetAllocationIntent(weights={'CASH': 1}), state
"""


@pytest.fixture(scope="module")
def packages(tmp_path_factory):
    workspace = tmp_path_factory.mktemp("e2e") / "prices"
    prepare(workspace, list(ETF), DAYS, RANK_RECIPE,
            params={"top": dict(type="integer", enum=[3, 5], default=3),
                    "score_case": dict(type="string", enum=["valid", "omitted", "extra", "nan"])})
    first = workspace / "PrajnaStrategies" / "basic"
    declaration = json.loads((first / "manifest.yaml").read_text())
    declaration.update(warmup_sessions=20, history_requirements={"bars": 20})
    (first / "manifest.yaml").write_text(json.dumps(declaration))
    second = first.with_name("reserve")
    second.mkdir()
    (second / "manifest.yaml").write_text(json.dumps(dict(declaration, strategy_id=second.name)))
    (second / "decision.py").write_text(CASH_RECIPE)
    window = workspace / ".prajna/price-windows/basic_window.json"
    body = json.loads(window.read_text())
    window.write_text(json.dumps(dict(body, warmup=DAYS[:20], development=DAYS[20:])))
    return workspace


@pytest.fixture(scope="module")
def stock_market(tmp_path_factory):
    workspace = tmp_path_factory.mktemp("stock-window")
    dates = tuple(map(date.fromisoformat, DAYS))
    lake = DailyLake.create(workspace / "PrajnaData", lambda *_: True)
    stamp = datetime.fromisoformat(DAYS[-1] + "T16:00:00+08:00")
    source, origin = "quark-stock-1d", "a" * 64
    parts = []
    for symbol in STOCK:
        path = workspace / f"{symbol}.parquet"
        rows = [dict(symbol=symbol, session=day, open_e4=100000, high_e4=100000, low_e4=100000,
                     close_e4=100000, volume=200, amount_e4=20000000) for day in dates]
        pq.write_table(pa.Table.from_pylist(rows, schema=SCHEMA), path, row_group_size=1, write_statistics=False)
        parts.append((Shard(source, symbol, symbol, dates, path.stat().st_size, file_digest(path),
                            stamp, stamp, stamp, origin), path))
    snapshot = lake.publish_batch(parts)
    declared = control(workspace, study=dict(account=STOCK_ACCOUNT, period=20, pricing="raw"),
                       name="basic_window", source=source, fields=["open_e4", "close_e4", "volume"],
                       scope="development", active=True, data_kind="synthetic", approved=stamp.isoformat(),
                       expires=None, symbols=list(STOCK), warmup=DAYS[:20], development=DAYS[20:],
                       sources={"2024": dict(origin=origin, received=stamp.isoformat(), approved=stamp.isoformat())},
                       snapshot=snapshot, objects=sorted(shard.sha256 for shard, _ in parts))
    declared.rename(declared.with_name("basic_window.json"))
    return workspace


def isolate_owner(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(tmp_path_factory.mktemp("owner")))


@pytest.mark.parametrize("pool", [STOCK, ETF, MIXED], ids=["stock", "etf", "mixed"])
def test_twenty_day_score_ties_and_reranking_on_the_actual_pool(pool):
    # Ties at the Top 3/5 cutoff, introduced in descending code order.
    histories = {s: [100] * 20 + [104 if s == pool[-1] else 101] for s in reversed(pool)}
    ranking = momentum(histories, period=20)
    assert list(ranking) == [pool[-1], *sorted(pool[:-1])]
    assert ranking[pool[-1]] == pytest.approx(.04)
    subset = {s: h for s, h in histories.items() if s != pool[-1]}
    assert list(momentum(subset, period=20)) == sorted(subset)
    for invalid in ([100] * 20, [100] * 19 + [None, 101]):
        with pytest.raises(ValueError, match=pool[0]):
            momentum(histories | {pool[0]: invalid}, period=20)


def test_negative_signal_is_reported_even_when_stock_recipe_goes_to_cash():
    scores = momentum({"A": [100] * 20 + [90]}, period=20)
    assert scores["A"] == pytest.approx(-.1)
    assert stock_target(scores, select(scores)) == {}


def test_descriptive_labels_use_exact_endpoints_and_separate_maturity():
    real_days = DAYS[:6]
    closes = [10, 11, 12, 15, None, 18]
    panel = {"S": dict(fields={"close": closes}, available_at={
        "close": [day + "T15:01:00+08:00" if c is not None else None
                  for day, c in zip(real_days, closes, strict=True)]})}
    report, = compare([definition("momentum", 1)], real_days, panel, start=real_days[2], horizons=[1, 3])
    one, three = report["horizons"]
    assert [(h["sessions"], h["count"], h["unavailable"], h["immature"]) for h in (one, three)] == [
        (1, 1, 2, 1), (3, 1, 0, 3)]
    for summary, change in ((one, .25), (three, .5)):
        assert summary["mean_return"] == pytest.approx(change)
        assert summary["mean_product"] == pytest.approx((12 / 11 - 1) * change)
        assert report["outcomes"][str(summary["sessions"])] == [change, None, None, None]


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_named_signal_compare_rejects_bad_horizons_before_use_and_does_not_open_positions(
        sample, tmp_path, tmp_path_factory, monkeypatch):
    isolate_owner(tmp_path_factory, monkeypatch)
    control(tmp_path, data_kind="synthetic")
    root = tmp_path_factory.mktemp("comparison") / "report"
    options = dict(workspace=tmp_path, period=1, compare=True)
    def accounting_is_forbidden(*args, **kwargs):
        pytest.fail("pure comparison attempted to initialize a trading account")
    monkeypatch.setattr(engine, "initial", accounting_is_forbidden)
    for invalid in ([1, 1], [0], [-1], [True], list(range(1, 66))):
        with pytest.raises(ValueError, match="distinct positive session horizons"):
            app.execute(root, "three", horizons=invalid, **options)
        with closing(app._open(root)) as db:
            for table in ("owner.usage", "owner.requests", "main.runs", "main.phases"):
                assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)
    report = app.execute(root, "three", horizons=[1, 2], **options)
    assert [h["sessions"] for h in report["reports"][0]["horizons"]] == [1, 2]
    with closing(app._open(root)) as db:
        assert db.execute("SELECT COUNT(*) FROM runs WHERE checkpoint IS NOT NULL").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM phases").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM factor_reports").fetchone()[0] > 0


def test_two_external_packages_admitted_by_name(packages, tmp_path, tmp_path_factory, monkeypatch):
    isolate_owner(tmp_path_factory, monkeypatch)
    for name in ("basic", "reserve"):
        preview = app.execute(tmp_path / "report", "basic_window", etf_workspace=packages,
                              strategy=name, parameters={"top": 5}, preview=True)
        assert (preview["strategy"], preview["parameters"]) == (name, {"top": 5})
        assert (preview["warmup"], preview["development"]) == (DAYS[:20], DAYS[20:])


def test_pure_score_dispatch_validates_every_member_before_reporting(packages, tmp_path, tmp_path_factory, monkeypatch):
    isolate_owner(tmp_path_factory, monkeypatch)
    options = dict(etf_workspace=packages, compare=True, horizons=[1, 2])
    root = tmp_path / "scores"

    # Require a working positive control. A selector failure must never prove
    # the callback, its output validation, or its account-free operation.
    report = app.execute(root, "basic_window", strategy="basic", parameters={"score_case": "valid"}, **options)
    summary, = report["reports"]
    assert {r["symbol"] for r in summary["rows"]} == set(ETF)
    assert all(r["value"] is None if r["symbol"] == ETF[0] else r["value"] == 1 for r in summary["rows"])
    assert [h["sessions"] for h in summary["horizons"]] == [1, 2]
    for invalid in ("extra", "omitted", "nan"):
        with pytest.raises(ValueError):
            app.execute(root, "basic_window", strategy="basic", parameters={"score_case": invalid}, **options)
    with pytest.raises(ValueError):
        app.execute(root, "basic_window", strategy="reserve", **options)
    with closing(app._open(root)) as db:
        assert db.execute("SELECT COUNT(*) FROM phases").fetchone() == (0,)


@pytest.mark.isolation
@pytest.mark.parametrize("name,top,expected", [
    ("basic", 3, ETF[:3]), ("basic", 5, ETF[:5]), ("reserve", 5, ()),
], ids=["top3", "top5", "second-package"])
def test_named_etf_package_runs_and_rereads(packages, name, top, expected, tmp_path, tmp_path_factory, monkeypatch):
    isolate_owner(tmp_path_factory, monkeypatch)
    # All fixture prices are 40, so canonical code breaks every tie.
    options = dict(etf_workspace=packages, strategy=name, parameters={"top": top})
    result = app.execute(tmp_path / "runs", "basic_window", **options)
    assert app.execute(tmp_path / "runs", "basic_window", show=True, **options) == result
    first_close = result["rows"][1]
    assert sorted(first_close["target"]) == list(expected)
    for weight in first_close["target"].values():
        assert float(weight) == pytest.approx(1 / top)
    assert sorted(result["rows"][2]["state"]["positions"]) == list(expected)


def declare_pool(package_root, prototype, requirements, benchmark):
    """Use the same synthetic source bytes, with grants matching the requested members."""
    from prajna.registry.packages import load_package

    path = package_root / "basic"
    path.mkdir(parents=True)
    manifest = json.loads((prototype / "manifest.yaml").read_text())
    template, = manifest["data_requirements"]
    manifest.update(market=requirements[0][0], benchmark=benchmark, data_requirements=[
        dict(template, market=market, universe=list(symbols)) for market, symbols in requirements])
    (path / "manifest.yaml").write_text(json.dumps(manifest))
    (path / "decision.py").write_bytes((prototype / "decision.py").read_bytes())
    return load_package(path)


@pytest.mark.parametrize("top", [3, 5])
def test_same_recipe_on_admitted_stock_pool(packages, stock_market, top, tmp_path, tmp_path_factory, monkeypatch):
    isolate_owner(tmp_path_factory, monkeypatch)
    package_root = tmp_path / "packages"
    loaded = declare_pool(package_root, packages / "PrajnaStrategies/basic",
                          [("cn_a_share_main_board", STOCK)], STOCK[0])
    assert set(loaded.manifest.data_requirements[0].universe) == set(STOCK)
    monkeypatch.setenv("PRAJNA_STRATEGIES_DIR", str(package_root))
    result = app.execute(tmp_path / "report", "basic_window", workspace=stock_market,
                         strategy="basic", symbols=list(STOCK), period=20, parameters={"top": top})
    assert set(result["rows"][1]["target"]) == set(sorted(STOCK)[:top])


@pytest.mark.parametrize("top", [3, 5])
def test_mixed_recipe_admission_preserves_both_market_requirements(packages, stock_market, top, tmp_path):
    # Both synthetic windows exist and grant the selected symbols. Admission of the same source
    # is the first missing boundary. A subsequent mixed run needs a unified named-window entry.
    stock = json.loads((stock_market / ".prajna/stock-windows/basic_window.json").read_text())
    etf = json.loads((packages / ".prajna/price-windows/basic_window.json").read_text())
    assert set(STOCK[:3]) <= set(stock["symbols"]) and set(ETF[:3]) <= set(etf["symbols"])
    loaded = declare_pool(tmp_path / "packages", packages / "PrajnaStrategies/basic",
                          [("cn_a_share_main_board", STOCK[:3]), ("cn_etf", ETF[:3])], STOCK[0])
    assert {s for req in loaded.manifest.data_requirements for s in req.universe} == set(MIXED)
    assert loaded.normalized_parameters({"top": top})["top"] == top
