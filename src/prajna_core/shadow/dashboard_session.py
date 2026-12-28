"""Restartable, synthetic-only phase exercise using the native Shadow journal."""

from sqlite3 import Error as DatabaseError

from prajna_core.adapters.observed_replay import ObservedReplay
from prajna_core.contracts.schema import digest
from prajna_core.data.dashboard_replay_quotes import SAMPLE_DAYS, sample_panel, sample_quotes
from prajna_core.registry.portfolio import PORTFOLIO_DEFAULTS

from . import dashboard_replay as demo
from .ledger import ShadowLedger

_SEED = SAMPLE_DAYS.index("2026-11-30")
_PHASES = [day + suffix for day in SAMPLE_DAYS[_SEED+1:] for suffix in ("T09:30", "T15:00")]
_RULES = demo.observation_allocations()
_ID = digest(["sample-paired-v2", SAMPLE_DAYS, _RULES, PORTFOLIO_DEFAULTS])
_KEYS = tuple(f"s{i+1:02d}" for i in range(len(_RULES)))


def _journal(root, key):
    return ShadowLedger.for_rehearsal(root, {
        "fixture_key": digest([_ID, key]), "strategy_id": "dashboard_example",
        "mode": "historical_replay", "data_kind": "synthetic",
    })


def seal_close(engine, last):
    day = last["date"]
    return {"snapshot": last, "account": engine.continuation_state(day),
            "marks": engine.panel.continuation_state(day)}


def _seed(index):
    market = sample_panel(SAMPLE_DAYS[:_SEED+1])
    panel, reason = demo.tracking_panel(market, index)
    options = demo.replay_options(index)
    track = ObservedReplay(panel, open_ended=True, **options)
    other = ObservedReplay(market.for_ledger(), open_ended=True, **options)
    sessions = [track.step() for _ in track.sessions]
    last = [other.step() for _ in other.sessions][-1]
    return {"date": market.dates[-1], "tracking": seal_close(track, sessions[-1]), "comparison": seal_close(other, last),
            "view": demo.paired_row(index, sessions, other.result(), track.result(), reason)}


def _restore(index, market, state):
    engine = ObservedReplay(market.for_ledger(capture_opening_references=True),
                            open_ended=True, **demo.replay_options(index))
    engine.panel.restore_continuation(market.dates[0], state["marks"])
    engine.restore_continuation(state["account"], [state["snapshot"]])
    return engine


def next_sample_phase(index, settled, opening, stamp, *, active):
    day = stamp[:10]
    previous = settled["date"][:10]
    if SAMPLE_DAYS.index(day) != SAMPLE_DAYS.index(previous)+1:
        raise ValueError("Cannot resume through an unobserved session")
    market = sample_panel((previous, day), opening=opening is None)
    track = _restore(index, market, settled["tracking"])
    if opening is None:
        if not stamp.endswith("09:30"):
            raise ValueError("Missing checked opening")
        if not active:
            track.pending = None  # Explicitly expire the unexecuted opening when paused.
        report = track.opening_snapshot()
        return {"date": stamp, "paused": not active, "opening": report, "references": track.panel.opening_recovery_state(day)}
    if not stamp.endswith("15:00") or opening["opening"]["date"] != day:
        raise ValueError("Different closing session")
    record = opening["opening"]
    track.panel.restore_opening_state(day, opening["references"], record["share_changes"])
    if opening["paused"]:
        track.pending = None
    last = track.closing_snapshot(record, allow_decision=active)
    other = _restore(index, market, settled["comparison"])
    paired = other.step()
    if paired["equity"]["nav"] is None:
        raise ValueError("Comparison not settled")
    return {"date": stamp, "paused": not active or opening["paused"], "tracking": seal_close(track, last), "comparison": seal_close(other, paired)}


def project_sample(records):
    """Project existing snapshots only. A registered opening never extends settled curves."""
    seed = records[0]["view"]
    view = {**seed, **{key: seed[key].copy() for key in ("curve", "trades", "backtest_trades", "signals")}}
    for record in records[1:]:
        if "opening" in record:
            continue
        last = record["tracking"]["snapshot"]
        paired = record["comparison"]["snapshot"]
        point, = demo.curve_points([last], {"equity_curve": [paired["equity"]]}, prior_costs=view["costs"])
        view["previous_nav"] = view["curve"][-1]["tracking"] if view["curve"] else view["initial_cash"]
        if record["paused"]:
            point["paused"] = True
            view["reason"] = "暂停错过的信号与交易不补做，回测侧继续按原规则运行。" + seed["reason"]
        view["curve"].append(point)
        view.update({key: point[key] for key in ("cash", "positions", "closes", "costs")})
        view["trades"].extend(demo.trades(last["fills"]))
        view["backtest_trades"].extend(demo.trades(paired["fills"]))
        if last["signal"]:
            reason = "月度调仓" if view["frequency"] == "monthly" else "带宽触发"
            view["signals"].append({"date": last["date"], "text": reason})
        view["pending"] = demo.pending_orders(last)
    if "opening" in records[-1]:
        opening = records[-1]["opening"]
        positions, costs = demo.holdings(opening["shares"], opening["fills"], view["costs"])
        view["opening"] = {"date": opening["date"], "cash": opening["cash"], "positions": positions,
                           "costs": costs, "trades": demo.trades(opening["fills"])}
        view["pending"] = []
    return view


