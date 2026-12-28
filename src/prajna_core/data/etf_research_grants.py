"""Owner-local authority; market receipts and Build/cache IDs are not grants."""

import json
import re
from contextlib import contextmanager
from datetime import UTC, datetime

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data import etf_research_preferences as pref
from prajna_core.data.daily_builds import daily_fields, daily_selection
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_evidence_refs import (
    FieldEvidencePermissionError,
    evidence_deadline,
    require_current_evidence,
)
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.market_versions import market_lake
from prajna_core.data.native_cycle_guard import shared_native_cycle_records
from prajna_core.data.standard_selection import selected_etf_symbols
from prajna_core.workspace.setup import (
    owner_workspace_reference,
    previous_overlap_owners,
    previous_portfolio_owners,
    previous_revocation_owner,
    workspace_state_lock,
)
from prajna_core.workspace.storage import validate_private_directory
from prajna_core.workspace.upgrade import safe_directory

PORTFOLIO_DISCOVERY_FIELDS = pref.PERSONAL_FIELDS

PURPOSES = ("historical_discovery", "system_replay")


class ResearchBuildError(ValueError):
    """Safe local diagnostic."""


class IncompleteGrantRecord(ResearchBuildError):
    """No usable discovery hint could be found alongside a damaged local record."""


def _directory(roots, create=False):
    base = roots.state_path.parent / "etf-research"
    safe_directory(base)
    validate_private_directory(base)
    if create:
        base.mkdir(mode=0o700, exist_ok=True)
        validate_private_directory(base)
    return base


@contextmanager
def research_grant_lock(roots):
    """Pin the owner grant store against revocation during a protected operation."""
    with legacy_v1.writer_lock(_directory(roots)):
        yield


def _check_use(grant):
    kind, archive = grant["data_kind"], grant["archive_reference"]
    if (grant["purpose"] not in PURPOSES or type(grant["allow_l3"]) is not bool
            or (grant["allow_l3"] and grant["purpose"] != "historical_discovery")):
        raise ResearchBuildError("Invalid ETF research grant")
    if kind == "synthetic" and archive == "fixture-v1":
        return
    # The authenticated producer checks the specific source and archive.
    # A personal price grant cannot turn into system replay or fixture use.
    if (kind != "real" or not isinstance(archive, str) or not archive.strip()
            or archive == "fixture-v1" or not grant["allow_l3"]):
        raise ResearchBuildError("Expected authorized historical ETF price exploration")


def grant_expiry(grant):
    if grant["expires_at"] is not None:
        return package_instant(grant["expires_at"], "grant expiry")
    if (grant["purpose"] != "historical_discovery" or grant["data_kind"] != "real"
            or grant["archive_reference"] != PERSONAL_ARCHIVE or grant["allow_l3"] is not True):
        raise ResearchBuildError("Ongoing use requires personal local ETF Discovery permission")
    return None


def _read(base, key):
    path = base / sha256_text(key, "ETF research grant")
    raw = read_local_packet(path, "ETF research grant", limit=16384)
    record = json.loads(raw)
    grant = record["grant"]
    keys = {"scope", "data_kind", "purpose", "allow_l3", "archive_reference", "version_id",
            "workspace_ref", "issued_at", "expires_at", "selection"}
    if grant["scope"] == "etf_research_grant_v2":
        keys.add("preference")
        pref.validate_preference(grant)
    elif grant["scope"] != "etf_research_grant_v1":
        raise ResearchBuildError("Invalid ETF research grant")
    if (record.keys() != {"grant", "revoked"} or type(record["revoked"]) is not bool or digest(grant) != key
            or grant.keys() != keys):
        raise ResearchBuildError("Invalid ETF research grant")
    _check_use(grant)
    sha256_text(grant["version_id"], "ETF handoff")
    sha256_text(grant["workspace_ref"], "workspace owner")
    issued = package_instant(grant["issued_at"], "grant issuance")
    expiry = grant_expiry(grant)
    if issued > datetime.now(UTC) or (expiry is not None and issued >= expiry):
        raise ResearchBuildError("Invalid ETF research grant lifetime")
    return record


def _save(base, key, record):
    legacy_v1.write_text_atomic(base / key, canonical_json(record), mode=0o600,
                                reject_symlink=True, require_unlinked=True)


def _owner(record, workspace):
    if record["grant"]["workspace_ref"] != workspace:
        raise ResearchBuildError("ETF research grant belongs to another workspace")


def _workspace(roots):
    return owner_workspace_reference(roots)


