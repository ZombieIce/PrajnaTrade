"""Bounded synthetic single-asset reference operations."""

import math
import operator
import statistics

_SCALAR = {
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


ROLLING = {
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
        fractional = op in ("div", "rolling_mean", "rolling_std", "rolling_rms")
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
    except OverflowError:
        return None, "non_finite"
