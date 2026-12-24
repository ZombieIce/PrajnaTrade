"""Pure checks of a future B1-owned phase state snapshot, never a state issuer."""

from datetime import datetime

from prajna_core.contracts.schema import digest, sha256_text, text
from prajna_core.market.pit import observed_signal_cutoff

_STATE_KEYS = frozenset({
    "scope_digest", "account_identity_digest", "account_approval_digest", "activation_digest", "activated_at",
    "activation_expires_at", "account_approved_at", "calendar_digest", "forward_grant_digest", "forward_source_digest",
    "history_authorization_id", "history_grant_digest", "history_source_digest", "first_forward_day", "initial_warmup",
    "last_complete_day", "last_complete_digest", "opening", "paused", "revoked", "completed_forward_window",
})


class ForwardPhaseStateUnavailable(ValueError):
    """The pending account has no verified activation or economic phase state."""


class ForwardArchiveUnavailable(ValueError):
    """Required committed forward warmup references do not exist or differ."""


def _stamp(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Expected aware stored phase authority timestamp")
    return parsed


def checked_phase_state(state, scope, approval, source, grant, phase, *, now):
    """Derive exactly the next authorized session and the rolling input window.

    Only a trusted, current account reader can establish state/commit identity;
    detached values passing this pure shape check are not account authority.
    """
    expected = {
        "scope_digest": digest(scope), "account_identity_digest": scope["account_identity_digest"],
        "account_approval_digest": digest(approval), "account_approved_at": approval["approved_at"],
        "calendar_digest": source["calendar_digest"], "forward_grant_digest": digest(grant),
        "forward_source_digest": digest(source), "paused": False, "revoked": False,
    }
    if (not isinstance(state, dict) or set(state) != _STATE_KEYS or phase not in ("opening", "closing")
            or any(state[key] != value for key, value in expected.items())
            or state["paused"] is not False or state["revoked"] is not False):
        raise ValueError("Current activation/account/phase scope differs or is paused/revoked")
    for key in ("activation_digest", "history_grant_digest", "history_source_digest"):
        sha256_text(state[key], key)
    text(state["history_authorization_id"], "fixed independent historical grant ID")
    activated, expires = _stamp(state["activated_at"]), _stamp(state["activation_expires_at"])
    if not (max(_stamp(scope["admitted_at"]), _stamp(approval["approved_at"]), _stamp(grant["approved_at"]))
            <= activated <= now < expires <= min(_stamp(approval["expires_at"]), _stamp(grant["expires_at"]))):
        raise ValueError("Actual activation time or authority interval differs")
    timezone = observed_signal_cutoff(scope["validation_end"], scope["clock"]).tzinfo
    threshold = max(scope["validation_end"], *(_stamp(value).astimezone(timezone).date().isoformat()
                    for value in (scope["admitted_at"], approval["approved_at"], state["activated_at"])))
    calendar = tuple(source["calendar"])
    first = next((i for i, day in enumerate(calendar) if day > threshold), None)
    count = scope["warmup_sessions"]
    if (first is None or first < count or state["first_forward_day"] != calendar[first]
            or state["initial_warmup"] != list(calendar[first-count:first])):
        raise ValueError("Activation lacks exact authoritative first day and fixed initial warmup")
    head_day, head = state["last_complete_day"], state["last_complete_digest"]
    if head_day is None:
        if head is not None:
            raise ValueError("No completed account day can have a non-genesis head")
        index = first
    else:
        sha256_text(head, "last complete account head")
        if head_day not in calendar or not first <= calendar.index(head_day) < len(calendar)-1:
            raise ValueError("Last complete day cannot advance this authoritative calendar")
        index = calendar.index(head_day) + 1
    day = calendar[index]
    if not observed_signal_cutoff(day, scope["clock"]) < expires:
        raise ValueError("Next session is outside activation/forward authority expiry")
    opening = state["opening"]
    if phase == "opening":
        if opening is not None:
            raise ValueError("Opening already committed; cannot read as a new opening")
    else:
        expected_opening = {"day": day, "scope_digest": digest(scope), "source_digest": digest(source),
                            "grant_digest": digest(grant), "calendar_digest": source["calendar_digest"],
                            "prior_complete_digest": head}
        if (not isinstance(opening, dict) or set(opening) != set(expected_opening) | {"digest", "facts_digest"}
                or any(opening[key] != value for key, value in expected_opening.items())):
            raise ValueError("Closing requires exact current committed opening and prior complete head")
        for key in ("digest", "facts_digest"):
            sha256_text(opening[key], f"immutable opening {key}")
    # Opening consumes the sealed prior-order/head state, never a rolling
    # historical archive or its values. Closing alone needs these references.
    if phase == "opening":
        return day, (), []
    warmup = calendar[index-count:index]
    history_tail = tuple(d for d in warmup if d < calendar[first])
    forward_days = tuple(d for d in warmup if d >= calendar[first])
    records = state["completed_forward_window"]
    reference = {"source_version": source["source_version"], "scope_digest": digest(scope),
                 "source_digest": digest(source), "grant_digest": digest(grant)}
    if (not isinstance(records, list) or len(records) != len(forward_days)
            or any(not isinstance(row, dict) or set(row) != set(reference) | {"day", "facts_digest", "complete_digest"}
                   or row["day"] != d or any(row[k] != v for k, v in reference.items())
                   for row, d in zip(records, forward_days, strict=True))
            or records and records[-1]["complete_digest"] != head):
        raise ForwardArchiveUnavailable("Exact previously committed authorized forward warmup archive unavailable")
    for row in records:
        for key in ("facts_digest", "complete_digest"):
            sha256_text(row[key], key)
    return day, history_tail, records
