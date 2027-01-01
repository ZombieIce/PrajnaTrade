"""Decode both unadjusted daily deliveries through the named offline entry point."""
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime

import pytest

from prajna import app, etf_window
from prajna.contracts import MonthlyEqualWeightBenchmark
from prajna.contracts.schema import digest
from prajna.data.daily_lake import file_digest
from prajna.shadow.dashboard import snapshot

SYMBOLS = ["510300", "510500"]
DAYS = ["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07", "2025-01-08"]


def packet(inbox, symbol, day, dual):
    clock = dict(symbol=symbol, days=[day], received=day+"T15:00:20+08:00", approved=day+"T15:00:30+08:00")
    key = symbol + "-" + day
    yield dict(kind="status", suspended=[False], evidence=digest(key), **clock)
    path = inbox / key
    path.write_text(json.dumps({"code": 0, "data": {"sh"+symbol: {"day": [
        [day, "10", "10.5", "11", "9", "12"]]}}}))
    yield dict(kind="tencent", path=path.name, sha256=file_digest(path), **clock)
    if dual:
        stamp = int(datetime.fromisoformat(day+"T15:00:00+08:00").timestamp()*1000)
        quote = dict(market="20", code=symbol, data_fields=["1", "7", "8", "9", "11", "13", "19"],
                     value=[[stamp, 10, 11, 9, 10.5, 1200, None]])
        ths = inbox / (key + "-ths")
        ths.write_text(json.dumps({"status_code": 0, "data": {"quote_data": [quote]}}))
        yield dict(kind="ths", path=ths.name, time_period="day_1", adjust_type="actual",
                   sha256=file_digest(ths), **dict(clock, approved=day+"T15:01:00+08:00"))


