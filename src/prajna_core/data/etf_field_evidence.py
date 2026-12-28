"""Native research evidence: distinguish invented clocks from explicitly exploratory daily history."""

import re
from datetime import time

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.daily_package import daily_decimal, package_instant, require_columns
from prajna_core.data.etf_personal_fixture import fixture_plan_recipe
from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff

PERSONAL_ARCHIVE = "baostock-personal-daily-v1"
_SCOPE = "synthetic-etf-field-records-v1"
_FUNDS = frozenset({"sh.511260", "sh.513300", "sh.518880"})
_FIELDS = {
    "etf_open": "open", "etf_high": "high", "etf_low": "low", "etf_close": "close",
    "etf_previous_close": "previous_close", "etf_volume": "volume", "etf_amount": "amount",
    "suspended": "suspended",
}
_CLOCK = observed_signal_clock()
_BASES = {
    "exact": "invented_original_release_record",
    "contemporaneous_bound": "invented_contemporaneous_capture",
    "exploratory_assumption": "invented_daily_publication_rule_and_historical_record",
    "unknown": "none",
}


def synthetic_field_scope(plan):
    codes = plan["codes"]
    return (
        plan["data_kind"] == "synthetic" and plan["source"] == "synthetic-baostock-sdk"
        and plan["fixture_sha256"] is not None and plan["profile"] == "minimal"
        and plan["asset"] == "etf" and 1 <= len(codes) <= len(_FUNDS)
        and set(codes) <= _FUNDS and list(codes) == sorted(set(codes))
    )


def _personal_codes(codes):
    # Native custody is one physical security per shard. The SDK directory
    # must independently verify instrument type before publication.
    if len(codes) != 1 or not isinstance(codes[0], str) or not codes[0].isascii():
        return False
    code = codes[0]
    try:
        venue = "SSE" if code.startswith("sh.") else "SZSE"
        native = legacy_v1.stock_code(venue, code[3:], etf=True)
    except ValueError:
        return False
    return code == native[:2] + "." + native[2:]


def personal_field_scope(plan, reference):
    """Only verified, unadjusted, native result tables. A local import never qualifies."""
    return (
        reference == PERSONAL_ARCHIVE and plan["data_kind"] == "real" and plan["source"] == "baostock-public-daily"
        and plan["fixture_sha256"] is None and plan["profile"] == "minimal"
        and plan["asset"] == "etf" and plan["price_basis"] == "unadjusted"
        and (bool(plan["codes"]) and set(plan["codes"]) <= _FUNDS or _personal_codes(plan["codes"]))
    )


def _daily_fact(cell, value, capture):
    field = cell["field"]
    # Market definition, not a claim about delivery, publication or executability.
    when = "09:30" if field == "etf_open" else "15:00"
    body = {
        **cell, "value_sha256": digest({"value": value, "unit": cell["unit"]}),
        "channel": "baostock_personal_daily", "effective_at": f"{cell['session']}T{when}:00+08:00",
        "release": {"kind": "exploratory_assumption", "lower": None, "upper": None,
                    "precision": "unknown", "basis": "daily_bar_after_close_for_exploration"},
        "revision": None, "replaces": None, "state": "observed", "expires_at": None, "revoked_at": None,
        "historical": {"grade": "L3", "reason": "daily_price_exploration_assumption"},
    }
    return {**body, "record_id": digest({"capture": capture, "fact": body})}


