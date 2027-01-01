"""Bound synthetic regressions for #438, not actual strategy or market evidence."""
import ast
import json
import subprocess
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prajna.contracts import MonthlyEqualWeightBenchmark
from prajna.contracts.schema import digest
from prajna.data.column_io import PRICE_FIELDS
from prajna.data.daily_lake import PriceLake, Shard
from prajna.data.daily_parquet import file_digest, qualified
from prajna.data.etf_events import share_events
from prajna.data.price_columns import PRICE_SCHEMA, encode

SYMBOL = "512100"
OTHER = "510300"
DAYS = ["2022-08-29", "2022-08-30", "2022-08-31", "2022-09-01", "2022-09-02",
        "2022-09-05", "2022-09-06", "2022-09-07"]


def cap_source():
    # Migrate the original #415 pure algorithm, not its retired ERC/template import.
    path = Path(__file__).resolve().parents[1] / "examples/strategies/external_etf_blend/decision.py"
    source = path.read_text()
    function, = [node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == "capped"]
    return "from math import fsum, isclose, isfinite\n\n" + ast.get_source_segment(source, function) + "\n"


@pytest.mark.parametrize("raw, expected", [
    ([.2] * 5, [.2] * 5),
    ([.5, .3, .2, 0, 0], [.4, .36, .24, 0, 0]),
    ([.8, .1, .05, .03, .02], [.4, .3, .15, .09, .06]),
    ([.7, .25, .03, .01, .01], [.4, .4, .12, .04, .04]),
])
def test_external_weight_cap(raw, expected):
    namespace = {}
    exec(cap_source(), namespace)
    capped = namespace["capped"]
    out = capped(raw, .4)
    assert out == pytest.approx(expected)
    assert capped(raw, .4) == out
    assert sum(out) == pytest.approx(1) and max(out) <= .4


@pytest.mark.parametrize("raw", [[.5, .5], [.6, .4, 0, 0, 0], [float("nan"), .3, .3, .4], [.4, .4, .4]])
def test_external_weight_cap_refuses_infeasible_inputs(raw):
    namespace = {}
    exec(cap_source(), namespace)
    with pytest.raises(ValueError, match="infeasible"):
        namespace["capped"](raw, .4)


