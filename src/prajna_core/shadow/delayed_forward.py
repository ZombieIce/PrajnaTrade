"""Mode B delayed daily proxy; pure transition before the account owner's commit.

Only Data-custody-checked day packets may be consumed by an account owner.
These calculations and detached records do not grant activation or execution.
"""

from copy import deepcopy
from datetime import datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.etf_portfolio import run_delayed_forward_phase_economics
from prajna_core.data.etf_threshold import (
    DELAYED_FORWARD_PHASE_PURPOSE,
    DELAYED_FORWARD_PHASE_SCOPE,
)

_SH = ZoneInfo("Asia/Shanghai")
_MODE = "daily_delayed"
_ROLES = {"candidate", "benchmark", "buy_hold"}


def _symbols(identity):
    if ((identity.get("data_kind"), identity.get("mode")) not in (("real", "forward"), ("synthetic", "forward_drill"))
            or (identity.get("data_kind") == "synthetic" and identity.get("tracking_mode") != "daily_delayed")
            or set(identity["account_roles"]) != _ROLES):
        raise ValueError("Expected original independent forward account and three roles")
    return sorted(set().union(*(role["members"] for role in identity["account_roles"].values())) - {"CASH"})


def _packet_rows(packet, symbols, *, now, day, phase):
    if (packet["previous_day"] != day or packet["members"] != symbols or set(packet["rows"]) != set(symbols)
            or packet["data_mode"] != "delayed_daily_open_proxy" or packet["actual_forward"] is not False
            or packet["incomplete_members"]):
        raise ValueError("Unverified complete previous daily member scope")
    sha256_text(packet["source_version"], "daily source")
    sha256_text(packet["packet_digest"], "daily packet")
    receipt, read = (datetime.fromisoformat(packet[k]) for k in ("received_at", "read_at"))
    if not (day < receipt.astimezone(_SH).date().isoformat() and receipt <= read <= now):
        raise ValueError("Daily receipt and processing chronology differs")
    rows, events = [], []
    for symbol in symbols:
        row = packet["rows"][symbol]
        # B never treats daily tradestatus or a later resumed first quote
        # as opening eligibility. Abnormal/missing rows stop the new ledger.
        if (row["symbol"] != symbol or row["status"] != "normal" or row["opening_status"] != "normal"
                or row["share_events"] is None or any(row[key] is None or not Decimal(row[key]).is_finite()
                    or Decimal(row[key]) <= 0 for key in ("open", "close", "previous_close"))):
            raise ValueError("Delayed daily opening/closing or event evidence requires HOLD")
        if any(event.get("reason") or event["full_day_halt"] for event in row["share_events"]):
            raise ValueError("Delayed opening share-event evidence conflicts")
        events.extend(row["share_events"])
        fields = {"etf_open": row["open"], "opening_suspended": False}
        if phase == "closing":
            fields.update(etf_close=row["close"], closing_suspended=False)
        for field, value in fields.items():
            facts = {"session": day, "symbol": symbol, "field": field, "value": value,
                     "unit": "flag" if field.endswith("suspended") else "CNY/unit",
                     "grade": "L3", "reason": "delayed_daily_price_proxy",
                     "effective_at": packet["received_at"], "release": {"upper": packet["read_at"]}}
            rows.append({**facts, "record_id": digest([packet["source_version"], facts])})
    return rows, events


def _projection(identity, packet, history, *, previous, now, phase):
    symbols = _symbols(identity)
    day = packet["previous_day"]
    history_days = [item["previous_day"] for item in history]
    if previous is None:
        warmup = history_days
        dates = [day]
    else:
        if history:
            raise ValueError("Incremental daily proxy uses sealed previous valuation only")
        n = identity["warmup_sessions"]
        warmup = previous["rolling_days"][-max(n, 1):-1]
        dates = [previous["snapshot"]["date"], day]
    rows, events = [], []
    for historical in history:
        values, share = _packet_rows(historical, symbols, now=now, day=historical["previous_day"], phase="closing")
        rows.extend(values)
        events.extend(share)
    current, share = _packet_rows(packet, symbols, now=now, day=day, phase=phase)
    rows.extend(current)
    events.extend(share)
    return {"scope": DELAYED_FORWARD_PHASE_SCOPE, "purpose": DELAYED_FORWARD_PHASE_PURPOSE,
            "data_kind": identity["data_kind"], "actual_forward": False, "formal_validation_eligible": False,
            "shadow_eligible": False, "status": "completed", "clock": identity["clock"],
            "processing_at": now.isoformat(), "warmup": warmup, "dev_calendar": dates,
            "selection": {"symbols": symbols, "fields": ["etf_open", "etf_close", "opening_suspended", "closing_suspended"]},
            "observations": rows, "share_events": events}