def personal_field_cells(rows, candidate, capture, isolated=(), *, volume=False):
    """Preserve old price-only evidence. New personal intake can also pin observed volume."""
    fields = ("etf_open", "etf_close", "suspended") + (("etf_volume",) if volume else ())
    by_table = {t: {(r["symbol"], r["date"]): r for r in rows[t]} for t in ("status", "daily")}
    reasons = {(r["symbol"], r["session"]): r["reason"] for r in isolated}
    facts = []
    for symbol, security in sorted(candidate["securities"].items()):
        for day, venues in sorted(candidate["calendar"].items()):
            if (security["exchange"] not in venues or day < security["listing"]
                    or (security["delisting"] is not None and day >= security["delisting"])):
                continue
            cutoff = observed_signal_cutoff(day, _CLOCK).isoformat()
            for field in fields:
                table = "status" if field == "suspended" else "daily"
                row = by_table[table].get((symbol, day))
                value = row.get(_FIELDS[field]) if row is not None else None
                cell = {
                    "symbol": symbol, "session": day, "field": field, "unit": candidate["units"][field],
                    "cutoff": cutoff, "presence": "missing_row" if row is None else "missing_field" if value is None else "present",
                }
                if table == "daily" and (symbol, day) in reasons:
                    cell["historical"] = {"grade": None, "reason": reasons[symbol, day]}
                    cell["presence"] = reasons[symbol, day]
                elif table == "daily" and row is not None and not row["volume"]:
                    # Data-quality exclusion, not a claim of opening-time knowledge.
                    cell["presence"] = "untraded_placeholder"
                    cell["historical"] = {"grade": None, "reason": cell["presence"]}
                elif value is not None:
                    cell = _daily_fact(cell, value, capture)
                else:
                    cell["historical"] = {"grade": None, "reason": cell["presence"]}
                facts.append(cell)
    return facts


def personal_metadata(candidate, cells):
    # Native version binds eligibility, identity and calendar even when the
    # research reader may not open the full source or held-out partitions.
    return {
        "listings": {code: item["listing"] for code, item in candidate["securities"].items()},
        "exchange_sessions": sorted(day for day, markets in candidate["calendar"].items() if markets),
        "cell_digest": digest(cells),
    }


