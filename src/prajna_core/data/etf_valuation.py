"""ETF valuation is not a market quote. Keep the native execution panel intact."""

from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
from fractions import Fraction
from math import ceil, floor

from prajna_core.data.etf_events import session_issue, share_events, validated_events
from prajna_core.data.etf_income import DividendLedger, reviewed_income
from prajna_core.data.etf_threshold import (
    FixedPanel,
    daily_panel,
    delayed_daily_cell,
    delayed_forward_phase_projection,
    real_forward_phase_projection,
)
from prajna_core.data.etf_threshold_model import assumed_daily_cell
from prajna_core.market.etf_valuation import UNUSUAL_MOVE
from prajna_core.market.pit import available_by, observed_signal_cutoff, session_cutoff


@dataclass(frozen=True, kw_only=True)
class PortfolioPanel(FixedPanel):
    marks: dict
    flags: dict
    factors: dict
    events: dict
    opening_conflicts: set
    jumps: set
    income_epochs: dict = field(default_factory=dict)
    income_proof: dict | None = None
    income: DividendLedger | None = None
    distributions: dict = field(default_factory=dict)
    changes: list = field(default_factory=list)
    carried: dict = field(default_factory=dict)
    opening_marks: dict = field(default_factory=dict)
    opening_references: dict | None = None
    unresolved: set = field(default_factory=set)

    def for_ledger(self, *, capture_opening_references=False):
        # A rounding residual belongs to one account, never to the shared market series.
        return replace(self, income=DividendLedger(self.income_proof, self.dates[0]) if self.income_proof else None,
                       changes=[], carried={}, opening_marks={}, opening_references={} if capture_opening_references else None, unresolved=set(),
                       flags={day: dict(rows) for day, rows in self.flags.items()})

    def openings(self, day):
        prices, blocked = super().openings(day)
        for symbol in self.unresolved:
            prices.pop(symbol, None)
            blocked[symbol] = "missing_event_evidence"
        return prices, blocked

    def unit_value(self, day, symbol, price):
        return self.carried.get((day, symbol), Fraction(str(price)))

    def before_open(self, index, shares):
        day = self.dates[index]
        changed = {}
        if self.opening_references is not None:
            self.opening_references.clear()
        if not index:
            return changed  # No account inherits positions from prehistory.
        prior = self.dates[index - 1]
        for symbol, held in shares.items():
            if not held:
                continue
            key = day, symbol
            previous = self.marks[prior, symbol]["price"]
            reference = self.unit_value(prior, symbol, previous) if previous is not None else None
            event = self.events.get(key)
            prior_conflict = self.flags.get(prior, {}).get(symbol) == "missing_event_evidence"
            if symbol in self.unresolved or prior_conflict or key in self.opening_conflicts:
                # A fresh quote cannot establish an unresolved registered quantity.
                self.unresolved.add(symbol)
                self.flags.setdefault(day, {})[symbol] = "missing_event_evidence"
                continue
            if event:
                # Calendar validation guarantees the previous session was the record date.
                rounding = ceil if event["rounding"] == "ceil" else floor
                quantity = rounding(Fraction(str(held)) * Fraction(event["ratio"]))
                if not quantity:
                    self.unresolved.add(symbol)
                    self.flags.setdefault(day, {})[symbol] = "missing_event_evidence"
                    continue
                changed[symbol] = quantity
                self.changes.append({"session": day, "symbol": symbol, "old_shares": held,
                                     "new_shares": quantity, "ratio": event["ratio"], "rounding": event["rounding"]})
                if reference is not None:
                    reference *= Fraction(str(held)) / quantity
            if reference is not None:
                if key in self.distributions:
                    # Cash per registered OLD unit. Use the account's actual converted
                    # quantity for the account reference (rounding can differ from market).
                    reference -= self.distributions[key] * Fraction(str(held)) / Fraction(str(changed.get(symbol, held)))
                if reference <= 0:
                    self.opening_marks[key] = None
                    continue
                if self.opening_references is not None:
                    self.opening_references[key] = reference
                self.opening_marks[key] = float(reference)
                if self.flags.get(day, {}).get(symbol) == "confirmed_halt":
                    self.carried[key] = reference
        return changed

    def opening_recovery_state(self, day):
        """Exact account-specific references computed by the original opening."""
        if self.opening_references is None:
            raise ValueError("Opening recovery references were not captured")
        return {"references": {symbol: str(value) for (session, symbol), value in self.opening_references.items()
                               if session == day},
                "unresolved": sorted(self.unresolved)}

    def restore_opening_state(self, day, state, changes):
        """Restore settled opening marks without applying the share action again."""
        if (set(state) != {"references", "unresolved"} or not set(state["references"]) <= set(self.symbols)
                or not set(state["unresolved"]) <= set(self.symbols)
                or not self.unresolved <= set(state["unresolved"])
                or any(change["session"] != day for change in changes)):
            raise ValueError("Invalid immutable opening valuation state")
        self.unresolved.update(state["unresolved"])
        self.changes.extend(deepcopy(changes))
        for symbol, value in state["references"].items():
            reference = Fraction(value)
            if reference <= 0:
                raise ValueError("Nonpositive recorded opening valuation reference")
            key = day, symbol
            if self.opening_references is not None:
                self.opening_references[key] = reference
            self.opening_marks[key] = float(reference)
            if self.flags.get(day, {}).get(symbol) == "confirmed_halt":
                self.carried[key] = reference
        for symbol in self.unresolved:
            self.flags.setdefault(day, {})[symbol] = "missing_event_evidence"

    def market_valuation_archive(self):
        """Sealed non-economic market mark/factor state for the fixed initial window."""
        days = [*self.prehistory, *self.dates]
        return {day: {symbol: {"mark": deepcopy(self.marks[day, symbol]), "factor": str(self.factors[day, symbol]),
                               "flag": self.flags.get(day, {}).get(symbol)}
                      for symbol in self.symbols} for day in days}

    def continuation_state(self, day):
        """Account-owned final marks and carry references for the adjacent day."""
        return {"day": day, "marks": {symbol: deepcopy(self.marks[day, symbol]) for symbol in self.symbols},
                "flags": deepcopy(self.flags.get(day, {})), "unresolved": sorted(self.unresolved),
                "carried": {symbol: str(value) for (session, symbol), value in self.carried.items() if session == day},
                "changes": deepcopy([item for item in self.changes if item["session"] == day])}

    def restore_continuation(self, day, state):
        """Only use prior sealed marks, no previous share conversion or economic action."""
        if (state["day"] != day or state["marks"] != {symbol: self.marks[day, symbol] for symbol in self.symbols}
                or not set(state["unresolved"]) <= set(self.symbols) or not set(state["carried"]) <= set(self.symbols)
                or any(item["session"] != day for item in state["changes"])):
            raise ValueError("Rolling prior marks differ from the immutable completed day")
        prior_flags = dict(self.flags.get(day, {}))
        for symbol in state["unresolved"]:
            prior_flags[symbol] = "missing_event_evidence"
        if prior_flags != state["flags"]:
            raise ValueError("Rolling prior valuation flags differ from complete day")
        self.unresolved.update(state["unresolved"])
        if prior_flags:
            self.flags[day] = prior_flags
        self.carried.update({(day, symbol): Fraction(value) for symbol, value in state["carried"].items()})
        self.changes.extend(deepcopy(state["changes"]))

    def decision_inputs(self, index, cutoff, count):
        # Preserve the existing observed-bars contract for editable packages.
        history, view = super().decision_inputs(index, cutoff, count)
        day = self.dates[index]

        def valuations(session):
            return {s: {"price": value, "source_date": self.marks[session, s]["source_date"],
                        "basis": ("carried_forward_prior_close" if self.flags.get(session, {}).get(s) == "confirmed_halt"
                                  else "observed_close")}
                    for s in self.symbols if (value := self.valuation_price(session, s, day)) is not None}

        view["same_session_valuations"] = valuations(day)
        if count:
            view["valuation_history"] = [
                {"session": frame["session"], "marks": valuations(frame["session"])} for frame in history["bars"]
            ]
        return history, view

    def valuation_price(self, day, symbol, asof):
        # Only convert older values into units already effective by this decision.
        # Use the market ratio, never this account's entitlement/rounding residual.
        key = day, symbol
        if not self.bars[key]["signal_eligible"] and self.flags.get(day, {}).get(symbol) != "confirmed_halt":
            return None
        if self.income_epochs and self.income_epochs[key] != self.income_epochs[asof, symbol]:
            return None  # A risk/lookback window must not bridge a missing ex-date quote.
        price = self.marks[key]["price"]
        if price is None or self.factors[key] == self.factors[asof, symbol]:
            return price
        return float(Fraction(str(price)) * self.factors[key] / self.factors[asof, symbol])

    def risk_window(self, history, day):
        days = [*(frame["session"] for frame in history["bars"]), day]
        coverage = {}
        for symbol in self.symbols:
            halt_days = longest = streak = observed = 0
            for session in days:
                if self.flags.get(session, {}).get(symbol) == "confirmed_halt":
                    halt_days += 1
                    streak += 1
                    longest = max(streak, longest)
                else:
                    streak = 0
                    observed += self.valuation_price(session, symbol, day) is not None
            coverage[symbol] = {"observed_quotes": observed, "halt_days": halt_days, "longest_halt": longest,
                                "usable": observed + halt_days == len(days)}
        return {"session": day, "window": len(days) - 1, "by_symbol": coverage,
                "warning": "halt_marks_may_understate_risk" if any(r["halt_days"] for r in coverage.values()) else None}

    def mark(self, symbol, index, cutoff):
        opening = cutoff == session_cutoff(self.dates[index], opening=True)
        if opening and not index:
            return super().mark(symbol, index, cutoff)
        key = self.dates[index], symbol
        result = self.marks[self.dates[index - int(opening)], symbol]
        if symbol in self.unresolved:
            return {"source_date": None, "age_observed_days": None, "price": None, "adjusted_close": None}
        if opening:
            return {**result, "price": self.opening_marks.get(key, result["price"])}
        if key in self.carried:
            return {**result, "price": float(self.carried[key])}
        return result


