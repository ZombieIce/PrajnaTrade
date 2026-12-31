"""Single-asset scalar and strictly trailing operations."""

import math
import operator
import statistics

CALL_ARITY = {
    "abs": 1, "where": 3, "minimum": 2, "maximum": 2, "sign": 1, "sqrt": 1, "log": 1, "exp": 1,
}

_SCALAR = {
    "minimum": min, "maximum": max, "sign": lambda x: (x > 0) - (x < 0),
    "sqrt": math.sqrt, "log": math.log, "exp": math.exp,
    "div": operator.truediv, "sub": operator.sub, "gt": operator.gt, "not": operator.not_,
    "and": lambda *values: all(values), "or": lambda *values: any(values),
    "ge": operator.ge, "eq": operator.eq, "add": operator.add,
    "mul": operator.mul, "pos": operator.pos, "neg": operator.neg, "abs": abs,
    "lt": operator.lt, "le": operator.le, "ne": operator.ne,
}


def _rms(values):
    # Even the Euclidean norm can overflow when the final RMS is finite.
    scale = max(map(abs, values))
    if scale == 0:
        return 0.0
    return scale * (math.hypot(*(x / scale for x in values)) / math.sqrt(len(values)))


def _mad(values):
    midpoint = statistics.median(values)
    return statistics.median(abs(x - midpoint) for x in values)


def _decay(values):
    # Finite, normalized span N, not recursive EMA with hidden prehistory.
    size = len(values)
    retention = (size - 1) / (size + 1)
    return statistics.fmean(values, weights=[retention ** k for k in reversed(range(size))])


def ranks(values, targets):
    """One-based ascending average tie rank, as a fraction of sample size."""
    size = len(values)
    return [(sum(x < t for x in values) + (values.count(t) + 1) / 2) / size for t in targets]


def zscores(values, targets):
    """Population z-scores. Flat input is undefined, not a score of zero."""
    center = statistics.mean(values)
    scale = statistics.pstdev(values)
    return [(t - center) / scale for t in targets]


ROLLING = {
    "rolling_rank": lambda xs: ranks(xs, xs[-1:])[0],
    "rolling_zscore": lambda xs: zscores(xs, xs[-1:])[0],
    "rolling_median": statistics.median, "rolling_mad": _mad,
    "rolling_range": lambda xs: max(xs) - min(xs),
    "decay_linear": lambda xs: statistics.fmean(xs, weights=range(1, len(xs) + 1)),
    "decay_exponential": _decay,
    "rolling_mean": statistics.fmean, "rolling_std": statistics.pstdev, "rolling_sum": sum,
    "rolling_min": min, "rolling_max": max,
    "rolling_rms": _rms,
}


def infer(op, operands):
    """Unitless scalars adopt a field's unit in comparisons, branches and addition."""
    if op == "where":
        condition, *operands = operands
        if condition["type"] != "boolean":
            raise ValueError("Expected boolean condition")
    kinds = {item["type"] for item in operands}
    units = [item["unit"] for item in operands]
    if op == "lag":
        return operands[0]["type"], units[0]
    if op in ("and", "or", "not"):
        if kinds != {"boolean"}:
            raise ValueError("Logical operations require booleans")
        return "boolean", "flag"
    if kinds <= {"number", "integer"}:
        if op in ("sqrt", "log", "exp"):
            if units[0] not in (None, "ratio"):
                raise ValueError("Expected dimensionless argument")
            return "number", "ratio"
        if op == "rolling_zscore":
            return "number", "score"
        if op in ("sign", "rolling_rank"):
            return "number", "ratio"
        fractional = op == "div" or (op in ROLLING and op not in (
            "rolling_min", "rolling_max", "rolling_range", "rolling_sum"
        ))
        kind = "number" if "number" in kinds or fractional else "integer"
    elif len(kinds) == 1 and op in ("eq", "ne", "where"):
        kind = operands[0]["type"]
    else:
        raise ValueError("Expected compatible operands")
    if op == "mul":
        if None in units:
            return kind, units[1] or units[0]
        if "ratio" in units:
            return kind, units[1] if units[0] == "ratio" else units[0]
        raise ValueError("Expected a scalar or ratio multiplier")
    if op == "div":
        if units[0] == units[1]:
            return "number", "ratio"
        if units[1] in (None, "ratio"):
            return "number", units[0]
        raise ValueError("Unsupported division units")
    if len(set(units) - {None}) > 1:
        raise ValueError("Incompatible units")
    if op in ("gt", "ge", "eq", "lt", "le", "ne"):
        return "boolean", "flag"
    return kind, next((unit for unit in units if unit), None)


def apply_row(node, inputs, i):
    op = node["op"]
    if i + 1 < node["history"]:
        return None, "warmup"
    if op == "lag":
        if not 1 <= node["window"] <= i:
            raise ValueError("Lag outside available history")
        return inputs[0][i - node["window"]]
    if op == "where":
        condition, reason = inputs[0][i]
        return (None, reason) if reason else inputs[1 if condition else 2][i]
    if op in ROLLING:
        if not 1 <= node["window"] <= i + 1:
            raise ValueError("Window outside available history")
        cells = inputs[0][i + 1 - node["window"]:i + 1]
    else:
        cells = [column[i] for column in inputs]
    values = []
    for value, reason in cells:
        if reason:
            return None, reason
        values.append(value)
    try:
        value = ROLLING[op](values) if op in ROLLING else _SCALAR[op](*values)
        if isinstance(value, (int, float)) and not math.isfinite(value):
            return None, "non_finite"
        return value, None
    except ZeroDivisionError:
        return None, "zero_denominator"
    except ValueError:
        if op not in ("sqrt", "log"):
            raise
        return None, "domain_error"
    except OverflowError:
        return None, "non_finite"
