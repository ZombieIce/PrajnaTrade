"""Worked shape projections, not claims of an empirical factor result."""

import math
from statistics import mean

from prajna_core.factor.alignment import Alignment, Cell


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
