"""Independent invented opening packets; never materialize a closing body."""

import json
from decimal import Decimal

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.etf_forward_day_availability import checked_facts, phase_fields
from prajna_core.market.pit import session_cutoff


def opening_packet(metadata, day):
    """Fixed synthetic origination, delivery and same-byte readback at opening."""
    if day not in metadata["calendar"] or metadata["fields"] != list(phase_fields("opening")):
        raise ValueError("Opening fixture outside exact independent source scope")
    at = session_cutoff(day, opening=True).isoformat()
    version = digest(metadata)
    index = metadata["calendar"].index(day)
    records = {}
    for i, symbol in enumerate(metadata["symbols"]):
        halt = i == 0 and day == "2025-04-02" and metadata["recipe"] == "shadow-forward-drill-halt-v1"
        if i == 0 and metadata["recipe"] == "shadow-forward-phase-conflicting-opening-v1":
            halt = True
        quote = format((Decimal(1000 + i * 70 + index * (i % 3 + 1) * 2) / 100).normalize(), "f")
        for field, value, unit in (("etf_open", None if halt and metadata["recipe"] != "shadow-forward-phase-conflicting-opening-v1" else quote, "CNY/unit"),
                                   ("opening_suspended", halt, "flag"), ("share_event_coverage", [], "share_events")):
            if i == 0 and field == "etf_open" and metadata["recipe"] == "shadow-forward-phase-missing-opening-v1":
                continue
            fact = {"session": day, "symbol": symbol, "field": field, "value": value, "unit": unit,
                    "price_basis": "unadjusted" if field == "etf_open" else None, "source_version": version,
                    "effective_at": at}
            fact_digest = digest(fact)
            # Evidence is generated from an invented delivered packet, not
            # the caller's value or a fabricated actual market timestamp.
            inbox = canonical_json(fact)
            receipt = {"fact_digest": digest(json.loads(inbox)), "received_at": at}
            queried = f"{day}T09:31:00+08:00" if metadata["recipe"] == "shadow-forward-phase-late-opening-v1" else at
            query = {"fact_digest": digest(json.loads(inbox)), "receipt_digest": digest(receipt),
                     "queryable_observed_by": queried}
            records[f"{day}/{symbol}/{field}"] = {"fact": fact, "receipt": receipt, "query": query}
            if receipt["fact_digest"] != fact_digest:
                raise ValueError("Synthetic opening delivery changed its fact")
    return {"scope": "synthetic_forward_opening_packet_v1", "data_kind": "synthetic", "actual_forward": False,
            "day": day, "source_version": version, "records": records}


def checked_opening_packet(metadata, day, packet, packet_digest):
    """Decode the independently stored opening fact/receipt/readback bytes."""
    if (not isinstance(packet, dict) or digest(packet) != packet_digest
            or set(packet) != {"scope", "data_kind", "actual_forward", "day", "source_version", "records"}
            or (packet["scope"], packet["data_kind"], packet["actual_forward"], packet["day"], packet["source_version"])
            != ("synthetic_forward_opening_packet_v1", "synthetic", False, day, digest(metadata))):
        raise ValueError("Wrong immutable independent synthetic opening packet")
    facts = {}
    for key, wrapped in packet["records"].items():
        if not isinstance(wrapped, dict) or set(wrapped) != {"fact", "receipt", "query"}:
            raise ValueError("Incomplete synthetic receipt or query binding")
        fact, receipt, query = (wrapped[n] for n in ("fact", "receipt", "query"))
        d, symbol, field = key.split("/", 2)
        if (set(fact) != {"session", "symbol", "field", "value", "unit", "price_basis", "source_version", "effective_at"}
                or (fact["session"], fact["symbol"], fact["field"]) != (d, symbol, field)
                or set(receipt) != {"fact_digest", "received_at"}
                or set(query) != {"fact_digest", "receipt_digest", "queryable_observed_by"}
                or receipt["fact_digest"] != digest(fact) or query["fact_digest"] != digest(fact)
                or query["receipt_digest"] != digest(receipt)):
            raise ValueError("Synthetic opening receipt/readback does not match delivered fact")
        facts[key] = {k: fact[k] for k in ("value", "unit", "price_basis", "source_version", "effective_at")}
        facts[key].update(packet_digest=packet_digest, fact_digest=digest(fact), receipt_digest=digest(receipt),
                          query_digest=digest(query), received_at=receipt["received_at"],
                          queryable_observed_by=query["queryable_observed_by"])
    # Synthetic observation clock fixed by the fixture; never caller actual
    # wall-clock/received timestamps. Late receipts are rejected by cutoff.
    checked, missing, late = checked_facts(metadata, {"source_version": digest(metadata)}, (day,), facts,
                                           calendar=metadata["calendar"], checked_at=session_cutoff(day),
                                           use_day=day, phase="opening")
    return tuple(f for _, f in sorted(checked.items())), tuple(sorted(missing)), tuple(sorted(late))


def verified_opening_packet(metadata, day, packet, packet_digest):
    """Original strict opening decoder: timely complete facts only."""
    facts, missing, late = checked_opening_packet(metadata, day, packet, packet_digest)
    if missing or late:
        raise ValueError("Independent synthetic opening facts missing or late")
    return facts
