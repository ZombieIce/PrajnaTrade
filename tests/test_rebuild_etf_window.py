"""Bound offline ETF Development, with invented prices and a missing session."""
import json
from datetime import date, datetime
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from prajna import etf_window
from prajna.contracts.schema import digest
from prajna.data.column_io import PRICE_FIELDS
from prajna.data.daily_lake import PriceLake, Shard
from prajna.data.daily_parquet import file_digest, qualified
from prajna.data.price_columns import PRICE_SCHEMA, encode


def shard_for(tmp_path, days, symbol, halt):
    stamp = "2025-01-15T08:00:00+08:00"
    rows = []
    source = "archive-etf-price"
    for day in days:
        record = dict(session=date.fromisoformat(day), symbol=qualified(symbol))
        for field in PRICE_FIELDS:
            status = field == "suspended"
            unit = "flag" if status else "CNY/unit"
            row = dict(symbol=symbol, session=day, field=field, cutoff=day+"T15:31:00+08:00",
                       license=dict(scope="private_research_and_archive"), unit=unit, source="baostock-public-daily")
            if halt and day == days[-1] and not status:
                row.update(presence="missing_row", reason="missing_row")
            else:
                value = halt and day == days[-1] if status else "10.125"
                row.update(value=value, value_sha256=digest(dict(value=value, unit=unit)),
                           grade="L3", state="observed", revision=None, replaces=None,
                           reason="daily_price_exploration_assumption", restriction="discovery_exploration_only",
                           release=dict(kind="exploratory_assumption", lower=None, upper=None, precision="unknown",
                                        basis="daily_bar_after_close_for_exploration"),
                           effective_at=day+("T09:30:00+08:00" if field == "etf_open" else "T15:00:00+08:00"),
                           system=dict(received_at=stamp, queryable_observed_by=stamp))
            record.update(encode(row))
        rows.append(record)
    shard = tmp_path / f"{symbol}.parquet"
    pq.write_table(pa.Table.from_pylist(rows, schema=PRICE_SCHEMA), shard, row_group_size=1, write_statistics=False)
    at = datetime.fromisoformat(stamp)
    part = Shard(source, "other/" + symbol, qualified(symbol), tuple(map(date.fromisoformat, days)),
                 shard.stat().st_size, file_digest(shard), None, at, at, digest(days))
    return part, shard


def typed_window(tmp_path, days, *, halt=False):
    lake = PriceLake.create(tmp_path / "PrajnaData", lambda *_: True)
    symbols = ["510300"] if halt else ["510300", "510500"]
    parts = [shard_for(tmp_path, days, symbol, halt) for symbol in symbols]
    split = 1 if halt else len(days) - 2
    w = dict(data_kind="synthetic", name="other", symbols=symbols, scope="development", active=True,
             approved=parts[0][0].approved.isoformat(), expires=None, warmup=days[:split], development=days[split:],
             events=[], fields=list(PRICE_FIELDS), source="archive-etf-price", origin=digest(days),
             snapshot=lake.publish_batch(parts), objects=sorted(part.sha256 for part, _ in parts))
    path = tmp_path / ".prajna/price-windows/other.json"
    path.parent.parent.mkdir(mode=0o700)
    path.parent.mkdir(mode=0o700)
    path.write_text(json.dumps(w))
    path.chmod(0o600)
    return etf_window.load_window(tmp_path, "other")


def test_typed_snapshot_selection_and_gaps(tmp_path, monkeypatch):
    days = ["2025-01-02", "2025-01-03"]
    window = typed_window(tmp_path, days, halt=True)
    path = window.path
    read = etf_window.read_groups

    def scalar_only(*args):
        assert not any(k.endswith("_evidence") for k in args[-1])
        return read(*args)

    monkeypatch.setattr(etf_window, "read_groups", scalar_only)
    result = etf_window.read_window(tmp_path, window, before_read=lambda _: True)
    assert [r["value"] for r in result["observations"]] == [Decimal("10.125"), Decimal("10.125"), False, True]
    assert {g["field"] for g in result["gaps"]} == {"etf_open", "etf_close"}
    assert all(g["source"] == "baostock-public-daily" and g["reason"] == "missing_row" for g in result["gaps"])
    assert not result["formal_validation_eligible"] and not result["shadow_eligible"]
    for scope in (dict(days=days[::-1]), dict(symbols=["510500"])):
        with pytest.raises(PermissionError):
            etf_window.read_window(tmp_path, window, before_read=lambda _: pytest.fail("unexpected read"), **scope)
    with pytest.raises(PermissionError):
        etf_window.read_window(tmp_path, window, before_read=lambda _: path.touch())


@pytest.mark.isolation
def test_typed_strategy_parameters_and_replay_are_independent(tmp_path):
    from prajna import app
    from prajna.contracts import MonthlyEqualWeightBenchmark

    days = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]
    window = typed_window(tmp_path, days)
    symbols = window["symbols"]
    package = tmp_path / "PrajnaStrategies" / "allocation"
    package.mkdir(parents=True)
    manifest = dict(strategy_id=package.name, market="cn_etf", data_requirements=[
        dict(universe=symbols, market="cn_etf", data_kinds=["bars", "status"],
             frequency="1d", price_basis="unadjusted", history_range="auto")],
        warmup_sessions=2, history_requirements={"bars": 2},
        benchmark=MonthlyEqualWeightBenchmark(constituents=symbols).to_json(),
        execution_policy="actual-open-lot-v1", plugin_entrypoint="decision:decide",
        schedule_policy={}, parameter_schema=dict(type="object", properties={
            "share": dict(type="number", minimum=0, maximum=1, default=0.5)}))
    (package / "manifest.yaml").write_text(json.dumps(manifest))
    (package / "decision.py").write_text("""from prajna.contracts import TargetAllocationIntent
def decide(context, state, params):
    weight = params['share']
    return TargetAllocationIntent(weights={'510300': weight, 'CASH': 1-weight}), None
""")
    root = tmp_path.parent / (tmp_path.name + "-account")

    def run(**options):
        return app.execute(root, "other", strategy=package.name, etf_workspace=tmp_path, **options)

    with pytest.raises(ValueError, match="Expected a declared study"):
        run()
    study = dict(pricing="raw", strategy=package.name, account=dict(
        precision="exact", lot=100, min_commission="0", sell_tax_rate="0", units=100,
        cash="1000000", fee_rate="0.0001", slippage_bps="2"))
    window.path.write_text(json.dumps(dict(window, study=study)))
    half = run()
    full = run(parameters={"share": 1})
    assert half["data_kind"] == "synthetic"
    assert {"execution_note", "price_limits_simulated"}.isdisjoint(half)
    assert half["rows"][1]["target"] == {"510300": "0.5"}
    assert full["rows"][1]["target"] == {"510300": "1.0"}
    assert half["rows"][-1]["state"]["positions"]["510300"] < full["rows"][-1]["state"]["positions"]["510300"]
    assert run(parameters={}, show=True) == half
    assert run(parameters={"share": 1}, show=True) == full
    assert run(audit=True)["verified_sessions"] == 4
