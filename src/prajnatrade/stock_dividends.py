"""Record-date A-share dividend settlement shared by Discovery and Shadow."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from typing import Any

from prajnatrade.trading_status import CN_TZ

ISSUER_ANNOUNCEMENT = "issuer_announcement"
VENDOR = "vendor"

_TERM_FIELDS = ("record_date", "ex_date", "pay_date", "security_class", "cash_per_share")


def dividend_close(day: str) -> datetime:
    return datetime.combine(date.fromisoformat(day), time(15), tzinfo=CN_TZ)


def dividend_cutoff(day: str, decision_policy: Mapping[str, Any] | None = None, *, end_of_day: bool = False) -> datetime:
    if end_of_day:
        return datetime.combine(date.fromisoformat(day), time(23, 59, 59), tzinfo=CN_TZ)
    if decision_policy is None:
        return dividend_close(day)
    from prajnatrade.decision_window import decision_cutoff

    return decision_cutoff(day, decision_policy)


def _terms(rows: list[dict]) -> dict[str, set]:
    terms: dict[str, set] = {field: set() for field in _TERM_FIELDS}
    for row in rows:
        for field in _TERM_FIELDS[:-1]:
            if row.get(field) is not None:
                terms[field].add(row[field])
        if row.get("security_class") not in (None, "A_share", "ETF"):
            continue
        amount = row.get("cash_per_share_cny")
        if amount is None and row.get("currency") == "CNY":
            amount = row.get("amount_per_share")
        if amount is not None:
            terms["cash_per_share"].add(amount)
    return terms


def _reported_terms(rows: list[dict], issuer_terms: dict[str, set] | None) -> dict[str, set]:
    # Only a payment date can be established by an explicitly linked vendor.
    # Issuer evidence is required for all terms that establish entitlement.
    reported = {}
    for field, values in _terms(rows).items():
        if values and (issuer_terms is None or field == "pay_date" or issuer_terms[field]):
            reported[field] = values if issuer_terms is None else values | issuer_terms[field]
    return reported


def event_terms(
    implementation: list[dict], corrections: list[dict],
) -> tuple[dict, list[str], list[dict]]:
    """Resolve settlement terms from one event's visible observations."""
    if not implementation:
        return {}, [], []
    source_backed = any("source_role" in row for row in (*implementation, *corrections))
    issuer_terms = None
    if source_backed:
        issuer_rows = [row for row in implementation if row.get("source_role") == ISSUER_ANNOUNCEMENT]
        references = {row["implementation_reference"] for row in issuer_rows if row.get("implementation_reference")}
        if not references:
            return {}, [], []
        if len(references) > 1:
            return {}, ["implementation_reference"], issuer_rows
        reference = references.pop()
        implementation = [row for row in implementation if row.get("implementation_reference") == reference]
        corrections = [row for row in corrections if row.get("implementation_reference") == reference]
        issuer_terms = _terms(issuer_rows)
    terms = _terms([])
    terms.update(_reported_terms(implementation, issuer_terms))
    revisions: dict[str, list[dict]] = {}
    for row in corrections:
        revisions.setdefault(row["date"], []).append(row)
    # Each correction revises only its reported fields. A linked vendor's
    # correction can supplement missing issuer fields or dispute an issuer term.
    for _, rows in sorted(revisions.items()):
        if issuer_terms is not None:
            issuer_terms.update({
                field: values for field, values in _terms([
                    row for row in rows if row.get("source_role") == ISSUER_ANNOUNCEMENT
                ]).items() if values
            })
        terms.update(_reported_terms(rows, issuer_terms))
    conflicts = [field for field, values in terms.items() if len(values) > 1]
    return (
        {field: next(iter(values)) if len(values) == 1 else None
         for field, values in terms.items()},
        conflicts,
        [*implementation, *(row for _, rows in sorted(revisions.items()) for row in rows)],
    )


