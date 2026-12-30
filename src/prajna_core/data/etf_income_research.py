"""Personal Discovery only: interval evidence; never upgrade this to the reviewed census."""

from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
from urllib.parse import urlsplit

from prajna_core.adapters.sina_fund_income import reconcile_history, source_urls
from prajna_core.contracts.schema import digest, session, sha256_text
from prajna_core.data.etf_income import reviewed_income
from prajna_core.data.etf_income_revision import revision_gap
from prajna_core.data.etf_income_terms import NOTICES

_OFFICIAL = ("sse.com.cn", "szse.cn", "cninfo.com.cn", "gffunds.com.cn", "bosera.com",
             "gtfund.com", "huaan.com.cn", "cmfchina.com")


def _source(row, symbol, collected, verify_document):
    parsed = urlsplit(row["source"])
    if (row["symbol"] != symbol or parsed.scheme != "https" or not parsed.hostname
            or not any(parsed.hostname == host or parsed.hostname.endswith("." + host) for host in _OFFICIAL)
            or parsed.username or parsed.password or not parsed.path.strip("/")
            or session(row["published_on"], "document publication") > collected):
        raise ValueError("invalid_document_reference")
    key = sha256_text(row["document_sha256"], "issuer document")
    if verify_document is not None:
        verify_document(key)
    return {key: row[key] for key in ("source", "published_on", "document_sha256")}


def _announcements_in_scope(rows, first, last):
    """Keep related lineages, including an attempted change to their record date."""
    by_record, by_document, neighbors, needed = {}, {}, {}, set()
    for row in rows:
        if row.get("stage") == "proposal":
            continue
        record = row["record_date"]
        by_record.setdefault(record, []).append(row)
        by_document.setdefault(row["document_sha256"], set()).add(record)
        if record <= last and row["pay_date"] >= first:
            needed.add(record)
    for record, group in by_record.items():
        for row in group:
            for previous in by_document.get(row.get("corrects"), ()):
                neighbors.setdefault(record, set()).add(previous)
                neighbors.setdefault(previous, set()).add(record)
    examined = set()
    for seed in sorted(needed):
        if seed in examined:
            continue
        linked, pending = [], {seed}
        while pending:
            record = pending.pop()
            examined.add(record)
            linked.extend(by_record[record])
            pending.update(neighbors.get(record, set()) - examined)
        yield linked


def _issuer_chain(group, symbol, collected, verify_document):
    distinct = {}
    for row in group:
        _source(row, symbol, collected, verify_document)
        record, ex, paid = (session(row[k], "issuer term") for k in ("record_date", "ex_date", "pay_date"))
        amount = Decimal(row["amount_per_unit"])
        stage = row.get("stage", "implementation")
        if not record < ex <= paid or not amount.is_finite() or not 0 < amount <= 100000:
            raise ValueError("invalid_issuer_entitlement_terms")
        if stage not in ("implementation", "correction", "withdrawal"):
            raise ValueError("invalid_issuer_announcement_stage")
        terms = (row["document_sha256"], record, ex, paid, amount, stage, row["published_on"], row.get("corrects"))
        # An identical pinned document at an official mirror does not establish
        # an additional event/version; differing facts or bytes still conflict.
        existing = distinct.get(terms)
        if existing is None or row["source"] < existing["source"]:
            distinct[terms] = {**row, "stage": stage, "amount": format(amount.normalize(), "f")}

    rows = list(distinct.values())
    originals = [r for r in rows if r["stage"] == "implementation"]
    if len(originals) != 1 or originals[0].get("corrects") is not None:
        raise ValueError("unreconciled_announcement_revision")
    original = originals[0]
    if original["published_on"] >= original["record_date"]:
        raise ValueError("terms_not_known_before_record")
    chain = [original]
    for row in sorted((r for r in rows if r is not original), key=lambda r: r["published_on"]):
        previous = chain[-1]
        if (row.get("corrects") != previous["document_sha256"]
                or row["published_on"] <= previous["published_on"]
                or row["document_sha256"] in {r["document_sha256"] for r in chain}):
            raise ValueError("unreconciled_announcement_revision")
        if reason := revision_gap(original, previous, row):
            raise ValueError(reason)
        chain.append(row)
    return chain


