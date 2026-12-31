"""One account transition. App supplies the calendar, facts and verified prior state."""

from datetime import datetime
from decimal import ROUND_DOWN, Decimal, localcontext
from fractions import Fraction

from .execution import (
    LimitBlocked,
    _date,
    _number,
    affordable,
    amount,
    fill_costs,
    settle_lots,
    split_lots,
)


def crossed(book, marks, weights, band):
    """Compare marked notionals before division, as in ETF band accounting."""
    values = {s: Fraction(book["carried"][s]) if s in book.get("carried", {}) else n * Fraction(marks[s])
              for s, n in book["positions"].items()}
    for claim in book["receivables"]:
        symbol = claim["symbol"]
        values[symbol] = values.get(symbol, 0) + Fraction(claim["amount"])
    values["CASH"] = Fraction(book["cash"])
    total = sum(values.values())
    return [s for s, weight in weights.items()
            if abs(values.get(s, 0) - total * Fraction(weight)) > total * Fraction(band)]


def _orders(state, held, values, quote, lot):
    # observed_replay._Account.match: reprice only unfinished legs at this open.
    order = state["pending"]
    if not isinstance(order, dict):
        if state.get("no_decision") and not state.get("remaining"):
            return {}
        targets = {} if order is None else {order: state["rules"]["units"]}
        return {s: targets.get(s, 0) - held.get(s, 0) for s in dict.fromkeys([*held, *targets])}
    legs = (held.keys() | order.keys()) - {"CASH"}
    if state.get("remaining"):
        legs &= state["remaining"].keys()
    orders = {}
    for s in sorted(legs):
        owned = held.get(s, 0)
        if not _number(order.get(s, 0)):
            orders[s] = -owned
            continue
        target = values[s] / quote(s)
        # Match observed_replay's lot-boundary tolerance, never the band test.
        delta = target - owned if owned % lot else target
        units = int(abs(delta) / lot + Decimal("1e-12")) * lot
        orders[s] = (-units if delta < 0 else units) if owned % lot else units - owned
    return orders


def initial(cash="10000", *, units=100, fee_rate="0.001", min_commission="0", sell_tax_rate="0",
            precision="cent", lot=None, slippage_bps=0, schedule=None, budget="shares") -> dict:
    """Bind target size and per-fill costs to this account's continuation."""
    if type(units) is not int or units <= 0:
        raise ValueError("Expected a positive whole number of shares")
    if precision not in ("cent", "exact") or lot is not None and (type(lot) is not int or lot <= 0):
        raise ValueError("Invalid settlement rules")
    rules = dict(units=units, fee_rate=str(_number(fee_rate)), sell_tax_rate=str(_number(sell_tax_rate)))
    if lot is not None:
        rules["lot"] = lot
    if budget == "notional" and lot:
        rules["budget"] = budget
    elif budget != "shares":
        raise ValueError("Invalid order budget")
    if precision == "exact":
        rules["precision"] = precision
    if slippage_bps:
        rules["slippage_bps"] = str(_number(slippage_bps))
    if schedule is not None:
        rules["schedule"] = schedule
    rules["min_commission"] = str(amount(_number(min_commission), rules))
    balance = str(amount(_number(cash), rules))
    return dict(rules=rules, day=None, phase=None, cash=balance, nav=balance, positions={}, pending=None,
                fills=[], locked=[], receivables=[], paid="0.00")


def _precise(method):
    from functools import wraps

    @wraps(method)
    def run(*args, **kwargs):
        with localcontext(prec=96):
            return method(*args, **kwargs)
    return run


