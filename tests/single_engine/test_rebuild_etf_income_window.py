"""Named ETF personal income from invented offline receipts, through the public CLI."""
import json
import os
import sqlite3
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

import prajna
from prajna.contracts import MonthlyEqualWeightBenchmark
from prajna.contracts.schema import digest
from prajna.data.daily_lake import file_digest

DAYS = ["2025-01-" + day for day in ("03", "06", "07", "08", "09", "10", "13")]
ETF = "510300"
POOL = [ETF, "510500"]


def intake(root, *, unknown=False, zero=False, archive=False, pricing="standard", bands=True):
    if archive:
        from test_rebuild_etf_window import typed_window

        window = typed_window(root, DAYS)
    owner = root / ".prajna"
    owner.mkdir(mode=0o700, exist_ok=True)
    inbox = owner / "intake"
    inbox.mkdir(mode=0o700)
    stamp = "2025-01-15T16:00:00+08:00"
    deliveries = []
    packets = []
    for symbol in POOL:
        packet = inbox / f"{symbol}.json"
        packet.write_text(json.dumps({"code": 0, "data": {"sh"+symbol: {"day": [
            [d, "10", "10", "10", "10", "12"] for d in DAYS]}}}))
        collected = dict(symbol=symbol, days=DAYS, received=stamp, approved=stamp)
        deliveries += [dict(kind="tencent", path=packet.name, sha256=file_digest(packet), **collected),
                       dict(kind="status", suspended=[False]*len(DAYS), evidence="c"*64, **collected)]
        packets.append(packet)
    fact = dict(symbol=ETF, source_role="issuer_announcement", source="synthetic-issuer",
                security_class="listed_etf", currency="CNY", event_id="synthetic-a",
                implementation_reference="synthetic-a-implementation", stage="implementation",
                date=DAYS[3], available_at=DAYS[3]+"T12:00:00+08:00", collected_at=stamp,
                availability_evidence="a"*64, record_date=DAYS[3], ex_date=DAYS[4],
                pay_date=DAYS[5], amount_unit="per_10_shares", amount=2)
    amendment = dict(fact, stage="correction", amount=3, date=DAYS[6],
                     available_at=DAYS[6]+"T12:00:00+08:00", availability_evidence="b"*64)
    terms = dict(evidence="e"*64, limits={s: [(9, 11)]*len(DAYS) for s in POOL},
                 facts=[] if zero or unknown else [fact, amendment])
    if not bands:
        terms.pop("limits")
        terms.pop("evidence")
    if not unknown:
        terms["coverage"] = {s: "d"*64 for s in POOL}
    package = root / "PrajnaStrategies" / "distribution"
    package.mkdir(parents=True)
    manifest = dict(strategy_id=package.name, market="cn_etf", data_requirements=[
        dict(universe=POOL, market="cn_etf", data_kinds=["bars", "status"], frequency="1d",
             price_basis="unadjusted", history_range="auto")], warmup_sessions=1,
        history_requirements={"bars": 1},
        benchmark=MonthlyEqualWeightBenchmark(constituents=POOL).to_json(),
        execution_policy="actual-open-lot-v1", plugin_entrypoint="decision:decide",
        schedule_policy={}, parameter_schema=dict(type="object", properties={}))
    (package / "manifest.yaml").write_text(json.dumps(manifest))
    (package / "decision.py").write_text("""from prajna.contracts import TargetAllocationIntent
def decide(context, state, params):
    i = 0 if state is None else state['i']
    return TargetAllocationIntent(weights={'510300' if i < 2 else 'CASH': 1.0}), {'i': i+1}
""")
    study = dict(strategy=package.name, period=1, pricing=pricing, time_basis="historical_replay",
                 account=dict(lot=100, cash="2200", min_commission="2", fee_rate="0", sell_tax_rate="0"))
    plan = dict(name="cash", active=True, etf=True, terms=terms, deliveries=deliveries,
                admission=dict(symbols=POOL, warmup=DAYS[:1], development=DAYS[1:],
                               data_kind="synthetic", approved=stamp, study=study))
    if archive:
        from prajna.data.daily_lake import DailyLake
        from prajna.data.stock_terms import publish

        lake = DailyLake(root / "PrajnaData", lambda *_: True)
        sessions = tuple(map(date.fromisoformat, DAYS))
        limits = {(s, d): (9, 11) for s in POOL for d in sessions} if bands else None
        with lake.writer():
            receipt = publish(lake, POOL, sessions, terms.get("coverage"), terms["facts"],
                              lambda *_: True, limits=limits, evidence=terms.get("evidence"))
        declaration = dict(window, name="cash", warmup=DAYS[:1], development=DAYS[1:],
                           study=study, stock_terms=receipt["id"], snapshot=receipt["snapshot"],
                           evidence=terms.get("evidence"))
        path = window.path.with_name("cash.json")
        path.touch(mode=0o600)
        path.write_text(json.dumps(declaration))
        return packets
    path = inbox / "cash.json"
    path.touch(mode=0o600)
    path.write_text(json.dumps(plan))
    return packets