def prepare(workspace, symbols, days, strategy, *, event=False, params=None):
    workspace.mkdir()
    stamp = datetime.fromisoformat("2025-01-15T08:00:00+08:00")
    source = "archive-etf-price"
    lake = PriceLake.create(workspace / "PrajnaData", lambda *_: True)
    parts = []
    for symbol in symbols:
        rows = []
        for day in days:
            halt = event and symbol == SYMBOL and day in (DAYS[4], DAYS[5])
            price = "40" if day < DAYS[4] else "110"
            if not event or symbol != SYMBOL:
                price = "40"
            record = dict(session=date.fromisoformat(day), symbol=qualified(symbol))
            for field in PRICE_FIELDS:
                status = field == "suspended"
                unit = "flag" if status else "CNY/unit"
                row = dict(symbol=symbol, session=day, field=field, cutoff=day+"T15:31:00+08:00",
                           license=dict(scope="private_research_and_archive"), unit=unit, source="baostock-public-daily")
                if halt and not status:
                    row.update(presence="missing_row", reason="missing_row")
                else:
                    value = halt if status else price
                    row.update(value=value, value_sha256=digest(dict(value=value, unit=unit)),
                               grade="L3", state="observed", revision=None, replaces=None,
                               reason="daily_price_exploration_assumption", restriction="discovery_exploration_only",
                               release=dict(kind="exploratory_assumption", lower=None, upper=None, precision="unknown",
                                            basis="daily_bar_after_close_for_exploration"),
                               effective_at=day+("T09:30:00+08:00" if field == "etf_open" else "T15:00:00+08:00"),
                               system=dict(received_at=stamp.isoformat(), queryable_observed_by=stamp.isoformat()))
                record.update(encode(row))
            rows.append(record)
        shard = workspace / f"{symbol}.parquet"
        pq.write_table(pa.Table.from_pylist(rows, schema=PRICE_SCHEMA), shard, row_group_size=1, write_statistics=False)
        parts.append((Shard(source, "other/"+symbol, qualified(symbol), tuple(map(date.fromisoformat, days)),
                            shard.stat().st_size, file_digest(shard), None, stamp, stamp, digest(days)), shard))
    package = workspace / "PrajnaStrategies" / "basic"
    package.mkdir(parents=True)
    manifest = dict(strategy_id=package.name, market="cn_etf", data_requirements=[
        dict(universe=symbols, market="cn_etf", data_kinds=["bars", "status"], frequency="1d",
             price_basis="unadjusted", history_range="auto")],
        warmup_sessions=2, history_requirements={"bars": 2},
        benchmark=MonthlyEqualWeightBenchmark(constituents=symbols).to_json(), execution_policy="actual-open-lot-v1",
        plugin_entrypoint="decision:decide", schedule_policy={},
        parameter_schema=dict(type="object", properties=params or {}))
    (package / "manifest.yaml").write_text(json.dumps(manifest))
    (package / "decision.py").write_text(strategy)
    w = dict(data_kind="synthetic", name="basic_window", symbols=symbols, scope="development", active=True,
             approved=stamp.isoformat(), expires=None, warmup=days[:2], development=days[2:],
             events=share_events(symbols, days, data_kind="real") if event else [], fields=list(PRICE_FIELDS),
             source=source, origin=digest(days), snapshot=lake.publish_batch(parts),
             objects=sorted(part.sha256 for part, _ in parts), study=dict(strategy=package.name, pricing="raw",
             account=dict(cash="400000", lot=100, precision="exact", fee_rate="0", min_commission="0",
                          sell_tax_rate="0", slippage_bps="0")))
    path = workspace / ".prajna/price-windows/basic_window.json"
    path.parent.parent.mkdir(mode=0o700)
    path.parent.mkdir(mode=0o700)
    path.write_text(json.dumps(w))
    path.chmod(0o600)


