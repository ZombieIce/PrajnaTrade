"""Pure fixed synthetic whole-prefix decoder, not a source or account grant."""
from datetime import datetime

from prajna_core.contracts.schema import digest
from prajna_core.data.etf_shadow_fixture import fixture_metadata, verify_fixture_day


def decode_forward_drill_fixture_packet(metadata, day, envelope, key, source_version):
    from prajna_core.data.etf_shadow_forward_timing import classify_synthetic_forward_timing

    if (digest(envelope) != key or set(envelope) != {"scope", "data_kind", "mode", "recipe", "packet"}
            or envelope["scope"] != "synthetic_shadow_forward_drill_day_v1" or envelope["data_kind"] != "synthetic"
            or envelope["mode"] != "forward_drill" or envelope["recipe"] != metadata["recipe"]):
        raise ValueError("Wrong independent synthetic forward drill day")
    packet = envelope["packet"]
    row = verify_fixture_day(fixture_metadata(metadata["fixture_recipe"]), day, packet, digest(packet))
    events = packet["events"]
    facts = {(event["symbol"], event["field"]): event for event in events if event["kind"] == "fact"}
    received = {event["fact_id"]: event for event in events if event["kind"] == "receipt"}
    queried = {event["fact_id"]: event for event in events if event["kind"] == "query"}
    states = {(item["symbol"], item["field"]): item["status"] for item in row["timing"]}
    required, observations, opening = [], {}, {}
    for symbol in metadata["symbols"]:
        status = facts.get((symbol, "suspended"))
        status_proven = states.get((symbol, "suspended")) == "timely"
        halted = status_proven and status["value"] is True
        opening[symbol] = ("confirmed_halt" if halted else "opening_observed" if status_proven
                           and states.get((symbol, "etf_open")) == "timely" else "opening_unproven")
        for field in metadata["fields"]:
            if halted and field != "suspended":
                continue
            field_id = f"{symbol}/{field}"
            required.append(field_id)
            if fact := facts.get((symbol, field)):
                receipt, query = received.get(fact["id"]), queried.get(fact["id"])
                observations[field_id] = {"source_version": source_version, "packet_digest": key, "fact_digest": fact["id"],
                                          "effective_at": fact["observed_at"], "receipt_digest": receipt["id"] if receipt else None,
                                          "received_at": receipt["observed_at"] if receipt else None,
                                          "query_digest": query["id"] if query else None,
                                          "queryable_observed_by": query["observed_at"] if query else None}
    timing = classify_synthetic_forward_timing(calendar=metadata["calendar"], session=day, source_version=source_version,
                                               required=required, observations=observations, scheduled_phase="primary_18",
                                               job_at=datetime.fromisoformat(row["job_at"]))
    opening_verified = "opening_unproven" not in opening.values()
    ready = row["status"] == "ready" and timing["status"] == "ready" and opening_verified
    if not ready:
        row.update(status="hold", observations=[], gaps=[])
        if not row["reasons"]:
            row["reasons"] = ["independent_forward_drill_timing_unproven"]
    proof = {"cutoff": row["cutoff"], "job_at": row["job_at"], "data_mode": "synthetic_forward_drill",
             "actual_forward": False, "input_status": row["timing"], "receipt_digest": key,
             "opening_eligibility_verified": opening_verified, "opening_status": opening, "classification": timing}
    return row, proof


def forward_drill_fixture_projection(metadata, source, warmup, days, *rows):
    return {"scope": "native_etf_shadow_forward_drill_projection_v1", "purpose": "synthetic_forward_drill_economic_rehearsal",
            "data_kind": "synthetic", "status": "completed", "actual_forward": False, "clock": metadata["clock"],
            "selection": {"symbols": metadata["symbols"], "fields": metadata["fields"]},
            "warmup": warmup, "dev_calendar": days, "observations": [cell for row in rows for cell in row["observations"]],
            "gaps": [gap for row in rows for gap in row["gaps"]], "share_events": [], "source_digest": source,
            "formal_validation_eligible": False, "shadow_eligible": False}
