"""Disclosed A-share replay marks; never price observations or execution inputs."""

from collections import defaultdict
from collections.abc import Mapping
from math import fsum, isfinite, sqrt
from statistics import mean, stdev

from prajna_core.adapters import legacy_v1
from prajna_core.market.pit import available_by, session_cutoff

UNUSUAL_MOVE = 0.07  # Shared price quality warning, not an execution limit.
PROVISIONAL_BASIS = "provisional_last_trusted_close"


def market_status_at_close(row: Mapping) -> Mapping:
    """Hide later status terms without discarding a separately evidenced close."""
    stamp = row.get("status_available_at")
    if stamp is None or available_by(stamp, session_cutoff(row["date"])):
        return row
    result = {key: value for key, value in row.items()
              if key not in ("halt", "status_basis", "status_available_at", "status_evidence_id")}
    return {**result, "trading_status": "unknown", "open": None}


def verify_provisional_marks(data: Mapping) -> dict[tuple[str, str], dict]:
    """Bind any marks to actual visible closes and unambiguous action coverage."""
    if not data.get("valuation_marks"):
        return {}
    calendar = {row["date"] for row in data["calendar"]}
    rows = {(row["symbol"], row["date"]): row for row in data["raw_bars"]}
    closes: dict[str, list[str]] = {}
    for (symbol, day), row in rows.items():
        if (row.get("trading_status") in {"trading", "partial_halt"}
                and legacy_v1.valid_price(row.get("close")) and not row.get("status_conflict")
                and available_by(row.get("close_available_at") or row.get("available_at"), session_cutoff(day))):
            closes.setdefault(symbol, []).append(day)
    result = {}
    for mark in data["valuation_marks"]:
        symbol, day, source = mark["symbol"], mark["date"], mark["source_date"]
        key = symbol, day
        target, anchor = rows.get(key, {}), rows.get((symbol, source), {})
        stamp = anchor.get("close_available_at") or anchor.get("available_at")
        unseen_at_close = not available_by(
            target.get("close_available_at") or target.get("available_at"), session_cutoff(day),
        )
        if (
            key in result or day not in calendar or source not in calendar or source >= day
            or mark["basis"] != PROVISIONAL_BASIS or not legacy_v1.valid_price(mark.get("price"))
            or mark["price"] != anchor.get("close") or mark.get("source_available_at") not in (None, stamp)
            or not available_by(stamp, session_cutoff(day))
            or (target.get("trading_status") not in (None, "unknown") and not unseen_at_close)
            or source != max((d for d in closes.get(symbol, []) if d < day), default=None)
            or any(action["symbol"] == symbol and source < action["date"] <= day for action in data["corporate_actions"])
        ):
            raise ValueError(f"{symbol} {day}: unsafe provisional holding valuation evidence")
        result[key] = {**mark, "source_available_at": stamp}
    return result


def _observed_marks(data: Mapping) -> dict[tuple[str, str], dict]:
    marks = {}
    for row in data["raw_bars"]:
        if (
            row.get("trading_status") != "unknown" or row.get("open") is not None
            or row.get("valuation_basis") != "observed_close_status_unverified"
            or row.get("status_conflict") or row.get("close_conflict")
            or not legacy_v1.valid_price(row.get("close")) or not legacy_v1.valid_price(row.get("volume"))
            or not row.get("availability_evidence")
        ):
            continue
        stamp = row.get("close_available_at")
        if available_by(stamp, session_cutoff(row["date"])):
            marks[row["symbol"], row["date"]] = {
                "price": row["close"], "source_available_at": stamp, "basis": row["valuation_basis"],
            }
    return marks


def _value_held_marks(point, marks, gaps):
    day = point["date"]
    unmarked = {
        symbol: holding for symbol, holding in point["holdings"].items()
        if holding.get("market_value") is None and holding["quantity"] > 0
    }
    # Never use a price mark to erase a corporate-action or other accounting gap.
    if not unmarked or point.get("investment") is not None or any(
        gap.get("reason") != "missing_or_unconfirmed_unadjusted_close" or gap["symbol"] not in unmarked
        for gap in gaps
    ) or any((symbol, day) not in marks for symbol in unmarked):
        return point
    holdings = dict(point["holdings"])
    provisional = False
    for symbol, holding in unmarked.items():
        mark = marks[symbol, day]
        price = mark["price"]
        valued = {
            **holding, "valuation_price": price, "market_value": holding["quantity"] * price,
            "valuation_basis": mark["basis"],
        }
        if mark["basis"] == PROVISIONAL_BASIS:
            provisional = True
            valued["provisional"] = {key: mark[key] for key in ("source_date", "source_available_at", "price")}
        else:
            valued.pop("gap_reason", None)
            valued.update(close=price, close_available_at=mark["source_available_at"], trading_status="unknown")
        holdings[symbol] = valued
    amounts = [holding["market_value"] for holding in holdings.values() if holding["quantity"] > 0]
    receivables = [row.get("amount") for row in point["receivables"]]
    if not all(type(value) in (float, int) and isfinite(value) for value in (*amounts, *receivables)):
        return point
    market_value, owed = fsum(amounts), fsum(receivables)
    return {
        **point, "holdings": holdings, "market_value": market_value, "dividend_receivables": owed,
        "valuation_basis": "provisional" if provisional else "observed_close_status_unverified",
        "nav": point["cash"] + market_value + owed,
    }


