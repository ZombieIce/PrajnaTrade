"""Disclosed A-share replay marks; never price observations or execution inputs."""

from collections.abc import Mapping
from math import fsum, isfinite

from prajna_core.adapters import legacy_v1
from prajna_core.market.pit import available_by, session_cutoff

PROVISIONAL_BASIS = "provisional_last_trusted_close"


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


def value_unknown_sessions(equity_curve: list[dict], marks: Mapping[tuple[str, str], dict]) -> list[dict]:
    """Value held positions on retained unknown sessions at their disclosed provisional marks.

    Only the valuation changes: fills, orders and cash stay exactly as the A-share engine
    recorded them. A point keeps its unknown NAV unless every unmarked holding has a mark.
    """
    points = []
    for point in equity_curve:
        unmarked = {
            symbol: holding for symbol, holding in point["holdings"].items()
            if holding.get("valuation_basis") == "missing" and holding.get("quantity")
        }
        receivable = point.get("dividend_receivables")
        if (
            not unmarked or any((symbol, point["date"]) not in marks for symbol in unmarked)
            or (receivable is None and point.get("receivables"))
        ):
            points.append(point)
            continue
        holdings = dict(point["holdings"])
        for symbol, holding in unmarked.items():
            mark = marks[symbol, point["date"]]
            holdings[symbol] = {
                **holding, "valuation_price": mark["price"], "market_value": holding["quantity"] * mark["price"],
                "valuation_basis": mark["basis"],
                "provisional": {"source_date": mark["source_date"], "source_available_at": mark["source_available_at"],
                                "price": mark["price"]},
            }
        valued = [holding.get("market_value") for holding in holdings.values() if holding.get("quantity")]
        if not all(type(value) in (int, float) and isfinite(value) for value in valued):
            points.append(point)
            continue
        market_value = fsum(valued)
        points.append({
            **point, "holdings": holdings, "market_value": market_value, "valuation_basis": "provisional",
            "nav": point["cash"] + market_value + (receivable or 0.0),
        })
    return points