def _portfolio_scope(grant):
    return (grant["purpose"] == "historical_discovery"
            and grant["selection"]["fields"] == list(PORTFOLIO_DISCOVERY_FIELDS))


def _portfolio_owner(roots, grant, workspace):
    owner = grant["workspace_ref"]
    if owner == workspace:
        return True
    if _portfolio_scope(grant):
        return owner in previous_portfolio_owners(roots)
    # Only a complete upgrade chain can establish an earlier narrow owner.
    return (grant["purpose"] == "historical_discovery"
            and grant["selection"]["fields"] in (["etf_close", "suspended"], ["etf_close", "etf_volume", "suspended"])
            and owner in (previous_overlap_owners(roots) or ()))


def _intent_owner(roots, grant, workspace):
    return grant["workspace_ref"] == workspace or grant["workspace_ref"] in (previous_overlap_owners(roots) or ())


def _live_parent(roots, base, grant, workspace, now):
    intent = grant.get("preference")
    if intent is None:
        return
    if not _intent_owner(roots, grant, workspace):
        raise pref.scope_gap("preference belongs to another workspace or its upgrade lineage is incomplete")
    if intent["parent"] is None:
        return
    record = _read(base, intent["parent"])
    anchor = record["grant"]
    if (anchor.get("preference") != {"source": intent["source"], "parent": None}
            or not _intent_owner(roots, anchor, workspace) or anchor["allow_l3"] != grant["allow_l3"]):
        raise pref.scope_gap("research preference provenance or owner changed")
    pref.ensure_live(record, now, grant_expiry)
    if "constraint" in intent:
        bound = _read(base, intent["constraint"])
        original = bound["grant"]
        limit, valid_until = grant_expiry(original), grant_expiry(grant)
        if (not pref.explicit(original) or not pref.same_selection(original, grant)
                or not _intent_owner(roots, original, workspace)
                or limit is None or valid_until is None or valid_until > limit):
            raise pref.scope_gap("exact selection's expiry constraint cannot be verified")
        pref.ensure_live(bound, now, grant_expiry)


def permitted(roots, key, *, source_deadline=None, consumer_deadline=None, portfolio=False):
    """Use one instant for owner, source, and any narrower delegated expiry."""
    workspace = _workspace(roots)
    base = _directory(roots)
    record = _read(base, key)
    grant = record["grant"]
    if not portfolio or not _portfolio_owner(roots, grant, workspace):
        _owner(record, workspace)
    now = datetime.now(UTC)
    expiry = grant_expiry(grant)
    if record["revoked"] or (expiry is not None and now >= expiry):
        raise ResearchBuildError("ETF research grant expired or revoked")
    _live_parent(roots, base, grant, workspace, now)
    require_current_evidence(source_deadline, now)
    if consumer_deadline is not None and now >= consumer_deadline:
        raise ResearchBuildError("Expired dependent ETF grant")
    return grant


def discovery_grants(roots, fields, *, symbols=None, key=None, covering=False):
    """Find local candidates only. Consumers still authenticate source and scope."""
    base = _directory(roots)
    owner = _workspace(roots)
    basket = selected_etf_symbols(symbols) if symbols is not None else None
    damaged, found = False, False
    for path in base.iterdir():
        if not re.fullmatch(r"[0-9a-f]{64}", path.name) or (key is not None and key != path.name):
            continue
        try:
            record = _read(base, path.name)
            grant = record["grant"]
            expiry = grant_expiry(grant)
            selection = grant["selection"]
            fields_ok = set(fields) <= set(selection["fields"]) if covering else selection["fields"] == sorted(fields)
            matches = (fields_ok
                       and (basket is None or selection["symbols"] == basket))
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            damaged = True
            continue
        if (not record["revoked"] and (expiry is None or datetime.now(UTC) < expiry)
                and grant["purpose"] == "historical_discovery"
                and matches
                and _portfolio_owner(roots, grant, owner)):
            try:
                _live_parent(roots, base, grant, owner, datetime.now(UTC))
            except (ValueError, OSError, KeyError, TypeError):
                continue
            found = True
            yield path.name
    if damaged and not found:
        raise IncompleteGrantRecord("Incomplete local ETF permission record; no usable grant was verified.")


def verify_prior_grant(roots, key, owner, current):
    """Verify historical scope under the grant lock. Never confer read authority."""
    record = _read(_directory(roots), key)
    _owner(record, owner)
    if record["revoked"]:
        raise ResearchBuildError("ETF research grant expired or revoked")
    # The caller verifies generation lineage against the immutable cycle.
    original = record["grant"]
    _live_parent(roots, _directory(roots), original, owner, datetime.now(UTC))
    if any(original.get(k) != current[k] for k in current.keys() - {"workspace_ref", "issued_at", "expires_at"}):
        raise ResearchBuildError("ETF grant renewal does not match the exact original authority")