def run(root, operation, *args, name="cash", legacy_profile=False):
    bootstrap = ""
    if legacy_profile:
        bootstrap = """import json
from prajna.registry import runner
profile = runner._profile
def escaped(stage, compute):
    return profile(stage, compute).replace(json.dumps(str(stage), ensure_ascii=False), json.dumps(str(stage)))
runner._profile = escaped
"""
    return subprocess.run(
        [sys.executable, "-c", bootstrap + "from prajna.app import main; main()", "--root", str(root.with_name(root.name + "-accounts")),
         operation, name, "--etf-workspace", str(root), *args],
        env=dict(os.environ, PYTHONPATH=str(Path(prajna.__file__).resolve().parents[1])),
        text=True, capture_output=True, timeout=120, check=False)


@pytest.mark.isolation
@pytest.mark.parametrize("case", ["positive", "zero", "unknown"])
def test_named_etf_cash_from_data_to_three_accounts(tmp_path, case):
    packets = intake(tmp_path, zero=case == "zero", unknown=case == "unknown")
    first = run(tmp_path, "run")
    if case == "unknown":
        assert first.returncode != 0 and "Missing reviewed terms" in first.stderr, first.stderr
        return
    assert first.returncode == 0, first.stderr
    result = json.loads(first.stdout)
    assert result["complete"] and result["pricing"] == "standard" and result["data_kind"] == "synthetic"
    assert {"execution_note", "price_limits_simulated"}.isdisjoint(result)
    rows = result["rows"]
    for role in ("state", "benchmark", "buy_hold"):
        qty = rows[5][role]["positions"][ETF]
        assert qty > 0
        amounts = [Decimal(r[role]["paid"]) for r in rows]
        scale = 1 if case == "positive" else 0
        if scale:
            assert Decimal(rows[5][role]["locked"][0]["quantity"]) == qty
            assert Decimal(rows[6][role]["receivables"][0]["amount"]) == qty * Decimal("0.2")
            assert not rows[9][role]["receivables"]
        assert amounts == [0]*9 + [qty * Decimal("0.2") * scale, 0, qty * Decimal("0.1") * scale]
    assert not rows[7]["state"]["positions"]
    for packet in packets:
        packet.unlink()  # No repeated source collection or price preparation for a frozen name.
    for command in ("show", "run"):
        again = run(tmp_path, command)
        assert again.returncode == 0, again.stderr
        assert again.stdout == first.stdout
    if case == "positive":
        short = run(tmp_path, "run", "--start", DAYS[4])
        assert short.returncode == 0, short.stderr
        short_rows = json.loads(short.stdout)["rows"]
        assert all(Decimal(row[role]["paid"]) == 0 for row in short_rows
                   for role in ("state", "benchmark", "buy_hold"))
        again = run(tmp_path, "show", "--start", DAYS[4])
        assert again.returncode == 0 and again.stdout == short.stdout, again.stderr
        denied = run(tmp_path, "run", "--mode", "validation")
        assert denied.returncode != 0 and "Wrong window purpose" in denied.stderr, denied.stderr


