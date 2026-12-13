"""Ordered, exact-session raw return spread on synthetic timed observations."""

from itertools import product

from prajna_core.contracts.schema import digest
from prajna_core.factor.alignment import align_sample
from prajna_core.factor.builtin import asset_expression
from prajna_core.factor.operators import apply_row

PAIR_OPERATOR = "return_spread"
_PAIRS = {
    f"{a}_{b}_spread": (left, right)
    for (a, left), (b, right) in product((("stock", "close"), ("etf", "etf_close")), repeat=2)
}


def pair_definitions():
    definitions = {}
    for name, (left, right) in _PAIRS.items():
        formula = f"{PAIR_OPERATOR}({left}, {right}, lag_days)"
        definition = asset_expression("cross_asset", formula, 1, fields=(left, right))
        definition["parameters"] = {"lag_days": {"type": "integer", "minimum": 0, "default": 1}}
        definition["output"]["shape"] = "Pair"
        definition["dependencies"]["compute"] = {"expression": "1", "aligned_pair": "1"}
        definitions[name] = definition
    return definitions


def _daily(rows, side):
    prices = [(r.cells[side].value, r.cells[side].reason) for r in rows]
    lag = {"op": "lag", "history": 2, "window": 1}
    prior = [apply_row(lag, [prices], i) for i in range(len(rows))]
    ratio = {"op": "div", "history": 2}
    gross = [apply_row(ratio, [prices, prior], i) for i in range(len(rows))]
    one = [(1, None)] * len(rows)
    return [apply_row({"op": "sub", "history": 2}, [gross, one], i) for i in range(len(rows))]


def pair_preview(resolution, sample):
    """Closed Pair operation, not a license to evaluate arbitrary Pair source."""
    name = resolution["factor"]
    if (resolution["namespace"] != "builtin" or name not in _PAIRS
            or resolution["definition"] != pair_definitions()[name]):
        raise ValueError("Only built-in raw return spreads support Pair expressions")
    fields = _PAIRS[name]
    lag = resolution["parameters"]["lag_days"]
    if type(lag) is not int or lag < 0:
        raise ValueError("Pair lag must be a nonnegative session count")
    history = lag + 2
    node = {"op": PAIR_OPERATOR, "type": "number", "unit": "ratio", "history": history,
            "fields": list(fields), "lag_days": lag}
    result = {"scope": "synthetic", "data_kind": "synthetic", "shape": "Pair",
              "status": "planned", "resolution": resolution,
              "plan": {"nodes": [node], "root": 0, "history": history}}
    if sample is None:
        return result
    aligned = align_sample(sample, mode="union", basis="raw", keep_empty=True)
    if tuple(c.field for c in aligned.rows[0].cells) != fields:
        raise ValueError(f"Expected two ordered close series: {fields}")
    pair_id = digest({"assets": aligned.assets, "fields": fields})
    result.update(aligned.to_json(), status="preview", pair_id=pair_id)
    left, right = (_daily(aligned.rows, side) for side in (0, 1))
    if lag:
        shift = {"op": "lag", "window": lag, "history": history}
        right = [apply_row(shift, [right], i) for i in range(len(right))]
    for i, row in enumerate(result["rows"]):
        value, reason = apply_row({"op": "sub", "history": history}, [left, right], i)
        row.update(value=value, reason=reason, right_session=aligned.rows[i - lag].session if i >= lag else None)
    return result
