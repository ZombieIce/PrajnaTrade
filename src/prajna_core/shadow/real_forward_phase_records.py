"""Pure construction/readback of immutable real-shaped phase records, not write authority."""

import json
from datetime import datetime

from prajna_core.contracts.schema import canonical_json, digest, session, text
from prajna_core.market.pit import observed_signal_cutoff

_ACTIVATION = "named_real_forward_activation_v1"
_OPENING = "named_real_forward_opening_v1"
_CLOSING = "named_real_forward_closing_v1"
_ROLES = {"candidate", "benchmark", "buy_hold"}


def _stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Expected aware phase authority time")
    return stamp


def build_real_activation(identity, approval, history, forward, request, *, now):
    """Derive first session only from live-validated inputs; caller cannot choose D."""
    if (identity.get("scope"), identity.get("data_kind"), identity.get("mode")) != (
            "named_real_pending_forward_account_v1", "real", "forward"):
        raise ValueError("Real activation needs the independently approved real account")
    scope = forward["scope"]
    if (history["scope"] != scope or scope["account_identity_digest"] != digest(identity)
            or scope["account_approval_digest"] != digest(approval)):
        raise ValueError("Activation scope differs from exact account authority")
    if set(request) != {"activation_id", "approved_by", "expires_at"}:
        raise ValueError("Explicit exact real activation request required")
    text(request["activation_id"], "activation ID")
    text(request["approved_by"], "activation approver")
    expires = _stamp(request["expires_at"])
    authorities = (approval, history["grant"], forward["grant"])
    if (now.utcoffset() is None or not max(_stamp(a["approved_at"]) for a in authorities) <= now < expires
            <= min(_stamp(a["expires_at"]) for a in authorities)):
        raise ValueError("Activation outside current account and grant interval")
    calendar = forward["source"]["calendar"]
    if (not calendar or [session(day, "forward calendar day") for day in calendar] != sorted(set(calendar))
            or forward["source"]["calendar_digest"] != digest(calendar)
            or history["source"]["calendar_digest"] != digest(calendar)):
        raise ValueError("Activation requires one exact independent calendar")
    tz = observed_signal_cutoff(scope["validation_end"], scope["clock"]).tzinfo
    threshold = max(scope["validation_end"], now.astimezone(tz).date().isoformat(),
                    *(_stamp(value).astimezone(tz).date().isoformat()
                      for value in (scope["admitted_at"], approval["approved_at"])))
    first = next((i for i, day in enumerate(calendar) if day > threshold), None)
    count = scope["warmup_sessions"]
    if (first is None or first < count or history["source"]["sessions"] != calendar[first-count:first]):
        raise ValueError("Activation lacks exact independently granted history prefix")
    day = calendar[first]
    if not observed_signal_cutoff(day, scope["clock"]) < expires:
        raise ValueError("Activation expiry does not cover first decision")
    return {"scope": _ACTIVATION, "data_kind": "real", **request, "activated_at": now.isoformat(),
            "scope_digest": digest(scope), "account_identity_digest": digest(identity),
            "account_approval_digest": digest(approval), "account_approved_at": approval["approved_at"],
            "calendar": calendar, "calendar_digest": digest(calendar), "first_forward_day": day,
            "initial_warmup": calendar[first-count:first],
            "history_authorization_id": history["grant"]["data_authorization_id"],
            "history_grant_digest": digest(history["grant"]), "history_source_digest": digest(history["source"]),
            "forward_authorization_id": forward["grant"]["data_authorization_id"],
            "forward_grant_digest": digest(forward["grant"]), "forward_source_digest": digest(forward["source"]),
            "forward_source_version": forward["source"]["source_version"]}


def check_real_activation(identity, approval, history, forward, activation):
    """Reproduce the exact original activation from immutable granted inputs."""
    request = {key: activation[key] for key in ("activation_id", "approved_by", "expires_at")}
    if activation != build_real_activation(identity, approval, history, forward, request,
                                           now=_stamp(activation["activated_at"])):
        raise ValueError("Stored real activation differs from original approved calendar or grants")


def build_real_opening_record(activation, day, prior_head, facts, economic):
    """Bind the observed opening and native output to the exact prior immutable head."""
    if economic.get("date") != day or set(economic["accounts"]) != _ROLES:
        raise ValueError("Expected all three opening accounts")
    return {"scope": _OPENING, "data_kind": "real", "day": day, "activation_digest": digest(activation),
            "prior_complete_digest": prior_head, "facts": facts, "facts_digest": digest(facts),
            "economic": economic}


def build_real_closing_record(activation, opening, facts, archive, snapshot, resume_state, *,
                              history_archive=None, valuation_archive=None):
    """Closing result retains opening identity and exact immutable forward facts."""
    day = opening["day"]
    if (snapshot["date"] != day or set(snapshot["accounts"]) != _ROLES
            or set(resume_state) != _ROLES):
        raise ValueError("Expected exact same-day three-account closing/continuation")
    calendar = activation["calendar"]
    index = calendar.index(day) + 1
    next_day = calendar[index] if index < len(calendar) else None
    next_orders = {role: {**book["signal"], "execution_date": next_day} if book.get("signal") is not None else None
                   for role, book in snapshot["accounts"].items()}
    if next_day is None and any(next_orders.values()):
        raise ValueError("No authoritative next real day for closing orders")
    return {"scope": _CLOSING, "data_kind": "real", "day": day, "activation_digest": digest(activation),
            "opening_digest": digest(opening), "prior_complete_digest": opening["prior_complete_digest"],
            "facts": facts, "facts_digest": digest(facts), "archive": archive, "archive_digest": digest(archive),
            "snapshot": snapshot, "resume_state": resume_state, "resume_state_digest": digest(resume_state),
            "history_archive": history_archive, "history_archive_digest": digest(history_archive),
            "valuation_archive": valuation_archive, "valuation_archive_digest": digest(valuation_archive),
            "next_day": next_day, "next_orders": next_orders}


