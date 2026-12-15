"""Daily synthetic alignment. No implicit data access or research authorization."""

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

from prajna_core.contracts.schema import JsonContract, number, text
from prajna_core.data.daily_package import package_instant, require_columns
from prajna_core.data.field_catalog import ACTION_BASES, FIELDS


@dataclass(frozen=True)
class Cell(JsonContract):
    asset: str
    field: str
    unit: str
    economic_at: str | None
    available_at: str | None
    lag_seconds: float | None
    basis: str
    value: float | None
    reason: str | None
    usable_at: str | None = None
    basis_effective_at: str | None = None
    basis_available_at: str | None = None


@dataclass(frozen=True)
class Frame(JsonContract):
    session: str
    decision_at: str
    cells: tuple[Cell, ...]


@dataclass(frozen=True)
class Alignment(JsonContract):
    mode: str
    max_age_seconds: int | None
    basis: str
    purpose: str
    assets: tuple[str, ...]
    decisions: tuple[str, ...]
    rows: tuple[Frame, ...]
    scope: str = "synthetic"
    data_kind: str = "synthetic"
    timezone: str = "Asia/Shanghai"
    decision_input: bool = False


def _instant(value, name: str) -> datetime:
    # Keep the Shanghai session but freeze its offset. Same-ZoneInfo arithmetic
    # otherwise compares wall times and ignores the repeated hour at fall-back.
    local = package_instant(value, name)
    return local.replace(tzinfo=timezone(local.utcoffset()))


def _basis_times(item):
    derived = set(ACTION_BASES) - {"raw"}
    if not isinstance(item, dict) or item.keys() - derived != {"economic_at", "available_at", "raw"}:
        raise ValueError("Expected timed raw observation and optional basis packets")
    ready = {}
    for name in sorted(item.keys() & derived):
        packet = item[name]
        require_columns(packet, {"effective_at", "available_at", "value"}, name)
        number(packet["value"], name)
        ready[name] = max(_instant(packet[k], k) for k in ("effective_at", "available_at"))
    return ready


def _select(identity, record, cutoff, basis, bound):
    stamp, available, item, ready = record
    elapsed = cutoff - stamp
    source = (*identity, item["economic_at"], item["available_at"], elapsed.total_seconds())
    # The display float can round away subsecond excess on very long spans.
    if bound is not None and elapsed // timedelta(microseconds=1) > bound * 1_000_000:
        return Cell(*source, basis, None, "stale")
    if basis == "auto":
        basis = "pit_adjusted" if "pit_adjusted" in ready and ready["pit_adjusted"] <= cutoff else "raw"
    if basis == "raw":
        return Cell(*source, basis, item["raw"], None, available.isoformat())
    if basis not in ready or ready[basis] > cutoff:
        return Cell(*source, basis, None, "missing_basis_evidence")
    packet = item[basis]
    return Cell(*source, basis, packet["value"], None, max(available, ready[basis]).isoformat(),
                packet["effective_at"], packet["available_at"])


def _observations(series, basis):
    require_columns(series, {"asset", "field", "observations"}, "series")
    asset = text(series["asset"], "asset")
    field = text(series["field"], "field")
    if field not in ("close", "etf_close", "open", "etf_open"):
        raise ValueError("Only open and close observations are supported")
    identity = (asset, field, "ratio" if basis == "total_return" else FIELDS[field].unit)
    if not isinstance(series["observations"], list) or len(series["observations"]) > 4096:
        raise ValueError("Expected at most 4096 observations per series")
    earliest = time(9, 30) if field.endswith("open") else time(15)
    by_day = {}
    for item in series["observations"]:
        ready = _basis_times(item)
        stamp = _instant(item["economic_at"], "economic_at")
        available = _instant(item["available_at"], "available_at")
        number(item["raw"], "raw")
        if stamp.time() < earliest or available < stamp:
            raise ValueError("Economic or publication time precedes the observation")
        day = stamp.date()
        if day in by_day:
            raise ValueError("Duplicate daily observation")
        by_day[day] = (stamp, available, item, ready)
    return identity, by_day


