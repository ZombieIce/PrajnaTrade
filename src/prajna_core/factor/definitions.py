"""Declarative definitions, distinct from both display metadata and resolved instances."""

import re

from jsonschema import Draft202012Validator
from packaging.version import Version

from prajna_core.contracts.schema import digest, freeze_json, number, sha256_text, text
from prajna_core.data.field_catalog import ACTION_BASES, FIELDS
from prajna_core.factor.trend import trend_definitions

BUILTINS = {
    **trend_definitions(),
    "momentum": {
        "family": "momentum", "source": "platform", "kind": "expression",
        "formula": "close / lag(close, days) - 1",
        "parameters": {"days": {"type": "integer", "minimum": 1, "default": 20}},
        "inputs": {"close": {"type": "number", "unit": "CNY/share"}},
        "price_basis": "raw", "timing": "close", "history": "infer",
        "output": {"shape": "Asset", "type": "number", "unit": "ratio"},
        "quality": "missing_with_reason",
        "dependencies": {"upstream": {}, "compute": {"expression": "1"}},
    }
}


def _object(value, name):
    if not isinstance(value, dict):
        raise ValueError(f"Expected {name} object")
    return value


def _typed(value, *, field=None):
    keys = {"type", "unit"}
    if field is None:
        keys.add("shape")
    if _object(value, "typed value").keys() != keys:
        raise ValueError("Expected type, unit and (on output) shape")
    if field is not None:
        if field not in FIELDS or value["unit"] != FIELDS[field].unit:
            raise ValueError(f"Unknown field or incorrect unit: {field}")
    elif value["shape"] not in ("Asset", "Pair", "Market", "Matrix"):
        raise ValueError("Unknown output shape")
    unit = text(value["unit"], "unit")
    if unit in ("flag", "open_flag"):
        allowed = ("boolean",)
    elif unit in ("symbol", "index_code", "classification"):
        allowed = ("string",)
    elif unit in {f.unit for f in FIELDS.values()} - {"versions", "index_codes"} | {"score", "count"}:
        allowed = ("integer", "number")
    else:
        raise ValueError("Unsupported scalar unit")
    if value["type"] not in allowed:
        raise ValueError(f"Incompatible type for {unit}")


def _check_declaration(definition):
    expected = {
        "family", "source", "kind", "formula", "parameters", "inputs", "output", "history",
        "dependencies", "price_basis", "timing", "quality",
    }
    _object(definition, "definition")
    if definition.get("kind") == "python" and "history" not in definition:
        raise ValueError("Python requires explicit history in sessions")
    if definition.keys() - {"display_name", "description"} != expected:
        raise ValueError("Missing or unknown definition metadata")
    freeze_json(definition)
    for key in ("family", "source", "formula", "timing", "quality", "display_name", "description"):
        if key in definition:
            text(definition[key], key)
    if definition["kind"] not in ("expression", "python") or definition["price_basis"] not in ACTION_BASES:
        raise ValueError("Unknown formula kind or price basis")
    history = definition["history"]
    if not (history == "infer" and definition["kind"] == "expression"):
        if type(history) is not int or history < 1:
            raise ValueError("Expected positive history in sessions; Python requires explicit history")
    _typed(definition["output"])
    inputs = _object(definition["inputs"], "inputs")
    for field, spec in inputs.items():
        _typed(spec, field=field)
    dependencies = _object(definition["dependencies"], "dependencies")
    if dependencies.keys() != {"compute", "upstream"}:
        raise ValueError("Declare compute and upstream dependencies")
    upstream = _object(dependencies["upstream"], "upstream")
    if not (inputs or upstream):
        raise ValueError("Expected at least one field or upstream factor")
    parameters = _object(definition["parameters"], "parameters")
    if inputs.keys() & upstream.keys() or parameters.keys() & (inputs.keys() | upstream.keys()):
        raise ValueError("Ambiguous input, upstream or parameter name")
    for name in (*upstream, *parameters):
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
            raise ValueError("Invalid upstream or parameter name")
    for version in upstream.values():
        sha256_text(version, "upstream version")
    for library, pin in _object(dependencies["compute"], "compute").items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", library):
            raise ValueError("Invalid compute dependency")
        Version(text(pin, "compute version"))


def instance(definition, overrides):
    _check_declaration(definition)
    declarations = definition["parameters"]
    if not isinstance(overrides, dict) or overrides.keys() - declarations.keys():
        raise ValueError("Unknown factor parameters")
    freeze_json(overrides)
    values = {}
    for name, constraint in declarations.items():
        # Only this closed scalar subset goes to jsonschema. Never resolve arbitrary references.
        if (_object(constraint, name).keys() - {"minimum", "maximum"} != {"type", "default"}
                or constraint["type"] not in ("boolean", "string", "integer", "number")):
            raise ValueError(f"Invalid constraint for {name}")
        for bound in constraint.keys() & {"minimum", "maximum"}:
            if constraint["type"] not in ("integer", "number"):
                raise ValueError("Only numeric parameters can have bounds")
            number(constraint[bound], bound)
        value = overrides.get(name, constraint["default"])
        validator = Draft202012Validator(constraint)
        if not validator.is_valid(constraint["default"]) or not validator.is_valid(value):
            raise ValueError(f"Invalid factor parameter: {name}")
        values[name] = int(value) if constraint["type"] == "integer" else value
    calculation = {key: definition[key] for key in (
        "kind", "formula", "inputs", "price_basis", "timing", "history", "output", "quality", "dependencies"
    )}
    return {"parameters": values, "calculation_id": digest({**calculation, "parameters": values})}