def _tag(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
        raise ValueError("Expected a synthetic source revision ID")
    return value


def _release(raw, effective, collected):
    require_columns(raw, {"kind", "lower", "upper", "basis"}, "synthetic release")
    kind = raw["kind"]
    if kind not in _BASES or raw["basis"] != _BASES[kind]:
        raise ValueError("Expected a matching synthetic source basis")
    if kind == "unknown":
        if raw["lower"] is not None or raw["upper"] is not None:
            raise ValueError("Unknown release cannot carry a time claim")
        return {**raw, "precision": "unknown"}
    lower = (None if kind == "contemporaneous_bound" and raw["lower"] is None
             else package_instant(raw["lower"], "release lower bound"))
    upper = package_instant(raw["upper"], "release upper bound")
    if (not effective <= upper <= collected or (lower is not None and not effective <= lower <= upper)
            or (kind == "exact" and lower != upper)
            or (kind == "exploratory_assumption" and lower == upper)):
        raise ValueError("Inconsistent release interval")
    return {
        "kind": kind, "lower": lower.isoformat() if lower is not None else None, "upper": upper.isoformat(),
        "precision": "instant" if kind == "exact" else "upper_bound" if lower is None else "interval",
        "basis": raw["basis"],
    }


def _historical(release, effective, cutoff, state):
    kind = release["kind"]
    if state == "withdrawn":
        return {"grade": "L4", "reason": "withdrawn_source_value"}
    if effective > cutoff:
        return {"grade": "L4", "reason": "economic_effective_after_cutoff"}
    if kind == "unknown":
        return {"grade": None, "reason": "no_historical_evidence"}
    if release["lower"] is not None and package_instant(release["lower"], "release lower bound") > cutoff:
        if kind == "exploratory_assumption":
            # An assumption can disqualify exploration, not prove when a fact was published.
            return {"grade": None, "reason": "hypothetical_release_after_cutoff"}
        return {"grade": "L4", "reason": "known_after_cutoff"}
    if package_instant(release["upper"], "release upper bound") > cutoff:
        return {"grade": None, "reason": "release_interval_crosses_cutoff"}
    if state == "corrected":
        return {"grade": None, "reason": "predecessor_lineage_not_verified"}
    grade, reason = {
        "exact": ("L1", "verified_synthetic_release"),
        "contemporaneous_bound": ("L2", "synthetic_contemporaneous_bound"),
        "exploratory_assumption": ("L3", "synthetic_exploration_assumption"),
    }[kind]
    return {"grade": grade, "reason": reason}


def _record(raw, collected, value, cell):
    require_columns(raw, {
        "symbol", "session", "field", "effective_at", "release", "revision", "replaces",
        "state", "expires_at", "revoked_at", "value_sha256",
    }, "synthetic field record")
    value_sha = digest({"value": value, "unit": cell["unit"]})
    if sha256_text(raw["value_sha256"], "field record value") != value_sha:
        raise ValueError("Field evidence does not match the captured value and unit")
    cutoff = observed_signal_cutoff(raw["session"], _CLOCK)
    effective = package_instant(raw["effective_at"], "economic time")
    # A printed date is not a clock. The fixture may model a status known early,
    # but cannot claim a closing measure existed before the market closed.
    floor = time(9, 30) if raw["field"] == "etf_open" else time(0) if raw["field"] in (
        "suspended", "etf_previous_close",
    ) else time(15)
    if effective.date().isoformat() != raw["session"] or effective.time() < floor:
        raise ValueError("Invalid synthetic economic time")
    revision = _tag(raw["revision"])
    state, replaces = raw["state"], raw["replaces"]
    if state == "original":
        if replaces is not None:
            raise ValueError("An original cannot replace another record")
    elif state not in ("corrected", "withdrawn"):
        raise ValueError("Unknown synthetic source record state")
    else:
        sha256_text(replaces, "predecessor record")
    release = _release(raw["release"], effective, collected)
    if state != "original" and release["kind"] not in ("exact", "contemporaneous_bound"):
        raise ValueError("A revision requires dated source evidence")
    validity = {k: package_instant(raw[k], k).isoformat() if raw[k] is not None else None
                for k in ("expires_at", "revoked_at")}
    result = {
        **cell, "record_id": digest({"record": raw, "value": value, "unit": cell["unit"]}),
        "value_sha256": value_sha,
        "channel": "local_invented_sdk_release_records",
        "effective_at": effective.isoformat(), "release": release, "revision": revision,
        "replaces": replaces, "state": state, **validity,
        "historical": _historical(release, effective, cutoff, state),
    }
    # A matching field never authorizes the rest of the source row.
    return result


def synthetic_field_cells(annotation, rows, candidate, *, bundled=False):
    """Bind assertions to the verified capture's normalized cells; never ingest a second price."""
    require_columns(annotation, {"schema", "records"}, "synthetic field evidence")
    records = annotation["records"]
    # Only byte-identical bundled output, already authenticated by normalize_sdk,
    # may use the fixed three claims per status cell. All other inputs keep their old limit.
    if (annotation["schema"] != _SCOPE or not isinstance(records, list)
            or (len(records) != 3 * len(rows["status"]) if bundled else len(records) > 1024)):
        raise ValueError("Expected bounded synthetic field records")
    daily, statuses = ({(r["symbol"], r["date"]): r for r in rows[table]} for table in ("daily", "status"))
    identities = {r["symbol"]: r for r in rows["securities"]}
    collected = package_instant(candidate["collected_at"], "capture")
    asserted = {}
    for record in records:
        key = record["symbol"], record["session"], record["field"]
        if key in asserted:
            raise ValueError("Duplicate synthetic field record")
        asserted[key] = record
    facts = []
    for symbol, security in sorted(identities.items()):
        for day, exchanges in sorted(candidate["calendar"].items()):
            if (security["exchange"] not in exchanges or day < security["listing"]
                    or (security["delisting"] is not None and day >= security["delisting"])):
                continue
            cutoff = observed_signal_cutoff(day, _CLOCK).isoformat()
            for field, column in _FIELDS.items():
                row = (statuses if field == "suspended" else daily).get((symbol, day))
                value = row.get(column) if row is not None else None
                source = asserted.pop((symbol, day, field), None)
                zero = (field == "etf_volume" and value == 0) or (
                    field == "etf_amount" and value is not None and daily_decimal(value, "amount") == 0
                )
                presence = (
                    "missing_row" if row is None else "missing_field" if value is None else "zero" if zero else "present"
                )
                cell = {
                    "symbol": symbol, "session": day, "field": field, "unit": candidate["units"][field],
                    "cutoff": cutoff,
                    "presence": presence,
                }
                if source is not None:
                    if value is None:
                        raise ValueError("Field evidence has no matching captured value")
                    cell = _record(source, collected, value, cell)
                else:
                    cell["historical"] = {"grade": None, "reason": (
                        "no_historical_evidence" if value is not None else cell["presence"]
                    )}
                facts.append(cell)
    if asserted:
        raise ValueError("Field evidence outside the captured scope")
    return facts


def field_contract(report, cells):
    real = report["data_kind"] == "real"
    rule = ("personal_daily_l3_v1" if real else fixture_plan_recipe(report["plan"]) or "three_etf_f9_rehearsal_v1")
    return {
        "scope": "native_personal_etf_field_evidence_v1" if real else "native_synthetic_etf_field_evidence_v1",
        "data_kind": report["data_kind"],
        "rule": rule, "clock": dict(_CLOCK),
        "version_id": report["version_id"], "capture_sha256": report["capture_sha256"],
        "package_sha256": report["package_sha256"], "plan_id": report["plan_id"],
        "source": report["plan"]["source"], "price_basis": report["plan"]["price_basis"],
        "license": report["retention"], "cells": cells,
        "decision_ready": False, "formal_validation_eligible": False, "shadow_eligible": False,
    }


def verify_field_readback(expected, receipt, key, instant):
    """Authenticate this receipt once, including its exact source envelope and readback clocks."""
    body = receipt["field_evidence"]
    # The reconstructed contract uses these very cells. Compare the remaining
    # envelope in wire form (False and 0 differ) without re-encoding the cells.
    if (receipt["field_evidence_id"] != key or digest(body) != key or "cells" not in body
            or canonical_json({**body, "cells": None}) != canonical_json(field_contract(expected, None))):
        raise ValueError("Invalid field evidence digest or source envelope")
    if expected["data_kind"] == "real":
        if digest(body["cells"]) != expected["coverage"]["personal_daily"]["cell_digest"]:
            raise ValueError("Personal price assumptions differ from the native source binding")
    observed = receipt["field_evidence_observation"]
    stamp = observed["system"]["queryable_observed_by"]
    if (package_instant(stamp, "readback observation") > instant
            or digest(_readback_observation(body, expected["collected_at"], stamp, key)) != digest(observed)):
        raise ValueError("Inconsistent actual field evidence receipt clocks")


def readback_observation(contract, collected_at, observed_at):
    return _readback_observation(contract, collected_at, observed_at, digest(contract))


def _readback_observation(contract, collected_at, observed_at, key):
    collected = package_instant(collected_at, "system receipt")
    observed = package_instant(observed_at, "completed readback")
    if observed < collected:
        raise ValueError("System clock moved before the verified receipt")
    admissibility = []
    for row in contract["cells"]:
        grade = row["historical"]["grade"]
        expiry, revoked = (
            package_instant(row[key], key) if row.get(key) is not None else None
            for key in ("expires_at", "revoked_at")
        )
        denied = ("fixture_evidence_revoked" if revoked and revoked <= observed else
                  "fixture_evidence_expired" if expiry and expiry <= observed else None)
        if denied:
            grade = None
        admissibility.append({
            "symbol": row["symbol"], "session": row["session"], "field": row["field"],
            "grade": grade, "reason": denied or row["historical"]["reason"],
            "use": "discovery_exploration_only" if grade == "L3" else
            "historical_evidence_only" if grade in ("L1", "L2") else
            "diagnosis_only" if grade == "L4" else "unavailable",
        })
    return {
        "scope": "native_personal_etf_readback_v1" if contract["data_kind"] == "real" else "native_synthetic_etf_readback_v1",
        "data_kind": contract["data_kind"],
        "field_evidence_id": key, "version_id": contract["version_id"],
        "system": {
            "collected_at": collected_at, "received_at": collected_at,
            "receipt_basis": "local_sdk_capture_read_complete",
            "queryable_observed_by": observed_at, "first_queryable_at": None,
            "queryability_basis": "authorized_version_readback_completed",
        },
        "same_session_system_replay": False, "fields": admissibility,
    }
