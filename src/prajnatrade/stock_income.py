"""Synthetic stock-account income, external funding and investment performance."""

from __future__ import annotations

import math
from calendar import monthrange
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

DIVIDEND_TAX_POLICY = "synthetic-a-share-disposal-v1"
EXTERNAL_CASH_FLOWS = "external_cash_flows"
_CENT = Decimal("0.01")
_EPSILON = 1e-8


class CashFlowShortfall(ValueError):
    """A frozen cash transfer exceeds spendable cash."""


def tax_enabled(stock_pool: Mapping | None) -> bool:
    return stock_pool is not None and stock_pool.get("dividend_tax_policy") == DIVIDEND_TAX_POLICY


def normalize_cash_flows(rows: object, sessions: Sequence[str], stock_pool: Mapping | None) -> list:
    """Validate the operator's dated CNY transfers before freezing their canonical order."""
    if not tax_enabled(stock_pool):
        raise ValueError(f"{EXTERNAL_CASH_FLOWS} requires the stock income policy.")
    if not isinstance(rows, list):
        raise ValueError(f"{EXTERNAL_CASH_FLOWS} must be an array.")
    ids, days = set(), set(sessions)
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"flow_id", "date", "direction", "amount"}:
            raise ValueError("An external cash flow requires flow_id, date, direction and amount.")
        identity, day, amount = row["flow_id"], row["date"], row["amount"]
        if not isinstance(identity, str) or not identity.strip() or identity != identity.strip():
            raise ValueError("An external cash flow requires a nonblank canonical flow_id.")
        if identity in ids:
            raise ValueError(f"Duplicate external cash flow ID: {identity}.")
        ids.add(identity)
        if not isinstance(day, str) or day not in days:
            raise ValueError("An external cash flow must apply to a covered trading session.")
        if row["direction"] not in ("inflow", "outflow"):
            raise ValueError("An external cash flow direction must be inflow or outflow.")
        if (
            type(amount) not in (int, float) or not 0 < amount < 1e15
            or Decimal(str(amount)) % _CENT
        ):
            raise ValueError("An external cash flow amount must be positive finite CNY in cents.")
    return sorted(rows, key=lambda row: (row["date"], row["flow_id"]))


def cash_flow_day(rows: list, prior: Mapping, cash: float) -> tuple[float, dict]:
    existing_ids = set(prior.get("committed_flow_ids", []))
    incoming_ids = {row["flow_id"] for row in rows}
    if reused := existing_ids & incoming_ids:
        raise ValueError(f"External cash flow ID already applied: {min(reused)}.")
    inflow = math.fsum(row["amount"] for row in rows if row["direction"] == "inflow")
    outflow = math.fsum(row["amount"] for row in rows if row["direction"] == "outflow")
    if outflow and outflow > cash + inflow + _EPSILON:
        raise CashFlowShortfall("External cash outflow exceeds available opening cash.")
    total_in = math.fsum((prior.get("cumulative_inflow", 0), inflow))
    total_out = math.fsum((prior.get("cumulative_outflow", 0), outflow))
    net = inflow - outflow
    return cash + net, {
        "entries": rows, "inflow": inflow, "outflow": outflow, "net": net,
        "cumulative_inflow": total_in, "cumulative_outflow": total_out,
        "cumulative_net": total_in - total_out,
        "committed_flow_ids": sorted(existing_ids | incoming_ids),
    }


def investment_day(nav: float | None, previous_nav: float | None, opening_nav: float | None,
                   flows: Mapping, previous: Mapping) -> dict:
    capital = None if previous_nav is None else previous_nav + flows["net"]
    prior_index = previous.get("wealth_index", 1.0)
    period_return, index = None, None
    if nav is not None and capital is not None and capital > 0:
        period_return = nav / capital - 1
        if prior_index is not None:
            index = prior_index * (1 + period_return)
    return {
        "opening_nav": opening_nav,
        "cumulative_pnl": (
            None if nav is None or opening_nav is None else nav - opening_nav - flows["cumulative_net"]
        ),
        "daily_return": period_return, "wealth_index": index,
    }


def _period(acquired: str, disposed: str) -> tuple[int, float]:
    start, end = date.fromisoformat(acquired), date.fromisoformat(disposed)
    month = 1 if start.month == 12 else start.month + 1
    year = start.year + (start.month == 12)
    month_later = date(year, month, min(start.day, monthrange(year, month)[1]))
    year_later = start.replace(
        year=start.year + 1, day=min(start.day, monthrange(start.year + 1, start.month)[1]),
    )
    return (end - start).days, (0.20 if end <= month_later else 0.10 if end <= year_later else 0.0)


def _disposals(fill: Mapping, remaining: Sequence[Mapping]) -> list[dict]:
    balances = {row["lot_id"]: row["quantity"] for row in remaining}
    return [
        {
            "symbol": fill["symbol"], "disposed_on": fill["date"],
            "position_purpose": fill["position_purpose"], **lot,
            "fraction_of_remaining_lot": (
                lot["quantity"] / (lot["quantity"] + balances.get(lot["lot_id"], 0))
            ),
        }
        for lot in fill["acquisition_lots"]
    ]