def real_session_row(activation, closing):
    return {"date": closing["day"], "snapshot": closing["snapshot"],
            "authority": {"activation_digest": digest(activation), "opening_digest": closing["opening_digest"],
                          "closing_digest": digest(closing)}}


def _records(db, table, identity, approval):
    values = {}
    for key, fingerprint, payload in db.execute(f"SELECT * FROM {table}"):
        record = json.loads(payload)
        if not isinstance(record, dict) or (fingerprint, payload) != (
                digest([identity, approval, record]), canonical_json(record)):
            raise ValueError("Invalid immutable real phase record fingerprint")
        values[key] = record
    return values


def read_real_phase_records(db, identity, approval):
    """Validate the whole existing account chain, never repair or compute a day."""
    activation = _records(db, "real_forward_activation", identity, approval).get(1)
    openings = _records(db, "real_forward_openings", identity, approval)
    closings = _records(db, "real_forward_closings", identity, approval)
    sessions = db.execute("SELECT * FROM sessions ORDER BY day").fetchall()
    if activation is None:
        if openings or closings or sessions:
            raise ValueError("Real economic records require an immutable activation")
        return {"activation": None, "openings": {}, "closings": {}, "opening": None, "rows": [], "head": None,
                "complete_heads": {}}
    if (activation.get("scope") != _ACTIVATION or activation.get("data_kind") != "real"
            or activation.get("account_identity_digest") != digest(identity)
            or activation.get("account_approval_digest") != digest(approval)):
        raise ValueError("Invalid stored real activation identity")
    calendar = activation["calendar"]
    if (activation["calendar_digest"] != digest(calendar)
            or activation["first_forward_day"] not in calendar):
        raise ValueError("Invalid stored real activation calendar")
    start = calendar.index(activation["first_forward_day"])
    dates = calendar[start:]
    if list(sorted(openings)) != dates[:len(openings)] or list(sorted(closings)) != dates[:len(closings)]:
        raise ValueError("Real phase dates do not follow the exact activation calendar")
    if len(openings) not in (len(closings), len(closings) + 1) or len(sessions) != len(closings):
        raise ValueError("Real phase or session chain is incomplete/conflicting")
    rows, heads = [], {}
    head = None
    for day in dates[:len(openings)]:
        opening = openings[day]
        if opening != build_real_opening_record(activation, day, head, opening["facts"], opening["economic"]):
            raise ValueError("Real opening differs from exact immutable prior head")
        if day not in closings:
            break
        close = closings[day]
        if close != build_real_closing_record(activation, opening, close["facts"], close["archive"],
                                               close["snapshot"], close["resume_state"],
                                               history_archive=close["history_archive"],
                                               valuation_archive=close["valuation_archive"]):
            raise ValueError("Real closing differs from exact immutable opening")
        row = real_session_row(activation, close)
        fingerprint = digest([head if head is not None else digest(identity), row])
        if sessions[len(rows)] != (day, fingerprint, canonical_json(row)):
            raise ValueError("Real complete session differs from its immutable closing")
        rows.append(row)
        heads[day] = head = fingerprint
    pending = openings[dates[len(closings)]] if len(openings) > len(closings) else None
    return {"activation": activation, "openings": openings, "closings": closings, "opening": pending,
            "rows": rows, "head": head, "complete_heads": heads}


def real_phase_state(state):
    """Project the existing B2 state contract from an authenticated stored chain."""
    activation = state["activation"]
    if activation is None:
        from prajna_core.data.etf_forward_phase_state import ForwardPhaseStateUnavailable

        raise ForwardPhaseStateUnavailable("No verified activated real account")
    result = {key: activation[key] for key in (
        "scope_digest", "account_identity_digest", "account_approval_digest", "account_approved_at",
        "calendar_digest", "forward_grant_digest", "forward_source_digest", "history_authorization_id",
        "history_grant_digest", "history_source_digest", "first_forward_day", "initial_warmup", "activated_at")}
    last = state["rows"][-1]["date"] if state["rows"] else None
    count = len(activation["initial_warmup"])
    days = list(state["complete_heads"])[-count:] if count else []
    archive = [{"day": day, "source_version": activation["forward_source_version"],
                "scope_digest": activation["scope_digest"], "source_digest": activation["forward_source_digest"],
                "grant_digest": activation["forward_grant_digest"],
                "facts_digest": state["closings"][day]["archive_digest"], "complete_digest": state["complete_heads"][day]}
               for day in days]
    opening = state["opening"]
    result.update(activation_digest=digest(activation), activation_expires_at=activation["expires_at"],
                  last_complete_day=last, last_complete_digest=state["head"], paused=False, revoked=False,
                  opening={"day": opening["day"], "scope_digest": activation["scope_digest"],
                           "source_digest": activation["forward_source_digest"], "grant_digest": activation["forward_grant_digest"],
                           "calendar_digest": activation["calendar_digest"], "prior_complete_digest": opening["prior_complete_digest"],
                           "digest": digest(opening), "facts_digest": opening["facts_digest"]} if opening else None,
                  completed_forward_window=archive)
    return result