@pytest.mark.isolation
def test_named_dual_first_unsettled_restart(tmp_path, monkeypatch):
    owner = tmp_path.parent / (tmp_path.name + "-owner")
    owner.mkdir(mode=0o700)
    monkeypatch.setenv("PRAJNA_DATA_DIR", str(owner))
    root = tmp_path.parent / (tmp_path.name + "-account")
    inbox = tmp_path / ".prajna" / "intake"
    inbox.parent.mkdir(mode=0o700)
    inbox.mkdir(mode=0o700)
    package = tmp_path / "PrajnaStrategies" / "fixed"
    package.mkdir(parents=True)
    manifest = dict(strategy_id=package.name, market="cn_etf", data_requirements=[
        dict(universe=SYMBOLS, market="cn_etf", data_kinds=["bars", "status"],
             frequency="1d", price_basis="unadjusted", history_range="auto")],
        warmup_sessions=1, history_requirements={"bars": 1},
        benchmark=MonthlyEqualWeightBenchmark(constituents=SYMBOLS).to_json(),
        execution_policy="actual-open-lot-v1", plugin_entrypoint="decision:decide",
        schedule_policy={}, parameter_schema=dict(type="object", properties={}))
    (package / "manifest.yaml").write_text(json.dumps(manifest))
    (package / "decision.py").write_text("""from prajna.contracts import TargetAllocationIntent
def decide(context, state, params):
    return TargetAllocationIntent(weights={'510300': 1.0}), None
""")
    config = dict(account=dict(lot=100, cash="2000", fee_rate="0"), pricing="raw", period=1, strategy="fixed")

    def issue(name, days, study, deliveries):
        plan = dict(name=name, active=True, etf=True, deliveries=deliveries, admission=dict(
            symbols=SYMBOLS, warmup=days[:1], development=days[1:], data_kind="synthetic",
            approved=days[-1]+"T15:01:00+08:00", study=study))
        path = inbox / (name+".json")
        path.touch(mode=0o600)
        path.write_text(json.dumps(plan))

    issue("sealed", DAYS[:3], dict(config, mode="validation"),
          [item for day in DAYS[:3] for s in SYMBOLS for item in packet(inbox, s, day, False)])
    options = dict(etf_workspace=tmp_path)
    assert app.execute(root, "sealed", mode="validation", **options)["complete"]
    assert app.execute(root, "sealed", mode="validation", show=True, **options)["final_nav"]
    names = ("track", "reference")
    first, last = DAYS[3:]
    for i in (3, 4):
        daily = [item for s in SYMBOLS for item in packet(inbox, s, DAYS[i], True)]
        for name in names:
            study = dict(config, mode="shadow", validation_name="sealed", shadow_calendar=[first, last])
            if name == "reference":
                study["reference_of"] = "track"
            issue(name if i == 3 else name+"-"+last.replace("-", ""), DAYS[i-1:i+1], study, daily)

    def settle():
        return app.after_close(root, names, last, paired=True, **options)

    missing = inbox / (SYMBOLS[0]+"-"+last+"-ths")
    held = missing.rename(tmp_path / "held")
    def phase(name, which):
        return app.execute(root, name, mode="shadow", pair=names, advance=(first, which), **options)

    from prajna.shadow.update import advance as named_advance

    def durable():
        files = tuple(sorted((str(p), file_digest(p)) for folder in (
            tmp_path / "PrajnaData", tmp_path / ".prajna" / "price-windows")
            for p in folder.rglob("*") if p.is_file()))
        with closing(sqlite3.connect(root / "state.sqlite")) as book, closing(sqlite3.connect(owner / "owner.sqlite")) as usage:
            return files, tuple(book.iterdump()), tuple(usage.iterdump())

    before = durable()
    with pytest.raises(FileNotFoundError):
        named_advance(root, names, first, "open", paired=True, **options)
    assert durable() == before
    app.start_shadow_pair(root, names, **options)
    before = durable()
    with monkeypatch.context() as no_prices:
        no_prices.setattr(etf_window, "read_window", lambda *_a, **_kw: pytest.fail("Early price read"))
        for present in (False, True):  # A skipped day cannot publish either window or consume a retry.
            if present:
                held.rename(missing)
            with pytest.raises(ValueError, match="cutoff conflicts"):
                named_advance(root, names, last, "open", paired=True, **options)
            assert durable() == before
    missing.rename(held)
    with pytest.raises(PermissionError, match="Missing matched tracking phase"):
        phase("reference", "open")
    phase("track", "open")
    half = durable()
    with pytest.raises(ValueError, match="Resume the incomplete pair"):
        named_advance(root, names, first, "close", paired=True, **options)
    assert durable() == half
    command = [sys.executable, "-c", "from prajna.app import main; main()", "--root", str(root)]
    advance = [*command, "advance", "track", "--mode", "shadow", "--paired-with", "reference",
               "--etf-workspace", str(tmp_path), "--phase", "open", "--day", first]
    opened = json.loads(subprocess.check_output(advance, text=True, timeout=90))
    assert [opened[n]["phases"] for n in names] == [1, 1]
    for extra in (["--stock-workspace", str(tmp_path)], ["--strategy", "other"]):
        assert subprocess.run(advance + extra, capture_output=True, timeout=30).returncode == 2
    future = subprocess.run(advance[:-1] + ["2025-01-09"], text=True, capture_output=True, timeout=30)
    assert future.returncode == 2 and "Outside approved sessions" in future.stderr
    with pytest.raises(PermissionError, match="Missing matched tracking phase"):
        phase("reference", "close")
    done = settle()
    assert [done[n]["phases"] for n in names] == [2, 2]
    assert done["track"]["rows"][-1]["state"]["no_decision"]
    assert done["reference"]["rows"][-1]["target"] == {SYMBOLS[0]: "1.0"}
    before = durable()
    with pytest.raises(ValueError, match="Conflicting prior head"):
        named_advance(root, names, last, "open", paired=True,
                      expected_heads={"track": done["track"]["head"], "reference": "stale"}, **options)
    assert durable() == before
    class Early(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(last + "T14:50:00+08:00").astimezone(tz)
    with monkeypatch.context() as temporary:
        temporary.setattr(app, "datetime", Early)
        assert all(r["status"] == "waiting" for r in named_advance(root, names, last, "open", paired=True, **options).values())
    assert durable() == before
    validation = inbox / "sealed.json"
    original = validation.read_bytes()
    validation.write_text(json.dumps(dict(json.loads(original), active=False)))
    with pytest.raises(PermissionError, match="Inactive owner control"):
        named_advance(root, names, last, "open", paired=True, **options)
    assert durable() == before
    validation.write_bytes(original)
    daily_plan = inbox / ("reference-" + last.replace("-", "") + ".json")
    original = daily_plan.read_bytes()
    daily_plan.write_text(json.dumps(dict(json.loads(original), active=False)))
    held.rename(missing)
    with pytest.raises(PermissionError, match="Inactive owner control"):
        named_advance(root, names, last, "open", paired=True, **options)
    assert durable() == before
    daily_plan.write_bytes(original)
    missing.rename(held)
    for _ in range(2):
        waiting = settle()
        assert all(waiting[n]["status"] == "waiting" and waiting[n]["source"] == "ths" for n in names)
    # Both accounts have the first day's immutable entries. Lose the derived
    # tips, not the journal. Restart through the same public command.
    with closing(sqlite3.connect(root / "state.sqlite")) as db, db:
        assert db.execute("UPDATE runs SET checkpoint=NULL WHERE mode='shadow'").rowcount == 2
    held.rename(missing)
    cmd = [*command, "after-close", names[0], "--paired-with", names[1], "--day", last,
           "--etf-workspace", str(tmp_path)]
    # Both callers choose the same missing day, but the second caller settles
    # it before the first reaches its read-only opening preflight.
    from prajna.shadow import update

    preflight = update.check_shadow_phase
    winner = {}

    def overlapping(*args, **kwargs):
        assert kwargs["advance"] == (last, "open") or winner
        if not winner:
            with monkeypatch.context() as nested:
                nested.setattr(update, "check_shadow_phase", preflight)
                winner.update(settle())
        return preflight(*args, **kwargs)

    with monkeypatch.context() as race:
        race.setattr(update, "check_shadow_phase", overlapping)
        overtaken = settle()
    assert winner == overtaken
    assert [winner[n]["phases"] for n in names] == [4, 4]
    before = durable()
    for request, phase, heads in ((last, "open", None), (first, "open", None),
                                  (last, "close", {n: done[n]["head"] for n in names})):
        with pytest.raises(ValueError, match="cutoff conflicts|Conflicting prior head"):
            named_advance(root, names, request, phase, paired=True, expected_heads=heads, **options)
        assert durable() == before
    with pytest.raises(ValueError, match="cutoff conflicts"):
        app.check_shadow_phase(root, "track", pair=names, advance=(first, "open"), settle_day=True, **options)
    with pytest.raises(ValueError, match="cutoff conflicts"):
        app.check_shadow_phase(root, "track", pair=names, advance=(last, "open"),
                               expected_head=done["track"]["head"], settle_day=True, **options)
    assert durable() == before
    final = json.loads(subprocess.check_output(cmd, text=True, timeout=90))
    assert final == winner
    windows = [etf_window.load_window(tmp_path, n+"-"+last.replace("-", ""), mode="shadow") for n in names]
    live, replay = windows
    assert (live["snapshot"], live["receipts"]) == (replay["snapshot"], replay["receipts"])
    assert {r[1][:6] for r in live["receipts"].values() if r[0] == "tencent-ths-etf-1d"} == set(SYMBOLS)
    for n, win in zip(names, windows, strict=True):
        assert final[n]["rows"][-1]["receipt"] == digest(dict(win, expires=None))
    missing.rename(held)
    assert settle() == final
    curve = snapshot(root, names, paired=True, **options)["rows"][0]["curve"]
    assert [r["date"] for r in curve] == [first, last]
    assert curve[-1]["tracking"] == 2000 and curve[-1]["backtest"] == 2100
