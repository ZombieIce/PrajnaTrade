"""V2 ETF evidence policy shared by the candidate and monthly benchmark."""

from . import legacy_v1


def issuer_payment_terms(rows: list[dict]) -> list[dict]:
    """An unverified vendor date cannot turn a receivable into spendable cash."""
    return [
        row if row.get("source_role") == legacy_v1.ISSUER_ANNOUNCEMENT
        else {key: value for key, value in row.items() if key != "pay_date"}
        for row in rows
    ]


def valuation_dividend_gaps(gaps: list[dict]) -> list[dict]:
    """An unknown payment day does not make a verified receivable unvalued."""
    return [
        {"date": gap["date"], "symbol": gap["symbol"], "reason": gap["reason"]}
        for gap in gaps if gap["reason"] != "pay_date_conflicting"
    ]



def suppress_incomplete_dividend_metrics(receipt: dict) -> None:
    """The frozen candidate replay reports gaps separately from numerical NAV."""
    curve = receipt["equity_curve"]
    start = curve[0]["date"]
    entitlement_gaps = [
        row for row in receipt["gaps"].get("dividends", [])
        # Both research accounts explicitly start cash-only. V1 has no
        # opening receipt for the candidate's inferred zero prehistory.
        if not (row["reason"] == "record_date_holdings_unavailable"
                and row.get("record_date") and row["record_date"] < start)
    ]
    if "dividends" in receipt["gaps"]:
        receipt["gaps"]["dividends"] = entitlement_gaps
    gaps = valuation_dividend_gaps(entitlement_gaps)
    if not gaps:
        return
    affected = {row["date"] for row in gaps}
    for point in curve:
        if point["date"] in affected:
            point["nav"] = None
    metrics = receipt["metrics"]
    for name in ("total_return", "max_drawdown", "sharpe", "investment_pnl"):
        if name in metrics:
            metrics[name] = None
    receipt["ending_equity"] = metrics["ending_equity"] = curve[-1]["nav"]
    metrics["valued_sessions"] = sum(point["nav"] is not None for point in curve)
    receipt["scoring"] = {"status": "incomplete_dividend_evidence", "sessions": sorted(affected)}
