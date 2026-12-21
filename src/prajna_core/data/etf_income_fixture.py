"""Synthetic-only ETF announcement contract, not an intake, grant, or runtime source."""

import re
from datetime import date, timedelta

from prajna_core.contracts.schema import digest, session, sha256_text
from prajna_core.data.daily_package import daily_decimal, require_columns
from prajna_core.data.etf_income_revision import revision_gap

SCHEMA = "synthetic-etf-income-inventory-v1"
SCOPE = "synthetic_etf_income_only"
_SOURCES = ("exchange", "manager")
_LIMIT = 2048


def _label(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", value):
        raise ValueError("Invalid synthetic ETF notice label")
    return value


def _document(notice, collected):
    require_columns(notice, {"id", "event", "stage", "published_on", "record_date", "ex_date",
                             "pay_date", "amount", "corrects"}, "synthetic ETF notice")
    row = {**notice, "id": _label(notice["id"]), "event": _label(notice["event"])}
    for key in ("published_on", "record_date", "ex_date", "pay_date"):
        session(row[key], key)
    if (row["published_on"] > collected or not row["record_date"] < row["ex_date"] <= row["pay_date"]
            or daily_decimal(row["amount"], "distribution") <= 0):
        raise ValueError("Invalid ETF announcement term or publication date")
    if row["stage"] == "implementation":
        if row["corrects"] is not None or row["published_on"] >= row["record_date"]:
            raise ValueError("ETF implementation must be evidenced before the record session")
    elif row["stage"] in ("correction", "withdrawal"):
        _label(row["corrects"])
    else:
        raise ValueError("Expected implementation or linked correction")
    return row


def _groups(rows, key):
    grouped = {}
    for row in rows:
        grouped.setdefault(row[key], []).append(row)
    return grouped


def _terms(row):
    return tuple(row[key] for key in ("published_on", "record_date", "ex_date", "pay_date")) + (
        daily_decimal(row["amount"], "distribution"),
    )


def _versions(rows):
    originals = sorted((r for r in rows if r["stage"] == "implementation"), key=lambda r: (r["published_on"], r["id"]))
    if not originals:
        return [], None
    primary = originals[0]
    chain = [primary]
    by_date = _groups((r for r in rows if r["stage"] != "implementation"), "published_on")
    for day, same_day in sorted(by_date.items()):
        if any(r["stage"] == "withdrawal" for r in same_day):
            return chain, ("withdrawal_requires_reconciliation", day)
        if len({_terms(r) for r in same_day}) != 1:
            return chain, ("conflicting_corrections", day)
        row = min(same_day, key=lambda r: r["id"])
        if reason := revision_gap(primary, chain[-1], row):
            return chain, (reason, day)
        chain.append(row)
    return chain, None


def _pending(event, rows, reason, after, last):
    # Date-only information is not available on publication day.
    first = min(row["record_date"] for row in rows)
    start = max(first, (date.fromisoformat(after) + timedelta(days=1)).isoformat()) if after < last else None
    return {
        "event_id": event, "reason": reason, "known_after": after, "from": start, "through": last,
        "notice_ids": sorted({r["id"] for r in rows}),
    }


def _cash_fact(symbol, row, primary):
    return {
        "symbol": symbol, "event_id": row["event"], "stage": row["stage"], "date": row["published_on"],
        "available_at": row["published_on"] + "T23:59:59.999999+08:00",
        "availability_evidence": "synthetic_publication_day_end",
        "source": "synthetic-etf-notice:" + row["id"], "source_role": "issuer_announcement",
        "implementation_reference": "synthetic-etf-notice:" + primary["id"],
        "security_class": "ETF", "currency": "CNY", "amount_unit": "per_share",
        **{key: row[key] for key in ("record_date", "ex_date", "pay_date", "amount")},
    }


def _enumerated(inventories, documents):
    require_columns(inventories, set(_SOURCES), "synthetic ETF inventories")
    accounted = set()
    all_complete = True
    for source in _SOURCES:
        row = inventories[source]
        require_columns(row, {"exhausted", "pages", "corrections_reconciled", "notice_ids"}, "inventory")
        ids = row["notice_ids"]
        if (type(row["exhausted"]) is not bool or type(row["corrections_reconciled"]) is not bool
                or type(row["pages"]) is not int or not 0 <= row["pages"] <= _LIMIT
                or not isinstance(ids, list) or len(ids) > _LIMIT):
            raise ValueError("Invalid synthetic ETF inventory proof")
        keys = {_label(i) for i in ids}
        if len(keys) != len(ids) or not keys <= documents.keys() or bool(keys) and not row["pages"]:
            raise ValueError("Unreconciled synthetic ETF inventory IDs")
        accounted.update(keys)
        all_complete &= row["pages"] > 0 and row["exhausted"] and row["corrections_reconciled"]
    if accounted != documents.keys():
        raise ValueError("Synthetic ETF documents are outside reconciled inventories")
    return all_complete


def _validated_inventory(packet, expected_version):
    require_columns(packet, {"schema", "data_kind", "symbol", "start", "end", "collected_on", "inventories",
                            "notices"}, "synthetic ETF inventory")
    if packet["schema"] != SCHEMA or packet["data_kind"] != "synthetic":
        raise ValueError("Expected a synthetic ETF cash inventory")
    symbol = packet["symbol"]
    if not isinstance(symbol, str) or not re.fullmatch(r"[0-9]{6}", symbol):
        raise ValueError("Expected a single synthetic ETF identity")
    first, last, collected = (session(packet[key], key) for key in ("start", "end", "collected_on"))
    if not first <= last <= collected or not isinstance(packet["notices"], list) or len(packet["notices"]) > _LIMIT:
        raise ValueError("Invalid synthetic ETF inventory scope")
    rows = [_document(notice, collected) for notice in packet["notices"]]
    complete = _enumerated(packet["inventories"], _groups(rows, "id"))
    for group in _groups(rows, "event").values():
        original_ids = {key: min(r["published_on"] for r in versions) for key, versions in
                        _groups((r for r in group if r["stage"] == "implementation"), "id").items()}
        if not original_ids:
            raise ValueError("Absent ETF implementation")
        for row in (r for r in group if r["stage"] != "implementation"):
            if row["corrects"] not in original_ids:
                raise ValueError("ETF correction has no matching implementation")
            if row["published_on"] <= original_ids[row["corrects"]]:
                raise ValueError("ETF correction does not follow implementation")
        if min(r["record_date"] for r in group) > last or not any(r["pay_date"] >= first for r in group):
            raise ValueError("Synthetic ETF event does not intersect its inventory scope")
    version = sha256_text(expected_version, "synthetic ETF inventory")
    if digest(packet) != version:
        raise ValueError("Synthetic ETF inventory version does not match")
    return symbol, first, last, complete, rows


def _note_conflicts(conflicts, groups, signature, reason):
    """A discrepancy cannot be known until both incompatible notices are published."""
    for group in groups.values():
        ordered = sorted(group, key=lambda row: row["published_on"])
        first = ordered[0]
        key = signature(first)
        different = next((row for row in ordered[1:] if signature(row) != key), None)
        if different is None:
            continue
        for row in ordered:
            counterpart = different if signature(row) == key else first
            day = max(row["published_on"], counterpart["published_on"])
            event = row["event"]
            if event not in conflicts or day < conflicts[event][1]:
                conflicts[event] = reason, day


def _reconciled_notices(symbol, rows, last):
    grouped = _groups(rows, "event")
    originals = [row for row in rows if row["stage"] == "implementation"]
    conflicts = {}
    _note_conflicts(conflicts, _groups(rows, "id"), lambda row: row, "conflicting_document_copies")
    _note_conflicts(conflicts, _groups(originals, "ex_date"), lambda row: row["event"], "ambiguous_ex_session")
    _note_conflicts(conflicts, _groups(originals, "event"), _terms, "ambiguous_implementation")
    notices, pending = [], []
    for event, group in grouped.items():
        conflict = conflicts.get(event)
        verifiable = group if conflict is None else [row for row in group if row["published_on"] < conflict[1]]
        chain, revision = _versions(verifiable)
        result = revision or conflict
        if result:
            pending.append(_pending(event, group, *result, last))
        if chain:
            notices.extend(_cash_fact(symbol, row, chain[0]) for row in chain)
    return (sorted(notices, key=lambda row: (row["event_id"], row["date"])),
            sorted(pending, key=lambda row: (row["event_id"], row["reason"])))


def verify_fixture(packet, expected_version):
    """Validate a pinned local fixture; success never proves real issuer or source authority."""
    symbol, first, last, complete, rows = _validated_inventory(packet, expected_version)
    notices, pending = _reconciled_notices(symbol, rows, last)
    closed = complete and not any(row["from"] is not None and row["from"] <= last for row in pending)
    return {
        "scope": SCOPE, "data_kind": "synthetic", "version": expected_version, "symbol": symbol, "start": first, "end": last,
        "complete": closed, "inventory_complete": complete,
        "notices": notices, "pending_events": pending,
        "state": ("fixture_events" if notices else "fixture_zero") if closed else "incomplete",
    }


def fixture_coverage(symbols, days, fixtures):
    """Assess only the exact requested synthetic basket and calendar, without opening data."""
    if (not symbols or len(set(symbols)) != len(symbols) or not days
            or set(fixtures) - set(symbols)):
        raise ValueError("Expected explicit synthetic basket and calendar")
    for day in days:
        session(day, "synthetic ETF session")
    if list(days) != sorted(set(days)):
        raise ValueError("Expected ordered, distinct synthetic ETF sessions")
    first, last = days[0], days[-1]
    calendar = set(days)
    evidence = {}
    for symbol in sorted(symbols):
        if symbol not in fixtures:
            evidence[symbol] = {"status": "incomplete", "reason": "no_pinned_fixture", "notices": []}
            continue
        packet, version = fixtures[symbol]
        actual_symbol, scope_start, scope_end, inventory_complete, rows = _validated_inventory(packet, version)
        if actual_symbol != symbol:
            raise ValueError("Synthetic ETF fixture does not match selected symbol")
        # Filter before comparing versions or collecting pending evidence, never retrospectively.
        known, unresolved = _reconciled_notices(symbol, [row for row in rows if row["published_on"] < last], scope_end)
        notices, missing = [], set()
        pending = [row for row in unresolved
                   if row["from"] is not None and row["from"] <= last and first <= row["through"]]
        disputed = {row["event_id"] for row in pending}
        for event, visible in _groups(known, "event_id").items():
            if event in disputed or visible[0]["record_date"] > last or visible[-1]["pay_date"] < first:
                continue
            notices.extend(visible)
            relevant = {visible[-1][key] for key in ("record_date", "ex_date", "pay_date")}
            missing.update(day for day in relevant - calendar if first <= day <= last)
        in_scope = scope_start <= first <= last <= scope_end
        reasons = [reason for condition, reason in (
            (not inventory_complete, "fixture_inventory_incomplete"), (not in_scope, "fixture_interval_gap"),
            (bool(missing), "missing_fixture_event_sessions"), (bool(disputed), "fixture_event_pending"),
        ) if condition]
        evidence[symbol] = {
            "status": "incomplete" if reasons else "fixture_events" if notices else "fixture_zero",
            "version": version, "missing_sessions": sorted(missing), "pending_events": pending,
            "notices": notices, "reasons": reasons,
        }
    return {"scope": SCOPE, "data_kind": "synthetic", "by_symbol": evidence,
            "complete": all(row["status"] != "incomplete" for row in evidence.values())}
