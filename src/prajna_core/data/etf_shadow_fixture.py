"""Fixed independent synthetic event stream for named historical Shadow replay.

This is an invented observation producer, not a provider, a live clock, a data
grant, or a substitute for the protected Validation source. Receipt/query
events are separate fixture records; no vendor settlement assumption is used.
"""

import json
from datetime import datetime
from decimal import Decimal, InvalidOperation

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.etf_personal_fixture import FIXTURE_NAME, fixture_symbols
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff, session_cutoff

FIXTURE_RECIPES = (
    "shadow-replay-timely-v1", "shadow-replay-halt-v1", "shadow-replay-late-query-v1",
    "shadow-replay-missing-query-v1", "shadow-replay-late-receipt-v1",
)
_CALENDAR = (
    "2025-03-20", "2025-03-21", "2025-03-24", "2025-03-25", "2025-03-26", "2025-03-27",
    "2025-03-28", "2025-03-31", "2025-04-01", "2025-04-02", "2025-04-03", "2025-04-04",
    "2025-04-07", "2025-04-08", "2025-04-09", "2025-04-10",
)
_FIELDS = {"etf_open": "CNY/unit", "etf_close": "CNY/unit", "suspended": "flag"}
_ANOMALY = "2025-04-02"
_JOB_HOUR = 18

# Fixed digest of the complete date-to-day-packet identity map for each
# observation event recipe. Verifying metadata need not open or regenerate
# any future day. A caller-created content-addressed manifest is not a
# registered fixture merely because its own digest is internally consistent.
_DAY_REF_DIGESTS = {
    "shadow-replay-timely-v1": "2aebd6526f018c6c93734ab67a77452898b3084e331de2e3d85f00f76812b8ac",
    "shadow-replay-halt-v1": "a48d217d0701e01d5501ccf09280ee34fdd4e8ab468bb289a05b996d3489b6ec",
    "shadow-replay-late-query-v1": "9e650f474945d3d2081b7cc889e1744c6c9f49b5b86929a5dc30ebca1dc5e181",
    "shadow-replay-missing-query-v1": "b39eaf1db9114a0a5660100d09005b237d58b480c657086cff27660ae920a2aa",
    "shadow-replay-late-receipt-v1": "718d151383ea6b9bb6fe06045848c6bc09433e83ffdb0352f937bad7495f9752",
}


def fixture_day_refs_digest(recipe):
    if recipe not in _DAY_REF_DIGESTS:
        raise ValueError("Unknown fixed synthetic Shadow observation fixture")
    return _DAY_REF_DIGESTS[recipe]


def fixture_metadata(recipe):
    if recipe not in FIXTURE_RECIPES:
        raise ValueError("Unknown independent synthetic Shadow observation fixture")
    return {
        "scope": "synthetic_shadow_observation_source_v1", "data_kind": "synthetic",
        "permission": "synthetic_only", "purpose": "historical_shadow_replay", "recipe": recipe,
        "calendar": list(_CALENDAR), "symbols": sorted(fixture_symbols(FIXTURE_NAME)),
        "fields": sorted(_FIELDS), "clock": observed_signal_clock(), "job_clock": "18:00",
        "share_event_basis": "explicit_invented_no_share_events",
    }


def _record(body):
    return {**body, "id": digest(body)}