def _status(row, cutoff, modeled):
    if row is None or row.get("unit", "flag") != "flag" or not available_by(row["effective_at"], cutoff):
        return None
    if ((modeled and assumed_daily_cell(row))
            or (row["grade"] in ("L1", "L2") and available_by(row["release"]["upper"], cutoff))):
        return row["value"]
    return None


def portfolio_panel(projection, *, symbols, prehistory, research_income=None, phase_status=False, sealed_valuation=None):
    delayed = phase_status and delayed_forward_phase_projection(projection)
    raw = daily_panel(projection, symbols=symbols, prehistory=prehistory, modeled=projection["data_kind"] == "real" and not (phase_status and (real_forward_phase_projection(projection) or delayed)),
                      phase_status=phase_status)
    status = {(r["session"], r["symbol"]): r for r in projection["observations"] if r["field"] == "suspended"}
    opening_status = status
    if phase_status:
        opening_status = {(r["session"], r["symbol"]): r for r in projection["observations"]
                          if r["field"] == "opening_suspended"}
        status = {(r["session"], r["symbol"]): r for r in projection["observations"]
                  if r["field"] == "closing_suspended"}
    days = [*raw.prehistory, *raw.dates]
    if sealed_valuation is not None:
        # Only the explicit synthetic continuation supplies previously verified
        # valuation state. Old data days are not evaluated again.
        if (not phase_status or len(raw.dates) != 2 or set(sealed_valuation) != set(days[:-1])
                or any(set(items) != set(symbols) for items in sealed_valuation.values())):
            raise ValueError("Exact sealed rolling valuation date/symbol window required")
    income = projection.get("dividend_evidence")
    if research_income is not None:
        from prajna_core.data.etf_income_research import SCOPE

        if (research_income != income or income.get("tier") != "personal_research_only"
                or income.get("scope") != SCOPE or income.get("data_kind") != projection["data_kind"]
                or set(income.get("coverage", {})) != set(symbols)
                or any((row.get("from"), row.get("through")) != (days[0], days[-1])
                       for row in income["coverage"].values())):
            raise ValueError("Invalid personal Discovery income binding")
    if research_income is None and income is not None and income != reviewed_income(symbols, days):
        raise ValueError("Unverified ETF dividend evidence or coverage")
    distributions = {(n["ex_date"], n["symbol"]): Fraction(n["amount"]) for n in income["notices"]
                     } if income and income["complete"] else {}
    selected = validated_events(projection.get("share_events", []), symbols, days)
    if raw.modeled and selected != share_events(symbols, days, data_kind="real"):
        raise ValueError("Mismatch between reviewed public ETF terms and selected execution evidence")
    events = {(e["effective_date"], e["symbol"]): e for e in selected}
    marks, flags, factors, epochs = {}, {}, {}, {}
    opening_conflicts, jumps = set(), set()
    for symbol in symbols:
        previous = source = age = None
        factor, epoch = Fraction(1), 0
        for day in days:
            key = day, symbol
            if sealed_valuation is not None and day != days[-1]:
                row = sealed_valuation[day][symbol]
                mark = row["mark"]
                if (set(row) != {"mark", "factor", "flag"} or set(mark) != {"source_date", "age_observed_days", "price", "adjusted_close"}
                        or mark["adjusted_close"] is not None):
                    raise ValueError("Incomplete sealed price-only rolling valuation mark")
                previous, source, age = mark["price"], mark["source_date"], mark["age_observed_days"]
                factor = Fraction(row["factor"])
                if factor <= 0:
                    raise ValueError("Invalid sealed market factor")
                if row["flag"] is not None:
                    flags.setdefault(day, {})[symbol] = row["flag"]
                marks[key], factors[key] = deepcopy(mark), factor
                continue
            bar = raw.bars[key]
            event = events.get(key)
            cutoff = observed_signal_cutoff(day, projection["clock"])
            historical_real = phase_status and real_forward_phase_projection(projection) and day in raw.prehistory
            status_cutoff = observed_signal_cutoff(raw.dates[-1], projection["clock"]) if historical_real else cutoff
            opening_status_cutoff = status_cutoff if historical_real else session_cutoff(day, opening=True)
            if delayed:
                status_cutoff = opening_status_cutoff = datetime.fromisoformat(projection["processing_at"])
                current_status = status.get(key)
                halt = current_status["value"] if delayed_daily_cell(current_status, status_cutoff) else None
            else:
                halt = _status(status.get(key), status_cutoff, raw.modeled)
            if phase_status and halt is True:
                # A close-only halt cannot prove an all-day halt or carry a stale mark.
                halt = _status(opening_status.get(key), opening_status_cutoff, False) is True
            issue = session_issue(
                has_open=raw.evidence[key]["open"] is not None, has_close=bar["close"] is not None,
                suspended=halt, has_previous=previous is not None,
                event=event,
            )
            if (phase_status and issue == "missing_open" and halt is False and bar["signal_eligible"]
                    and _status(opening_status.get(key), opening_status_cutoff, False) is True):
                # A separately proven opening halt is not missing opening evidence.
                # Keep the opening blocked and evaluate the timely resumed close normally.
                issue = None
            if event and not event.get("reason"):
                factor *= Fraction(event["ratio"])
            if event and (event.get("reason") or event["full_day_halt"]):
                # Only a contemporaneous contradiction can alter the opening. A
                # conflicting EOD report invalidates the close and subsequent units.
                opening = session_cutoff(day, opening=True)
                proof = raw.evidence[key]["open"]
                quoted = (proof and proof["grade"] in ("L1", "L2")
                          and available_by(proof["effective_at"], opening)
                          and available_by(proof["release_upper"], opening))
                if event.get("reason") or quoted or _status(opening_status.get(key), opening, False) is False:
                    opening_conflicts.add(key)
                raw.evidence[key]["reason"] = ("missing_event_evidence" if key in opening_conflicts
                                                else "announced_full_day_halt")
            if event and not event.get("reason") and previous is not None:
                previous = float(Fraction(str(previous)) / Fraction(event["ratio"]))
            distribution = distributions.get(key, Fraction(0))
            split = Fraction(event["ratio"]) if event and not event.get("reason") else Fraction(1)
            per_new_unit = distribution / split
            if previous is not None and distribution:
                previous = float(Fraction(str(previous)) - per_new_unit)
                if previous <= 0:
                    if issue == "confirmed_halt":
                        issue = "missing_quote"
                    previous = None
            if issue in (None, "missing_open") and previous and abs(bar["close"] / previous - 1) > UNUSUAL_MOVE:
                jumps.add(key)
                issue = issue or "anomalous_price_jump"
            if issue:
                flags.setdefault(day, {})[symbol] = issue
            if issue == "confirmed_halt":
                age += 1
            else:
                previous = None if issue == "missing_event_evidence" else bar["close"]
                source, age = (day, 0) if previous else (None, None)
            if distribution:
                if previous is None or previous <= 0 or (not bar["signal_eligible"] and issue != "confirmed_halt"):
                    # No rescaling before the gap, no switch of policy for previous decisions.
                    epoch += 1
                else:
                    factor *= 1 + per_new_unit / Fraction(str(previous))
            if distributions:
                epochs[key] = epoch
            factors[key] = factor
            marks[key] = {"source_date": source, "age_observed_days": age, "price": previous, "adjusted_close": None}
    return PortfolioPanel(**vars(raw), marks=marks, flags=flags, events=events, factors=factors,
                          opening_conflicts=opening_conflicts, jumps=jumps, income_proof=income, distributions=distributions, income_epochs=epochs)