def label_cells(series, *, cutoff: datetime, basis: str) -> dict[str, Cell]:
    """Exact synthetic endpoints known by a bounded fit, never a decision series."""
    if basis not in ("raw", "total_return"):
        raise ValueError("Expected raw or total return label basis")
    identity, by_day = _observations(series, basis)
    cells = {}
    for day, record in by_day.items():
        stamp, published, item, ready = record
        if published > cutoff:
            continue
        # An event after the endpoint cannot change that endpoint's wealth.
        if basis == "total_return" and basis in ready:
            if _instant(item[basis]["effective_at"], "effective_at") > stamp:
                del ready[basis]
        cells[day.isoformat()] = _select(identity, record, cutoff, basis, None)
    return cells


def _column(series, cutoffs, max_age_seconds, basis):
    identity, by_day = _observations(series, basis)
    # Sweep visibility events, retaining the latest *economic* observation.
    # A delayed earlier quote never displaces a more recent known price.
    events = iter(sorted(by_day.values(), key=lambda r: max(r[:2])))
    upcoming = next(events, None)
    record = None
    for cutoff in cutoffs:
        while upcoming is not None and max(upcoming[:2]) <= cutoff:
            if record is None or upcoming[0] > record[0]:
                record = upcoming
            upcoming = next(events, None)
        if record is None or (max_age_seconds is None and record[0].date() != cutoff.date()):
            yield Cell(*identity, None, None, None, basis, None, "no_visible_observation")
        else:
            yield _select(identity, record, cutoff, basis, max_age_seconds)


def align_sample(sample: dict, *, mode: str, max_age_seconds: int | None = None,
                 basis: str = "auto", purpose: str = "decision", keep_empty: bool = False) -> Alignment:
    """Align caller-supplied synthetic ticks, never a market Build or grant."""
    if basis not in ("auto", *ACTION_BASES) or purpose not in ("decision", "review", "label"):
        raise ValueError("Unsupported price basis or purpose")
    if basis == "retrospective" and purpose == "decision":
        raise ValueError("Retrospective prices cannot enter decisions")
    require_columns(sample, {"scope", "decisions", "series"}, "alignment sample")
    if sample["scope"] != "synthetic" or mode not in ("independent", "union", "intersection", "asof"):
        raise ValueError("Expected synthetic sample and supported alignment mode")
    if keep_empty and mode != "union":
        raise ValueError("Only exact-date union can retain all-missing clock rows")
    if mode == "asof":
        if type(max_age_seconds) is not int or max_age_seconds < 0:
            raise ValueError("Backward asof requires a nonnegative --max-age-seconds")
    elif max_age_seconds is not None:
        raise ValueError("--max-age-seconds is for asof only")
    series, decisions = sample["series"], sample["decisions"]
    if not isinstance(series, list) or not 1 <= len(series) <= 64:
        raise ValueError("Expected 1..64 synthetic series")
    if not isinstance(decisions, list) or not 1 <= len(decisions) <= 4096 or len(decisions) * len(series) > 100_000:
        raise ValueError("Expected 1..4096 decisions and at most 100000 aligned cells")
    cutoffs = [_instant(d, "decision_at") for d in decisions]
    if any(a.date() >= b.date() for a, b in zip(cutoffs, cutoffs[1:], strict=False)):
        raise ValueError("Require strictly increasing Shanghai decision days")
    columns = [_column(s, cutoffs, max_age_seconds, basis) for s in series]
    rows = []
    for cutoff, decision, cells in zip(cutoffs, decisions, zip(*columns, strict=True), strict=True):
        visible = tuple(c for c in cells if c.economic_at is not None)
        session = cutoff.date().isoformat()
        if mode == "independent":
            rows.extend(Frame(session, decision, (c,)) for c in visible)
        elif keep_empty or mode == "asof" or (visible and (mode == "union" or len(visible) == len(cells))):
            rows.append(Frame(session, decision, cells))
    assets = tuple(s["asset"] for s in series)
    if len(set(assets)) != len(assets) or any(a.strip() != a for a in assets):
        raise ValueError("Expected distinct unpadded asset identifiers")
    return Alignment(mode, max_age_seconds, basis, purpose, assets, tuple(decisions), tuple(rows))
