"""Synthetic fixture boundary; no Build, label or market access here."""

from prajna_core.contracts.schema import number, session, text


def check_sample(definition, sample):
    if (not isinstance(sample, dict) or sample.keys() != {"scope", "sessions", "fields"}
            or sample["scope"] != "synthetic"):
        raise ValueError("Expected synthetic sample with sessions and fields")
    axis, fields = sample["sessions"], sample["fields"]
    if not isinstance(axis, list) or not 1 <= len(axis) <= 4096:
        raise ValueError("Expected 1..4096 synthetic sessions")
    for i, day in enumerate(axis):
        session(day, "session")
        if i and day <= axis[i - 1]:
            raise ValueError("Sessions must be strictly increasing")
    if not isinstance(fields, dict) or fields.keys() != definition["inputs"].keys():
        raise ValueError("Expected exactly the declared input fields")
    for name, values in fields.items():
        if not isinstance(values, list) or len(values) != len(axis):
            raise ValueError(f"Expected one value per session: {name}")
        kind = definition["inputs"][name]["type"]
        for value in values:
            if value is None:
                continue
            check_scalar(kind, value, name)


def check_scalar(kind, value, name):
    if kind == "number":
        number(value, name)
    elif kind == "string":
        text(value, name)
    elif type(value) is not {"integer": int, "boolean": bool}[kind]:
        raise ValueError(f"Expected {kind} for {name}")
    elif kind == "integer":
        number(value, name)