def _settlement_observations(
    facts: list[dict],
) -> dict[tuple[str, str], dict[str, list[dict]]]:
    grouped: dict[tuple[str, str], dict[str, list[dict]]] = {}
    for group in facts:
        if group["stage"] in ("implementation", "correction"):
            key = (group["symbol"], group["event_id"])
            grouped.setdefault(key, {}).setdefault(group["stage"], []).extend(
                row for row in group["observations"] if row.get("source")
            )
    return grouped


def _include_booked_evidence(
    stages: dict[str, list[dict]], previous: dict,
) -> None:
    for row in previous["evidence"]:
        observations = stages.setdefault(row["stage"], [])
        if row not in observations:
            observations.append(row)
    for observations in stages.values():
        observations.sort(key=lambda row: (row["source"], row["available_at"], row["date"]))


def settle_stock_dividends(
    day: str,
    facts: list[dict],
    prior_booked: list[dict],
    record_closes: Mapping[str, Mapping[str, float]],
    cash_actions: Sequence[dict],
    *,
    opening_date: str | None = None,
    opening_entitlements: Sequence[dict] = (),
    opening_assumes_no_entitlements: bool = False,
    security_classes: Sequence[str] = ("A_share",),
) -> tuple[float, dict[str, Any]]:
    """Return today's cash movement and complete dividend evidence for the close.

    Facts are already cut off at the account's signal time. Only this account's
    actual, committed closing positions or event-specific opening evidence can
    establish record-date ownership.
    """
    grouped = _settlement_observations(facts)
    booked = {(row["symbol"], row["event_id"]): row for row in prior_booked}
    for key, previous in booked.items():
        _include_booked_evidence(grouped.setdefault(key, {}), previous)
    record_entitlements, entitlements, payments, corrections, gaps = [], [], [], [], []
    opening_records = {(row["symbol"], row["event_id"]): row for row in opening_entitlements}
    for (symbol, event_id), record in sorted(opening_records.items()):
        if (symbol, event_id) not in grouped:
            gaps.append({
                "symbol": symbol, "event_id": event_id, "date": day,
                "record_date": record["record_date"], "ex_date": None,
                "reason": "implementation_evidence_missing", "conflict_fields": [],
                "evidence": [], "record_date_evidence": record,
            })
    for action in cash_actions:
        key = (action["symbol"], action.get("event_id"))
        stages = grouped.get(key, {})
        terms, _, _ = event_terms(stages.get("implementation", []), stages.get("correction", []))
        if not terms:
            evidence = {
                "action_id": f"cash_dividend:{key[0]}:{day}", **action,
            }
            gaps.append({
                "symbol": key[0], "event_id": key[1], "date": day,
                "record_date": action.get("record_date"), "ex_date": day,
                "reason": "stock_cash_action_unlinked", "conflict_fields": [],
                "evidence": [evidence],
            })
    cash_movements: list[float] = []
    for (symbol, event_id), stages in sorted(grouped.items()):
        identity = {"symbol": symbol, "event_id": event_id}
        key = (symbol, event_id)
        previous = booked.get(key)
        implementation = stages.get("implementation", [])
        terms, conflicts, evidence = event_terms(implementation, stages.get("correction", []))
        reason = "implementation_evidence_missing" if not terms else None
        if not terms and not conflicts:
            evidence = [*implementation, *stages.get("correction", [])]
        record_date, ex_date = terms.get("record_date"), terms.get("ex_date")
        pay_date, per_share = terms.get("pay_date"), terms.get("cash_per_share")
        pre_opening = opening_date is not None and record_date is not None and record_date < opening_date
        if previous is None and opening_date is not None and pay_date is not None and pay_date < opening_date:
            continue
        proof = opening_records.get(key) if pre_opening else None
        proof_fields = (
            {"record_date_evidence": proof}
            if proof is not None and proof["record_date"] == record_date else {}
        )
        quantity = (
            previous["quantity"] if previous is not None and record_date == previous["record_date"]
            else proof["quantity"] if proof_fields
            else (0 if opening_assumes_no_entitlements else None) if pre_opening
            else record_closes.get(record_date or "", {}).get(symbol)
        )
        if (
            day == record_date and ex_date is not None and day < ex_date and quantity
            and terms["security_class"] in security_classes
        ):
            record_entitlements.append({
                **identity, "record_date": day, "quantity": quantity, "evidence": evidence,
            })
        if day == opening_date and proof_fields and not set(conflicts) - {"pay_date"}:
            record_entitlements.append({
                **identity, "record_date": record_date, "quantity": quantity,
                "evidence": evidence, **proof_fields,
            })
        if previous is None and not pre_opening and ex_date is not None and day < ex_date:
            continue
        if previous is None and quantity == 0:
            continue
        if set(conflicts) - {"pay_date"}:
            reason = "conflicting_dividend_terms"
        elif record_date is None or ex_date is None:
            reason = reason or "entitlement_dates_unverified"
        elif record_date >= ex_date or (pay_date is not None and pay_date < ex_date):
            reason = "invalid_dividend_dates"
        elif previous is not None and (
            previous["record_date"] != record_date or previous["ex_date"] != ex_date
        ):
            reason = "booked_entitlement_dates_changed"
        elif quantity is None:
            reason = "record_date_holdings_unavailable"
        elif terms["security_class"] not in security_classes or per_share is None:
            reason = "cash_amount_unverified"
        if reason is not None or "pay_date" in conflicts:
            gaps.append({
                **identity, "date": day, "record_date": record_date, "ex_date": ex_date,
                "reason": reason or "pay_date_conflicting",
                "conflict_fields": conflicts, "evidence": evidence, **proof_fields,
            })
        if reason is not None:
            if previous is not None:
                booked[key] = {**previous, "evidence": evidence}
            continue

        updated = {
            **identity, "record_date": record_date, "ex_date": ex_date, "pay_date": pay_date,
            "quantity": quantity, "cash_per_share": per_share,
            "amount": quantity * per_share, "evidence": evidence, **proof_fields,
            "status": "receivable" if pay_date is not None else "pending_verification",
        }
        already_paid = previous is not None and previous["status"] == "paid"
        if already_paid:
            updated.update(status="paid", received_on=previous["received_on"])
        if previous is None:
            entitlements.append(updated)
        elif any(previous[field] != updated[field] for field in ("amount", "pay_date")):
            delta = updated["amount"] - previous["amount"]
            corrections.append({
                **identity, "date": day,
                "target": "cash" if already_paid else "receivable",
                "amount": delta, "before": previous, "after": updated,
                "revision_id": f"{symbol}:{event_id}:{day}",
            })
            if already_paid:
                cash_movements.append(delta)
        if not already_paid and pay_date is not None and pay_date <= day:
            cash_movements.append(updated["amount"])
            updated = {**updated, "status": "paid", "received_on": day}
            payments.append(updated)
        booked[key] = updated

    entries = [booked[key] for key in sorted(booked)]
    return math.fsum(cash_movements), {
        "record_entitlements": record_entitlements,
        "entitlements": entitlements,
        "payments": payments,
        "corrections": corrections,
        "receivables": [row for row in entries if row["status"] != "paid"],
        "booked": entries,
        "entitled_total": math.fsum(row["amount"] for row in entries),
        "cash_total": math.fsum(row["amount"] for row in entries if row["status"] == "paid"),
        "evidence_gaps": gaps,
    }


def record_dates(facts: list[dict], before: str) -> set[str]:
    """Prior dates whose close quantities may be needed by the stock ledger."""
    dates = set()
    for stages in _settlement_observations(facts).values():
        _, _, evidence = event_terms(stages.get("implementation", []), stages.get("correction", []))
        dates.update(row["record_date"] for row in evidence if row.get("record_date") and row["record_date"] < before)
    return dates