def _assessment_key(row: Mapping) -> tuple:
    return row["symbol"], row["event_id"], row["lot_id"], row["disposed_on"]


def _assess(
    booked: Sequence[Mapping], record_lots: Mapping, sales: Sequence[Mapping],
) -> tuple[list[dict], list[dict]]:
    assessments, pending = [], []
    sales_by_lot: dict[tuple, list] = {}
    for sale in sales:
        sales_by_lot.setdefault((sale["symbol"], sale["lot_id"]), []).append(sale)
    for event in booked:
        symbol, record = event["symbol"], event["record_date"]
        identity = {"symbol": symbol, "event_id": event["event_id"]}
        paid = event["status"] == "paid"
        lots = record_lots.get(record, {}).get(symbol, [])
        if not lots or not math.isclose(
            math.fsum(lot["quantity"] for lot in lots), event["quantity"]
        ):
            pending.append({
                **identity, "reason": "record_date_acquisition_lots_unavailable", "tax_amount": None,
            })
            continue
        for lot in lots:
            remaining = lot["quantity"]
            acquired = lot.get("acquired_on")
            lot_id = lot["lot_id"]
            evidence = {
                **identity, "lot_id": lot_id, "acquired_on": acquired,
                "position_purpose": lot["position_purpose"], "record_date": record,
            }
            if acquired is None:
                pending.append({
                    **evidence, "reason": "acquisition_date_unknown", "tax_amount": None,
                })
                continue
            for sale in sales_by_lot.get((symbol, lot_id), []):
                if sale["disposed_on"] <= record:
                    continue
                entitled_quantity = remaining * sale["fraction_of_remaining_lot"]
                remaining -= entitled_quantity
                days, rate = _period(acquired, sale["disposed_on"])
                basis = Decimal(str(entitled_quantity)) * Decimal(str(event["cash_per_share"]))
                tax = float((basis * Decimal(str(rate))).quantize(_CENT, rounding=ROUND_HALF_UP))
                assessment = {
                    **evidence, "disposed_on": sale["disposed_on"],
                    "sold_quantity": sale["quantity"], "entitled_quantity": entitled_quantity,
                    "holding_days": days, "rate": rate, "tax_amount": tax,
                    "withheld": tax if paid else 0.0,
                }
                assessments.append(assessment)
                if not paid and tax:
                    reason = "pay_date_unverified" if event["pay_date"] is None else "dividend_not_paid"
                    pending.append({**assessment, "reason": reason})
            if remaining > _EPSILON:
                pending.append({
                    **evidence, "entitled_quantity": remaining,
                    "reason": "disposal_date_unknown", "tax_amount": None,
                })
    return assessments, pending


def reserve_sale_tax(prior: Mapping, fill: Mapping, remaining: Sequence[Mapping]) -> float:
    """Deduct known withholding on this actual sale before spending its proceeds."""
    booked = [
        row for row in prior.get("booked", [])
        if row["status"] == "paid" and row["symbol"] == fill["symbol"]
    ]
    assessments, _ = _assess(
        booked, prior.get("tax_record_lots", {}),
        [*prior.get("tax_disposals", []), *_disposals(fill, remaining)],
    )
    return math.fsum(row["withheld"] for row in assessments if row["disposed_on"] == fill["date"])


def settle_dividend_tax(
    day: str, dividends: dict, prior: Mapping, record_lots: Mapping,
    fills: Sequence[Mapping], closing_lots: Mapping,
) -> tuple[float, dict]:
    """Reconcile tax to current entitlement terms and actual, not intended, disposals."""
    sales = [
        *prior.get("tax_disposals", []),
        *(sale for fill in fills if fill["side"] == "sell"
          for sale in _disposals(fill, closing_lots[fill["symbol"]])),
    ]
    known_dates = {row["record_date"] for row in dividends["booked"]}
    retained_lots = {
        record: lots for record, lots in
        {**prior.get("tax_record_lots", {}), **record_lots}.items() if record in known_dates
    }
    assessments, pending = _assess(dividends["booked"], retained_lots, sales)
    pending.extend({
        "symbol": row["symbol"], "event_id": row["event_id"],
        "reason": row["reason"], "tax_amount": None,
    } for row in dividends["evidence_gaps"])
    previous = {_assessment_key(row): row["withheld"] for row in prior.get("tax_assessments", [])}
    movements = [
        {**row, "date": day, "amount": delta, "previous_withheld": old}
        for row in assessments
        if (delta := round(row["withheld"] - (old := previous.get(_assessment_key(row), 0)), 2))
    ]
    total = math.fsum(row["withheld"] for row in assessments)
    return math.fsum(row["amount"] for row in movements), {
        **dividends, "tax_policy": DIVIDEND_TAX_POLICY,
        "gross_cash_total": dividends["cash_total"],
        "withheld_tax_total": total, "net_cash_total": dividends["cash_total"] - total,
        "pending_tax": pending,
        "pending_tax_total": (None if any(row["tax_amount"] is None for row in pending)
                              else math.fsum(row["tax_amount"] for row in pending)),
        "tax_movements": movements, "tax_assessments": assessments,
        "tax_disposals": sales, "tax_record_lots": retained_lots,
    }