def entitlements(facts, instant, previous=None):
    """Normalize admitted issuer terms once for all portfolios at the current close."""
    from .clock import cutoff

    claims, changes = {}, {}
    for row in sorted(facts, key=lambda r: datetime.fromisoformat(r["available_at"])):
        public = datetime.fromisoformat(row["available_at"])
        record, symbol = row["record_date"], row["symbol"]
        if (row.get("source_role", "issuer_announcement") != "issuer_announcement"
                or row["stage"] not in ("implementation", "correction")
                or row["amount_unit"] not in ("per_share", "per_10_shares")):
            raise ValueError("Unverified distribution terms")
        if public > instant:
            raise ValueError("Future disclosure")
        if public > cutoff(record, "close") and row["stage"] == "implementation":
            raise ValueError("Late implementation requires claim reconciliation")
        cash = _number(row["amount"]) / (10 if row["amount_unit"] == "per_10_shares" else 1)
        item = row["ex_date"], row["pay_date"], str(cash), "close", row["event_id"]
        if record == instant.date().isoformat():
            if symbol in claims and claims[symbol][-1] != item[-1]:
                raise ValueError("Multiple same-session entitlements need separate evidence")
            claims[symbol] = item
        elif (record < instant.date().isoformat() and row["stage"] == "correction"
              and previous is not None and public > previous):
            changes[symbol, item[-1]] = (symbol, *item)
    return dict(dividends=claims, corrections=list(changes.values()))


def _claims(state, day, phase, positions, dividends, corrections, money):
    """Reprice the original record-date quantity only on the revision date."""
    if phase == "open" and (dividends or corrections):
        raise ValueError("Only close accepts registrations and revisions")
    history = state.get("settled_claims", [])
    claims = state.get("locked", []) + state.get("receivables", []) + history
    by_id = {(c["symbol"], c["event_id"]): c for c in claims if "event_id" in c}
    for symbol, terms in (dividends or {}).items():
        ex, pay, rate, *options = terms
        if not day < _date(ex) <= _date(pay) or len(options) > 2:
            raise ValueError("Invalid dividend dates or terms")
        available = options[0] if options else "open"
        if available not in ("open", "close"):
            raise ValueError("Invalid payment phase")
        quantity = positions.get(symbol, 0)
        value = _number(rate) * quantity
        item = dict(symbol=symbol, ex=ex, pay=pay, amount=money(value), available=available)
        if len(options) == 2:
            key = options[1]
            if not isinstance(key, str) or not key or (symbol, key) in by_id:
                raise ValueError("Invalid dividend identity")
            item.update(event_id=key, quantity=str(quantity))
        if value or "event_id" in item:
            claims.append(item)

    paid = Decimal(0)
    changes = {}
    for symbol, ex, pay, rate, available, key in corrections or ():
        old = by_id.get((symbol, key))
        if (old is None or old["ex"] != ex or _date(pay) < ex
                or available not in ("open", "close") or (symbol, key) in changes):
            raise ValueError("Unverified dividend correction")
        value = money(_number(rate) * _number(old["quantity"]))
        changes[symbol, key] = dict(old, amount=value, pay=pay, available=available)

    locked, due, settled = [], [], []
    for claim in claims:
        item = changes.get((claim["symbol"], claim.get("event_id")), claim)
        if claim.get("settled"):
            paid += Decimal(item["amount"]) - Decimal(claim["amount"])
            settled.append(item)
        elif item["ex"] > day:
            locked.append(item)
        elif item["pay"] < day or (item["pay"] == day and (phase == "close" or item["available"] == "open")):
            paid += Decimal(item["amount"])
            if "event_id" in item:
                settled.append(dict(item, settled=True))
        else:
            due.append(item)
    result = dict(locked=locked, receivables=due)
    if settled:
        result["settled_claims"] = settled
    return result, paid


