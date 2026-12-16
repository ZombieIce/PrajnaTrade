"""Independent synthetic opening-status producer and fit-only consumer. No decision inputs."""

import json
from datetime import UTC

from prajna_core.contracts.schema import digest
from prajna_core.data.calendar_preview import unique_sample_keys
from prajna_core.data.daily_package import package_instant, require_columns
from prajna_core.data.market_versions import discovery_pins, read_discovery_open_pins
from prajna_core.factor import fixed
from prajna_core.factor.alignment import label_cells
from prajna_core.factor.label_returns import LabelWindow
from prajna_core.factor.labels import opening_status
from prajna_core.market.pit import observed_signal_cutoff, session_cutoff


def _open_field(grant, cycle):
    field = "etf_open" if grant["kind"] == "etf" else "open"
    if field not in cycle["authorization"]["selection"]["fields"]:
        raise ValueError("Cycle has no opening price permission")
    return field


NATIVE_FIT_SCHEMA = "native-fixed-fit-grant-v1"


def register(roots, args):
    """Operator-only fixture registration. No prices, cutoffs or unbound inputs in a fit request."""
    parent = fixed.lookup(roots, "decisions", args.grant)
    fixed.check_workspace(roots, parent)
    if parent.get("schema") == fixed.NATIVE_GRANT_SCHEMA:
        raise ValueError("An opening fixture cannot supply native ETF fit evidence")
    binding = fixed.permitted(roots, args, args.grant, saved=parent)
    decision, cycle, members = binding.grant, binding.cycle, binding.members
    _open_field(decision, cycle)
    fixture = json.loads(args.fixture, object_pairs_hook=unique_sample_keys)
    require_columns(fixture, {"source", "statuses"}, "opening fixture")
    statuses = fixture["statuses"]
    if (fixture["source"] != "synthetic-open-v1" or not isinstance(statuses, dict)
            or not 1 <= len(statuses) <= 2 or decision["symbol"] not in statuses
            or not statuses.keys() <= set(members)):
        raise ValueError("Expected synthetic statuses for authorized members")
    days = cycle["development"]
    endpoints = set(days[days.index(decision["session"]) + 1:])
    pins = {}
    for symbol, values in statuses.items():
        if not isinstance(values, dict) or not values or not values.keys() <= endpoints:
            raise ValueError("Expected only Discovery opening dates after the decision")
        pins[symbol] = {}
        for day, item in values.items():
            opening_status(item, day, package_instant(decision["discovery_end"], "Discovery").astimezone(UTC))
            pins[symbol][day] = fixed.record(roots, "opening_events", {
                "scope": "synthetic_opening_status", "data_kind": "synthetic", "source": fixture["source"],
                "decision_grant": args.grant, "symbol": symbol, "day": day, "status": item,
            })
    packet = {"scope": "synthetic_opening_status", "data_kind": "synthetic", "source": fixture["source"],
              "decision_grant": args.grant, "pins": pins}
    return {"scope": "synthetic_opening_status", "status": "registered", "data_kind": "synthetic",
            "fixture_version": fixed.record(roots, "opening_fixtures", packet)}


def _binding(roots, args, parent, fixture_id, fit_day, horizons, benchmark):
    binding = fixed.permitted(roots, args, parent)
    decision, cycle, version, members = binding.grant, binding.cycle, binding.version, binding.members
    field = _open_field(decision, cycle)
    days = cycle["development"]
    validate_fit_window(decision, days, fit_day, horizons)
    symbols = [decision["symbol"]]
    if benchmark is not None:
        if benchmark not in members or benchmark in symbols:
            raise ValueError("Expected an authorized, distinct benchmark")
        symbols.append(benchmark)
    fixture = fixed.lookup(roots, "opening_fixtures", fixture_id)
    if fixture["decision_grant"] != parent or not set(symbols) <= fixture["pins"].keys():
        raise ValueError("Opening fixture version does not match the requested grant")
    bound = observed_signal_cutoff(fit_day, cycle["authorization"]["clock"])
    grant = {
        **decision, "purpose": "discovery_fit", "decision_input": False, "decision_grant": parent,
        "fit_session": fit_day, "fit_at": bound.isoformat(), "horizons": horizons, "benchmark": benchmark,
        "fixture_version": fixture_id, "opening_source": fixture["source"], "opening_field": field,
        "path": "next_open_open", "metrics": ["raw", "excess"] if benchmark else ["raw"],
    }
    windows, _, _ = fit_windows(grant, days)
    endpoints = sorted({d for _, entry, end in windows for d in (entry, end)})
    grant.update(fit_sessions=endpoints, partition_index_id=digest(discovery_pins(version, endpoints)))
    return grant, cycle, version, symbols, fixture["pins"]


def validate_fit_window(decision, days, fit_day, horizons):
    if (fit_day not in days or fit_day < decision["session"] or not isinstance(horizons, list)
            or not 1 <= len(horizons) <= 64 or any(type(h) is not int or h < 1 for h in horizons)
            or len(set(horizons)) != len(horizons)):
        raise ValueError("Expected a Discovery fit session and distinct positive session horizons")


