"""Operation-local reuse of named ETF response tables, with exact private provenance."""

import json
from hashlib import sha256

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE, personal_field_scope
from prajna_core.data.market_versions import (
    archived_pack,
    read_daily_version_header,
    read_pack_receipt,
)

_ROLES = ("calendar", "directory")


def _scope(plan, role):
    return {
        **{k: plan[k] for k in ("source", "data_kind", "endpoint", "adapter", "timezone", "clock", "policy",
                                  "archive_scope", "profile", "market", "asset", "upstream")},
        "calendar": plan["columns"]["calendar"], "directory": plan["columns"]["directory"],
        # Exact exchange calendar, not a projection of sparse bars.
        "selection": plan["interval"] if role == "calendar" else plan["codes"],
    }


def _table(packet, plan, role):
    return packet["calendar"] if role == "calendar" else packet["directory"][plan["codes"][0]]


def fetched_components(plan, raw):
    """Pin only the SDK components that this successful transfer actually fetched."""
    packet = json.loads(raw)
    return {role: digest(_table(packet, plan, role))
            for role in _ROLES if role not in packet.get("reused_components", {})}


class ETFHistoryBatch:
    """Operation-local response reuse. No sessions, retries or extra archive writes."""

    def __init__(self, data):
        self.data = data
        self._origins = {}

    def offer(self, plan):
        components = {}
        for role in _ROLES:
            if item := self._origins.get((role, digest(_scope(plan, role)))):
                _verify(self.data, plan, role, item["table"], item["ref"])
                components[role] = item
        return components

    def remember(self, result, *, warm):
        plan, version = result["plan"], result["version_id"]
        source = read_daily_version_header(self.data, version)
        receipt = read_pack_receipt(self.data, result["receipt_id"])
        if (receipt["scope"] != "daily_acquisition" or receipt["status"] != "recorded"
                or receipt["version_id"] != version or receipt["retention"] != source["license"]
                or receipt["field_evidence_id"] != result["field_evidence_id"]
                or receipt["collected_at"] != source["collected_at"]
                or any(result.get(key) != value or receipt.get(key) != value
                       for key, value in source["acquisition"].items())):
            raise ValueError("ETF batch result is not bound to a verified source receipt")
        if not warm:
            return
        roles = [role for role in result.get("fetched_components", {})
                 if (role, digest(_scope(plan, role))) not in self._origins]
        if not roles:
            return
        capture = result["capture_sha256"]
        raw = archived_pack(self.data, capture)
        if not raw or len(raw) != result["capture_bytes"] or sha256(raw).hexdigest() != capture:
            raise ValueError("ETF batch response origin cannot be verified")
        packet = json.loads(raw)
        ref = {"version_id": version, "capture_sha256": capture, "receipt_id": result["receipt_id"]}
        for role in roles:
            table = _table(packet, plan, role)
            _verify(self.data, plan, role, table, ref)
            self._origins[(role, digest(_scope(plan, role)))] = {"table": table, "ref": ref}


def _verify(data, plan, role, table, ref):
    # Only immutable policy metadata; never open the source version's bars
    # while consuming a successor or a narrower date view.
    if not isinstance(ref, dict) or ref.keys() != {"version_id", "capture_sha256", "receipt_id"}:
        raise ValueError("Malformed ETF component provenance")
    version = sha256_text(ref["version_id"], "ETF component source version")
    source = read_daily_version_header(data, version)
    bound = source["acquisition"]
    old = bound["plan"]
    receipt = read_pack_receipt(data, sha256_text(ref["receipt_id"], "ETF component source receipt"))
    if (bound["plan_id"] != digest(old) or not personal_field_scope(old, PERSONAL_ARCHIVE)
            or len(old["codes"]) != 1 or _scope(old, role) != _scope(plan, role)
            or source["license"] != {"reference": PERSONAL_ARCHIVE, "scope": "private_research_and_archive"}
            or ref["capture_sha256"] != bound["capture_sha256"]
            or receipt["scope"] != "daily_acquisition" or receipt["status"] != "recorded"
            or receipt["version_id"] != version or receipt["retention"] != source["license"]
            or receipt["collected_at"] != source["collected_at"]
            or any(receipt.get(key) != value for key, value in bound.items())
            or receipt.get("fetched_components", {}).get(role) != digest(table)):
        raise ValueError("ETF batch response scope or original transport evidence differs")


def verify_components(data, plan, raw, *, expected=None):
    """Check the exact schedule and component proofs before recording or rereading."""
    packet = json.loads(raw)
    refs = packet.get("reused_components", {})
    if expected is not None and refs != {role: item["ref"] for role, item in expected.items()}:
        raise ValueError("ETF worker returned a different response reuse schedule")
    if not isinstance(refs, dict) or refs.keys() - set(_ROLES):
        raise ValueError("Invalid ETF batch response proof")
    if refs and (not personal_field_scope(plan, PERSONAL_ARCHIVE) or len(plan["codes"]) != 1):
        raise ValueError("ETF batch response proof outside named native scope")
    for role, ref in refs.items():
        _verify(data, plan, role, _table(packet, plan, role), ref)
    return refs