@_precise
def step(state: dict, day: str, phase: str, prices: dict[str, float], target: str | dict | None = None,
         *, fee_rate=None, dividends=None, corrections=None, suspended=None, fill_limits=None, price_limits=None, splits=None,
         retry=False, decide=True) -> dict:
    """Close registers symbol -> (ex date, payment date, cash per share) and orders.

    A symbol means fixed units. Portfolio weights rebalance at next open,
    an empty allocation liquidates, and None holds a portfolio.
    Explicit fee_rate overrides only this phase. Fills and paid are
    phase deltas. Missing execution or valuation prices stop the whole transition.
    Suspended symbols use supplied last marks only. Open limits are in shares.
    A missed close decision keeps only outstanding orders, never a new sale.
    """
    _date(day)
    if phase not in ("open", "close") or (state["phase"] is not None and not (
        phase == "open" and state["phase"] == "close" and day > state["day"]
        or phase == "close" and state["phase"] == "open" and day == state["day"]
    )):
        raise ValueError("Unexpected session or phase")
    if state["rules"].get("lot") and isinstance(target, str):
        raise ValueError("A portfolio requires explicit weights")
    if isinstance(target, dict):
        if not state["rules"].get("lot") or sum(map(_number, target.values())) > 1:
            raise ValueError("Invalid weights or missing lot")
        target = {s: str(_number(w)) for s, w in target.items()}
    elif target is not None and (not isinstance(target, str) or not target.strip()):
        raise ValueError("Invalid target")
    if type(decide) is not bool or type(retry) is not bool:
        raise ValueError("Expected explicit decision flags")
    if retry or not decide:
        if phase != "close" or target is not None or (retry and not state.get("remaining")):
            raise ValueError("Expected close without a new order")
        target = state["pending"]
    limits = {} if fill_limits is None else fill_limits
    if (not isinstance(limits, dict) or (phase != "open" and fill_limits is not None)
            or any(type(n) is not int or n < 0 for n in limits.values())):
        raise ValueError("Expected nonnegative opening share limits")
    halted = {symbol: _number(mark) for symbol, mark in (suspended or {}).items()}
    if halted.keys() & prices.keys() or not all(halted.values()):
        raise ValueError("Expected independent positive suspended marks")
    quotes = {symbol: _number(price) for symbol, price in prices.items()}
    if not all(quotes.values()):
        raise ValueError("Expected positive prices")

    def quote(symbol):
        if symbol in halted:
            return halted[symbol]
        if symbol not in quotes:
            raise ValueError("Required price missing")
        return quotes[symbol]

    cash = _number(state["cash"])
    rules = state["rules"].copy()
    terms = rules.copy()
    if price_limits:
        terms["price_limits"] = price_limits
    if fee_rate is not None:
        terms["fee_rate"] = str(_number(fee_rate))
        if "schedule" in terms:
            terms["schedule"] = [dict(entry, fee_rate=terms["fee_rate"]) for entry in terms["schedule"]]

    def money(value):
        return str(amount(value, terms))

    positions = state["positions"].copy()
    lots = state.get("lots", {}).copy()
    if rules.get("lot"):
        if positions != {s: sum(q for _, q in batches) for s, batches in lots.items()}:
            raise ValueError("Positions diverge from acquisition lots")
        extra_lots = {"lots": lots}
    else:
        extra_lots = {}
    if splits and (phase != "open" or not rules.get("lot")):
        raise ValueError("Share action requires opening batches")
    # The registered total, unlike the theoretical ratio, is specific to each book.
    # Keep the pre-event notional until the first tradable quote, including across restarts.
    carried = {s: value for s, value in state.get("carried", {}).items() if s in halted}
    for symbol, ratio in (splits or {}).items():
        split_lots(lots, symbol, *ratio)
        if symbol in positions:
            if symbol in halted:
                carried.setdefault(symbol, str(halted[symbol] * positions[symbol]))
            positions[symbol] = sum(q for _, q in lots[symbol])
    if carried:
        extra_lots["carried"] = carried
        for symbol, value in carried.items():
            halted[symbol] = _number(value) / positions[symbol]

    def holdings_value():
        return sum(_number(carried[s]) if s in carried else quote(s) * n for s, n in positions.items())

    claims, paid = _claims(state, day, phase, positions, dividends, corrections, money)
    due = claims["receivables"]
    fills = []
    extra = extra_lots
    if phase == "open" and target is not None:
        raise ValueError("Only close accepts decisions")
    cash += paid
    if cash < 0:
        raise ValueError("Insufficient cash after correction")
    if phase == "open":
        order = state["pending"]
        remaining = {}
        lot = rules.get("lot", 1)
        equity = cash + holdings_value() + sum(_number(c["amount"]) for c in due)
        values = {s: equity * _number(w) for s, w in order.items()} if isinstance(order, dict) else {}
        for claim in due:
            s = claim["symbol"]
            if s in values:
                values[s] = max(0, values[s] - _number(claim["amount"]))
        orders = _orders(state, positions, values, quote, lot)
        if isinstance(order, dict):
            extra["orders"] = {}
            # Resolve every leg before scaling the batch. A blocked leg is still
            # outstanding, unlike a target that cannot fund a whole lot.
            for symbol, requested in list(orders.items()):
                reason = None
                if symbol in halted:
                    reason = "suspended"
                elif requested and price_limits and symbol in price_limits:
                    try:
                        fill_costs(day, symbol, requested, quote(symbol), terms)
                    except LimitBlocked:
                        reason = "limit_up" if requested > 0 else "limit_down"
                if reason:
                    remaining[symbol] = orders.pop(symbol)
                elif rules.get("budget") == "notional" and requested >= 0 and symbol in order:
                    cap = values[symbol] - positions.get(symbol, 0) * quote(symbol)
                    if cap > 0:
                        requested = orders[symbol] = affordable(day, symbol, requested, quote(symbol), terms, cap, lot)
                        if not requested:
                            reason = "lot_rounding_residual"
                if reason:
                    extra["orders"][symbol] = dict(requested=requested, filled=0, reason=reason)
        budgets = None
        for symbol in sorted(orders, key=lambda s: orders[s] > 0):
            held, requested = positions.get(symbol, 0), orders[symbol]
            reason = None
            if not requested:
                continue
            blocked = symbol in halted or (requested > 0 and isinstance(order, str)
                                           and any(other != symbol for other in positions))
            limit = 0 if blocked else limits.get(symbol, abs(requested))
            if requested > 0 and isinstance(order, dict):
                if budgets is None:
                    # lot_buying.buy_envelopes: scale the batch once after all sales.
                    demands = {s: n * quote(s) for s, n in orders.items() if n > 0}
                    caps = {}
                    for s in demands:
                        price, fee, tax, transfer = fill_costs(day, s, orders[s], quote(s), terms)
                        caps[s] = amount(price * orders[s], terms) + fee + tax + transfer
                    budgets = caps
                    if sum(caps.values()) > cash:
                        scale = cash / sum(demands[s] for s in caps)
                        budgets = {s: min(cap, demands[s] * scale) for s, cap in caps.items()}
                if limit:
                    limit = affordable(day, symbol, min(limit, requested), quote(symbol), terms,
                                       budgets.get(symbol, 0), lot)
            if requested < 0 and limit < abs(requested):
                limit -= limit % lot
            quantity = max(-limit, min(requested, limit))
            if quantity:
                try:
                    price, commission, tax, transfer = fill_costs(day, symbol, quantity, quote(symbol), terms)
                except LimitBlocked:
                    quantity = 0
            if quantity != requested:
                remaining[symbol] = requested - quantity
                reason = "cash_constrained" if quantity >= 0 and requested > 0 else "unfilled"
            if isinstance(order, dict):
                extra["orders"][symbol] = dict(requested=requested, filled=quantity, reason=reason)
            if not quantity:
                continue
            if rules.get("lot"):
                settle_lots(lots, day, symbol, quantity)
            fee = commission + tax + transfer
            cash -= amount(price * quantity, terms) + fee
            if cash < 0:
                raise ValueError("Insufficient cash")
            if held + quantity:
                positions[symbol] = held + quantity
            else:
                del positions[symbol]
            fill = dict(symbol=symbol, quantity=quantity, price=str(price), fee=money(fee))
            if _number(rules["min_commission"]) or _number(rules["sell_tax_rate"]) or rules.get("schedule"):
                fill.update(commission=money(commission), tax=money(tax))
            if transfer:
                fill["transfer_fee"] = money(transfer)
            fills.append(fill)
        if remaining:
            extra["remaining"] = remaining
            target = order
    else:
        if not decide or (rules.get("lot") and target is None):
            extra["no_decision"] = True
        if (retry or not decide) and state.get("remaining"):
            extra["remaining"] = state["remaining"].copy()

    nav = cash + holdings_value()
    nav += sum(_number(item["amount"]) for item in due)
    return dict(rules=rules, day=day, phase=phase, cash=money(cash), nav=money(nav), positions=positions,
                pending=target, fills=fills, paid=money(paid), **claims, **extra)