def _set_complete_metrics(receipt, curve):
    """Recompute only cash-funded Discovery NAV statistics, using the marked curve."""
    opening = receipt.get("opening_equity", receipt["initial_cash"])
    values = [point["nav"] for point in curve]
    metrics = receipt["metrics"]
    metrics["total_return"] = values[-1] / opening - 1 if opening else None
    peak = opening
    drawdown = 0.0 if opening else None
    if peak:
        for value in values:
            peak = max(peak, value)
            drawdown = min(drawdown, value / peak - 1)
    metrics["max_drawdown"] = drawdown
    returns = [right / left - 1 for left, right in zip(values, values[1:], strict=False) if left]
    deviation = stdev(returns) if len(returns) > 1 else 0.0
    metrics["sharpe"] = mean(returns) / deviation * sqrt(252) if deviation > 0 else None


def score_discovery_valuation(receipt: dict, data: Mapping, *, evidence_aware: bool) -> None:
    """Score reliable closes and expose provisional estimates in Development only."""
    _score_valuation(receipt, data, verify_provisional_marks(data), evidence_aware=evidence_aware)


def score_observed_valuation(receipt: dict, data: Mapping) -> None:
    """Score a protected comparison using observed marks, never provisional estimates."""
    _score_valuation(receipt, data, {}, evidence_aware=True)


def _score_valuation(receipt, data, provisional, *, evidence_aware):
    observed = _observed_marks(data)
    if not (observed or provisional or evidence_aware):
        return
    marks = {**provisional, **observed}
    gaps = defaultdict(list)
    for gap in receipt["gaps"]["valuation"]:
        gaps[gap["date"]].append(gap)
    curve = [_value_held_marks(point, marks, gaps[point["date"]]) for point in receipt["equity_curve"]]
    receipt["equity_curve"] = curve
    estimated = [p["date"] for p in curve if p.get("valuation_basis") == "provisional"]
    observed_days = [p["date"] for p in curve if p.get("valuation_basis") == "observed_close_status_unverified"]
    incomplete = [p["date"] for p in curve if p["nav"] is None or p["date"] in estimated]
    receipt["provisional_valuation"] = {"sessions": estimated, "legacy_metrics_exclude_provisional": True}
    if observed_days:
        receipt["observed_valuation_without_status"] = {"sessions": observed_days}
        # Preserve unreconciled losses and provisional gaps; only confirmed
        # marks clear the missing-price gap for their exact held session.
        receipt["gaps"]["valuation"] = [
            gap for gap in receipt["gaps"]["valuation"]
            if not (gap["date"] in observed_days and (gap["symbol"], gap["date"]) in observed)
        ]
        metrics = receipt["metrics"]
        metrics["valuation_gaps"] = len(receipt["gaps"]["valuation"])
        metrics["valued_sessions"] += len(observed_days)
        if "missing_valuation_sessions" in metrics:
            metrics["missing_valuation_sessions"] -= len(observed_days)
        if summary := receipt.get("valuation_summary"):
            summary["valued_sessions"] = metrics["valued_sessions"]
            summary["missing_valuation_sessions"] = metrics["missing_valuation_sessions"]
            summary["observed_close_status_unverified_sessions"] = len(observed_days)
        if curve[-1]["date"] in observed_days:
            receipt["ending_equity"] = metrics["ending_equity"] = curve[-1]["nav"]
        if not incomplete:
            _set_complete_metrics(receipt, curve)
    if incomplete:
        receipt["scoring"] = {"status": "incomplete_valuation", "sessions": incomplete}
        for metric in ("total_return", "max_drawdown", "sharpe", "investment_pnl"):
            if metric in receipt["metrics"]:
                receipt["metrics"][metric] = None