def fixture_packet(recipe, day):
    """Emit a fixed day's invented original, receipt and completed-query events."""
    source = fixture_metadata(recipe)
    if day not in source["calendar"]:
        raise ValueError("Session outside the independent synthetic observation fixture")
    tasks = []

    def stamp(clock):
        return f"{day}T{clock}+08:00"  # synthetic event clock, never wall-clock proof

    idx = source["calendar"].index(day)
    for i, symbol in enumerate(source["symbols"]):
        anomaly = i == 0 and day == _ANOMALY
        halted = anomaly and recipe == "shadow-replay-halt-v1"
        for field, unit in _FIELDS.items():
            if halted and field != "suspended":
                continue
            price = Decimal(1000 + i * 70 + idx * (i % 3 + 1) * 2 + int(field == "etf_close")) / 100
            value = halted if field == "suspended" else str(price)
            effective, received, query = ("09:30:00", "09:30:00", "09:30:00") if field != "etf_close" else (
                "15:00:00", "15:10:00", "15:20:00")
            if anomaly and field == "etf_close":
                if recipe == "shadow-replay-late-receipt-v1":
                    received, query = "15:32:00", "15:33:00"
                elif recipe == "shadow-replay-late-query-v1":
                    query = "15:32:00"
            value_id = digest({"value": value, "unit": unit})
            fact = _record({"kind": "fact", "symbol": symbol, "field": field, "unit": unit, "value": value,
                            "value_sha256": value_id, "observed_at": stamp(effective)})
            tasks.extend(((stamp(effective), 0, fact), (stamp(received), 1, fact)))
            if not (anomaly and field == "etf_close" and recipe == "shadow-replay-missing-query-v1"):
                tasks.append((stamp(query), 2, fact))
    # Advance the independent fixture clock through actual delivery/readback
    # operations. A successful query event comes from decoding the received
    # bytes, not the original fact passed directly into the query receipt.
    events, emitted, inbox = [], {}, {}
    for at, phase, fact in sorted(tasks, key=lambda item: (item[0], item[1], item[2]["id"])):
        key = fact["id"]
        if phase == 0:
            emitted[key] = canonical_json(fact)
            events.append(fact)
        elif phase == 1:
            raw = emitted[key]
            delivered = json.loads(raw)
            receipt = _record({"kind": "receipt", "fact_id": key, "value_sha256": delivered["value_sha256"],
                               "observed_at": at})
            inbox[key] = (raw, receipt["id"])
            events.append(receipt)
        else:
            raw, receipt_id = inbox[key]
            found = json.loads(raw)
            events.append(_record({"kind": "query", "fact_id": key, "receipt_id": receipt_id,
                                   "value_sha256": digest({"value": found["value"], "unit": found["unit"]}),
                                   "observed_at": at, "result": "found"}))
    return {"scope": "synthetic_shadow_observation_day_v1", "data_kind": "synthetic", "recipe": recipe,
            "date": day, "job_at": f"{day}T{_JOB_HOUR}:00:00+08:00", "events": events}


def _stamp(event, day):
    stamp = datetime.fromisoformat(event["observed_at"])
    cutoff = observed_signal_cutoff(day, observed_signal_clock())
    if stamp.utcoffset() is None or stamp.astimezone(cutoff.tzinfo).date() != cutoff.date():
        raise ValueError("Synthetic observation clock differs from its session")
    return stamp


def _events(packet, day, symbols):
    facts, receipts, queries = {}, {}, {}
    schemas = {
        "fact": {"kind", "symbol", "field", "unit", "value", "value_sha256", "observed_at", "id"},
        "receipt": {"kind", "fact_id", "value_sha256", "observed_at", "id"},
        "query": {"kind", "fact_id", "receipt_id", "value_sha256", "observed_at", "result", "id"},
    }
    last = None
    fact_ids = set()
    for event in packet["events"]:
        kind = event.get("kind")
        if (kind not in schemas or set(event) != schemas[kind]
                or digest({k: v for k, v in event.items() if k != "id"}) != event["id"]):
            raise ValueError("Invalid synthetic observation event identity")
        marker = (_stamp(event, day), ("fact", "receipt", "query").index(kind))
        if last is not None and marker < last:
            raise ValueError("Synthetic observation clock or event order regressed")
        last = marker
        if kind == "fact":
            key = event["symbol"], event["field"]
            if (key in facts or key[0] not in symbols or key[1] not in _FIELDS
                    or event["unit"] != _FIELDS[key[1]]
                    or digest({"value": event["value"], "unit": event["unit"]}) != event["value_sha256"]):
                raise ValueError("Observed synthetic fact differs from its exact field")
            if key[1] == "suspended":
                if type(event["value"]) is not bool:
                    raise ValueError("Expected an explicit synthetic suspension flag")
            else:
                try:
                    price = Decimal(event["value"])
                    if not isinstance(event["value"], str) or not price.is_finite() or price <= 0:
                        raise ValueError("Invalid synthetic price")
                except (InvalidOperation, TypeError) as exc:
                    raise ValueError("Invalid synthetic price") from exc
            facts[key] = event
            fact_ids.add(event["id"])
        else:
            if event["fact_id"] not in fact_ids or kind == "query" and event["fact_id"] not in receipts:
                raise ValueError("Synthetic receipt or readback preceded its recorded input")
            found = receipts if kind == "receipt" else queries
            if event["fact_id"] in found:
                raise ValueError("Duplicate synthetic receipt or query event")
            found[event["fact_id"]] = event
    ids = {row["id"] for row in facts.values()}
    if not (receipts.keys() <= ids and queries.keys() <= receipts.keys()):
        raise ValueError("Orphan synthetic observation receipt or query")
    return facts, receipts, queries