@pytest.mark.isolation
@pytest.mark.parametrize("archive", [True, False])
def test_named_etf_income_trial_is_explicit_and_not_strict(tmp_path, archive):
    intake(tmp_path, archive=archive, pricing="income_trial", bands=False)
    first = run(tmp_path, "run")
    assert first.returncode == 0, first.stderr
    report = json.loads(first.stdout)
    assert report["complete"] and report["pricing"] == "income_trial"
    assert report["price_limits_simulated"] is False and report["time_basis"] == "historical_replay"
    assert report["execution_note"] == ("研究含息试算：全部计分日开盘均未模拟涨跌停限制；"
                                        "策略、月度等权、买入持有三账的模拟成交、份额、权益、现金及净值"
                                        "均受该假设影响，不能据此证明实际可成交。")
    rows = report["rows"]
    for role in ("state", "benchmark", "buy_hold"):
        qty = rows[5][role]["positions"][ETF]
        assert qty > 0
        assert Decimal(rows[6][role]["receivables"][0]["amount"]) == qty * Decimal("0.2")
        assert Decimal(rows[9][role]["paid"]) == qty * Decimal("0.2")
        assert Decimal(rows[11][role]["paid"]) == qty * Decimal("0.1")
    assert not rows[7]["state"]["positions"]
    for role in ("state", "benchmark", "buy_hold"):
        events = [e for e in report["dividend_journal"] if e["account"] == role]
        assert [e["stage"] for e in events] == ["locked", "receivables", "settled_claims", "settled_claims"]
        assert [e["correction"] for e in events] == [False, False, False, True]
        qty = Decimal(events[0]["quantity"])
        assert [Decimal(e["simulated_payment"]) for e in events] == [0, 0, qty * Decimal(".2"), qty * Decimal(".1")]
        for event, index in zip(events, (5, 6, 9, 11), strict=True):
            assert event["day"] == rows[index]["day"] and event["phase"] == rows[index]["phase"]
            assert event["symbol"] == ETF and Decimal(event["quantity"]) == qty
            assert event["event_id"] == "synthetic-a" and event["cash"] == rows[index][role]["cash"]
            assert event["record_date"] == rows[5]["day"]
            assert (event["nav"], event["previous_nav"]) == (rows[index][role]["nav"], rows[index-1][role]["nav"])
    preview = run(tmp_path, "preview")
    assert preview.returncode == 0, preview.stderr
    assert json.loads(preview.stdout)["execution_note"] == report["execution_note"]
    path = tmp_path / ".prajna/price-windows/cash.json"
    declaration = json.loads(path.read_text())
    strict = path.with_name("strict.json")
    strict.touch(mode=0o600)
    declaration.update(name="strict", study=dict(declaration["study"], pricing="standard"))
    if "intake" in declaration:
        plan = json.loads((tmp_path / ".prajna/intake/cash.json").read_text())
        plan.update(name="strict")
        plan["admission"]["study"] = declaration["study"]
        control = tmp_path / ".prajna/intake/strict.json"
        control.touch(mode=0o600)
        control.write_text(json.dumps(plan))
        declaration["intake"] = digest(plan)
    strict.write_text(json.dumps(declaration))
    for command in ("show", "run"):
        denied = run(tmp_path, command, name="strict")
        assert denied.returncode != 0 and "reviewed bands" in denied.stderr
    assert run(tmp_path, "run", "--mode", "validation").returncode != 0
    assert run(tmp_path, "run", "--mode", "shadow").returncode != 0
    # Removing all stored market and term payloads proves ordinary viewing is
    # independent of the input bodies, and no second decision is computed.
    for file in (tmp_path / "PrajnaData").rglob("*.parquet"):
        file.rename(file.with_suffix(".offline"))
    again = run(tmp_path, "show")
    assert again.returncode == 0 and again.stdout == first.stdout, again.stderr


@pytest.mark.isolation
def test_named_etf_archive_strict_terms_read(tmp_path):
    intake(tmp_path, archive=True)
    first = run(tmp_path, "run")
    assert first.returncode == 0, first.stderr
    assert json.loads(first.stdout)["pricing"] == "standard"


@pytest.mark.isolation
def test_income_trial_requires_coverage_not_empty_event_list(tmp_path):
    intake(tmp_path, archive=True, unknown=True, pricing="income_trial")
    denied = run(tmp_path, "run")
    assert denied.returncode != 0 and "Missing reviewed terms" in denied.stderr


