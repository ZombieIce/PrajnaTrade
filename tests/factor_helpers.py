"""JSON fixtures for single-asset synthetic expression previews."""

import json
from datetime import date, timedelta


def sample(close, *, quote_status=None, **other):
    return json.dumps({
        "scope": "synthetic",
        **({"quote_status": quote_status} if quote_status is not None else {}),
        "sessions": [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(len(close))],
        "fields": {"close": close, **other},
    })