def _announcement_chains(info, symbol, first, last, collected, verify_document):
    histories = {}
    for linked in _announcements_in_scope(info["announcements"], first, last):
        # Date-only publications at the last close are still after its signal.
        visible = [row for row in linked if row["published_on"] < last]
        if not visible:
            continue
        known = _issuer_chain(visible, symbol, collected, verify_document)
        record = known[0]["record_date"]
        after = [r for r in linked if r["published_on"] >= last]
        try:
            current = _issuer_chain([*visible, *after], symbol, collected, verify_document) if after else known
        except (ValueError, ArithmeticError):
            # Later *unreconciled* terms do not erase historical facts. If the
            # updated vendor response differs, the old projection is not reproducible.
            current = known
        histories[record] = (known, current, bool(after))
    return histories


def income_seam_witness(info, symbol, first, last, collected, verify_document):
    """Private normalized boundary flags, including announced future ex-days.

    Economic projection deliberately omits events not yet ex-dividend.
    Incremental preparation must separately remember whether the source
    observed unsettled rights or a revision lineage at the boundary, without
    retaining or exposing those future terms.
    """
    scope = "synthetic_income_seam_v1"
    unknown = {"scope": scope, "left": "unknown", "right": "unknown"}
    if verify_document is None:
        return unknown
    flags = {"scope": scope, "left": "clear", "right": "clear"}
    documents, corrected = {}, set()
    try:
        for row in info["announcements"]:
            stage = row.get("stage", "implementation")
            if stage == "proposal":
                continue
            ref = _source(row, symbol, collected, verify_document)
            rec, ex, pay = (session(row[key], "issuer term") for key in ("record_date", "ex_date", "pay_date"))
            published = ref["published_on"]
            amount = Decimal(row["amount_per_unit"])
            prior = row.get("corrects")
            if (stage not in ("implementation", "correction", "withdrawal") or not rec < ex <= pay
                    or not amount.is_finite() or not 0 < amount <= 100000
                    or (stage == "implementation") != (prior is None)):
                return unknown
            terms = (rec, ex, pay, published, stage, prior, amount)
            if documents.setdefault(ref["document_sha256"], terms) != terms:
                return unknown
            # Conservatively retain the existence of an already announced
            # but unsettled distribution, even before its ex-date or record.
            if min(rec, published) < first <= pay:
                flags["left"] = "blocked"
            if min(rec, published) <= last < pay:
                flags["right"] = "blocked"
        for _, _, _, published, stage, prior, _ in documents.values():
            if stage != "implementation":
                if prior not in documents or prior in corrected or documents[prior][3] >= published:
                    return unknown
                corrected.add(prior)
                old_publication = documents[prior][3]
                if old_publication < first <= published:
                    flags["left"] = "blocked"
                if old_publication <= last < published:
                    flags["right"] = "blocked"
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return unknown
    return flags


def _listed_identity(info, symbol, collected, verify_document):
    identity = info["report_zero_identity"]
    if (not verify_document or type(identity) is not dict or
            any(identity.get(field) != info[field] for field in ("share_class", "exchange", "listed_on"))):
        raise ValueError("report_zero_listing_unverified")
    return {**_source(identity, symbol, collected, verify_document), "symbol": symbol,
            **{key: info[key] for key in ("share_class", "exchange", "listed_on")}}


def _reports(symbol, first, last, collected, info, capture, terms, verify_document, *, report_zero=False):
    """Closing a period is retrospective quality evidence, not a signal publication time."""
    cursor = date.fromisoformat(first)
    versions = []
    for row in sorted(info["reports"], key=lambda r: r["start"]):
        start, end = (session(row[k], "report period") for k in ("start", "end"))
        if end < first or start > last:
            continue
        if (start > end or row["published_on"] < end or start > cursor.isoformat()
                or row.get("amended_unreconciled") or not row.get("document_sha256")):
            raise ValueError("unverified_report_coverage")
        if "share_class" in row and row["share_class"] != info["share_class"]:
            raise ValueError("report_share_class_mismatch")
        source = _source(row, symbol, collected, verify_document)
        # Compare over the report's own period, never compare a full report with a partial window.
        if report_zero:
            if (row.get("statement") != "no_cash_distribution" or row.get("report_kind") not in ("annual", "interim")
                    or row.get("share_class") != "listed_etf" or Decimal(row["amount_per_unit"]) != 0):
                raise ValueError("explicit_zero_distribution_report_required")
            for action in info["announcements"]:
                if action.get("stage") != "proposal" and start <= action["ex_date"] <= end:
                    raise ValueError("report_zero_issuer_conflict")
        rows = reconcile_history(capture, symbol, info["exchange"], max(start, info["listed_on"]), end,
                                 upcoming=terms, allow_report_zero=report_zero)
        total = sum(Decimal(r["amount"]) for r in rows if start <= r["ex_date"] <= end)
        if not Decimal(row["amount_per_unit"]).is_finite() or total != Decimal(row["amount_per_unit"]):
            raise ValueError("official_period_total_mismatch")
        versions.append({**source, "start": start, "end": end,
                         **({"report_kind": row["report_kind"], "statement": row["statement"]} if report_zero else {})})
        cursor = max(cursor, date.fromisoformat(end) + timedelta(days=1))
    if cursor <= date.fromisoformat(last):
        raise ValueError("period_report_gap")
    return versions


