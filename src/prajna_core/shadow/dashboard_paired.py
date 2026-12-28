"""Paired example books. Only the independent dated fixture can simulate executions."""

from datetime import UTC
from math import floor, fsum, isfinite

from prajna_core.adapters import legacy_v1
from prajna_core.adapters.observed_replay import ObservedReplay
from prajna_core.contracts import TargetAllocationIntent
from prajna_core.contracts.schema import digest
from prajna_core.data import dashboard_replay_quotes as sample
from prajna_core.data.dashboard_quotes import previous_mark_day, weekend_closes
from prajna_core.data.etf_threshold import FixedPanel
from prajna_core.market.etf_valuation import UNUSUAL_MOVE
from prajna_core.registry.portfolio import PORTFOLIO_DEFAULTS

from .dashboard_replay import observation_allocations, replay_options
from .dashboard_session import next_sample_phase, project_sample, seal_close
from .ledger import ShadowLedger

_RULE = observation_allocations()[0]
_CASH = PORTFOLIO_DEFAULTS["initial_cash"]
_HELD = tuple(s for s, w in _RULE["weights"].items() if w)


def _start(closes):
    shares = {s: 100*floor(_CASH*w/(100*closes[s])) if w else 0
              for s, w in _RULE["weights"].items()}
    cash = _CASH - fsum(shares[s]*closes[s] for s in _HELD)
    return cash, shares


def _book(frame, previous, role):
    """Use the fixed rule only within an already allocated month. No executable bars."""
    day, marks = frame["day"], frame["closes"]
    dates = [previous["date"], day] if previous else [day]
    symbols = _RULE["symbols"]
    panel = FixedPanel(dates=dates, symbols=symbols, adjustments={}, evidence={},
                       bars={(day, s): {"close": marks.get(s), "signal_eligible": False} for s in symbols})
    options = replay_options(0)
    if not previous:
        # The first observation is a supplied allocation, never a retroactive order.
        options["decision"] = lambda ctx, state, *, history: (TargetAllocationIntent(), state)
    engine = ObservedReplay(panel, open_ended=True, **options)
    if previous:
        sealed = previous[role]
        engine.restore_continuation(sealed["continuation"], [sealed["snapshot"]])
    else:
        cash, shares = _start(marks)
        account = engine.account
        account.cash, account.shares = cash, shares
        account.lots = legacy_v1.StockLots(symbols, {
            s: [{"lot_id": "sample:"+s, "position_purpose": "core", "acquired_on": None, "quantity": n}]
            for s, n in shares.items() if n})
        # The simulated starting target is an assumption, not a fill or an acquisition date.
        account.transition["last_filled_target"] = dict(_RULE["weights"])
    snapshot = engine.step()
    if (snapshot["attempt"] or snapshot["signal"] or snapshot["fills"]
            or snapshot["equity"]["nav"] is None or snapshot["equity"]["valuation_gaps"]):
        raise ValueError("A price-only example cannot execute an order")
    # The archive owns market prices. Keep only the derived economic state in the journal.
    del snapshot["equity"]["marks"]
    return {"snapshot": snapshot, "continuation": engine.continuation_state(day)}


def _eligible(frame, previous):
    marks = frame["closes"]
    if any(not isfinite(marks.get(s, 0)) or marks.get(s, 0) <= 0 for s in _HELD):
        return "持仓缺收盘价或停牌，等待核对"
    if previous:
        if frame["prior"] != previous["day"]:
            return "缺相邻日线，等待核对"
        if previous["day"][:7] != frame["day"][:7]:
            return "进入调仓月，等待独立决策与成交依据"
        if any(abs(marks[s]/previous["closes"][s]-1) >= UNUSUAL_MOVE for s in _HELD):
            return "持仓价格异常，等待份额事件核对"
    return None


def _sample_anchor():
    # The fixed rule has no rolling input. Feed the prior close in isolation,
    # retain its pending intent, and start measuring returns on the next day.
    day = sample.MONTH_REFERENCE
    panel = sample.sample_panel((day,))

    def initial():
        engine = ObservedReplay(panel.for_ledger(), open_ended=True, **replay_options(0))
        return seal_close(engine, engine.step())

    track, other = initial(), initial()
    signal = track["snapshot"]["signal"]
    if not signal or signal["purpose"] != "initial" or signal != other["snapshot"]["signal"]:
        raise ValueError("Missing compatible prior strategy intent")
    view = {**_RULE, **PORTFOLIO_DEFAULTS, "data_kind": "synthetic", "curve": [], "costs": {},
            "trades": [], "backtest_trades": [], "signals": [{"date": signal["date"], "text": "首次建仓"}],
            "pending": [], "reason": "合成现金建仓。每月首个交易日收盘决策，下一交易日开盘撮合。佣金 1 bp，滑点 2 bp。"}
    return {"date": sample.MONTH_PHASES[0], "tracking": track, "comparison": other, "view": view}