def prior_development_grant(roots, key, owner, current):
    """Authenticate historical provenance, never return a live access object."""
    record = _read(_directory(roots), key)
    _owner(record, owner)
    original = record["grant"]
    if (record["revoked"] or original["scope"] != "etf_research_grant_v1"
            or current["scope"] != "etf_research_grant_v1"
            or original["purpose"] != "historical_discovery"
            or any(original[k] != current[k] for k in
                   original.keys() - {"selection", "issued_at", "expires_at"})):
        raise ResearchBuildError("Original narrow Development provenance is not verified")
    return original


def has_etf_discovery_preference(roots):
    """Detect explicit intent, not authority. Never create a folder or read a market object."""
    base = _directory(roots)
    if not base.exists():
        return False
    try:
        return any("preference" in record["grant"] for _, record in pref.records(base, _read))
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        raise pref.scope_gap("damaged local research permission; cannot determine the recorded preference") from None


def _reuse_registration(roots, base, workspace, grant, source, deadline):
    # Called under grant + workspace locks. The broad preference cannot relax
    # an explicit time limit or revocation already recorded for this selection.
    now = datetime.now(UTC)
    items = list(pref.records(base, _read))

    def valid(g):
        return _intent_owner(roots, g, workspace)

    parent, anchor = pref.current_anchor(items, valid, source, grant["allow_l3"], now, grant_expiry)
    intent = {"source": source, "parent": parent}
    anchor_expiry = grant_expiry(anchor)
    expiry = min((d for d in (anchor_expiry, deadline) if d is not None), default=None)
    exact = [(key, entry) for key, entry in items if
             pref.same_selection(entry["grant"], grant) and valid(entry["grant"])]
    constraints = []
    for key, record in exact:
        old = record["grant"]
        limit = grant_expiry(old)
        explicit = pref.explicit(old)
        if (explicit or old["issued_at"] >= anchor["issued_at"]) and (
                record["revoked"] or (limit is not None and now >= limit)):
            raise pref.scope_gap("exact selection was expired or revoked")
        if key != parent and explicit and limit is not None and (anchor_expiry is None or limit < anchor_expiry):
            constraints.append((limit, key))
    if constraints:
        limit, intent["constraint"] = min(constraints)
        expiry = min(limit, expiry) if expiry is not None else limit
    for key, record in exact:
        old = record["grant"]
        if (old["workspace_ref"] == workspace and old["version_id"] == grant["version_id"]
                and grant_expiry(old) == expiry and (
                    old.get("preference") == intent or (key == parent and "constraint" not in intent))):
            pref.ensure_live(record, now, grant_expiry)
            return intent, expiry, {**old, "status": "reused", "grant_id": key}
    return intent, expiry, None


def require_handoff_fields(plan, purpose, fields):
    if "date_view" in plan and (purpose != "historical_discovery" or not set(fields) <= set(plan["date_view"]["fields"])):
        raise ResearchBuildError("ETF date view authorizes only its recorded Discovery fields")


def verify_legacy_cycle_scope(roots, *, before_read):
    """Validate the shared index without reclassifying a liveness denial as corruption."""
    try:
        shared_native_cycle_records(market_lake(roots.data), before_read=before_read)
    except (ResearchBuildError, FieldEvidencePermissionError):
        raise
    except (ValueError, OSError, KeyError, TypeError, AttributeError):
        raise ResearchBuildError("Cannot verify current ETF research scope") from None


