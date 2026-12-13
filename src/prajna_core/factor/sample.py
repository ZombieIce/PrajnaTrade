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


# A carried ledger mark is not a quote. Do not mask independent status
# fields (e.g. ST) or a published reference price with today's quote status.
_QUOTE_FIELDS = {
    "open", "high", "low", "close", "volume", "amount", "turnover",
    "etf_open", "etf_high", "etf_low", "etf_close", "etf_volume", "etf_amount",
}


def expression_status(definition, sample):
    """Validate an expression fixture while keeping the Python sample contract closed."""
    if not isinstance(sample, dict):
        raise ValueError("Expected synthetic sample")
    body = sample.copy()
    body.pop("quote_status", None)
    check_sample(definition, body)
    size = len(body["sessions"])
    status = sample.get("quote_status", ["observed"] * size)
    if (not isinstance(status, list) or len(status) != size
            or any(s not in ("observed", "stale", "suspended", "missing") for s in status)):
        raise ValueError("Expected one valid quote_status per session")
    for i, halted in enumerate(body["fields"].get("suspended", ())):
        if "quote_status" not in sample:
            if halted:
                status[i] = "suspended"
        elif (halted and status[i] == "observed") or (halted is False and status[i] == "suspended"):
            raise ValueError("Contradictory quote_status and suspension field")
    return status


def expression_column(name, values, status):
    column = []
    for value, state in zip(values, status, strict=True):
        if name in _QUOTE_FIELDS and state != "observed":
            column.append((None, state))
        else:
            column.append((value, None if value is not None else f"missing_input:{name}"))
    return column