@pytest.mark.isolation
def test_income_trial_unicode_stage_failure_resumes_same_account(tmp_path, monkeypatch):
    intake(tmp_path, archive=True, pricing="income_trial", bands=False)
    scratch = tmp_path.with_name(tmp_path.name + "-中文临时目录")
    scratch.mkdir(mode=0o700)
    monkeypatch.setenv("TMPDIR", str(scratch))
    account = tmp_path.with_name(tmp_path.name + "-accounts") / "state.sqlite"
    owner = Path(os.environ["PRAJNA_DATA_DIR"]) / "owner.sqlite"

    def inspect():
        with sqlite3.connect(account.as_uri() + "?mode=ro", uri=True) as db:
            runs = db.execute("SELECT name,mode,binding,head FROM runs").fetchall()
            count = db.execute("SELECT count(*) FROM phases").fetchone()[0]
        with sqlite3.connect(owner.as_uri() + "?mode=ro", uri=True) as db:
            uses = db.execute("SELECT mode,symbol,day,fields FROM usage ORDER BY symbol,day").fetchall()
            grants = db.execute("SELECT name,body,active FROM grants ORDER BY name").fetchall()
            assert db.execute("SELECT count(*) FROM requests").fetchone() == (0,)
        return runs, count, uses, grants

    # Simulate exactly the legacy SBPL stage encoding in the first process.
    failed = run(tmp_path, "run", legacy_profile=True)
    assert failed.returncode == 2 and "plugin_execution_failed" in failed.stderr
    assert failed.stdout == ""
    before, count, uses, grants = inspect()
    assert len(before) == 1 and count == 0 and len(uses) == len(DAYS)*len(POOL)
    assert len(grants) == 1
    assert all(row[-1] == 92 for row in uses)

    # Same declaration, strategy, data snapshot, name, account and owner.
    resumed = run(tmp_path, "run")
    assert resumed.returncode == 0, resumed.stderr
    report = json.loads(resumed.stdout)
    assert report["pricing"] == "income_trial" and report["complete"]
    assert report["phases"] == 2*(len(DAYS)-1)
    after, count, final_uses, final_grants = inspect()
    assert len(after) == 1 and after[0][:3] == before[0][:3]
    assert after[0][3] != before[0][3] and after[0][3] == report["head"]
    assert count == report["phases"] and uses == final_uses and grants == final_grants
    for role in ("state", "benchmark", "buy_hold"):
        qty = report["rows"][5][role]["positions"][ETF]
        assert qty > 0 and Decimal(report["rows"][9][role]["paid"]) == qty*Decimal("0.2")
        assert Decimal(report["rows"][11][role]["paid"]) == qty*Decimal("0.1")
    same = run(tmp_path, "show")
    assert same.returncode == 0 and same.stdout == resumed.stdout
    assert inspect() == (after, count, uses, grants)


def test_trial_reuses_only_catalog_not_claim_bodies_or_authority(tmp_path, monkeypatch):
    from datetime import datetime
    from unittest.mock import Mock

    from prajna import etf_window, stock_window
    from prajna.data import stock_terms

    intake(tmp_path, archive=True, pricing="income_trial", bands=False)
    window = etf_window.load_window(tmp_path, "cash")
    checked = Mock(wraps=stock_terms.checked_index)
    monkeypatch.setattr(stock_terms, "checked_index", checked)
    checks = []

    def terms(read, day):
        return read(tmp_path, window, POOL, [day], as_of=datetime.fromisoformat(day + "T15:31:00+08:00"),
                    check=lambda: checks.append(day) or True, forward=False, limits=False)

    expected = [terms(etf_window.read_terms, day) for day in DAYS]
    assert checked.call_count == len(DAYS)
    with stock_window.historical_terms(tmp_path, window) as read:
        assert [terms(read, day) for day in DAYS] == expected
        assert checked.call_count == len(DAYS) + 1 and set(checks) == set(DAYS)
        with pytest.raises(PermissionError):
            read(tmp_path, window, POOL, [DAYS[3]], as_of=datetime.fromisoformat(DAYS[3]+"T15:31:00+08:00"),
                 check=lambda: False, forward=False, limits=False)
        packet = next((tmp_path / "PrajnaData").rglob(digest(expected[3][1][0]) + ".json"))
        packet.rename(packet.with_suffix(".unavailable"))
        with pytest.raises(FileNotFoundError):
            terms(read, DAYS[3])
    with pytest.raises(PermissionError):
        terms(read, DAYS[0])
    with pytest.raises(FileNotFoundError), stock_window.historical_terms(tmp_path, window) as read:
        terms(read, DAYS[0])
        window.path.rename(window.path.with_suffix(".revoked"))
        terms(read, DAYS[0])
