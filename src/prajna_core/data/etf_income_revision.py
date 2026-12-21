"""Shared eligibility for date-only ETF cash-notice revisions."""

from decimal import Decimal


def revision_gap(original, previous, replacement):
    """Do not retrospectively change a locked entitlement or a settled payout."""
    day = replacement["published_on"]
    if replacement["stage"] == "withdrawal":
        return "withdrawal_requires_reconciliation"
    if any(replacement[k] != original[k] for k in ("record_date", "ex_date")):
        return "entitlement_date_revision_pending"
    if Decimal(replacement["amount"]) != Decimal(previous["amount"]) and day >= original["ex_date"]:
        return "late_amount_revision_pending"
    if day >= min(replacement["pay_date"], previous["pay_date"]):
        return "payment_date_revision_pending"
    return None
