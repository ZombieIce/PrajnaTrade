"""Decision-input timing only; does not grant an account or authorize an order."""

from collections.abc import Mapping, Sequence
from datetime import datetime

from prajna_core.market.pit import observed_signal_clock, observed_signal_cutoff


def classify_decision_inputs(
    required: Sequence[str], observations: Mapping[str, tuple[datetime | None, datetime | None, datetime | None]],
    *, session: str, schedule: Mapping, job_at: datetime,
) -> dict:
    """Require dated facts, system receipt and completed queryability proof for every input.

    Callers must read the three clocks from the verified version, not a public-market
    availability assumption. A later readback is not proof of earlier queryability.
    This classification is not a release, authority check, or proof of a decision.
    """
    cutoff = observed_signal_cutoff(session, observed_signal_clock(schedule))
    if job_at.utcoffset() is None or job_at < cutoff:
        raise ValueError("A Shadow timing check requires an aware job time at or after the decision cutoff")
    keys = set(required)
    if not keys or len(keys) != len(required) or not set(observations) <= keys:
        raise ValueError("Expected exactly the release's required input identities (missing inputs may be absent)")
    status = {}
    for key in required:
        row = observations.get(key)
        if row is None:
            status[key] = "missing"
            continue
        effect, received, queryable = row
        if any(not isinstance(t, datetime) or t.utcoffset() is None for t in row if t is not None):
            raise ValueError("Missing aware observation timing")
        missing = next((label for t, label in zip(row, ("effect_missing", "receipt_missing", "queryability_unproven"),
                                                   strict=True) if t is None), None)
        if missing:
            status[key] = missing
            continue
        if not effect <= received <= queryable <= job_at or effect.astimezone(cutoff.tzinfo).date() != cutoff.date():
            raise ValueError("Observation dates or receipt/readback sequence are inconsistent")
        status[key] = ("received_after_cutoff" if received > cutoff else
                       "queryability_not_proven_by_cutoff" if queryable > cutoff else "timely")
    same_day = job_at.astimezone(cutoff.tzinfo).date() == cutoff.date()
    eligible = same_day and all(s == "timely" for s in status.values())
    return {"session": session, "cutoff": cutoff.isoformat(), "job_at": job_at.isoformat(),
            "decision_status": "eligible_inputs" if eligible else "missed", "input_status": status}
