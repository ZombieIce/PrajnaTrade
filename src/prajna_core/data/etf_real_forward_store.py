"""Private, read-only real-shaped source custody. No provider entitlement issuer."""

import json
import os
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from datetime import UTC, datetime
from threading import get_ident

from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.etf_shadow_observation_store import observation_exists, observation_namespace
from prajna_core.data.local_evidence import read_local_packet_at

_FORWARD = "personal_real_forward_data_only"
_HISTORY = "personal_real_forward_historical_warmup_only"
_NAMESPACES = {_FORWARD: "etf-real-forward-observed", _HISTORY: "etf-real-forward-warmup"}
_ACTIVE = ContextVar("active_real_forward_provider_store", default=())


class ProviderStoreUnavailable(ValueError):
    """No independently authorized provider or verified observation store."""


def _check_lawful_provider_entitlement(roots, scope, source_reference_digest, source=None):
    """Installed provider authority only; no file or caller digest grants permission."""
    raise ProviderStoreUnavailable("No independently verified lawful real forward provider entitlement")


def _check_lawful_provider_packet(roots, scope, source, packet, receipt, query):
    """Provider-specific raw quality, source origin and actual local readback proof.

    The generic store checks physical immutable records and their relationships.
    Neither those relationships nor a claimed timestamp prove lawful ingestion.
    No real authorized implementation is installed.
    """
    raise ProviderStoreUnavailable("No independently verified real provider raw fact provenance")


