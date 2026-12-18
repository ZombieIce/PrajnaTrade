"""Reuse explicit owner intent, never an archive receipt or another basket's read grant."""

import re

from prajna_core.contracts.schema import sha256_text
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE

SOURCES = {"real": ("baostock-public-daily", PERSONAL_ARCHIVE), "synthetic": ("synthetic-baostock-sdk", "fixture-v1")}
PERSONAL_FIELDS = ("etf_close", "etf_open", "suspended")


class ETFPreferenceError(ValueError):
    """Operator-safe explanation of why existing preference cannot be reused."""


def scope_gap(reason):
    return ETFPreferenceError(
        "Previous scope: confirmed personal ETF Discovery on the same source and owner only. "
        f"Requested scope differs or cannot be verified: {reason}. "
        "Check the source and current research permission; explicitly record the changed scope if permitted."
    )


def source_scope(plan, headers, fields, purpose):
    source, archive = SOURCES.get(plan["data_kind"], (None, None))
    if (not source or plan["archive_reference"] != archive or not headers
            or any(h["source"] != source or h["license"] != {"reference": archive, "scope": "private_research_and_archive"}
                   for h in headers.values())):
        raise scope_gap("source or private archival/research rights changed")
    if purpose != "historical_discovery" or fields != list(PERSONAL_FIELDS):
        raise scope_gap("purpose or portfolio fields changed")
    return source


def validate_preference(grant):
    pref = grant["preference"]
    if (not isinstance(pref, dict) or pref.keys() not in ({"source", "parent"}, {"source", "parent", "constraint"})
            or (pref["source"], grant["archive_reference"]) != SOURCES.get(grant["data_kind"])
            or grant["purpose"] != "historical_discovery" or grant["selection"]["fields"] != list(PERSONAL_FIELDS)):
        raise scope_gap("invalid local preference")
    if pref["parent"] is not None:
        sha256_text(pref["parent"], "ETF preference parent")
    if "constraint" in pref:
        if pref["parent"] is None:
            raise scope_gap("an explicit preference cannot have a delegated constraint")
        sha256_text(pref["constraint"], "ETF preference expiry constraint")


def same_selection(first, second):
    return all(first[k] == second[k] for k in ("purpose", "archive_reference", "data_kind", "allow_l3", "selection"))


def explicit(grant):
    """A prior automatic grant is not a new operator decision."""
    intent = grant.get("preference")
    return intent is None or intent["parent"] is None


def records(base, read):
    for path in base.iterdir():
        if re.fullmatch("[0-9a-f]{64}", path.name):
            yield path.name, read(base, path.name)


def current_anchor(items, owner_valid, source, allow_l3, now, expiry):
    # A later decision supersedes an older one. In particular don't fall back
    # from revoked or expired intent to an older matching live confirmation.
    options = [(record["grant"]["issued_at"], key, record) for key, record in items
               if record["grant"].get("preference") == {"source": source, "parent": None}
               and record["grant"]["allow_l3"] is allow_l3 and owner_valid(record["grant"])]
    if not options:
        raise scope_gap("no explicit matching research preference; download permission does not cover research")
    _, key, record = max(options, key=lambda x: (x[0], x[1]))
    ensure_live(record, now, expiry)
    return key, record["grant"]


def ensure_live(record, now, expiry):
    until = expiry(record["grant"])
    if record["revoked"] or (until is not None and now >= until):
        raise scope_gap("research preference or corresponding exact grant expired or revoked")