def authorize(roots, args):
    decision = fixed.lookup(roots, "decisions", args.grant)
    fixed.check_workspace(roots, decision)
    if decision.get("schema") == fixed.NATIVE_GRANT_SCHEMA:
        from prajna_core.factor.native_fit import authorize_native_fit

        return authorize_native_fit(roots, args, decision)
    if args.native:
        raise ValueError("Native fit requires a same-version native decision grant")
    grant, *_ = _binding(roots, args, args.grant, args.fixture_version, args.fit_session,
                         json.loads(args.horizons), args.benchmark)
    return {**grant, "grant_id": fixed.record(roots, "fits", grant), "status": "authorized"}


def fit_windows(grant, days):
    """One independent i+1 → i+1+h entry/exit pair. Never shift or read past the cut."""
    entry = days.index(grant["session"]) + 1
    windows, pending, clipped = [], [], []
    for h in grant["horizons"]:
        if entry + h >= len(days):
            clipped.append(h)
        elif days[entry + h] > grant["fit_session"]:
            pending.append(h)
        else:
            windows.append((h, days[entry], days[entry + h]))
    return windows, pending, clipped


def _endpoint(roots, grant, pins, values, symbol, day, cutoff):
    pin = pins[symbol].get(day)
    if pin is None:
        return None, "unknown", ()
    fixed.live(grant["expires_at"])
    event = fixed.lookup(roots, "opening_events", pin)
    if (event["decision_grant"] != grant["decision_grant"] or event["day"] != day
            or event["symbol"] != symbol or event["source"] != grant["opening_source"]):
        raise ValueError("Mismatched opening status evidence")
    status, stamp = opening_status(event["status"], day, cutoff)
    if stamp is None:
        return None, status, ()
    suspended, flag_stamp = values.get((symbol, day, "suspended"), (None, None))
    if suspended is not False:
        return None, "suspended" if suspended else "unknown", ()
    field = grant["opening_field"]
    value, published = values.get((symbol, day, field), (None, None))
    if value is None:
        return None, status, ()
    opening = {"economic_at": session_cutoff(day, opening=True).isoformat(), "available_at": published, "raw": value}
    cells = label_cells({"asset": symbol, "field": field, "observations": [opening]}, cutoff=cutoff, basis="raw")
    return cells.get(day), status, (stamp, flag_stamp)


def _fit_values(roots, grant, cycle, version, symbols, cutoff):
    pins = fixed.checked_pins(grant, cycle, version, grant["fit_sessions"])
    if not pins.keys() <= set(cycle["development"]):
        raise ValueError("Fit endpoints cannot use warmup or a protected session")

    def checkpoint():
        fixed.live(grant["expires_at"])

    rows = read_discovery_open_pins(roots.data, pins, symbols, checkpoint)
    result = {}
    for (day, column), observations in rows.items():
        name = grant["opening_field"] if column == "open" else column
        for row in observations:
            symbol = row["symbol"]
            key = (symbol, day, name)
            if row["date"] != day or symbol not in symbols or key in result:
                raise ValueError("Endpoint row differs from its authorized partition")
            stamp = row["available_at"]
            if package_instant(stamp, "endpoint available_at").astimezone(UTC) <= cutoff:
                value = float(row[column]) if column == "open" else row[column]
                result[key] = (value, stamp)
    return result


def evaluate(roots, args):
    saved = fixed.lookup(roots, "fits", args.grant)
    fixed.check_workspace(roots, saved)
    if saved.get("schema") == NATIVE_FIT_SCHEMA:
        from prajna_core.factor.native_fit import evaluate_native_fit

        return evaluate_native_fit(roots, args, saved)
    grant, cycle, version, symbols, pins = _binding(
        roots, args, saved["decision_grant"], saved["fixture_version"],
        saved["fit_session"], saved["horizons"], saved["benchmark"],
    )
    if digest(grant) != args.grant:
        raise ValueError("Mismatched fit authorization")
    cutoff = min(package_instant(grant[key], key).astimezone(UTC) for key in ("fit_at", "discovery_end"))
    windows, pending, clipped = fit_windows(grant, cycle["development"])
    rows = []
    if windows:
        days = grant["fit_sessions"]
        values = _fit_values(roots, grant, cycle, version, symbols, cutoff)
        endpoints = {(s, d): _endpoint(roots, grant, pins, values, s, d, cutoff) for s in symbols for d in days}
        for horizon, entry, end in windows:
            pairs = []
            for symbol in symbols:
                first, buy, start_times = endpoints[symbol, entry]
                last, sell, end_times = endpoints[symbol, end]
                pairs.append(LabelWindow(first, last, buy, sell, start_times + end_times))
            outcomes = pairs[0].measure(grant, [], None, pairs[1] if len(pairs) > 1 else None)
            rows.append({"horizon": horizon, "entry_session": entry, "exit_session": end, "returns": outcomes})
    return fixed.receipt(roots, grant, {"status": "evaluated", "rows": rows, "pending": pending, "clipped": clipped})
