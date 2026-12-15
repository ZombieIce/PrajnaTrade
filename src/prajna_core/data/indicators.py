"""Private, formula-specific reconstruction. Never an authorization or a factor."""

from argparse import Namespace
from decimal import ROUND_HALF_EVEN, Decimal, localcontext

from prajna_core.data.capital import market_cap, read_local_evidence
from prajna_core.data.daily_package import package_instant
from prajna_core.data.field_catalog import FIELDS
from prajna_core.data.financials import select_filings
from prajna_core.data.local_evidence import require_external_original
from prajna_core.data.market_versions import require_independent_filing

_CAPS = {
    "total_market_cap": "total_shares",
    "circulating_a_market_cap": "circulating_a_shares",
    "free_float_market_cap": "free_float_shares",
}


def _cap(stock, shares):
    if reserved := FIELDS[shares].reserved_reason:
        return {"status": "RESERVED", "value": None, "reason": reserved}
    reason = stock["reasons"].get(shares) or stock["reasons"].get("raw_close")
    if reason:
        status = "STALE" if reason == "stale_event_snapshot" else "UNAVAILABLE"
        return {"status": status, "value": None, "reason": reason}
    value = stock["total_market_cap"] if shares == "total_shares" else market_cap(stock["raw_close"], stock[shares])
    return {"status": "READY", "value": value, "reason": None}


_RATIOS = {
    "pe_annual": ("total_market_cap", "attributable_net_profit", "annual"),
    "ps_annual": ("total_market_cap", "revenue", "annual"),
    "pb_period": ("total_market_cap", "attributable_equity", "instant"),
    "net_margin_ytd": ("net_profit", "revenue", "ytd"),
    "pe_ttm": ("total_market_cap", "attributable_net_profit_ttm", "ttm"),
}


def _filings(args, report, data_root):
    if args.filings is None:
        if any(v is not None for v in (args.period, args.filings_sha256, args.delay_sessions)):
            raise ValueError("Expected --filings with filing options")
        return None, None
    if not args.period or not args.filings_sha256:
        raise ValueError("Expected --period and --filings-sha256")
    require_external_original(args.filings)
    raw = read_local_evidence(args.filings, args.filings_sha256, "filing")
    require_independent_filing(data_root, args.filings_sha256)
    selection = Namespace(sha256=args.filings_sha256, as_of=report["as_of"], period=args.period,
                          company="consolidated", flow="ytd", purpose="decision",
                          fields=None, symbols=None, delay_sessions=args.delay_sessions or 0)
    try:
        filings, meta = select_filings(raw, selection, report_calendar_gap=True)
    except RecursionError:
        raise ValueError("Invalid filing nesting") from None
    if report["data_kind"] != filings["data_kind"]:
        raise ValueError("Expected filings of matching data kind")
    filings["stale"] = package_instant(filings["collected_at"], "collection") < package_instant(report["as_of"], "cutoff")
    return filings, meta


def _matching(symbol, identity, filings, meta, day, conflicts):
    if not filings:
        reason = "no_filings_supplied"
    elif filings["stale"]:
        reason = "stale_filing_snapshot"
    elif symbol not in filings["symbols"]:
        reason = "missing_filing_identity"
    else:
        issuer = meta["securities"][symbol]
        if any(identity[k] != issuer[k] for k in ("listing", "exchange", "security_type")):
            reason = "identity_conflict"
        elif issuer["delisting"] and issuer["delisting"] <= day:
            reason = "identity_conflict"
        elif identity["exchange"] in conflicts:
            reason = "calendar_conflict"
        else:
            return filings["symbols"][symbol]
    return {"fields": {}, "reason": reason, "tier": None, "decision_input": False}


def _ratio(stock, definition, filings):
    num, den, basis = definition
    filing = stock["filing"]
    fields = filing["fields"]
    left = stock["total_market_cap"] if num == "total_market_cap" else fields.get(num, {}).get("value")
    right = fields.get(den, {}).get("value")
    item = {"status": "UNAVAILABLE", "value": None, "flags": [], "denominator_value": right}
    if basis == "ttm":
        return {**item, "status": "RESERVED", "reason": "unverified_trailing_periods"}
    if basis == "annual" and filings and filings["report_type"] != "annual":
        return {**item, "denominator_value": None, "reason": "requires_annual_report"}
    if not filing["decision_input"]:
        status = "STALE" if filing["reason"] == "stale_filing_snapshot" else "UNAVAILABLE"
        return {**item, "status": status, "reason": filing["reason"]}
    if right is not None and Decimal(right) < 0:
        item["flags"].append("negative_denominator")
    if filing["tier"] == "reconstructed_pit":
        item["flags"].append(filing["reason"])
    if right is None:
        return {**item, "reason": "missing_" + den}
    if not Decimal(right):
        return {**item, "reason": "zero_denominator"}
    if left is None:
        return {**item, "reason": "missing_" + num}
    with localcontext() as ctx:
        ctx.prec, ctx.rounding = 50, ROUND_HALF_EVEN
        value = format((Decimal(left) / Decimal(right)).normalize(), "f")
    return {**item, "status": "READY", "value": value, "reason": None}


def explain_indicators(report, identities, calendar, args, *, data_root):
    names = args.fields or [*_CAPS, *_RATIOS]
    if len(set(names)) != len(names) or set(names) - _CAPS.keys() - _RATIOS.keys():
        raise ValueError("Expected distinct public indicator names")
    filings, meta = _filings(args, report, data_root)
    conflicts = set()
    if filings:
        for row in calendar:
            day = row["date"]
            if day <= report["date"] and day in meta["calendar"]:
                conflicts.update(set(row["open_exchanges"]) ^ set(meta["calendar"][day]))
    definitions = {
        name: {"formula": "unadjusted_A_close * " + shares, "unit": FIELDS["total_market_cap"].unit,
               "kind": "public_derived", "dependencies": ["raw_close", shares]}
        for name, shares in _CAPS.items() if name in names
    }
    for name in names:
        if name in _CAPS:
            continue
        num, den, basis = _RATIOS[name]
        definitions[name] = {
            "denominator_unit": "CNY",
            "formula": f"{num} / {den}", "dependencies": [num, den], "denominator": den,
            "basis": basis, "kind": "public_derived", "unit": "multiple" if num == "total_market_cap" else "ratio",
        }
    for symbol, stock in report["symbols"].items():
        identity = identities[symbol]
        stock["identity"] = {k: identity[k] for k in ("listing", "exchange", "security_type")}
        stock["filing"] = _matching(symbol, identity, filings, meta, report["date"], conflicts)
        items = {name: _cap(stock, shares) for name, shares in _CAPS.items() if name in names}
        items.update({name: _ratio(stock, spec, filings) for name, spec in _RATIOS.items() if name in names})
        stock["indicators"] = items
    return {**report, "scope": "historical_indicators", "formula_version": "cn-indicators-v1",
            "definitions": definitions, "f9_assessed": False,
            "filings": {k: v for k, v in filings.items() if k != "symbols"} if filings else None}

# Isolated #327 code selection fixture.
