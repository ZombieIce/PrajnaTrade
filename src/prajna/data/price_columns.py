"""ETF quote values are scalar columns. Keep field evidence with its own quote."""
import json
from datetime import datetime
from decimal import Decimal

import pyarrow as pa

from prajna.contracts.schema import canonical_json
from prajna.data.column_io import PRICE_FIELDS

STATUS = "exchange-etf-status"
ETF_SOURCES = (STATUS, "archive-etf-price", "invented-etf")
_PRICE = pa.decimal128(28, 10)
_SUFFIXES = {"": _PRICE, "_source": pa.string(), "_visible": pa.timestamp("us", tz="UTC"),
             "_reason": pa.string(), "_evidence": pa.string()}
_COLUMNS = {key + suffix: pa.bool_() if key + suffix == "suspended" else kind
            for key in PRICE_FIELDS for suffix, kind in _SUFFIXES.items()}
PRICE_SCHEMA = pa.schema([("symbol", pa.string()), ("session", pa.date32()), *_COLUMNS.items()])
_SQL = {_PRICE: "decimal(28,10)", pa.bool_(): "boolean", pa.string(): "varchar",
        pa.timestamp("us", tz="UTC"): "timestamptz"}
PRICE_SQL = ", ".join(f"{key} {_SQL[kind]}" for key, kind in _COLUMNS.items())


def physical(fields):
    return tuple(key + suffix for key in fields for suffix in _SUFFIXES)


def encode(cell):
    if "_scale" in cell or ("value" in cell and cell["value"] is None):
        raise ValueError("Invalid null or reserved ETF field")
    evidence = cell.copy()
    key = evidence["field"]
    value = evidence.pop("value", None)
    if key != "suspended" and value is not None:
        number = Decimal(value)
        if not isinstance(value, str) or not number.is_finite() or number <= 0:
            raise ValueError("Invalid ETF decimal")
        scale = max(0, -number.as_tuple().exponent)
        if scale > 10 or number.adjusted() >= 18 or format(number, f".{scale}f") != value:
            raise ValueError("ETF decimal would change during storage")
        evidence["_scale"] = scale
        value = number
    stamp = evidence.get("system", {}).get("queryable_observed_by")
    visible = datetime.fromisoformat(stamp) if stamp else None
    if visible is not None and visible.utcoffset() is None:
        raise ValueError("Expected aware visibility time")
    return {key: value, key+"_visible": visible, key+"_source": evidence.pop("source"),
            key+"_reason": evidence.pop("reason"), key+"_evidence": canonical_json(evidence)}


def decode(row, key):
    evidence = json.loads(row[key+"_evidence"])
    evidence.update(source=row[key+"_source"], reason=row[key+"_reason"])
    if "value" in evidence or evidence["field"] != key:
        raise ValueError("Unexpected quote in evidence")
    if key != "suspended" and row[key] is not None:
        scale = evidence.get("_scale")
        if type(scale) is not int or not 0 <= scale <= 10:
            raise ValueError("Invalid ETF precision")
    if row[key] is not None:
        evidence["value"] = (row[key] if key == "suspended"
                             else format(row[key], f".{evidence.pop('_scale')}f"))
    if encode(evidence) != {name: row[name] for name in physical((key,))}:
        raise ValueError("ETF value or visibility does not match evidence")
    return evidence
