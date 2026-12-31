"""Use the real strategy callback, accounts and admission checks with synthetic evidence."""
import json
from decimal import Decimal

import pytest
from test_rebuild_etf_window import typed_window

from prajna import app, etf_window, stock_window
from prajna.contracts import MonthlyEqualWeightBenchmark

DAYS = [f"2025-01-{i:02d}" for i in (3, 6, 7, 8, 9, 10, 13)]
S = "510300"


@pytest.mark.isolation
@pytest.mark.parametrize("late", [True, False])
def test_standard_etf_terms_and_clock(tmp_path, monkeypatch, late):
    window = typed_window(tmp_path, DAYS)
    symbols = window["symbols"]
    package = tmp_path / "PrajnaStrategies" / "distribution"
    package.mkdir(parents=True)
    manifest = dict(strategy_id=package.name, market="cn_etf", data_requirements=[
        dict(universe=symbols, market="cn_etf", data_kinds=["bars", "status"],
             frequency="1d", price_basis="unadjusted", history_range="auto")],
        warmup_sessions=1, history_requirements={"bars": 1},
        benchmark=MonthlyEqualWeightBenchmark(constituents=symbols).to_json(),
        execution_policy="actual-open-lot-v1", plugin_entrypoint="decision:decide",
        schedule_policy={}, parameter_schema=dict(type="object", properties={}))
    (package / "manifest.yaml").write_text(json.dumps(manifest))
    (package / "decision.py").write_text("""from prajna.contracts import TargetAllocationIntent
def decide(context, state, params):
    return TargetAllocationIntent(weights={'CASH' if state else '510300': 1.0}), {"held": True}
""")
    account = dict(lot=100, cash="2200", min_commission="2", fee_rate="0", sell_tax_rate="0")
    study = dict(strategy=package.name, period=1, pricing="standard", time_basis="point_in_time", account=account)
    window.path.write_text(json.dumps(dict(window, study=study, stock_terms="a"*64, evidence="b"*64,
                                           warmup=DAYS[:1], development=DAYS[1:])))
    read = etf_window.read_window

    def projected(*args, **kwargs):
        data = read(*args, **kwargs)
        for row in data["observations"]:
            row["available_at"] = row["session"] + ("T15:02:00+08:00" if late else "T15:01:00+08:00")
        return data

    def economics(root, bound, pool, days, *, limits, notices, forward, check, as_of):
        day, = days
        assert check() and forward and limits != notices and pool == symbols
        assert as_of.strftime("%H:%M") == ("09:30" if limits else "15:31")
        if limits:
            return {(s, day): dict(lower=9, upper=10.125 if day == DAYS[2] else 11, evidence="band")
                    for s in pool}, []
        event = dict(symbol=S, record_date=DAYS[3], ex_date=DAYS[4], pay_date=DAYS[5],
                     amount_unit="per_10_shares", amount=2, stage="implementation", event_id="cash",
                     source_role="issuer_announcement", available_at=DAYS[3]+"T12:00:00+08:00")
        facts = [event] if day >= DAYS[3] else []
        if day == DAYS[6]:
            facts.append(dict(event, amount=3, stage="correction", available_at=day+"T12:00:00+08:00"))
        return {}, facts

    monkeypatch.setattr(etf_window, "read_window", projected)
    monkeypatch.setattr(stock_window, "read_terms", economics)
    monkeypatch.setattr(etf_window, "read_terms", economics, raising=False)
    root = tmp_path.parent / (tmp_path.name + "-account")
    if late:
        with pytest.raises(PermissionError, match="Late ETF"):
            app.execute(root, "other", etf_workspace=tmp_path)
        return
    result = app.execute(root, "other", etf_workspace=tmp_path)
    rows = result["rows"]
    assert rows[2]["state"]["orders"][S]["reason"] == "limit_up"
    assert rows[4]["state"]["fills"][0]["fee"] == "2.00"
    assert not rows[6]["state"]["positions"]
    for role, shares in (("state", 200), ("benchmark", 100), ("buy_hold", 100)):
        assert [Decimal(row[role]["paid"]) for row in rows[8:]] == [0, shares//5, 0, shares//10]
    assert app.execute(root, "other", etf_workspace=tmp_path, show=True) == result
