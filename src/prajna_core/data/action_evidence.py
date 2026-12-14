"""One structurally validated action response, independent of Build and PIT selection."""

import json

from prajna_core.contracts.schema import session, text
from prajna_core.data.calendar_preview import unique_sample_keys
from prajna_core.data.daily_package import (
    check_source_license,
    daily_decimal,
    package_instant,
    require_columns,
)

ACTION_LIMIT = 1024 * 1024


def _notices(packet, available):
    notices = packet["notices"]
    response = packet["response"]
    if (response not in ("records", "empty", "failed") or not isinstance(notices, list)
            or bool(notices) != (response == "records")):
        raise ValueError("Inconsistent action response")
    seen = set()
    statuses = []
    for notice in notices:
        require_columns(notice, {"id", "status", "published", "cash", "reference_cash", "bonus",
                                 "transfer", "conversion"}, "action notice")
        identifier = text(notice["id"], "notice ID")
        status = notice["status"]
        if identifier in seen or status not in ("proposal", "approved", "implemented", "cancelled"):
            raise ValueError("Ambiguous action notice")
        seen.add(identifier)
        statuses.append(status)
        stamp = text(notice["published"], "publication")
        if len(stamp) == 10:
            if session(stamp, "publication date") > available.date().isoformat():
                raise ValueError("Early action availability")
        elif package_instant(stamp, "publication") > available:
            raise ValueError("Early action availability")
        ratios = {k: daily_decimal(notice[k], k) for k in ("cash", "reference_cash", "bonus", "transfer", "conversion")}
        if packet["unit"] == "CNY/unit":
            if ratios["conversion"] <= 0 or ratios["bonus"] or ratios["transfer"]:
                raise ValueError("Expected a positive ETF conversion, not stock terms")
        elif ratios["conversion"] != 1:
            raise ValueError("Unexpected stock conversion")
    if statuses.count("implemented") > 1 or ("implemented" in statuses and "cancelled" in statuses):
        raise ValueError("Conflicting implementation evidence")


def decode_action_packet(raw):
    """Decode one declared response, not proof of execution, entitlement or settlement."""
    if len(raw) > ACTION_LIMIT:
        raise ValueError("Invalid action evidence size")
    try:
        packet = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_sample_keys)
    except RecursionError:
        raise ValueError("Invalid action evidence nesting") from None
    if not isinstance(packet, dict) or packet.get("schema") != "cn-action-day-v1":
        raise ValueError("Expected cn-action-day-v1")
    require_columns(packet, {"schema", "data_kind", "date", "symbol", "unit", "source", "license",
                             "collected_at", "available_at", "response", "notices"}, "action evidence")
    check_source_license(packet)
    if packet["unit"] not in ("CNY/share", "CNY/unit"):
        raise ValueError("Invalid action units")
    available = package_instant(packet["available_at"], "action availability")
    received = package_instant(packet["collected_at"], "action receipt")
    if available > received:
        raise ValueError("Terms available after collection")
    _notices(packet, available)
    return packet, received