def record_grant(roots, args, inspect, *, verify_scope=None):
    """Issue from trusted evidence. The product adapter binds its physical cycle index here."""
    workspace = _workspace(roots)
    aim = args.research_purpose
    ongoing = getattr(args, "confirm_source_until_revoked", False) is True
    reuse = getattr(args, "reuse_etf_discovery_preference", False) is True
    remember = getattr(args, "remember_etf_discovery_preference", False) is True
    if reuse and (remember or ongoing or args.expires_at is not None):
        raise pref.scope_gap("reuse cannot extend or replace the original preference's duration")
    expiry = None if ongoing or reuse else package_instant(args.expires_at, "grant expiry")
    now = datetime.now(UTC)
    if (remember or reuse) and aim != "historical_discovery":
        raise pref.scope_gap("research purpose is not historical Discovery")
    if ((expiry is not None and expiry <= now) or aim not in PURPOSES
            or (args.allow_l3 and aim != "historical_discovery")):
        raise ResearchBuildError("Invalid ETF research purpose or expiry")
    fields = sorted(daily_fields("etf", args.fields))
    if len(fields) != len(args.fields):
        raise ResearchBuildError("Expected distinct ETF observation fields")
    ceiling = package_instant(args.as_of, "grant cutoff")
    if ceiling > now:
        raise ResearchBuildError("Grant cutoff cannot be a future timestamp")
    requested = {
        "universe": {"symbols": selected_etf_symbols(args.symbols)}, "fields": fields, "as_of": ceiling.isoformat(),
        "interval": DateRange(args.start, args.end).to_json(),
    }
    version = sha256_text(args.etf_handoff_version, "ETF field handoff")

    deadline = None

    def checkpoint():
        if _workspace(roots) != workspace:
            raise ResearchBuildError("ETF research owner changed")
        instant = datetime.now(UTC)
        if expiry is not None and instant >= expiry:
            raise ResearchBuildError("ETF research grant expired")
        require_current_evidence(deadline, instant)

    stored, headers, receipts = inspect(roots, version, checkpoint)
    deadline = evidence_deadline(receipts.values())
    if ongoing and (args.expires_at is not None or deadline is not None or not headers
                    or any(h["license"] != {"reference": PERSONAL_ARCHIVE, "scope": "private_research_and_archive"}
                           for h in headers.values())):
        raise ResearchBuildError("Cannot confirm ongoing private ETF research and archival rights")
    plan = stored["plan"]
    require_handoff_fields(plan, aim, fields)
    selection = daily_selection({"universe": {"symbols": plan["etf_symbols"]}, "fields": fields,
                                 "interval": plan["interval"], "as_of": ceiling.isoformat()},
                                symbols=requested["universe"]["symbols"], **requested["interval"], fields=fields)
    grant = {
        "scope": "etf_research_grant_v1", "data_kind": plan["data_kind"], "purpose": aim, "allow_l3": args.allow_l3,
        "archive_reference": plan["archive_reference"], "version_id": version, "workspace_ref": workspace,
        "issued_at": now.isoformat(), "expires_at": expiry.isoformat() if expiry else None, "selection": selection,
    }
    _check_use(grant)
    source = pref.source_scope(plan, headers, fields, aim) if remember or reuse else None
    if not reuse:
        grant_expiry(grant)
        if verify_scope is not None:
            verify_scope(roots, before_read=checkpoint)
    base = _directory(roots, create=True)
    with legacy_v1.writer_lock(base), workspace_state_lock(roots):
        checkpoint()
        if source:
            intent = {"source": source, "parent": None}
            if reuse:
                intent, expiry, prior = _reuse_registration(roots, base, workspace, grant, source, deadline)
                # Revocation is serialized by the owner lock. The bound expiry includes
                # the anchor, exact constraint and source; check it before every open.
                if verify_scope is not None:
                    checkpoint()
                    verify_scope(roots, before_read=checkpoint)
                    checkpoint()
                if prior is not None:
                    return prior
                grant["expires_at"] = expiry.isoformat() if expiry else None
            elif deadline is not None and expiry is not None:
                expiry = min(expiry, deadline)
                grant["expires_at"] = expiry.isoformat()
            grant.update(scope="etf_research_grant_v2", preference=intent)
            grant_expiry(grant)
            checkpoint()
        key = digest(grant)
        # Unique issuance time keeps a new approval separate from a revoked grant.
        if (base / key).exists():
            raise ResearchBuildError("ETF research grant was already issued")
        _save(base, key, {"grant": grant, "revoked": False})
    return {**grant, "status": "recorded", "grant_id": key}


def revoke(roots, key):
    workspace = _workspace(roots)
    base = _directory(roots)
    with legacy_v1.writer_lock(base), workspace_state_lock(roots):
        if _workspace(roots) != workspace:
            raise ResearchBuildError("ETF research owner changed")
        record = _read(base, key)
        reference = record["grant"]["workspace_ref"]
        if not _portfolio_owner(roots, record["grant"], workspace):
            try:
                previous_owner = previous_revocation_owner(roots, reference)
            except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                raise ResearchBuildError(
                    "Previous ETF research authority remains unusable; revocation was not confirmed. "
                    "Keep the original setup snapshots. A missing binding from an older "
                    "upgrade cannot be backfilled."
                ) from None
            if not previous_owner:
                raise ResearchBuildError("ETF research grant belongs to another workspace")
        _save(base, key, {**record, "revoked": True})
    return {"status": "completed", "scope": "etf_research_grant_revocation",
            "data_kind": record["grant"]["data_kind"], "grant_id": key}
