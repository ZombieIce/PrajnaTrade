"""Frozen daily ETF evidence and split-aware decision views for Development."""
import os
import re
from decimal import Decimal
from fractions import Fraction

from prajna.clock import cutoff as phase_cutoff
from prajna.contracts import MonthlyEqualWeightBenchmark
from prajna.data.etf_events import session_issue
from prajna.market.pit import available_by, observed_signal_clock, observed_signal_cutoff
from prajna.registry.packages import load_package, strategies_root


def frozen_package(workspace, symbols, strategy, parameters=None, environment_lock=None):
    if not isinstance(strategy, str) or not re.fullmatch("[a-z][a-z0-9_]*", strategy):
        raise ValueError("Expected a named strategy package")
    root = strategies_root(os.getenv("PRAJNA_STRATEGIES_DIR", workspace / "PrajnaStrategies"))
    path = root / strategy
    if path.resolve() != path:
        raise PermissionError("Expected a direct strategy package")
    package = load_package(path, environment_lock=environment_lock, workspace=workspace)
    manifest = package.manifest
    requirement, = manifest.data_requirements
    declared = sorted(requirement.universe)
    subset = (getattr(requirement, "allow_subset", False) and symbols and
              symbols == sorted(set(symbols)) and set(symbols) < set(declared))
    if (manifest.strategy_id != path.name or requirement.market != "cn_etf"
            or requirement.frequency != "1d" or requirement.price_basis != "unadjusted"
            or requirement.date_axis != "authority" or (declared != symbols and not subset)
            or manifest.execution_policy != "actual-open-lot-v1"
            or manifest.benchmark != MonthlyEqualWeightBenchmark(constituents=declared)
            or observed_signal_clock(manifest.schedule_policy) != observed_signal_clock()
            or set(manifest.history_requirements) - {"bars"}):
        raise PermissionError("Unexpected ETF strategy contract")
    params = package.normalized_parameters(parameters)
    count = max(manifest.warmup_sessions, manifest.history_requirements.get("bars", 0))
    if "window" in params and (type(params["window"]) is not int or not 0 < params["window"] <= count):
        raise ValueError("Unexpected frozen ETF history")
    return package, params, count


def require_study_range(package, days, period):
    bounds = package.manifest.data_requirements[0].history_range
    if len(days)-period < 2 or (bounds != "auto" and (days[0] < bounds.start or days[-1] > bounds.end)):
        raise ValueError("Outside frozen ETF history")


