"""Synthetic Discovery labels. No workspace, decision callback or execution engine."""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import time

from prajna_core.contracts.schema import digest, session
from prajna_core.data.daily_package import package_instant
from prajna_core.factor.alignment import Cell, align_sample
from prajna_core.factor.label_returns import METRICS, OPTIONS, LabelWindow, return_policy
from prajna_core.universe.schedule import due

_PRESETS = {"quick": [1, 5, 20], "default": [1, 3, 5, 10, 20, 60], "long": [20, 60, 120, 250]}
_PATHS = ["next_open_open", "close_close", "next_open_close"]


def _selection(values, allowed, name):
    if (not isinstance(values, list) or not values or any(v not in allowed for v in values)
            or len(set(values)) != len(values)):
        raise ValueError(f"Invalid or duplicate {name}")
    return values


def _clocks(request, days):
    horizons = request.get("horizons", "default")
    if isinstance(horizons, str):
        horizons = _PRESETS.get(horizons)
    if (not isinstance(horizons, list) or not 1 <= len(horizons) <= 64
            or any(not (type(h) is int and h > 0) and h not in ("month", "quarter", "rebalance")
                   for h in horizons) or len(horizons) != len(set(horizons))):
        raise ValueError("Expected quick/default/long or 1..64 distinct positive or calendar horizons")
    if "rebalance" in horizons:
        dates = request.get("rebalance_dates")
        if not isinstance(dates, list) or not dates or len(dates) > len(days):
            raise ValueError("Expected rebalance decision dates")
        dates = [session(d, "rebalance") for d in dates]
        if sorted(set(dates)) != dates or not set(dates) <= set(days):
            raise ValueError("Expected increasing Discovery rebalance dates")
    elif "rebalance_dates" in request:
        raise ValueError("Unexpected rebalance dates")
    return horizons, _selection(request.get("paths", _PATHS[:2]), _PATHS, "paths")


def _ends(horizon, days, request):
    if isinstance(horizon, int):
        return [i + horizon for i in range(len(days))]
    if horizon == "rebalance":
        dates = set(request["rebalance_dates"])
        edges = [i for i, day in enumerate(days) if day in dates]
    else:
        edges = [i for i in range(len(days)) if due(horizon + "_last", days, i, days[0], None)]
    # The next strictly later close, not an unconfirmed truncated period end.
    edges.append(len(days))
    return [edges[bisect_right(edges, i)] for i in range(len(days))]


def _calendar(request):
    required = {"scope", "discovery_end", "decisions", "opens", "closes", "open_status"}
    optional = {"horizons", "paths", "rebalance_dates", "metrics"} | OPTIONS
    if (not isinstance(request, dict) or request.keys() - optional != required
            or request["scope"] != "synthetic"):
        raise ValueError("Expected only synthetic Discovery label inputs")
    decisions = request["decisions"]
    if not isinstance(decisions, list) or not 1 <= len(decisions) <= 4096:
        raise ValueError("Expected synthetic Discovery decisions")
    cutoffs = [package_instant(d, "decision_at") for d in decisions]
    days = [d.date().isoformat() for d in cutoffs]
    if (any(d.time() < time(15) or d.weekday() >= 5 for d in cutoffs)
            or days != sorted(set(days)) or days[-1] != session(request["discovery_end"], "discovery_end")):
        raise ValueError("Expected increasing after-close decisions ending on the declared Discovery cutoff")
    return days


def _assets(request, days):
    sessions = set(days)
    for name, fields, clock in (("opens", ("open", "etf_open"), time(9, 30)),
                                ("closes", ("close", "etf_close"), time(15))):
        series = request[name]
        if not isinstance(series, list) or not 1 <= len(series) <= 64:
            raise ValueError("Expected synthetic series")
        for item in series:
            if (not isinstance(item, dict) or item.get("field") not in fields
                    or not isinstance(item.get("asset"), str) or not isinstance(item.get("observations"), list)
                    or len(item["observations"]) > len(days)):
                raise ValueError("Invalid opening or closing series")
            for tick in item["observations"]:
                stamp = package_instant(tick.get("economic_at") if isinstance(tick, dict) else None, "economic_at")
                if stamp.date().isoformat() not in sessions or stamp.time() != clock:
                    raise ValueError("Expected only exact Discovery opening and closing observations")
    assets = [s["asset"] for s in request["opens"]]
    if (len(request["closes"]) != len(assets) or any(
            a["asset"] != b["asset"] or a["field"].replace("open", "close") != b["field"]
            for a, b in zip(request["opens"], request["closes"], strict=True))):
        raise ValueError("Opening and closing identities and units must match")
    states = request["open_status"]
    if not isinstance(states, dict) or states.keys() != set(assets):
        raise ValueError("Expected opening eligibility per asset")
    for values in states.values():
        if (not isinstance(values, list) or len(values) != len(days)
                or any(x not in ("tradable", "unknown", "buy_blocked", "sell_blocked", "suspended")
                       for x in values)):
            raise ValueError("Expected one opening status per Discovery session")
    return assets