def portfolio_step(book, day, phase, marks, choice, halted, splits=None, **terms):
    """ETF retry policy from etf_portfolio. The matcher owns outstanding legs."""
    retries = book.get("retries", 0)
    pending = phase == "close" and bool(book.get("remaining"))
    paused = book.get("paused", False) or (pending and retries == 3)
    retry = pending and not paused
    result = step(book, day, phase, marks, None if pending or paused else choice,
                  suspended=halted, retry=retry, splits=splits, **terms)
    if "constructed" in book:
        result["constructed"] = book["constructed"]
    elif phase == "open" and book["pending"] is not None and not result.get("remaining") and not paused:
        result["constructed"] = day
    if paused:
        result["paused"] = True
    if result.get("remaining") or paused:
        result["retries"] = retries + int(retry)
    return result


def portfolio_complete(row):
    return (not (row.get("decision") or {}).get("allocation_error")
            and all(row[role].get("constructed") and not row[role].get("paused")
                    and not row[role].get("remaining") for role in ("state", "benchmark", "buy_hold")))


def equal_target(symbols):
    # Avoid rounding the sum above one when the pool size does not divide ten.
    with localcontext(rounding=ROUND_DOWN):
        return dict.fromkeys(symbols, str(Decimal(1) / len(symbols)))