class PairedAccount:
    """Refresh marks freely. A new checked publication alone advances both books."""

    @classmethod
    def dated_example(cls, root):
        return cls(root, sample, version="dated-funded-v1", receipt=sample.MONTH_PHASES, kind="synthetic")

    def __init__(self, root, prices, *, version, receipt, kind):
        if prices is sample and kind != "synthetic":
            raise ValueError("Dated openings are confined to the synthetic journal")
        self.prices = prices
        self.ledger = ShadowLedger.for_price_sample(root, {
            "strategy_id": "dashboard_fixed", "mode": "sample_marks", "data_kind": kind,
            "fixture_key": digest(["fixed-price-v1", kind, version, receipt, _RULE, PORTFOLIO_DEFAULTS]),
        })
        self.records, self.head = self.ledger.days()

    def refresh(self, symbols):
        from prajna_core.data.dashboard_quotes import MemberSamplePrices

        if isinstance(self.prices, MemberSamplePrices):
            snapshot = self.prices.quote_snapshot(symbols)
            with self.prices.admit():
                return self._refresh(symbols, snapshot)
        return self._refresh(symbols)

    def _refresh(self, symbols, snapshot=None):
        from datetime import datetime

        if sorted(symbols) != _RULE["symbols"]:
            raise ValueError("Expected the entire selected sample universe")
        prices, history = self.prices, self.records
        series, head = self.ledger.days()
        if head != self.head or len(series) != len(history):
            raise ValueError("Price journal changed")
        if prices is sample:
            return self._dated_snapshot()
        pins = {row["date"]: row["physical"] for row in history}
        frames = prices.closed_days(since=history[-1]["date"] if history else None, pins=pins or None)
        previous = None
        if history:
            if not frames or digest(frames[0]) != history[-1]["source"]:
                raise ValueError("Previous publication does not match the sample ledger")
            previous = frames.pop(0)
        result = prices.quote_snapshot(symbols) if snapshot is None else snapshot
        blocked = None
        for frame in frames:
            blocked = _eligible(frame, previous)
            if blocked:
                break
            last = history[-1] if history else None
            row = {"date": frame["day"], "source": digest(frame), "physical": frame["physical_digest"],
                   "version": frame["version"], "receipt": frame["receipt"], "available_at": frame["available_at"],
                   "tracking": _book(frame, last, "tracking"), "backtest": _book(frame, last, "backtest")}
            if not last:
                row["basis"] = {s: frame["closes"][s] * row["tracking"]["snapshot"]["equity"]["shares"][s]
                                for s in _HELD}
            prices.check()
            self.head = self.ledger.append(self.head, row)
            history.append(row)
            previous = frame
        if previous is None:
            raise ValueError("Missing an initial complete published close")
        prices.check()
        quotes, closes = result["quotes"], previous["closes"]
        latest = previous["day"]
        day = max([latest, *(q["at"][:10] for q in quotes.values() if q["at"])])
        blocked = blocked or getattr(prices, "coverage_block", None)
        if day[:7] != latest[:7]:
            blocked = "进入调仓月，等待独立决策与成交依据"
        prior = previous_mark_day(latest, latest, day, {}) if day > latest else previous["prior"]
        closed = weekend_closes(datetime.now(UTC), latest, closes, quotes, result["cached"])
        differences = sorted(s for s, q in quotes.items() if s in closes and q["at"] and q["at"][:10] == latest
                             and q["at"][11:16] >= "15:00" and abs(q["price"] - closes[s]) > 1e-8)
        equity = history[-1]["tracking"]["snapshot"]["equity"]
        curve = [{"date": r["date"], **{k: r[k]["snapshot"]["equity"]["nav"] for k in ("tracking", "backtest")}}
                 for r in history]
        view = {**_RULE, "initial": _CASH, "cash": equity["cash"], "positions": equity["shares"],
                "costs": {s: total/equity["shares"][s] for s, total in history[0]["basis"].items() if equity["shares"][s]},
                "curve": curve, "closes": closes, "waiting": day > latest or bool(blocked), "blocked": blocked,
                "trades": [], "backtest_trades": [], "signals": [], "pending": [],
                "reason": "两账从相同样例份额和现金起步。月内无调仓，无新增成交或费用。仅按价格核算。"}
        return {**result, "pair": view, "day": day, "prior": prior, "anchor": curve[0]["date"],
                "weekend_closes": closed, "differences": differences, "settled": closes if day == latest else {}}

    def _dated_snapshot(self):
        """Consume the checked fixture prefix. Never infer a fill from a closing bar or tick."""
        through = sample.published_sample_through()
        prefix = sample.MONTH_PHASES[:sample.MONTH_PHASES.index(through)+1]
        if through < sample.MONTH_ANCHOR + "T15:00":
            raise ValueError("Initial sample session not settled")
        records = self.records
        if tuple(r["date"] for r in records) != prefix[:len(records)]:
            raise ValueError("Published sample no longer covers the journal")
        for stamp in prefix[len(records):]:
            if not records:
                row = _sample_anchor()
            else:
                opening = records[-1] if "opening" in records[-1] else None
                previous = records[-2] if opening else records[-1]
                row = next_sample_phase(0, previous, opening, stamp, active=True)
            self.head = self.ledger.append(self.head, row)
            records.append(row)
        view = project_sample(records)
        day = through[:10]
        intraday = "opening" in view
        prior = view["curve"][-1]["date"] if intraday else None
        return {"pair": {**view, "initial": _CASH, "waiting": intraday}, "day": day, "prior": prior,
                "anchor": sample.MONTH_ANCHOR, "quotes": sample.sample_quotes(day) if intraday else {},
                "weekend_closes": [], "differences": [], "cached": []}
