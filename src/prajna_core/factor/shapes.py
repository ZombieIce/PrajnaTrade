"""Worked shape projections, not claims of an empirical factor result."""

import math
from statistics import mean

from prajna_core.factor.alignment import Alignment, Cell
from prajna_core.factor.operators import ranks, zscores

CROSS_SECTION = {"cs_rank": (ranks, "ratio"), "cs_zscore": (zscores, "score")}


def _measure(cells: tuple[Cell, ...], *, market=False):
    units = {c.unit for c in cells}
    result = {"unit": next(iter(units)) if len(units) == 1 else None, "value": None}
    if len(units) != 1:
        return {**result, "reason": "incompatible_units"}
    for cell in cells:
        if cell.reason is not None:
            return {**result, "reason": cell.reason}
    if len({c.basis for c in cells}) != 1:
        return {**result, "reason": "mixed_price_basis"}
    value = mean(c.value for c in cells) if market else cells[0].value - cells[1].value
    if not math.isfinite(value):
        return {**result, "reason": "non_finite"}
    return {**result, "value": value, "reason": None}


def _output(cells, shape):
    if shape == "Pair":
        return {"left": cells[0].asset, "right": cells[1].asset, **_measure(cells)}
    if shape == "Market":
        return _measure(cells, market=True)
    matrix = [[_measure((a, b)) for b in cells] for a in cells]
    return {
        "row_ids": [c.asset for c in cells], "column_ids": [c.asset for c in cells],
        **{key + "s": [[entry[key] for entry in row] for row in matrix] for key in ("unit", "value", "reason")},
    }


def shape_preview(aligned: Alignment, shape: str = "Asset") -> dict:
    if shape not in ("Asset", "Pair", "Market", "Matrix"):
        raise ValueError("Expected Asset, Pair, Market or Matrix")
    if shape == "Pair" and len(aligned.assets) != 2:
        raise ValueError("Pair needs exactly two assets")
    if shape != "Asset" and aligned.mode == "independent":
        raise ValueError("Choose an explicit joint axis for a joint output")
    if shape == "Matrix" and len(aligned.assets)**2 * len(aligned.rows) > 100_000:
        raise ValueError("Matrix preview limited to 100000 entries")
    report = {"status": "preview", "shape": shape, "type": "number", **aligned.to_json()}
    if shape != "Asset":
        for row, frame in zip(report["rows"], aligned.rows, strict=True):
            row["output"] = _output(frame.cells, shape)
    return report


def cross_section(aligned: Alignment, op: str) -> dict:
    """Score the full exact-time sample. Never silently shrink the reference set."""
    if op not in CROSS_SECTION or aligned.mode != "union" or aligned.purpose != "decision":
        raise ValueError("Expected cs_rank or cs_zscore on exact union with decision timing")
    if len(aligned.rows) != len(aligned.decisions):
        raise ValueError("Align with keep_empty=True to preserve the full clock")
    if len({c.field for c in aligned.rows[0].cells}) != 1:
        raise ValueError("Cross-sectional inputs require the same catalog field")
    calculate, unit = CROSS_SECTION[op]
    report = shape_preview(aligned)
    report["operator"] = op
    for row, frame in zip(report["rows"], aligned.rows, strict=True):
        reason = next((c.reason for c in frame.cells if c.reason), None)
        if not reason and len({c.basis for c in frame.cells}) != 1:
            reason = "mixed_price_basis"
        if not reason:
            values = [c.value for c in frame.cells]
            try:
                scores = calculate(values, values)
                if not all(map(math.isfinite, scores)):
                    reason = "non_finite"
            except ZeroDivisionError:
                reason = "zero_denominator"
            except OverflowError:
                reason = "non_finite"
        row["outputs"] = [
            {"asset": asset, "unit": unit, "value": None if reason else scores[i], "reason": reason}
            for i, asset in enumerate(aligned.assets)
        ]
    return report