def _agrees(row, event):
    return all(row[k] == event[k] for k in ("record_date", "ex_date", "pay_date")) and (
        Decimal(row["amount"]) == Decimal(event["amount"]))


def _notices(symbol, event, history, collected):
    # Cash facts carry the original issuer reference through every revision. The
    # ledger's for_decision() filters date-only records before applying terms.
    if history is None:
        candidates = [(d, "https://www.sse.com.cn/disclosure/fund/announcement/" + ref)
                      for s, d, rec, ex, pay, value, ref in NOTICES if s == symbol
                      and [rec, ex, pay] == [event[k] for k in ("record_date", "ex_date", "pay_date")]
                      and Decimal(value) == Decimal(event["amount"])]
        if len(candidates) != 1:
            raise ValueError("publication_or_exchange_payment_unconfirmed")
        known, url = candidates[0]
        if known >= event["record_date"] or known > collected:
            raise ValueError("terms_not_known_before_record")
        chain = [{**event, "published_on": known, "source": url, "stage": "implementation"}]
    else:
        chain, current, later = history
        if not (_agrees(chain[-1], event) or _agrees(current[-1], event)):
            raise ValueError("historical_source_version_not_reproducible" if later
                             else "unreconciled_announcement_revision")
    anchor = chain[0]["source"]
    return [{
        **{k: row[k] for k in ("record_date", "ex_date", "pay_date", "amount", "stage", "source")},
        "symbol": symbol, "event_id": symbol + ":" + event["ex_date"],
        "security_class": "ETF", "currency": "CNY", "amount_unit": "per_share",
        "source_role": "issuer_announcement", "implementation_reference": anchor,
        "date": row["published_on"], "available_at": row["published_on"] + "T23:59:59.999999+08:00",
        "availability_evidence": "publication_day_end_not_system_receipt",
        **({k: row[k] for k in ("document_sha256", "corrects") if k in row}),
    } for row in chain]


def _reviewed_zero_tail(symbol, first, last, rows):
    """Join only a verified zero-distribution tail to a separately proven prefix."""
    coverage = reviewed_income([symbol], [first, last])["coverage"]
    seam = coverage["from"]
    if not first < seam <= last <= coverage["through"]:
        raise ValueError("reviewed_zero_segment_not_available")
    tail = reviewed_income([symbol], [seam, last])
    if tail["uncovered_symbols"] or tail["notices"]:
        raise ValueError("reviewed_zero_segment_not_available")
    # Check the full vendor projection, not a deliberately clipped prefix. A
    # crossing payment must also agree with existing tail evidence.
    if any(row["pay_date"] >= seam for row in rows):
        raise ValueError("reviewed_zero_seam_conflict")
    return {"from": seam, "through": last, "scope": "existing_reviewed_zero_segment",
            "source": tail["coverage"]["source"], "reviewed_evidence_id": tail["evidence_id"]}


