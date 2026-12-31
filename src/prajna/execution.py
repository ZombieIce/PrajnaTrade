"""Decimal execution terms for a single opening, without data or account access."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation, localcontext


class LimitBlocked(ValueError):
    """The opening is at the same-side limit without evidence of queue execution."""


def _number(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError("Invalid execution term") from error
    if not result.is_finite() or result < 0:
        raise ValueError("Expected finite nonnegative execution term")
    return result


def amount(value, rules):
    """Round monetary amounts, never the raw unit price."""
    precision = rules.get("precision", "cent")
    if precision == "exact":
        return value
    if precision != "cent":
        raise ValueError("Unknown settlement precision")
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _date(day):
    if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
        raise ValueError("Expected ISO execution date")
    return day


def _rates(selected):
    if not isinstance(selected, dict) or not {"fee_rate", "min_commission", "sell_tax_rate"} <= selected.keys():
        raise ValueError("Missing trading costs")
    fee = _number(selected["fee_rate"])
    minimum = _number(selected["min_commission"])
    buy = _number(selected.get("buy_tax_rate", 0))
    sell = _number(selected["sell_tax_rate"])
    transfer = _number(selected.get("transfer_fee_rate", 0))
    if max(fee, buy, sell, transfer) >= 1:
        raise ValueError("Expected rates below one")
    return fee, minimum, buy, sell, transfer


def _effective(day, rules):
    if "schedule" not in rules:
        return _rates(rules)
    if not isinstance(rules["schedule"], list):
        raise ValueError("Invalid cost schedule")
    previous = ""
    selected = None
    for entry in rules["schedule"]:
        rates = _rates(entry)
        effective = _date(entry.get("effective_from"))
        if effective <= previous:
            raise ValueError("Expected increasing cost dates")
        previous = effective
        if effective <= day:
            selected = rates
    if selected is None:
        raise ValueError("No effective trading costs")
    return selected


def _terms(day, symbol, quantity, price, rules):
    if type(quantity) is not int or not quantity or not isinstance(price, Decimal) or not _number(price):
        raise ValueError("Expected signed whole shares and positive Decimal price")
    fee, minimum, buy, sell, transfer = _effective(_date(day), rules)
    slip = _number(rules.get("slippage_bps", 0)) / 10000
    if slip >= 1:
        raise ValueError("Invalid slippage")
    fill = price * (1 + slip if quantity > 0 else 1 - slip) if slip else price
    limits = rules.get("price_limits", {})
    if symbol in limits:
        band = limits[symbol]
        if not isinstance(band, dict) or set(band) != {"lower", "upper", "evidence"}:
            raise ValueError("Incomplete price limits")
        low, high = _number(band["lower"]), _number(band["upper"])
        if (not 0 < low <= price <= high or low == high
                or not isinstance(band.get("evidence"), str) or not band["evidence"].strip()):
            raise ValueError("Expected evidenced limits containing the opening")
        if price == (high if quantity > 0 else low):
            raise LimitBlocked("Opening at same-side limit")
        fill = min(high, max(low, fill))
    return fill, fee, minimum, buy if quantity > 0 else sell, transfer


def _charges(units, rules, price, rate, minimum, tax, transfer):
    gross = amount(price * units, rules)
    return (gross, amount(max(minimum, gross * rate), rules),
            amount(gross * tax, rules), amount(gross * transfer, rules))


def fill_costs(day, symbol, quantity, price, rules):
    """Return slipped price, commission, directional tax and bilateral transfer fee."""
    with localcontext() as ctx:
        ctx.prec = 96
        terms = _terms(day, symbol, quantity, price, rules)
        return (terms[0], *_charges(abs(quantity), rules, *terms)[1:])


def affordable(day, symbol, quantity, price, rules, cash, lot):
    """Largest requested whole-lot buy covered by cash including all charges."""
    if type(lot) is not int or lot <= 0 or type(quantity) is not int or quantity < 0:
        raise ValueError("Expected positive lot and nonnegative whole buy quantity")
    budget = _number(cash)
    if not quantity:
        return 0
    with localcontext() as ctx:
        ctx.prec = 96
        try:
            terms = _terms(day, symbol, quantity, price, rules)
        except LimitBlocked:
            return 0
        low, high = 0, quantity // lot
        while low < high:
            mid = (low + high + 1) // 2
            if sum(_charges(mid * lot, rules, *terms)) <= budget:
                low = mid
            else:
                high = mid - 1
        return low * lot


def _batches(lots, symbol):
    previous = ""
    for acquired, units in lots.get(symbol, []):
        if _date(acquired) < previous or type(units) is not int or units <= 0:
            raise ValueError("Invalid acquisition batch")
        previous = acquired
        yield acquired, units


def settle_lots(lots, day, symbol, quantity):
    """Apply a signed fill FIFO, keeping same-session buys locked until a later day."""
    _date(day)
    if type(quantity) is not int or not quantity:
        raise ValueError("Expected signed whole shares")
    sale = max(-quantity, 0)
    result = []
    for acquired, units in _batches(lots, symbol):
        if acquired > day:
            raise ValueError("Future acquisition batch")
        taken = min(sale, units) if acquired < day else 0
        sale -= taken
        if units > taken:
            result.append([acquired, units - taken])
    if sale:
        raise ValueError("Sale exceeds T+1 sellable shares")
    if quantity > 0:
        if result and result[-1][0] == day:
            result[-1][1] += quantity
        else:
            result.append([day, quantity])
    if result:
        lots[symbol] = result
    else:
        del lots[symbol]


def split_lots(lots, symbol, numerator, denominator, rounding=None):
    """Register once, then distribute by largest remainder, oldest first on ties."""
    if (any(type(n) is not int or n <= 0 for n in (numerator, denominator))
            or rounding not in (None, "floor", "ceil")):
        raise ValueError("Expected positive integral share ratio and supported rounding")
    batches = list(_batches(lots, symbol))
    if not batches:
        return
    total = sum(q for _, q in batches) * numerator
    registered = (total + (denominator - 1 if rounding == "ceil" else 0)) // denominator
    if not registered:
        raise ValueError("Missing terms for zero registered shares")
    parts = [divmod(q * numerator, denominator) for _, q in batches]
    if rounding is None and any(rem for _, rem in parts):
        raise ValueError("Fractional acquisition batch after share action")
    extra = registered - sum(q for q, _ in parts)
    winners = set(sorted(range(len(parts)), key=lambda i: -parts[i][1])[:extra])
    lots[symbol] = [[day, size] for i, (day, _) in enumerate(batches)
                    if (size := parts[i][0] + (i in winners))]