def index_value(previous, marks, cash, day=None, dividends=None, corrections=None):
    """Equal amounts at the first scored close, fractional units and no fees."""
    base = previous["base"] if previous else {s: str(p) for s, p in marks.items()}
    value = Decimal(cash) * sum(Decimal(p) / Decimal(base[s]) for s, p in marks.items()) / len(base)
    previous = previous or {}
    if not (dividends or corrections or "income" in previous):
        return dict(base=base, nav=str(value))
    positions = {s: Decimal(cash) / len(base) / Decimal(p) for s, p in base.items()}
    claims, paid = _claims(previous, day, "close", positions, dividends, corrections, str)
    income = Decimal(previous.get("income", "0")) + paid
    value += income + sum(Decimal(c["amount"]) for c in claims["receivables"])
    return dict(base=base, nav=str(value), income=str(income), **claims)


def books(prior, opening, day, phase, marks, halted, target, *, portfolio, stock, eligible, ready,
          seq, total, previous_day, symbols, splits=None, **terms):
    """One economic transition per role, independent of the caller's research mode."""
    choices = {"state": target}
    if portfolio:
        equal = equal_target(symbols)
        for role in ("benchmark", "buy_hold"):
            book = prior.get(role, opening)
            first = not book.get("constructed")
            monthly = (role == "benchmark" and previous_day and day[:7] != previous_day[:7]
                       and book.get("constructed") != day)
            can_order = (ready and seq < total - 1 and not book.get("remaining")
                         and not book.get("paused") and book["pending"] is None)
            choices[role] = equal if can_order and (first or monthly) else None
    else:
        choices["benchmark"] = symbols[0] if eligible else None
    results = {}
    for role, choice in choices.items():
        if stock and role == "benchmark":
            previous = prior.get(role)
            results[role] = index_value(previous, {**halted, **marks}, opening["cash"], day,
                                        terms.get("dividends"), terms.get("corrections")) if phase == "close" else previous
            continue
        book = dict(prior[role], rules=opening["rules"]) if prior else opening
        if portfolio:
            results[role] = portfolio_step(book, day, phase, marks, choice, halted, splits, **terms)
        else:
            results[role] = step(book, day, phase, marks, choice, suspended=halted,
                                 decide=phase != "close" or eligible, splits=splits, **terms)
    return results