class BoardSession:
    """Only the fixture publication command advances time. Quotes and GET are read-only."""

    def __init__(self, root):
        self.root = root
        self.feed = _journal(root, "publications")
        entries, self.head = self.feed.days()
        self.events = []
        self.selection = {}
        self.sequence = 0
        if not entries:
            if any(root.glob("shadow_rehearsals/*/*/*/shadow.sqlite")):
                raise ValueError("Missing publication journal for existing examples")
            self.manage(self.head, {_KEYS[0]: "active"})
        for entry in entries:
            if entry["date"] != self._sequence_key():
                raise ValueError("Incomplete publication journal")
            if "selection" in entry:
                self._validate(entry["selection"])
                self.selection = entry["selection"]
            else:
                if (len(self.events) >= len(_PHASES) or entry["phase"] != _PHASES[len(self.events)]
                        or entry["active"] != self._active() or not entry["active"]):
                    raise ValueError("Unexpected fixture publication order")
                self.events.append(entry)
            self.sequence += 1
        self._load()

    def _active(self):
        return sorted(k for k, state in self.selection.items() if state == "active")

    def _sequence_key(self):
        return f"{self.sequence:012d}"

    def _validate(self, selection):
        transitions = {None: ("active",), "active": ("active", "paused", "archived"),
                       "paused": ("paused", "active", "archived"), "archived": ("archived",)}
        if (not isinstance(selection, dict) or not selection or not self.selection.keys() <= selection.keys()
                or any(k not in _KEYS or state not in transitions[self.selection.get(k)]
                       for k, state in selection.items())):
            raise ValueError("Invalid update to the example list")

    def manage(self, head, selection):
        self._validate(selection)
        if head != self.head:
            raise ValueError("The example list changed")
        self.head = self.feed.append(head, {"date": self._sequence_key(), "selection": selection})
        self.selection = dict(selection)
        self.sequence += 1

    def _load(self):
        self.rows = []
        for index, key in enumerate(_KEYS):
            try:
                ledger = _journal(self.root, key)
                records, head = ledger.days()
                if not records:
                    if self.events:
                        raise ValueError("Previously initialized example ledger missing")
                    seed = _seed(index)
                    head = ledger.append(head, seed)
                    records.append(seed)
                # Stop at the last selected publication. On explicit resumption only,
                # value carried positions across missed sessions, with decisions and orders off.
                end = max((n for n, e in enumerate(self.events, 1) if key in e["active"]), default=0)
                if len(records) > end+1 or records[0]["date"] != SAMPLE_DAYS[_SEED]:
                    raise ValueError("Example advances beyond the publication journal")
                binding = digest([_ID, key])
                for position, event in enumerate(self.events[:end], 1):
                    stamp = event["phase"]
                    binding = digest([binding, event])
                    if position < len(records):
                        row = records[position]
                        if (row["date"] != stamp or row.get("publication") != binding
                                or ("opening" in row) != stamp.endswith("09:30")):
                            raise ValueError("Example ledger differs from publication history")
                        continue
                    opening = records[-1] if "opening" in records[-1] else None
                    settled = records[-2] if opening else records[-1]
                    if stamp != _PHASES[len(records)-1]:
                        raise ValueError("Unexpected publication sequence")
                    item = next_sample_phase(index, settled, opening, stamp, active=key in event["active"])
                    item["publication"] = binding
                    head = ledger.append(head, item)
                    records.append(item)
                view = project_sample(records)
                if "opening" in view:
                    view["marks"] = sample_quotes(view["opening"]["date"])
                view["interrupted"] = len(records) != len(self.events)+1
            except (ValueError, TypeError, LookupError, RuntimeError, ArithmeticError, OSError, DatabaseError):
                view = {"error": "该策略账本未通过核对，未提交不完整日"}
            self.rows.append({"id": key, "initial": PORTFOLIO_DEFAULTS["initial_cash"], **view})

    def publish(self, stage, active):
        if (type(stage) is not int or not 0 <= stage <= len(self.events) or not isinstance(active, list)
                or not active or any(key not in _KEYS for key in active)):
            raise ValueError("Unexpected fixture publication request")
        if stage == len(self.events) < len(_PHASES):
            if sorted(active) != self._active():
                raise ValueError("The running list changed")
            event = {"date": self._sequence_key(), "phase": _PHASES[stage], "active": sorted(active)}
            self.head = self.feed.append(self.head, event)
            self.events.append(event)
            self.sequence += 1
            self._load()
        return self.read()

    def read(self):
        stage = len(self.events)
        day = self.events[-1]["phase"][:10] if stage else SAMPLE_DAYS[_SEED]
        opening = bool(stage % 2)
        return {"stage": stage, "head": self.head, "selection": self.selection.copy(), "day": day, "intraday": opening, "rows": self.rows,
                "next": _PHASES[stage] if stage < len(_PHASES) else None,
                "quotes": sample_quotes(day) if opening else {}}