class Portfolio:
    """Extracted FixedPanel and PortfolioPanel views. Keep missing bars distinct from marks."""

    def __init__(self, grant, projection, *, days=None, opening=False):
        self.symbols = grant["symbols"]
        calendar = grant["calendar"]
        days = calendar if days is None else list(days)
        if not days:
            raise ValueError("Missing ETF sessions")
        self.start = calendar.index(days[0])
        end = self.start + len(days)
        if calendar[self.start:end] != days:
            raise PermissionError("Expected consecutive ETF sessions")
        self.days = calendar[:end]
        self.dates = self.days[grant["period"]:]
        opening_day = days[-1] if opening else None
        sessions = set(days)
        deadlines = {(d, phase): phase_cutoff(d, phase) for d in days for phase in ("open", "close")} if (
            grant.get("time_basis") == "point_in_time") else {}
        cells = {}
        for row in projection["observations"]:
            d, s, field = key = row["session"], row["symbol"], row["field"]
            if (d not in sessions or s not in self.symbols or key in cells
                    or field not in ("etf_open", "etf_close", "suspended")
                    or (d == opening_day and field == "etf_close")):
                raise PermissionError("Outside ETF phase projection")
            phase = "close" if field == "etf_close" else "open"
            if deadlines and not available_by(row.get("available_at"), deadlines[d, phase]):
                raise PermissionError("Late ETF observation")
            cells[key] = row
        self.visible = {(d, s): cell.get("available_at") for (d, s, f), cell in cells.items() if f == "etf_close"}
        self.exploration = projection.get("exploration_only") is True or (
            "exploration_only" not in projection and all(
                cell.get("release", {}).get("kind") == "exploratory_assumption"
                for (_, _, f), cell in cells.items() if f == "etf_close"
            )
        )
        self.splits, events = {}, {}
        for e in projection["share_events"]:
            if e["effective_date"] not in sessions or e["symbol"] not in self.symbols:
                raise PermissionError("Outside ETF event projection")
            events[e["effective_date"], e["symbol"]] = e
            ratio = Fraction(e["ratio"])
            self.splits.setdefault(e["effective_date"], {})[e["symbol"]] = (ratio.numerator, ratio.denominator, e.get("rounding"))
        self.quotes, self.marks, self.suspended = {}, {}, {}
        for s in self.symbols:
            last, source, factor = None, None, Fraction(1)
            for d in days:
                price, close, status = (cells.get((d, s, f)) for f in ("etf_open", "etf_close", "suspended"))
                event = events.get((d, s))
                if status is None:
                    raise ValueError("Missing ETF status")
                if d == opening_day and price is not None:
                    if status["value"] is not False or event:
                        raise ValueError("Unverified ETF opening")
                    self.quotes[d, s] = Decimal(price["value"]), None
                    continue
                issue = session_issue(has_open=price is not None, has_close=close is not None,
                                      suspended=status["value"], has_previous=last is not None, event=event)
                if issue == "confirmed_halt":
                    self.suspended[d, s] = last
                    if event:
                        ratio = Fraction(event["ratio"])
                        factor *= ratio
                        last = last * ratio.denominator / ratio.numerator
                elif issue or status["value"] is not False:
                    raise ValueError("Unverified ETF opening or valuation")
                else:
                    last, source = Decimal(close["value"]), d
                    self.quotes[d, s] = Decimal(price["value"]), last
                if d != opening_day:
                    self.marks[d, s] = last, source, factor

    def mark(self, symbol, index, cutoff):
        if not 0 <= index < len(self.dates) or (self.dates[index], symbol) not in self.marks:
            raise PermissionError("No ETF valuation for this phase")
        return {"price": self.marks[self.dates[index], symbol][0]}

    def decision_inputs(self, index, cutoff, count):
        if not 0 <= index < len(self.dates) or (self.dates[index], self.symbols[0]) not in self.marks:
            raise PermissionError("No ETF decision for this phase")
        today = self.dates[index]
        if cutoff != observed_signal_cutoff(today, observed_signal_clock()):
            raise PermissionError("Unexpected decision cutoff")
        stop = len(self.days) - len(self.dates) + index
        if not 0 <= count <= stop - self.start:
            raise ValueError("Missing prehistory")
        prior = self.days[stop-count:stop]

        def rows(day):
            bars = {}
            for s in self.symbols:
                if (day, s) in self.quotes:
                    bars[s] = dict(close=float(self.quotes[day, s][1]), available_at=self.visible[day, s])
            return bars

        def marked(day):
            result = {}
            for s in self.symbols:
                price, source, factor = self.marks[day, s]
                if not self.exploration and not available_by(self.visible[source, s], cutoff):
                    raise PermissionError("ETF valuation unavailable at decision")
                value = Fraction(price) * factor / self.marks[today, s][2]
                result[s] = dict(price=float(value), source_date=source,
                                 basis="observed_close" if source == day else "carried_forward_prior_close")
            return result

        history = {"bars": [dict(session=d, rows=[dict(symbol=s, **r) for s, r in rows(d).items()]) for d in prior]} if count else {}
        current = rows(today)
        return history, dict(date_axis="native_etf", same_session_bars=current, missing_history_bars={},
                             missing_same_session=sorted(set(self.symbols) - current.keys()),
                             same_session_valuations=marked(today),
                             valuation_history=[dict(session=d, marks=marked(d)) for d in prior])