def compile_asset(symbol, first, last, collected, info, capture, *, reuse_reviewed_zero=False, verify_document=None):
    """Return only bounded economic terms; raw documents never enter a Discovery projection."""
    meta = {"from": first, "through": last, "source_urls": source_urls(symbol, info["exchange"]),
            "source_hashes": {key: sha256(raw).hexdigest() for key, raw in capture.items()},
            "attestation_id": digest(info), "cross_check": "same_provider_not_independent", "collected_on": collected}
    try:
        if (info["share_class"] != "listed_etf" or info["currency"] != "CNY"
                or not session(info["listed_on"], "listing") <= first <= last <= collected):
            raise ValueError("listed_share_or_window_mismatch")
        report_zero = "report_zero_identity" in info
        identity = _listed_identity(info, symbol, collected, verify_document) if report_zero else None
        chains = _announcement_chains(info, symbol, first, last, collected, verify_document)
        terms = [current[-1] for known, current, later in chains.values()]
        try:
            rows = reconcile_history(capture, symbol, info["exchange"], first, last,
                                     upcoming=[*terms, *(known[-1] for known, _, _ in chains.values())],
                                     allow_report_zero=report_zero)
        except ValueError as err:
            if str(err) in ("same_origin_distribution_conflict", "factor_cash_missing_from_history") and any(
                later for _, _, later in chains.values()
            ):
                raise ValueError("historical_source_version_not_reproducible") from None
            raise
        # A later disclosure may not be an input to the original decision, but a
        # conflicting payment prevents attesting retrospectively to zero income.
        if not rows and any(a.get("stage") != "proposal" and a["ex_date"] <= last and a["pay_date"] >= first
                               for a in info["announcements"]):
            raise ValueError("report_zero_issuer_conflict")
        if report_zero and rows:
            raise ValueError("report_zero_source_conflict")
        records = {row["record_date"] for row in rows}
        for known, current, later in chains.values():
            if any(term["pay_date"] >= first and term["ex_date"] <= last and term["record_date"] not in records
                   for term in (known[-1], current[-1])):
                raise ValueError("historical_source_version_not_reproducible" if later
                                 else "issuer_event_missing_from_distribution_history")
        # Explicit per-symbol opt-in. It never broadens the packaged census or
        # upgrades this assembled evidence from personal research to reviewed.
        tail = _reviewed_zero_tail(symbol, first, last, rows) if reuse_reviewed_zero else None
        through = (date.fromisoformat(tail["from"]) - timedelta(days=1)).isoformat() if tail else last
        periods = _reports(symbol, first, through, collected, info, capture, terms, verify_document,
                           report_zero=report_zero)
        notices = [n for event in rows for n in _notices(symbol, event, chains.get(event["record_date"]),
                                                         collected)]
        return {**meta, "status": "events" if notices else "verified_zero",
                "notices": notices, "period_checks": periods, "reasons": [],
                **({"zero_basis": "issuer_reports_with_factor_check", "listed_identity": identity} if report_zero else {}),
                **({"reviewed_zero_segment": tail, "separately_checked_through": through} if tail else {})}
    except (KeyError, TypeError, UnicodeError, ValueError, ArithmeticError) as err:
        msg = str(err)
        return {**meta, "status": "incomplete", "notices": [], "reasons": [
            msg if msg.isascii() and msg.replace("_", "").isalpha() else "unusable_source_evidence"]}


SCOPE = "personal_etf_discovery_income"


def select_basket(assets, symbols, days, data_kind, version):
    calendar = set(days)
    missing, notices, coverage, sessions = [], [], {}, []
    for symbol in sorted(symbols):
        row = assets.get(symbol, {"status": "incomplete", "from": days[0], "through": days[-1],
                                  "notices": [], "reasons": ["no_prepared_income_evidence"]})
        if (row["from"], row["through"]) != (days[0], days[-1]):
            raise ValueError("Income packet outside requested interval")
        coverage[symbol] = {k: v for k, v in row.items() if k != "notices"}
        if row["status"] == "incomplete":
            missing.append(symbol)
        notices.extend(row["notices"])
        for n in row["notices"]:
            for d in {n[k] for k in ("record_date", "ex_date", "pay_date")}:
                if days[0] <= d <= days[-1] and d not in calendar:
                    sessions.append({"symbol": symbol, "session": d})
    evidence = {"scope": SCOPE, "tier": "personal_research_only", "data_kind": data_kind, "version": version, "coverage": coverage,
                "uncovered_symbols": missing, "notices": notices, "missing_event_sessions": sorted(
                    sessions, key=lambda r: (r["symbol"], r["session"])), "complete": not (missing or sessions),
                "pay_basis": "exchange_investor_date_close", "amount_basis": "gross_cny_per_old_unit"}
    return {**evidence, "evidence_id": digest(evidence)}