def calculate_daily_close(identity, package, parameters, *, packet, history, previous, prefix, calendar, checked_at, checkpoint):
    """Run only one previous economic day; a genesis seed is returned separately.

    The fixed processing clock is *not* the market's open or close time.
    Prefix contains the sealed genesis strategy seed plus later actual proxy days.
    """
    if (not isinstance(checked_at, datetime) or checked_at.utcoffset() is None
            or list(calendar) != sorted(set(calendar))):
        raise ValueError("Expected actual aware processing time and exact authoritative calendar")
    local = checked_at.astimezone(_SH)
    today = local.date().isoformat()
    if today not in calendar or calendar.index(today) == 0 or packet["decision_day"] != today:
        raise ValueError("Daily update date differs from actual next trading session")
    day = calendar[calendar.index(today)-1]
    if packet["previous_day"] != day:
        raise ValueError("Daily update requires exact previous trading session")
    count = identity["warmup_sessions"]
    at = calendar.index(day)
    if previous is None:
        if prefix or at < count or [p["previous_day"] for p in history] != list(calendar[at-count:at]):
            raise ValueError("Genesis daily decision needs exact preceding indicator window")
    elif (not prefix or prefix[-1] != previous["snapshot"]
          or previous["snapshot"]["date"] != calendar[at-1]
          or previous["plan"]["day"] != day):
        raise ValueError("Delayed daily continuation differs from the prior locked plan")
    if previous is not None:
        marks = previous["valuation_archive"][previous["snapshot"]["date"]]
        for symbol, row in packet["rows"].items():
            if (row["share_events"] or row["previous_close"] is None or marks[symbol]["mark"]["price"] is None
                    or Decimal(row["previous_close"]) != Decimal(str(marks[symbol]["mark"]["price"]))):
                raise ValueError("Prior daily close or share action differs from sealed raw valuation; HOLD")
    lock_next = bool(packet["can_lock_today"] and local.time() < time(9, 10))
    checkpoint()
    opening_input = _projection(identity, packet, history, previous=previous, now=local, phase="opening")
    close_input = _projection(identity, packet, history, previous=previous, now=local, phase="closing")
    native = {"options": identity["cost_rules"], "checkpoint": checkpoint, "account_roles": identity["account_roles"],
              "expected_prefix": prefix, "resume_state": previous["resume_state"] if previous else None,
              "valuation_archive": previous["valuation_archive"] if previous else None}
    opening = run_delayed_forward_phase_economics(opening_input, package, parameters, **native)
    if previous is None and any(book["fills"] for book in opening["accounts"].values()):
        raise ValueError("Daily seed cannot fabricate earlier trades")
    if previous is not None:
        for role, book in opening["accounts"].items():
            expected = previous["plan"]["orders"][role]
            if book["pending_order"] != expected:
                raise ValueError("Delayed settlement differs from the immutable original order")
    closed = run_delayed_forward_phase_economics(close_input, package, parameters, opening=opening,
                                                 lock_next=lock_next, **native)
    continuation = closed.pop("resume_state")
    valuation = deepcopy(previous["valuation_archive"]) if previous else {}
    valuation.update(closed.pop("valuation_archive"))
    orders = {role: book["signal"] for role, book in closed["accounts"].items()}
    if not lock_next and any(order is not None for order in orders.values()):
        raise ValueError("Missed plan cutoff cannot generate a replacement order")
    plan = {"day": today, "status": "locked" if lock_next else "no_plan", "locked_at": local.isoformat() if lock_next else None,
            "reason": None if lock_next else "missed_cutoff", "input_digest": packet["packet_digest"], "orders": orders}
    checkpoint()
    return {"mode": _MODE, "seed": previous is None, "processed_at": local.isoformat(), "source_version": packet["source_version"],
            "packet_digest": packet["packet_digest"], "data_received_at": packet["received_at"],
            "data_read_at": packet["read_at"], "source_read_at": packet.get("actual_read_at"), "opening": opening, "snapshot": closed, "resume_state": continuation,
            "valuation_archive": valuation, "rolling_days": list(calendar[max(0,at-max(count,1)+1):at+1]),
            "plan": plan}
