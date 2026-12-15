"""Synthetic Discovery labels. No workspace, decision callback or execution engine."""

from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, time

from prajna_core.contracts.schema import digest, session
from prajna_core.data.daily_package import package_instant, require_columns
from prajna_core.factor.alignment import Cell, align_sample, label_cells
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


def _receipt(item):
    """Combine publication and optional receipt without inventing an earlier clock."""
    if not isinstance(item, dict) or "received_at" not in item:
        return item
    normalized = item.copy()
    received = package_instant(normalized.pop("received_at"), "received_at")
    published = package_instant(item.get("available_at"), "available_at")
    if received.astimezone(UTC) < published.astimezone(UTC):
        raise ValueError("Receipt precedes publication")
    if "economic_at" in item:
        stamp = package_instant(item["economic_at"], "economic_at")
        if published.astimezone(UTC) < stamp.astimezone(UTC):
            raise ValueError("Publication precedes observation")
    normalized["available_at"] = received.isoformat()
    return normalized


def opening_status(value, day, bound):
    ready = None
    if bound is not None:
        value = _receipt(value)
        require_columns(value, {"value", "economic_at", "available_at"}, "timed opening status")
        stamp = package_instant(value["economic_at"], "economic_at")
        ready = package_instant(value["available_at"], "available_at")
        if (stamp.date().isoformat() != day or stamp.time() != time(9, 30)
                or ready.astimezone(UTC) < stamp.astimezone(UTC)):
            raise ValueError("Expected a timed status for this exact open")
        value = value["value"]
    if value not in ("tradable", "unknown", "buy_blocked", "sell_blocked", "suspended"):
        raise ValueError("Invalid opening status")
    if ready is None:
        return value, None
    if ready.astimezone(UTC) > bound:
        return "status_not_visible", None
    return value, ready.isoformat()


def _assets(request, days, bound):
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
    if len(set(assets)) != len(assets) or any(a.strip() != a for a in assets):
        raise ValueError("Expected distinct unpadded asset identifiers")
    states = request["open_status"]
    if not isinstance(states, dict) or states.keys() != set(assets):
        raise ValueError("Expected opening eligibility per asset")
    openings = {}
    for asset, values in states.items():
        if not isinstance(values, list) or len(values) != len(days):
            raise ValueError("Expected one opening status per Discovery session")
        openings[asset] = [opening_status(v, day, bound) for v, day in zip(values, days, strict=True)]
    return assets, openings


def _quotes(request, basis, bound):
    # The session axis lives outside the quote union, including whole-pool gaps.
    quotes = {}
    for side in ("opens", "closes"):
        if bound is not None:
            for series in request[side]:
                ticks = []
                for tick in series["observations"]:
                    item = _receipt(tick)
                    if "total_return" in item:
                        item = {**item, "total_return": _receipt(item["total_return"])}
                    ticks.append(item)
                cells = label_cells({**series, "observations": ticks}, cutoff=bound, basis=basis)
                quotes.update({(side, day, cell.asset): cell for day, cell in cells.items()})
            continue
        view = align_sample({"scope": request["scope"], "decisions": request["decisions"],
                             "series": request[side]}, mode="union", basis=basis, purpose="label")
        quotes.update({(side, r.session, c.asset): c for r in view.rows for c in r.cells})
    return quotes


@dataclass(frozen=True)
class _Panel:
    days: list[str]
    decisions: list[str]
    states: dict[str, list[tuple[str, str | None]]]
    raw: dict[tuple[str, str, str], Cell]
    total: dict[tuple[str, str, str], Cell]
    policy: dict

    def window(self, quotes, asset, path, entry, end):
        first = "closes" if path == "close_close" else "opens"
        last = "opens" if path == "next_open_open" else "closes"
        buy = sell = "tradable"
        status_times = ()
        if last == "opens":
            buy, buy_at = self.states[asset][entry]
            sell, sell_at = self.states[asset][end]
            status_times = tuple(t for t in (buy_at, sell_at) if t is not None)
        return LabelWindow(
            quotes.get((first, self.days[entry], asset)), quotes.get((last, self.days[end], asset)),
            buy, sell, status_times,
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
    if isinstance(request, dict) and "fit_at" in request and isinstance(request.get("decisions"), list):
        # This fixture contributes both sides of the comparison. It grants nothing.
        sample = request.copy()
        fit_at = sample.pop("fit_at")
        return bounded_labels(sample, discovery_decisions=tuple(sample["decisions"]), fit_at=fit_at)
    return _scan(request, _calendar(request), None)


def bounded_labels(request, *, discovery_decisions: tuple[str, ...], fit_at: str):
    """Pure label arithmetic; the caller must verify its projection and clock separately."""
    if (not isinstance(request, dict) or "fit_at" in request
            or not isinstance(request.get("decisions"), list)
            or tuple(request["decisions"]) != discovery_decisions):
        raise ValueError("Label request conflicts with frozen Discovery clock")
    days = _calendar(request)
    cutoff = discovery_decisions[-1]
    bound = min(package_instant(fit_at, "fit_at").astimezone(UTC),
                package_instant(cutoff, "decision_at").astimezone(UTC))
    report = _scan(request, days, bound)
    report["timing"] = {"fit_at": fit_at, "discovery_cutoff": cutoff, "authority": "synthetic_only"}
    return report


def _scan(request, days, bound):
    horizons, paths = _clocks(request, days)
    assets, openings = _assets(request, days, bound)
    metrics = _selection(request.get("metrics", ["raw"]), METRICS, "metrics")
    policy = return_policy(request, metrics, assets, days[0])
    if len(days) * len(assets) * len(paths) * len(horizons) * len(metrics) > 100_000:
        raise ValueError("At most 100000 label outcomes")
    total = _quotes(request, "total_return", bound) if "total_return" in metrics else {}
    panel = _Panel(days, request["decisions"], openings, _quotes(request, "raw", bound), total, policy)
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
    schema = "synthetic-label-v1" if bound is None else "synthetic-label-timed-v2"
    definition = {"schema": schema, "policy": policy, "horizons": horizons,
                  "paths": paths, "rebalance_dates": request.get("rebalance_dates", [])}
    return {
        "status": "preview", "scope": "synthetic", "data_kind": "synthetic",
        "purpose": "label", "decision_input": False, "timezone": "Asia/Shanghai", "unit": "ratio",
        **definition, "definition_id": digest(definition), "assets": assets, "price_fields": fields,
        "discovery_end": days[-1], "clipped": clipped, "rows": rows,
    }
