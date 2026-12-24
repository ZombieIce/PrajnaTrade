"""Synthetic acceptance below the unreleased #417 trust boundary; no new admission authority."""
import json
import os
import subprocess
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from test_v2_observed_daily import ETF, SSE, replay_options, synthetic_panel

import prajna_core
from prajna_core.adapters.observed_replay import ObservedReplay
from prajna_core.contracts import TargetAllocationIntent
from prajna_core.contracts.schema import digest

DAYS = ("2030-01-30", "2030-01-31", "2030-02-01", "2030-02-04")
ROLES = ("candidate", "benchmark", "buy_hold")
REQUIRED = tuple(f"{symbol}/{field}" for symbol in (ETF, SSE) for field in ("open", "close", "suspended"))


def clocks(day, received="15:29"):
    def stamp(hm):
        return datetime.fromisoformat(f"{day}T{hm}:00+08:00")
    return {key: (stamp("09:30" if key.endswith("/open") else "15:00"), stamp(received), stamp(received))
            for key in REQUIRED}, stamp("18:00")


def accounts(tmp_path, mode="forward_drill", strategy="invented"):
    from prajna_core.shadow.rehearsal import SyntheticShadowJournal
    return SyntheticShadowJournal(tmp_path, fixture_id=digest(strategy), mode=mode, sessions=DAYS,
                                  required=REQUIRED, schedule={"signal_cutoff": "15:31"})


def economics(days):
    panel = synthetic_panel(days, {(ETF, DAYS[2]): {"close": 14, "high": 14},
                                   (ETF, DAYS[3]): {"open": 14, "close": 14, "high": 14}})
    panel = replace(panel, symbols=(ETF, SSE))
    # Exercise the shared matcher under a sealed, invented policy; no package/User code.
    def decision(role):
        def decide(context, state, *, history):
            if not state or (role != "buy_hold" and context.month_session == 1):
                weights = {ETF: .75, SSE: .25} if role == "candidate" else {ETF: .5, SSE: .5}
                return TargetAllocationIntent(weights=weights, purpose="initial" if not state else "monthly"), True
            return TargetAllocationIntent(), True
        return decide
    result = []
    engines = {role: ObservedReplay(panel, **{**replay_options(), "decision": decision(role),
                  "initial_cash": 100_000, "transaction_cost_bps": 5, "slippage_bps": 3, "open_ended": True})
               for role in ROLES}
    for _ in days:
        result.append({role: account.step() for role, account in engines.items()})
    return result


def test_reopen_idempotent_orders_and_three_month_boundary_accounts(tmp_path):
    journal = accounts(tmp_path)
    for index, day in enumerate(DAYS):
        inputs, job = clocks(day)
        journal.step(day, inputs, job, economics)
        journal = accounts(tmp_path)
        current = journal.report()
        assert journal.step(day, inputs, job, lambda *_: pytest.fail("duplicate execution")) == current
        assert current["sessions"] == index + 1
    days = journal.history()
    for role in ROLES:
        assert days[0]["accounts"][role]["equity"]["cash"] == 100_000
        assert not any(days[0]["accounts"][role]["equity"]["shares"].values())
        assert sum(fill["fee"] for fill in days[1]["accounts"][role]["fills"]) > 0
    for role in ("candidate", "benchmark"):
        assert days[2]["accounts"][role]["signal"]["purpose"] == "monthly"
        assert days[3]["accounts"][role]["attempt"]["signal_date"] == DAYS[2]
    assert days[2]["accounts"]["buy_hold"]["signal"] is None
    assert days[3]["accounts"]["buy_hold"]["attempt"] is None
    assert current["accounts"]["candidate"]["nav"] != current["accounts"]["benchmark"]["nav"]
    assert set(current["relative_to"]) == set(ROLES[1:])
    assert accounts(tmp_path, "historical_replay").report()["sessions"] == 0
    assert accounts(tmp_path, strategy="other").report()["sessions"] == 0
    assert not (tmp_path / "shadow_ledgers").exists()


def test_missed_never_fills_or_becomes_timely_on_retry(tmp_path):
    journal = accounts(tmp_path)
    inputs, job = clocks(DAYS[0], "18:00")
    journal.step(DAYS[0], inputs, job, lambda *_: pytest.fail("no new order or marks from late input"))
    assert journal.report()["status"] == "missed"
    assert journal.history()[0]["accounts"] is None
    fresh, job = clocks(DAYS[0])
    assert accounts(tmp_path).step(DAYS[0], fresh, job, economics)["status"] == "missed"
    with pytest.raises(ValueError, match="missed"):
        journal.step(DAYS[1], *clocks(DAYS[1]), economics)
    replay = accounts(tmp_path, "historical_replay")
    replay.step(DAYS[0], inputs, job, economics)
    assert replay.report()["status"] == "historical_replay"
    assert replay.report()["data_kind"] == "synthetic"
    with pytest.raises(ValueError, match="synthetic"):
        accounts(tmp_path, "forward")

