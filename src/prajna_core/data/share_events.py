"""Structural share-event evidence only. No market-cap selection or PIT judgments."""

import json
import re
from collections import defaultdict

from prajna_core.contracts.schema import session, text
from prajna_core.data.calendar_preview import unique_sample_keys
from prajna_core.data.daily_package import check_source_license, package_instant, require_columns
from prajna_core.data.field_catalog import FIELDS

SHARES = ("total_shares", "circulating_a_shares", "free_float_shares")


def _packet(raw, kind):
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_sample_keys)
    except RecursionError:
        raise ValueError("Invalid share-event nesting") from None
    require_columns(data, {"schema", "data_kind", "source", "license", "collected_at", "units", "events"},
                    "share-event packet")
    check_source_license(data)
    if data["schema"] != "cn-share-events-v1" or data["data_kind"] != kind:
        raise ValueError("Expected cn-share-events-v1 of matching data kind")
    if data["units"] != {k: FIELDS[k].unit for k in SHARES} or not isinstance(data["events"], list):
        raise ValueError("Expected events in shares")
    return data


def _release(row, collected):
    limit = collected
    if row["received_at"] is not None:
        limit = package_instant(row["received_at"], "event receipt")
        if limit > collected:
            raise ValueError("Receipt after collection")
    if row["basis"] == "retrospective" and row["published"] is None:
        return None, None
    stamp = text(row["published"], "publication")
    if len(stamp) == 10:
        date, instant = session(stamp, "publication"), None
    else:
        instant = package_instant(stamp, "publication")
        date = instant.date().isoformat()
    if date > limit.date().isoformat() or (instant and instant > limit):
        raise ValueError("Publication after receipt or collection")
    if row["basis"] == "filing" and date <= row["effective"]:
        raise ValueError("Filing publication must follow the period end")
    return date, instant


def _history(packet, identities):
    collected = package_instant(packet["collected_at"], "event collection")
    groups = defaultdict(list)
    for row in packet["events"]:
        require_columns(row, {"symbol", "listing", "effective", "field", "value", "basis", "document",
                              "version", "published", "received_at"}, "share event")
        symbol = text(row["symbol"], "symbol")
        key = row["field"]
        if symbol not in identities or row["listing"] != identities[symbol]["listing"] or key not in SHARES:
            raise ValueError("Invalid event identity or field")
        effective = session(row["effective"], "effective")
        if type(row["value"]) is not int or not 0 <= row["value"] < 2**63:
            raise ValueError("Expected integer share count")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", text(row["document"], "document")):
            raise ValueError("Expected a non-secret event reference")
        if row["basis"] == "retrospective" and row["version"] is None:
            _release(row, collected)
            continue  # A later estimate is not a published original.
        if row["basis"] not in ("change", "filing") or type(row["version"]) is not int:
            raise ValueError("Expected a versioned notice or filing")
        groups[symbol, key, effective].append(row)
    for chain in groups.values():
        chain.sort(key=lambda r: r["version"])
        previous_day = previous_instant = None
        documents = set()
        for index, row in enumerate(chain, 1):
            date, instant = _release(row, collected)
            if (index != row["version"] or row["document"] in documents
                    or row["basis"] != chain[0]["basis"]
                    or (previous_day and (date < previous_day or
                        (date == previous_day and not (instant and previous_instant and instant > previous_instant))))):
                raise ValueError("Ambiguous share-event revision history")
            documents.add(row["document"])
            previous_day, previous_instant = date, instant
    return groups


def decode_share_events(raw, kind, identities):
    """Return the original packet separately from ordered, versioned chains."""
    packet = _packet(raw, kind)
    return packet, _history(packet, identities)