def _proof(day, fact, receipt, query, job_at):
    effective = _stamp(fact, day)
    if effective != (session_cutoff(day, opening=True) if fact["field"] != "etf_close"
                     else observed_signal_cutoff(day, observed_signal_clock()).replace(hour=15, minute=0)):
        raise ValueError("Synthetic fact effective clock differs from its field")
    if receipt is None:
        return "receipt_missing", None, None
    received = _stamp(receipt, day)
    if receipt["value_sha256"] != fact["value_sha256"] or not effective <= received <= job_at:
        raise ValueError("Synthetic receipt differs from its fact or clock")
    if query is None:
        return "queryability_unproven", received, None
    queryable = _stamp(query, day)
    if (query["result"] != "found" or query["receipt_id"] != receipt["id"]
            or query["value_sha256"] != fact["value_sha256"] or not received <= queryable <= job_at):
        raise ValueError("Synthetic query differs from its receipt, fact or clock")
    cutoff = observed_signal_cutoff(day, observed_signal_clock())
    if received > cutoff:
        return "received_after_cutoff", received, queryable
    if queryable > cutoff:
        return "queryability_not_proven_by_cutoff", received, queryable
    if fact["field"] != "etf_close" and queryable > session_cutoff(day, opening=True):
        return "opening_queryability_unproven", received, queryable
    return "timely", received, queryable


def verify_fixture_day(metadata, day, packet, expected_digest):
    """Verify one independent recorded observation; absent/late is never a timely input."""
    if digest(packet) != expected_digest:
        raise ValueError("Synthetic observation day digest differs from its source reference")
    if (metadata != fixture_metadata(metadata["recipe"]) or day not in metadata["calendar"]
            or set(packet) != {"scope", "data_kind", "recipe", "date", "job_at", "events"}
            or packet["scope"] != "synthetic_shadow_observation_day_v1" or packet["data_kind"] != "synthetic"
            or packet["date"] != day or packet["recipe"] != metadata["recipe"]):
        raise ValueError("Synthetic observation day differs from its exact source scope")
    job_at = _stamp({"observed_at": packet["job_at"]}, day)
    cutoff = observed_signal_cutoff(day, metadata["clock"])
    if job_at != cutoff.replace(hour=_JOB_HOUR, minute=0):
        raise ValueError("Expected the fixed synthetic 18:00 Shanghai replay job")
    facts, receipts, queries = _events(packet, day, metadata["symbols"])
    observations, timing, gaps, reasons = [], [], [], set()
    for symbol in metadata["symbols"]:
        status = facts.get((symbol, "suspended"))
        halted = status is not None and status["value"] is True
        if halted and any((symbol, f) in facts for f in ("etf_open", "etf_close")):
            raise ValueError("Confirmed synthetic halt conflicts with prices")
        if halted:
            gaps.append({"session": day, "symbol": symbol, "reason": "confirmed_halt"})
        for field in _FIELDS:
            fact = facts.get((symbol, field))
            if fact is None:
                if not halted or field == "suspended":
                    reasons.add("missing_observation")
                    timing.append({"symbol": symbol, "field": field, "status": "missing_observation"})
                continue
            key = fact["id"]
            state, received, queryable = _proof(day, fact, receipts.get(key), queries.get(key), job_at)
            clocks = {"effective_at": fact["observed_at"],
                      "received_at": received.isoformat() if received else None,
                      "queryable_observed_by": queryable.isoformat() if queryable else None}
            timing.append({"symbol": symbol, "field": field, "status": state, **clocks})
            if state != "timely":
                reasons.add(state)
                continue
            observations.append({"session": day, "symbol": symbol, "field": field,
                                 "record_id": key, "unit": fact["unit"], "value": fact["value"],
                                 "value_sha256": fact["value_sha256"], "grade": "L2",
                                 "effective_at": fact["observed_at"],
                                 "release": {"upper": clocks["queryable_observed_by"],
                                             "basis": "independent_synthetic_query_observation"},
                                 "system": {k: clocks[k] for k in ("received_at", "queryable_observed_by")}})
    return {"status": "hold" if reasons else "ready", "data_kind": "synthetic", "actual_forward": False,
            "data_mode": "historical_replay", "date": day, "cutoff": cutoff.isoformat(),
            "job_at": job_at.isoformat(), "timing": timing, "reasons": sorted(reasons),
            "gaps": gaps if not reasons else [], "observations": observations if not reasons else []}
