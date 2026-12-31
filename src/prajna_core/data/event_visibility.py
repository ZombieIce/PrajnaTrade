"""Select identifiers from complete, authorized revision metadata before reading values."""

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True)
class Revision:
    key: tuple[str, str, date] | tuple[str, str, date, str]
    sequence: int
    effective: datetime
    public: datetime
    received: datetime | None
    approved: datetime | None


def visible(revisions, key, decision, *, forward):
    """The trusted phase owner chooses forward mode. Never search older values on failure."""
    if type(forward) is not bool or decision.utcoffset() is None:
        raise ValueError("Missing phase or decision time")
    seen = set()
    selected = None
    for item in revisions:
        if (
            item.key != key
            or item.sequence in seen
            or type(item.sequence) is not int
            or item.effective.utcoffset() is None
            or item.public.utcoffset() is None
        ):
            raise ValueError("Invalid revision identity or clock")
        seen.add(item.sequence)
        if max(item.effective, item.public) > decision:
            continue
        if selected is None or (item.public, item.sequence) > (selected.public, selected.sequence):
            selected = item
    if selected is None:
        raise ValueError("No public effective revision")
    if forward:
        require_receipt(selected.public, selected.received, selected.approved, decision)
    return selected


def require_receipt(public, received, approved, decision):
    """Fail closed after picking an effective public revision, never search earlier values."""
    if (
        any(t is None or t.utcoffset() is None for t in (public, received, approved, decision))
        or not max(public, received) <= approved <= decision
    ):
        raise ValueError("Required revision not received and approved by decision")


def quark_revision(dataset, row, *, received=None, approved=None):
    """Original availability metadata only. Dividend progress does not establish payment."""
    from prajna_core.market.pit import session_cutoff

    day = row["available_date"]
    if (
        dataset not in ("dividends", "financials")
        or not row["symbol"]
        or not row["report_period"]
        or not day
        or not row["announcement_date"]
        or day <= row["announcement_date"]
        or (dataset == "financials" and (not row["revision_date"] or day <= row["revision_date"]))
        or (dataset == "dividends" and not row["progress"])
    ):
        raise ValueError("Invalid Quark visibility metadata")
    key = (dataset, row["symbol"], row["report_period"])
    if dataset == "dividends":
        key = (*key, row["progress"])
    stamp = session_cutoff(day.isoformat(), opening=True)
    return Revision(key, row["version_seq"], stamp, stamp, received, approved)