def cli(tmp_path, installed_cli_environment):
    command, env = installed_cli_environment

    def invoke(root, workspace, operation, *args, fault=False):
        if fault:
            # Simulate a process failure at the next phase after a committed open.
            # Resume through the real CLI; no production stop hook or substitute ledger.
            script = """from pathlib import Path
import sys
from prajna import app
books = app.books
def fail(prior, opening, day, phase, *args, **kwargs):
    if day == sys.argv[3] and phase == 'close':
        raise RuntimeError('synthetic interruption after committed opening')
    return books(prior, opening, day, phase, *args, **kwargs)
app.books = fail
app.execute(Path(sys.argv[1]), 'basic_window', etf_workspace=Path(sys.argv[2]))
"""
            result = subprocess.run([command.with_name("python"), "-IB", "-c", script, root, workspace, DAYS[4]],
                                    cwd=tmp_path, env=env, timeout=60, capture_output=True, text=True)
            assert result.returncode != 0 and "synthetic interruption after committed opening" in result.stderr
            return None
        result = subprocess.run([command, "--root", root, operation, "basic_window", "--etf-workspace", workspace,
                                 *args], cwd=tmp_path, env=env, timeout=60, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr or result.stdout
        return json.loads(result.stdout)
    return invoke


@pytest.mark.isolation
def test_installed_external_cap_named_variant(tmp_path, installed_cli_environment):
    symbols = ["510300", "510500", "511260", "513300", "518880"]
    workspace = tmp_path / "work"
    strategy = cap_source() + '''\nfrom prajna.contracts import TargetAllocationIntent

def decide(context, state, params):
    if state:
        return TargetAllocationIntent(), state
    raw = [.7, .25, .03, .01, .01]
    try:
        weights = capped(raw, params["cap"])
    except ValueError as exc:
        return TargetAllocationIntent(), {"allocation_error": str(exc)}
    return TargetAllocationIntent(weights=dict(zip(sorted(context.shares), weights, strict=True))), {"weights": weights}
'''
    prepare(workspace, symbols, DAYS[:5], strategy, params=dict(cap=dict(type="number", default=.4)))
    invoke = cli(tmp_path, installed_cli_environment)
    root = tmp_path / "account"
    first = invoke(root, workspace, "run")
    other = invoke(root, workspace, "run", "--parameters", '{"cap": 0.6}')
    expected = [.4, .4, .12, .04, .04]
    assert list(map(float, first["rows"][1]["target"].values())) == pytest.approx(expected)
    assert list(map(float, other["rows"][1]["target"].values())) == pytest.approx([.6, 1/3, .04, 1/75, 1/75])
    assert first != other and first["data_kind"] == other["data_kind"] == "synthetic"
    assert invoke(root, workspace, "show") == first
    assert invoke(root, workspace, "show", "--parameters", '{"cap": 0.6}') == other
    assert invoke(root, workspace, "audit")["verified_phases"] == len(first["rows"])
    rejected = invoke(root, workspace, "run", "--parameters", '{"cap": 0.1}')
    assert not rejected["complete"]
    assert all(not row["state"]["fills"] for row in rejected["rows"])
    assert rejected["rows"][1]["decision"]["allocation_error"] == "invalid_model"


@pytest.mark.isolation
def test_installed_conversion_pending_risk_window_and_restart(tmp_path, installed_cli_environment):
    workspace = tmp_path / "work"
    strategy = '''from prajna.contracts import TargetAllocationIntent

def decide(context, state, params):
    obs = context.calendar_cursors["observed_inputs"]
    samples = [*obs["valuation_history"], {"session": context.signal_date, "marks": obs["same_session_valuations"]}]
    risk = [(r["session"], r["marks"]["512100"]["price"], r["marks"]["512100"]["basis"]) for r in samples]
    target = {"512100": 1} if not state else {"CASH": 1} if context.signal_date == "2022-09-01" else None
    return TargetAllocationIntent(weights=target), {"risk": risk}
'''
    prepare(workspace, [OTHER, SYMBOL], DAYS, strategy, event=True)
    invoke = cli(tmp_path, installed_cli_environment)
    full = invoke(tmp_path / "full", workspace, "run")
    resumed_root = tmp_path / "resumed"
    invoke(resumed_root, workspace, "run", fault=True)
    partial = invoke(resumed_root, workspace, "show")
    assert partial["rows"] == full["rows"][:5]
    assert invoke(resumed_root, workspace, "show") == partial
    resumed = invoke(resumed_root, workspace, "run")
    assert resumed["rows"] == full["rows"]
    assert invoke(resumed_root, workspace, "show") == resumed
    assert invoke(resumed_root, workspace, "audit")["verified_phases"] == len(resumed["rows"])
    rows = resumed["rows"]
    for role, previous, converted in (("state", 10000, 3656), ("benchmark", 5000, 1828), ("buy_hold", 5000, 1828)):
        assert rows[3][role]["positions"][SYMBOL] == previous
        for row in rows[4:8]:
            book = row[role]
            assert book["positions"][SYMBOL] == converted
            assert sum(n for _, n in book["lots"][SYMBOL]) == converted
            assert not book["fills"] and Decimal(book["nav"]) == 400000
            assert Decimal(book["carried"][SYMBOL]) == 40*previous
        assert Decimal(rows[8][role]["nav"]) == 400000-40*previous+110*converted
    assert rows[4]["state"]["orders"][SYMBOL]["reason"] == "suspended"
    assert rows[4]["state"]["remaining"][SYMBOL] == -3656
    assert rows[8]["state"]["fills"][0]["quantity"] == -3656
    assert SYMBOL not in rows[8]["state"]["positions"]
    before = rows[3]["decision"]["strategy_state"]["risk"]
    assert [r[1] for r in before] == [40, 40, 40]
    risk = rows[9]["decision"]["strategy_state"]["risk"]
    assert [r[0] for r in risk] == DAYS[4:7]
    assert [r[1] for r in risk] == pytest.approx([40/.36555, 40/.36555, 110])
    assert [r[2] for r in risk] == ["carried_forward_prior_close"] * 2 + ["observed_close"]