def _quotes(request, basis):
    # The session axis lives outside the quote union, including whole-pool gaps.
    quotes = {}
    for side in ("opens", "closes"):
        view = align_sample({"scope": request["scope"], "decisions": request["decisions"],
                             "series": request[side]}, mode="union", basis=basis, purpose="label")
        quotes.update({(side, r.session, c.asset): c for r in view.rows for c in r.cells})
    return quotes


@dataclass(frozen=True)
class _Panel:
    days: list[str]
    decisions: list[str]
    states: dict[str, list[str]]
    raw: dict[tuple[str, str, str], Cell]
    total: dict[tuple[str, str, str], Cell]
    policy: dict

    def window(self, quotes, asset, path, entry, end):
        first = "closes" if path == "close_close" else "opens"
        last = "opens" if path == "next_open_open" else "closes"
        states = self.states[asset]
        return LabelWindow(
            quotes.get((first, self.days[entry], asset)), quotes.get((last, self.days[end], asset)),
            states[entry] if last == "opens" else "tradable",
            states[end] if last == "opens" else "tradable",
        )

    def row(self, asset, i, path, horizon, entry, end):
        window = self.window(self.raw, asset, path, entry, end)
        total = benchmark = None
        if "total_return_base" in self.policy:
            total = self.window(self.total, asset, path, entry, end)
        if "benchmark" in self.policy:
            benchmark = self.window(self.raw, self.policy["benchmark"], path, entry, end)
        lookback = self.policy.get("risk_days")
        history = []
        if lookback and i >= lookback:
            history = [self.raw.get(("closes", day, asset)) for day in self.days[i - lookback:i + 1]]
        return {
            "asset": asset, "session": self.days[i], "decision_at": self.decisions[i],
            "path": path, "horizon": horizon,
            "kind": "executable_proxy" if path == "next_open_open" else "statistical",
            "entry_session": self.days[entry], "exit_session": self.days[end],
            "entry_at": window.entry.economic_at if window.entry else None,
            "exit_at": window.end.economic_at if window.end else None,
            "entry_raw": window.entry.value if window.entry else None,
            "exit_raw": window.end.value if window.end else None,
            "returns": window.measure(self.policy, history, total, benchmark),
        }


def label_preview(request):
    """Compare forward endpoints on a supplied Discovery clock, not a quote union."""
    days = _calendar(request)
    horizons, paths = _clocks(request, days)
    assets = _assets(request, days)
    metrics = _selection(request.get("metrics", ["raw"]), METRICS, "metrics")
    policy = return_policy(request, metrics, assets, days[0])
    if len(days) * len(assets) * len(paths) * len(horizons) * len(metrics) > 100_000:
        raise ValueError("At most 100000 label outcomes")
    total = _quotes(request, "total_return") if "total_return" in metrics else {}
    panel = _Panel(days, request["decisions"], request["open_status"], _quotes(request, "raw"), total, policy)
    rows, clipped = [], []
    for horizon in horizons:
        ends = _ends(horizon, days, request)
        for path in paths:
            skipped = 0
            for i, edge in enumerate(ends):
                entry = i + (path != "close_close")
                end = edge + (path == "next_open_open")
                if end >= len(days):
                    skipped += len(assets)
                    continue
                for asset in assets:
                    rows.append(panel.row(asset, i, path, horizon, entry, end))
            clipped.append({"path": path, "horizon": horizon, "count": skipped})
    fields = {a["asset"]: {"opens": a["field"], "closes": b["field"]}
              for a, b in zip(request["opens"], request["closes"], strict=True)}
    definition = {"schema": "synthetic-label-v1", "policy": policy, "horizons": horizons,
                  "paths": paths, "rebalance_dates": request.get("rebalance_dates", [])}
    return {
        "status": "preview", "scope": "synthetic", "data_kind": "synthetic",
        "purpose": "label", "decision_input": False, "timezone": "Asia/Shanghai", "unit": "ratio",
        **definition, "definition_id": digest(definition), "assets": assets, "price_fields": fields,
        "discovery_end": days[-1], "clipped": clipped, "rows": rows,
    }
