"""Replayable definitions and reports on one delivered, point-in-time panel."""
import json
from statistics import fmean

from prajna.contracts.schema import canonical_json, digest, text

from .expression import _calculate, _Plan, _project
from .operators import CALL_ARITY, ROLLING


def definition(name, period, *, etf=False):
    if name not in ("momentum", "reversal") or type(period) is not int or period < 1:
        raise ValueError("Expected a return strategy and positive period")
    field = "etf_close" if etf else "close"
    change = f"{field} / lag({field}, days) - 1"
    return dict(name=name, formula=change if name == "momentum" else f"-({change})",
                parameters={"days": period})


def _fixed(item):
    if (not isinstance(item, dict) or item.keys() != {"name", "formula", "parameters"}
            or not isinstance(item["parameters"], dict)):
        raise ValueError("Expected a complete factor definition")
    text(item["name"], "name")
    if item["parameters"].keys() & {"label", "forward_return", "score", "eligibility", "horizons",
                                    "mean_return", "mean_product", "rating", "favorite", "outcomes", "lag", *CALL_ARITY, *ROLLING}:
        raise ValueError("Expected factor parameters only")
    return _Plan(item["formula"], item["parameters"])


def check_inputs(definitions, horizons, *, etf, history=None):
    """Validate submitted definitions before usage. History includes the signal day."""
    if (not isinstance(horizons, (list, tuple)) or len(horizons) > 64
            or any(type(n) is not int or n < 1 for n in horizons) or len(set(horizons)) != len(horizons)):
        raise ValueError("Expected distinct positive session horizons")
    if definitions is None:
        return []
    if not isinstance(definitions, list) or not definitions:
        raise ValueError("Expected a nonempty list of factor definitions")
    plans = [_fixed(item) for item in definitions]
    for plan in plans:
        if etf is not None and plan.fields != {"etf_close" if etf else "close"}:
            raise ValueError("Unexpected fields for this market")
        result = plan.nodes[plan.root]
        if history is not None and (type(history) is not int or history < result["history"]
                                    or result["type"] not in ("integer", "number")):
            raise ValueError("Strategy requires a numeric factor within declared history")
    return plans


def _summaries(rows, index, prices, horizons, outcomes):
    """Statistical close-to-close outcomes on exact sessions only, without bridging gaps."""
    for n in horizons:
        returns, products = [], []
        labels = outcomes[str(n)] = []
        immature = 0
        for row in rows:
            labels.append(None)
            i = index[row["session"]]
            if i+n >= len(index):
                immature += 1
                continue
            if row["value"] is None:
                continue
            quotes = prices[row["symbol"]]
            start, end = quotes[i], quotes[i+n]
            if start is None or end is None or min(start, end) <= 0:
                continue
            change = end / start - 1
            labels[-1] = change
            returns.append(change)
            products.append(change * row["value"])
        yield dict(sessions=n, count=len(returns), immature=immature, unavailable=len(rows)-immature-len(returns),
                   mean_return=fmean(returns) if returns else None,
                   mean_product=fmean(products) if products else None)


def compare(definitions, sessions, panels, *, start, horizons=()):
    """Persist each definition with its report. The caller retains the window identity."""
    if not definitions or not panels:
        raise ValueError("Expected definitions and a nonempty pool")
    plans = check_inputs(definitions, horizons, etf=None)
    offset = sessions.index(start)
    reports = []
    required = set()
    for item, plan in zip(definitions, plans, strict=True):
        spec = json.loads(canonical_json(item))
        required.update(plan.fields)
        reports.append(dict(definition=spec, id=digest(spec), rows=[]))
    if horizons and required not in ({"close"}, {"etf_close"}):
        raise ValueError("Horizon comparison requires raw close inputs")
    prices = {}
    for symbol in sorted(panels):
        text(symbol, "symbol")
        panel = panels[symbol]
        if panel.keys() != {"fields", "available_at"} or any(col.keys() != required for col in panel.values()):
            raise ValueError("Expected only required fields and visibility")
        projected = _project(sessions, **panel)
        if horizons:
            prices[symbol] = [value for value, _ in next(iter(projected.values()))]
        ordinary = None
        for plan, report in zip(plans, reports, strict=True):
            inputs = projected
            if "suspended" in required - plan.fields:
                if ordinary is None:
                    ordinary = _project(sessions, **{
                        key: {k: v for k, v in columns.items() if k != "suspended"}
                        for key, columns in panel.items()
                    })
                inputs = ordinary
            values = _calculate(plan, sessions, inputs)
            report["rows"].extend(dict(row, symbol=symbol) for row in values[offset:])
    if horizons:
        index = {day: i for i, day in enumerate(sessions)}
        for report in reports:
            report["outcomes"] = {}  # Descriptive targets, never signal inputs. Same order as rows.
            report["horizons"] = list(_summaries(report["rows"], index, prices, horizons, report["outcomes"]))
    return reports
