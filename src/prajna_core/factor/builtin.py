"""Standalone raw close Asset declarations for the typed expression planner."""

from prajna_core.data.field_catalog import FIELDS

CLOSE_FIELDS = (("", "close"), ("etf_", "etf_close"))


def asset_expression(family, formula, days, *, fields=("close",), flag=False):
    output = {"type": "boolean", "unit": "flag"} if flag else {"type": "number", "unit": "ratio"}
    return {
        "family": family, "source": "platform", "kind": "expression", "formula": formula,
        "parameters": {"days": {"type": "integer", "minimum": 1, "default": days}},
        "inputs": {name: {"type": "number", "unit": FIELDS[name].unit} for name in fields},
        "price_basis": "raw", "timing": "close", "history": "infer",
        "output": {"shape": "Asset", **output},
        "quality": "missing_with_reason",
        "dependencies": {"upstream": {}, "compute": {"expression": "1"}},
    }
