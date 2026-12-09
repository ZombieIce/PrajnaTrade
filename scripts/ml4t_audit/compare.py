"""Reconcile normalized public observations, without filling unavailable fields."""

from decimal import Decimal

UNAVAILABLE = {"unavailable": True}
TOLERANCES = {"currency": Decimal("0.01"), "ratio": Decimal("0.000001")}


def _equal(left, right, kind):
    if kind == "exact":
        return left == right and (isinstance(left, bool) == isinstance(right, bool))
    if left is None or right is None:
        return left is right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _equal(value, right[key], kind) for key, value in left.items()
        )
    if any(type(value) not in (int, float) for value in (left, right)):
        return False
    a, b = Decimal(str(left)), Decimal(str(right))
    return a.is_finite() and b.is_finite() and abs(a - b) <= TOLERANCES[kind]


def compare(prajna, ml4t, fields):
    mismatches = []
    for field, kind in fields.items():
        if field not in prajna or field not in ml4t or not _equal(prajna[field], ml4t[field], kind):
            mismatches.append({
                "field": field, "class": kind,
                "prajna": prajna.get(field, UNAVAILABLE), "ml4t": ml4t.get(field, UNAVAILABLE),
            })
    return mismatches
