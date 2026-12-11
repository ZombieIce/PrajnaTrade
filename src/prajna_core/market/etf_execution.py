"""ETF execution eligibility shared by the operator and authoritative adapter."""

from collections.abc import Mapping

from prajna_core.adapters import legacy_v1
from prajna_core.market.pit import available_by, session_cutoff


def execution_ineligibility(
    row: Mapping, *, require_band: bool, check_availability: bool,
) -> str | None:
    """Return the first lack of evidence, before order-side matching and cost rules."""
    status = row.get("trading_status")
    if row.get("status_conflict") or row.get("open_conflict"):
        return "status_conflict"
    if status == "suspended":
        return "suspended"
    if status not in ("trading", "partial_halt"):
        return "status_unverified"
    day = row["date"]
    if row.get("execution_blocker") == "quote_available_after_session":
        return "price_not_available"
    if check_availability:
        stamp = row.get("close_available_at") or row.get("available_at")
        if not available_by(stamp, session_cutoff(day)):
            return "price_not_available"
        if row.get("status_available_at") and not available_by(
            row["status_available_at"], session_cutoff(day, opening=True),
        ):
            return "status_not_available"
    if not legacy_v1.is_executable_open(
        row, session_cutoff(day, opening=True), execution_rule_version=legacy_v1.ACTUAL_OPEN_LOT_RULES,
    ):
        return "opening_trade_unverified"
    if require_band and not _has_price_band(row):
        return "price_band_unverified"
    return None


def _has_price_band(row: Mapping) -> bool:
    limits = row.get("price_limits")
    if not isinstance(limits, Mapping):
        return False
    if not isinstance(limits.get("evidence"), str) or not limits["evidence"].strip():
        return False
    low, high = limits.get("lower"), limits.get("upper")
    return (legacy_v1.valid_price(low) and legacy_v1.valid_price(high)
            and low < high and low <= row["open"] <= high)