def test_separate_processes_observe_pause_and_resume_without_rebooking(tmp_path):
    # Actual interpreter exits between calls. Only an invented fixture and local temporary SQLite are used.
    source = Path(__file__).resolve()
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(Path(prajna_core.__file__).resolve().parent.parent), str(source.parent)))}
    script = """
import json, sys
from pathlib import Path
from test_v2_shadow_rehearsal import accounts, clocks, economics, DAYS
j = accounts(Path(sys.argv[1]))
def step(i): return j.step(DAYS[i], *clocks(DAYS[i]), economics)
if sys.argv[2] == 'first':
    step(0); step(1); j.set_paused(True)
elif sys.argv[2] == 'paused':
    try: step(2)
    except ValueError as e: assert 'paused' in str(e)
    else: raise AssertionError('expected pause')
elif sys.argv[2] == 'resume':
    j.set_paused(False); step(2); step(2); step(3)
print(json.dumps(j.report()))
"""
    def run(action):
        result = subprocess.run([sys.executable, "-c", script, str(tmp_path), action], env=env, cwd=tmp_path,
                                capture_output=True, text=True, check=True, timeout=30)
        return json.loads(result.stdout)
    first, stopped, resumed, again = (run(action) for action in ("first", "paused", "resume", "report"))
    assert first == stopped and first["paused"] and first["sessions"] == 2
    assert resumed == again and not resumed["paused"] and resumed["sessions"] == 4
    assert len(accounts(tmp_path).history()) == 4


def test_moved_clock_or_other_required_field_does_not_reuse_an_existing_journal(tmp_path):
    from prajna_core.shadow.rehearsal import SyntheticShadowJournal
    old = accounts(tmp_path)
    old.step(DAYS[0], *clocks(DAYS[0]), economics)
    for required, cutoff in [(REQUIRED, "15:32"), (REQUIRED[:-1], "15:31")]:
        other = SyntheticShadowJournal(tmp_path, fixture_id=digest("invented"), mode="forward_drill",
                                       sessions=DAYS, required=required, schedule={"signal_cutoff": cutoff})
        assert other.report()["sessions"] == 0
    assert old.report()["sessions"] == 1


def test_incomplete_or_revised_three_book_replay_never_commits_partial_day(tmp_path):
    journal = accounts(tmp_path)
    one = journal.step(DAYS[0], *clocks(DAYS[0]), economics)
    def changed_prior(days):
        rows = economics(days)
        rows[0]["buy_hold"]["equity"]["cash"] += 1
        return rows
    def missing_role(days):
        rows = economics(days)
        del rows[-1]["benchmark"]
        return rows
    for invalid, match in [(changed_prior, "diverged"), (missing_role, "three same-session")]:
        with pytest.raises(ValueError, match=match):
            accounts(tmp_path).step(DAYS[1], *clocks(DAYS[1]), invalid)
        assert accounts(tmp_path).report() == one
    assert accounts(tmp_path).step(DAYS[1], *clocks(DAYS[1]), economics)["sessions"] == 2


def test_receipt_1529_queryability_1530_vs_1532_never_backfills_forward_order(tmp_path):
    timely_root = tmp_path / "timely"
    late_root = tmp_path / "late"
    timely_root.mkdir()
    late_root.mkdir()
    day = DAYS[0]
    inputs, job = clocks(day, "15:29")
    key = f"{ETF}/close"
    effect, received, _ = inputs[key]
    timely = {**inputs, key: (effect, received, datetime.fromisoformat(f"{day}T15:30:00+08:00"))}
    late = {**inputs, key: (effect, received, datetime.fromisoformat(f"{day}T15:32:00+08:00"))}

    valid = accounts(timely_root)
    ready = valid.step(day, timely, job, economics)
    assert ready["status"] == "forward_drill" and ready["accounts"]["candidate"]["pending"]
    assert valid.history()[0]["timing"]["input_status"][key] == "timely"
    next_day = valid.step(DAYS[1], *clocks(DAYS[1]), economics)
    assert next_day["accounts"]["candidate"]["fills"]

    missed = accounts(late_root)
    def forbidden(*args):
        pytest.fail("A late quote must not reach the simulated order engine")
    blocked = missed.step(day, late, job, forbidden)
    assert blocked["status"] == "missed" and blocked["accounts"] == {}
    assert missed.history()[0]["timing"]["input_status"][key] == "queryability_not_proven_by_cutoff"
    assert missed.history()[0]["observation_clocks"][key] == {
        "effective_at": effect.isoformat(), "received_at": received.isoformat(),
        "queryable_observed_by": late[key][2].isoformat(),
    }
    reopened = accounts(late_root)
    assert reopened.step(day, timely, job, forbidden) == blocked
    assert reopened.history()[0]["accounts"] is None
    with pytest.raises(ValueError, match="missed"):
        reopened.step(DAYS[1], *clocks(DAYS[1]), forbidden)
