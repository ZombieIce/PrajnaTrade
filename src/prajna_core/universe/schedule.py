"""Frozen selection clocks over calendar sessions, never future trades."""

import calendar
import json
from datetime import date, timedelta

from prajna_core.contracts.schema import session
from prajna_core.data.calendar_preview import unique_sample_keys

CLOCKS = ("update", "calculate", "screen", "rebalance", "risk")


def _clock(value):
    if isinstance(value, str):
        if value == "daily" or value in {f"{p}_{edge}" for p in ("week", "month", "quarter")
                                         for edge in ("first", "last")}:
            return value
    if isinstance(value, dict) and len(value) == 1:
        n = value.get("every")
        if type(n) is int and n > 0:
            return value
        if value.get("event") in ("st", "suspended", "delisting_period"):
            return value
        dates = value.get("dates")
        if isinstance(dates, list) and dates:
            checked = {session(day, "clock date") for day in dates}
            if len(checked) == len(dates):
                return {"dates": sorted(checked)}
    raise ValueError("Invalid planning clock")


def _excludes_st(rule):
    """Can a known ST stock possibly survive? Do not apply a veto from just one union branch."""
    possible = []
    for step in rule["steps"]:
        if "operation" in step:
            left, right = (possible[i] for i in step["inputs"])
            op = step["operation"]
            result = {(a or b) if op == "union" else a and (b if op == "intersection" else not b)
                      for a in left for b in right}
        elif step.get("field") == "st":
            result = {step["value"]}
        elif "st" in step.get("exclude", ()) or step.get("market") == "cn_etf":
            result = {False}
        elif step.get("market") in ("cn_all", "cn_main_board"):
            result = {True}
        else:
            result = {False, True}
        possible.append(result)
    stages = rule.get("pipeline", {}).get("stages", ())
    return True not in possible[-1] or any(s.get("field") == "st" and not s["value"] for s in stages)


def plan_policy(raw, rule):
    try:
        config = json.loads(raw, object_pairs_hook=unique_sample_keys)
    except RecursionError:
        raise ValueError("Planning policy too deep") from None
    if (rule["type"] != "selection" or not isinstance(config, dict)
            or config.keys() - {*CLOCKS, "amount", "st", "delisting_period", "removal"}
            or type(config.get("amount")) is not int or not 0 < config["amount"] <= 2**53):
        raise ValueError("Expected a selection and positive per-name CNY amount")
    clocks = {key: _clock(config.get(key, "daily")) for key in CLOCKS}
    st = config.get("st", "next_open" if _excludes_st(rule) else "selection")
    period = config.get("delisting_period", "next_open")
    removal = config.get("removal", "rebalance")
    if (st not in ("selection", "next_open", "rebalance")
            or any(v not in ("next_open", "rebalance") for v in (period, removal))):
        raise ValueError("Invalid planning disposition")
    return {"amount": config["amount"], **clocks, "st": st, "delisting_period": period,
            "removal": removal}


def _period(day, frequency):
    d = date.fromisoformat(day)
    if frequency == "week":
        return d - timedelta(days=d.weekday()), d + timedelta(days=4 - d.weekday())
    months = 3 if frequency == "quarter" else 1
    first = d.month - (d.month - 1) % months
    last = first + months - 1
    begin = d.replace(month=first, day=1)
    end = d.replace(month=last, day=calendar.monthrange(d.year, last)[1])
    # The Build contract excludes weekend sessions even at a truncated edge.
    if begin.weekday() >= 5:
        begin += timedelta(days=7 - begin.weekday())
    end -= timedelta(days=max(0, end.weekday() - 4))
    return begin, end


def due(clock, days, index, start, events):
    """None means an incomplete calendar edge, not an inferred period boundary."""
    day = days[index]
    if clock == "daily":
        return True
    if isinstance(clock, dict):
        if "event" in clock:
            return events(day)[clock["event"]]
        if "every" in clock:
            return index % clock["every"] == 0
        return day in clock["dates"]
    frequency, edge = clock.split("_")
    first, last = _period(day, frequency)
    if edge == "first":
        if index:
            return days[index - 1] < first.isoformat()
        return True if start <= first.isoformat() else None
    if index + 1 < len(days):
        return days[index + 1] > last.isoformat()
    return True if last.isoformat() == day else None


def scheduled(policy, days, day, start, events):
    """Trace the last publication backwards; later updates never change a latched screen."""
    index = days.index(day)
    triggers = {k: due(policy[k], days, index, start, events) for k in CLOCKS}
    inputs = {}
    for key in ("screen", "calculate", "update"):
        while index >= 0:
            signal = due(policy[key], days, index, start, events)
            if signal is not False:
                if signal is None:  # Unknown event could supersede the last publication.
                    index = -1
                break
            index -= 1
        inputs[key] = days[index] if index >= 0 else None
    return triggers, inputs


def visible_policy(policy, days, day):
    visible = dict(policy)
    allowed = set(days[:days.index(day) + 1])
    for key in CLOCKS:
        clock = policy[key]
        if isinstance(clock, dict) and "dates" in clock:
            visible[key] = {"dates": [d for d in clock["dates"] if d in allowed]}
    return visible