def _stamp(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise ValueError("Invalid actual provider timestamp") from None
    if parsed.utcoffset() is None:
        raise ValueError("Provider timestamps must be aware")
    return parsed


def _name(prefix, key):
    return prefix + "-" + sha256_text(key, "independent real observation object") + ".json"


def _identity(fd, name):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size


class _Source:
    def __init__(self, roots, scope, final_ref, fd, owner, current):
        self.roots, self.scope, self.ref, self.fd = roots, deepcopy(scope), final_ref, fd
        self.owner, self.current, self.thread = owner, current, get_ident()
        self.live = True
        self.pins = {}
        self.proofs = {}
        self.source = None

    def read(self, name, expected=None):
        try:
            before = _identity(self.fd, name)
            raw = read_local_packet_at(self.fd, name, "real forward provider", private=True)
            after = _identity(self.fd, name)
            obj = json.loads(raw)
        except (OSError, ValueError, UnicodeError):
            raise ValueError("Missing or invalid real provider evidence object") from None
        if (raw != canonical_json(obj).encode("ascii") or before != after
                or expected is not None and digest(obj) != expected):
            raise ValueError("Real provider evidence object identity changed")
        pin = (before, digest(obj))
        if name in self.pins and self.pins[name] != pin:
            raise ValueError("Pinned real provider evidence object changed")
        self.pins[name] = pin
        return obj

    def check(self):
        if not self.live or self.thread != get_ident():
            raise ValueError("Real provider store is not live on the owning thread")
        self.current()
        if self.owner != self.scope["workspace_ref"] or self.scope["owner_uid"] != os.geteuid():
            raise ValueError("Real provider store owner differs from account scope")
        if observation_exists(self.fd, _name("withdrawn", self.ref)):
            raise ValueError("Real provider source withdrawn")
        _check_lawful_provider_entitlement(self.roots, deepcopy(self.scope), self.ref, deepcopy(self.source))
        for name, pin in self.pins.items():
            # A changed mode, hardlink, symlink, identity or byte content must
            # not survive until an account's last checkpoint.
            self.read(name, pin[1])
        for packet, receipt, query in self.proofs.values():
            _check_lawful_provider_packet(self.roots, deepcopy(self.scope), deepcopy(self.source),
                                          deepcopy(packet), deepcopy(receipt), deepcopy(query))


def require_real_provider_entitlement(roots, scope, source_reference_digest):
    """Refuse absent lawful installed provider before opening the independent store."""
    _check_lawful_provider_entitlement(roots, deepcopy(scope), source_reference_digest)


@contextmanager
def open_real_provider_store(roots, scope, *, purpose, source_reference_digest):
    """Held owner-private independent namespace, no source discovery or writes."""
    namespace = _NAMESPACES.get(purpose)
    if namespace is None:
        raise ValueError("Unexpected independent real source purpose")
    ref = sha256_text(source_reference_digest, "exact real source reference")
    if any(entry.live and entry.roots == roots and entry.source["purpose"] == purpose
           for entry in _ACTIVE.get()):
        raise ValueError("Duplicate real provider namespace lease")
    require_real_provider_entitlement(roots, scope, ref)
    # Fail closed even if owner-created files imitate an authorized provider.
    # Actual installed entitlement checker must validate source on each entry
    # and checkpoint; nothing in this module can issue it.
    with ExitStack() as stack:
        try:
            fd, owner, current = stack.enter_context(observation_namespace(roots, namespace=namespace))
        except OSError:
            raise ProviderStoreUnavailable("No independently verified lawful real forward source store") from None
        entry = _Source(roots, scope, ref, fd, owner, current)
        if owner != scope["workspace_ref"] or scope["owner_uid"] != os.geteuid():
            raise ValueError("Real provider store owner differs from account scope")
        if observation_exists(fd, _name("withdrawn", ref)):
            raise ValueError("Real provider source withdrawn")
        entry.source = entry.read(_name("source", ref), ref)
        if (not isinstance(entry.source, dict) or entry.source.get("purpose") != purpose
                or entry.source.get("account_scope_digest") != digest(scope)
                or entry.source.get("data_kind") != "real"):
            raise ValueError("Real provider source differs from exact account and purpose")
        entry.check()
        token = _ACTIVE.set((*_ACTIVE.get(), entry))
        try:
            yield deepcopy(entry.source), entry.check
        finally:
            entry.live = False
            _ACTIVE.reset(token)



def _entry(roots, scope, source):
    matching = [entry for entry in _ACTIVE.get() if entry.live and entry.roots == roots
                and entry.scope == scope and entry.source == source]
    if len(matching) != 1:
        raise ProviderStoreUnavailable("Expected exact live real provider store custody")
    if matching[0].thread != get_ident():
        raise ValueError("Real provider store belongs to another thread")
    entry = matching[0]
    entry.check()
    return entry


def _fact(entry, day, symbol, field):
    source, scope = entry.source, entry.scope
    key = f"{day}/{symbol}/{field}"
    index_name = _name("fact-index", digest([entry.ref, key]))
    if not observation_exists(entry.fd, index_name):
        # No index is not a proof of missing market data, but it cannot
        # provide an actionable fact. An existing invalid index is a conflict.
        raise ProviderStoreUnavailable("Actual verified provider observation index unavailable")
    index = entry.read(index_name)
    if (not isinstance(index, dict) or set(index) != {"scope", "source_reference_digest", "field_key",
                                                       "packet_digest", "receipt_digest", "query_digest"}
            or (index["scope"], index["source_reference_digest"], index["field_key"]) != (
                "real_forward_fact_index_v1", entry.ref, key)):
        raise ValueError("Real provider field index differs from the exact requested identity")
    packet, receipt, query = (entry.read(_name(name, index[name + "_digest"]), index[name + "_digest"])
                              for name in ("packet", "receipt", "query"))
    if (not isinstance(packet, dict) or set(packet) != {"scope", "source_reference_digest", "fact",
                                                        "source_at", "provider_evidence"}
            or packet["scope"] != "real_forward_provider_packet_v1" or packet["source_reference_digest"] != entry.ref):
        raise ValueError("Real provider packet identity differs")
    fact = packet["fact"]
    if (not isinstance(fact, dict) or set(fact) != {"session", "symbol", "field", "value", "unit", "price_basis",
                                                     "source_version", "effective_at"}
            or (fact["session"], fact["symbol"], fact["field"], fact["source_version"]) != (
                day, symbol, field, source["source_version"])):
        raise ValueError("Real provider fact source or identity differs")
    fact_digest = digest(fact)
    if (not isinstance(receipt, dict) or set(receipt) != {"scope", "packet_digest", "fact_digest", "received_at"}
            or (receipt["scope"], receipt["packet_digest"], receipt["fact_digest"]) != (
                "real_forward_provider_receipt_v1", index["packet_digest"], fact_digest)
            or not isinstance(query, dict) or set(query) != {"scope", "packet_digest", "fact_digest", "receipt_digest",
                                                            "queryable_observed_by", "readback_fact"}
            or (query["scope"], query["packet_digest"], query["fact_digest"], query["receipt_digest"]) != (
                "real_forward_provider_query_v1", index["packet_digest"], fact_digest, index["receipt_digest"])
            or digest(query["readback_fact"]) != fact_digest):
        raise ValueError("Real provider packet/receipt/same-value readback proof differs")
    if not (_stamp(fact["effective_at"]) <= _stamp(packet["source_at"]) <= _stamp(receipt["received_at"])
            <= _stamp(query["queryable_observed_by"]) <= datetime.now(UTC)):
        raise ValueError("Real provider source/receipt/readback chronology differs")
    # This is an actual private installed source hook, not a public caller
    # assertion. Retain its trust boundary even in the invented fixture.
    _check_lawful_provider_packet(entry.roots, deepcopy(scope), deepcopy(source), deepcopy(packet),
                                  deepcopy(receipt), deepcopy(query))
    entry.proofs[key] = (packet, receipt, query)
    return {**{name: fact[name] for name in ("value", "unit", "price_basis", "source_version", "effective_at")},
            "packet_digest": index["packet_digest"], "fact_digest": fact_digest,
            "receipt_digest": index["receipt_digest"], "query_digest": index["query_digest"],
            "received_at": receipt["received_at"], "queryable_observed_by": query["queryable_observed_by"]}


def read_real_provider_facts(roots, scope, source, days, fields):
    """Read only direct requested field objects under the already held lease."""
    entry = _entry(roots, scope, source)
    period = source["calendar"] if source["purpose"] == _FORWARD else source["sessions"]
    if (not isinstance(days, tuple) or not days or tuple(sorted(set(days))) != days
            or not set(days) <= set(period) or not fields or not set(fields) <= set(scope["fields"])):
        raise ValueError("Real provider requested day or field outside exact source scope")
    rows = {}
    for day in days:
        for symbol in scope["symbols"]:
            for field in fields:
                row = _fact(entry, day, symbol, field)
                rows[f"{day}/{symbol}/{field}"] = row
    entry.check()
    return rows
