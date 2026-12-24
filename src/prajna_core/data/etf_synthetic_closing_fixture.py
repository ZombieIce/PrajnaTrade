"""Independent invented closing observations, never an opening/real quotation."""

import json
from decimal import Decimal

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.etf_forward_day_availability import checked_facts, phase_fields
from prajna_core.market.pit import session_cutoff

CLOSING_FIXTURE_RECIPES = (
    "shadow-forward-drill-timely-v1", "shadow-forward-drill-halt-v1", "shadow-forward-drill-late-query-v1",
    "shadow-forward-drill-missing-query-v1", "shadow-forward-drill-late-receipt-v1",
    "shadow-forward-phase-late-closing-v1", "shadow-forward-phase-missing-closing-v1",
    "shadow-forward-phase-closing-halt-v1", "shadow-forward-phase-conflicting-closing-v1",
)


def closing_packet(metadata, day):
    """Generate closing-only fixture fact, receipt and independent readback."""
    if (day not in metadata["calendar"] or metadata["fields"] != list(phase_fields("closing"))
            or metadata["recipe"] not in CLOSING_FIXTURE_RECIPES):
        raise ValueError("Closing fixture outside exact independent source scope")
    recipe, version = metadata["recipe"], digest(metadata)
    index = metadata["calendar"].index(day)
    records, full_day_halts = {}, []

    def stamp(clock):
        return f"{day}T{clock}:00+08:00"  # explicitly invented observation clock

    for i, symbol in enumerate(metadata["symbols"]):
        anomaly = i == 0 and day == "2025-04-02"
        full_halt = anomaly and recipe == "shadow-forward-drill-halt-v1"
        closing_halt = full_halt or i == 0 and recipe == "shadow-forward-phase-closing-halt-v1"
        if full_halt:
            full_day_halts.append(symbol)
        close = format((Decimal(1001 + i * 70 + index * (i % 3 + 1) * 2) / 100).normalize(), "f")
        previous = format((Decimal(1001 + i * 70 + (index - 1) * (i % 3 + 1) * 2) / 100).normalize(), "f")
        if i == 0 and recipe == "shadow-forward-phase-conflicting-closing-v1":
            previous = format((Decimal(previous) + 1).normalize(), "f")
        for field, value, unit in (("etf_close", None if closing_halt else close, "CNY/unit"),
                                   ("previous_close", previous, "CNY/unit"), ("closing_suspended", closing_halt, "flag"),
                                   ("share_event_coverage", [], "share_events")):
            if i == 0 and recipe == "shadow-forward-phase-missing-closing-v1" and field == "etf_close":
                continue
            market_close = field in {"etf_close", "closing_suspended"}
            effective = stamp("15:00" if market_close else "09:30")
            received, queried = (("15:10", "15:20") if market_close else ("09:30", "09:30"))
            if field == "etf_close":
                if anomaly and recipe == "shadow-forward-drill-late-receipt-v1":
                    received, queried = "15:32", "15:33"
                elif (anomaly and recipe == "shadow-forward-drill-late-query-v1"
                      or i == 0 and recipe == "shadow-forward-phase-late-closing-v1"):
                    queried = "15:32"
            fact = {"session": day, "symbol": symbol, "field": field, "value": value, "unit": unit,
                    "price_basis": "unadjusted" if field in {"etf_close", "previous_close"} else None,
                    "source_version": version, "effective_at": effective}
            inbox = canonical_json(fact)
            receipt = {"fact_digest": digest(json.loads(inbox)), "received_at": stamp(received)}
            query = ({"fact_digest": digest(json.loads(inbox)), "receipt_digest": digest(receipt),
                      "queryable_observed_by": stamp(queried)}
                     if not (anomaly and recipe == "shadow-forward-drill-missing-query-v1" and field == "etf_close") else None)
            records[f"{day}/{symbol}/{field}"] = {"fact": fact, "receipt": receipt, "query": query}
    return {"scope": "synthetic_forward_closing_packet_v1", "data_kind": "synthetic", "actual_forward": False,
            "day": day, "source_version": version, "records": records, "fixture_full_day_halts": full_day_halts}


def verified_closing_packet(metadata, day, packet, packet_digest):
    """Decode exact fixture bytes and expose missing/late distinctly from verified facts."""
    if (not isinstance(packet, dict) or digest(packet) != packet_digest
            or set(packet) != {"scope", "data_kind", "actual_forward", "day", "source_version", "records", "fixture_full_day_halts"}
            or (packet["scope"], packet["data_kind"], packet["actual_forward"], packet["day"], packet["source_version"])
            != ("synthetic_forward_closing_packet_v1", "synthetic", False, day, digest(metadata))):
        raise ValueError("Wrong immutable independent synthetic closing packet")
    # A final suspension flag alone is not proof of a full-day halt. Only
    # the explicit fixed fixture state can supply the latter assertion.
    full_day_halts = ([metadata["symbols"][0]] if day == "2025-04-02"
                      and metadata["recipe"] == "shadow-forward-drill-halt-v1" else [])
    if packet["fixture_full_day_halts"] != full_day_halts:
        raise ValueError("Synthetic full-day halt assertion differs from its fixed recipe")
    facts = {}
    for key, wrapped in packet["records"].items():
        if not isinstance(wrapped, dict) or set(wrapped) != {"fact", "receipt", "query"}:
            raise ValueError("Incomplete synthetic closing receipt or query binding")
        fact, receipt, query = (wrapped[n] for n in ("fact", "receipt", "query"))
        d, symbol, field = key.split("/", 2)
        if (set(fact) != {"session", "symbol", "field", "value", "unit", "price_basis", "source_version", "effective_at"}
                or (fact["session"], fact["symbol"], fact["field"]) != (d, symbol, field)
                or set(receipt) != {"fact_digest", "received_at"} or receipt["fact_digest"] != digest(fact)
                or query is not None and (set(query) != {"fact_digest", "receipt_digest", "queryable_observed_by"}
                    or query["fact_digest"] != digest(fact) or query["receipt_digest"] != digest(receipt))):
            raise ValueError("Synthetic closing receipt/readback differs from delivered fact")
        facts[key] = {k: fact[k] for k in ("value", "unit", "price_basis", "source_version", "effective_at")}
        facts[key].update(packet_digest=packet_digest, fact_digest=digest(fact), receipt_digest=digest(receipt),
                          query_digest=digest(query) if query is not None else None, received_at=receipt["received_at"],
                          queryable_observed_by=query["queryable_observed_by"] if query is not None else None)
    checked, missing, late = checked_facts(metadata, {"source_version": digest(metadata)}, (day,), facts,
                                           calendar=metadata["calendar"], checked_at=session_cutoff(day),
                                           use_day=day, phase="closing")
    return tuple(f for _, f in sorted(checked.items())), tuple(sorted(missing)), tuple(sorted(late)), tuple(full_day_halts)
