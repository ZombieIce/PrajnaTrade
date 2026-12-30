"""Limited, reviewed public ETF terms for personal Discovery. Not an event feed."""

from datetime import date
from decimal import Decimal, InvalidOperation

from prajna_core.contracts.schema import digest

# Versioned with the package. Only the original advance notice is evidence
# here, not the subsequent confirmation, NAV or a retrospectively adjusted bar.
_SHARE_TERMS = (
    {
        "symbol": "512100", "record_date": "2022-09-01", "effective_date": "2022-09-02",
        "known_on": "2022-08-24", "ratio": "0.36555",  # new units per registered old unit
        "rounding": "ceil", "full_day_halt": True,
        "source": ("https://www.sse.com.cn/disclosure/fund/announcement/c/new/"
                   "2022-08-24/512100_20220824_1_x5QccCZk.pdf"),
    },
    {
        "symbol": "513500", "record_date": "2022-03-28", "effective_date": "2022-03-29",
        "known_on": "2022-03-18", "ratio": "2",  # two new units per registered old unit
        # Integer units double exactly; the existing rounding step is a no-op.
        "rounding": "floor", "full_day_halt": True,
        "source": ("https://www.sse.com.cn/disclosure/fund/announcement/c/new/"
                   "2022-03-18/513500_20220318_1_ZwC16pmA.pdf"),
    },
)


def _usable(terms, previous):
    # A publication date does not establish any intraday availability. Only
    # support the immediate next-session conversion of registered holdings.
    if terms.keys() != {"symbol", "record_date", "effective_date", "known_on",
                        "ratio", "rounding", "full_day_halt", "source"}:
        return False
    try:
        ratio = Decimal(terms["ratio"])
        return (previous is not None and terms["record_date"] == previous
                and date.fromisoformat(terms["known_on"]) < date.fromisoformat(previous)
                and isinstance(terms["source"], str) and terms["source"].startswith("https://www.sse.com.cn/disclosure/")
                and isinstance(terms["ratio"], str) and ratio.is_finite() and ratio > 0 and ratio != 1
                and terms["rounding"] in ("ceil", "floor")
                and type(terms["full_day_halt"]) is bool)
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return False


def share_events(symbols, days, *, data_kind):
    """Select only authorized warmup + Development terms for the operator plan."""
    if data_kind != "real":
        return []
    return validated_events(_SHARE_TERMS, symbols, days)


def validated_events(terms_list, symbols, days):
    """Check the operator's selected terms again before replaying a projection."""
    previous = dict(zip(days[1:], days[:-1], strict=True))
    selected = {}
    for terms in terms_list:
        symbol, day = key = terms["symbol"], terms["effective_date"]
        if symbol not in symbols or day not in days:
            continue
        if not _usable(terms, previous.get(day)) or (key in selected and selected[key] != terms):
            selected[key] = {"symbol": symbol, "effective_date": day, "reason": "missing_event_evidence"}
        else:
            selected[key] = dict(terms)
    return sorted(selected.values(), key=lambda item: (item["effective_date"], item["symbol"]))


def session_issue(*, has_open, has_close, suspended, has_previous, event):
    """Classify admitted fields, not price levels or intraday execution eligibility."""
    if event and event.get("reason"):
        return "missing_event_evidence"
    announced = event and event["full_day_halt"]
    if announced and (has_open or has_close or suspended is False):
        return "missing_event_evidence"
    if not has_open and not has_close and (announced or suspended is True):
        return "confirmed_halt" if has_previous else "missing_previous_close"
    if not has_close:
        return "missing_quote"
    return None if has_open else "missing_open"


_DISCOVERY_FIELDS = {"etf_close", "etf_open", "suspended"}
_FLAGS = {digest({"value": value, "unit": "flag"}): value for value in (False, True)}


def _session_state(cells, event, has_previous):
    # Use only previously admitted flag fingerprints; do not open partitions,
    # infer a value from an absent status or count a mark as a price field.
    issue = session_issue(
        has_open="etf_open" in cells, has_close="etf_close" in cells,
        suspended=_FLAGS.get(cells.get("suspended")), has_previous=has_previous, event=event,
    )
    return issue, issue in (None, "confirmed_halt", "missing_open")


def native_etf_coverage(selected, admitted, days, data_kind):
    """Only count already admitted fields. This is not a claim of tradability."""
    present = {s: {f: {} for f in selected["fields"]} for s in selected["symbols"]}
    for row in admitted:
        present[row["symbol"]][row["field"]][row["session"]] = row["value_sha256"]
    terms = share_events(selected["symbols"], days, data_kind=data_kind)
    events = {(e["symbol"], e["effective_date"]): e for e in terms}
    totals = {}
    for symbol, fields in present.items():
        complete = set.intersection(*(set(by_day) for by_day in fields.values()))
        totals[symbol] = {
            "first_session": min(complete, default=None), "last_session": max(complete, default=None),
            "sessions": len(days), "complete_sessions": len(complete),
            "missing_fields": {field: len(days) - len(found) for field, found in fields.items()},
        }
        if fields.keys() == _DISCOVERY_FIELDS:
            has_previous = False
            for day in days:
                cells = {f: values[day] for f, values in fields.items() if day in values}
                issue, has_previous = _session_state(cells, events.get((symbol, day)), has_previous)
                if issue:
                    totals[symbol].setdefault("session_issues", []).append({"session": day, "reason": issue})
    return totals
