"""Owner-local authority; market receipts and Build/cache IDs are not grants."""

import json
import re
from contextlib import contextmanager
from datetime import UTC, datetime

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.daily_builds import daily_fields, daily_selection
from prajna_core.data.daily_package import package_instant
from prajna_core.data.etf_evidence_refs import evidence_deadline, require_current_evidence
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.standard_selection import selected_etf_symbols
from prajna_core.workspace.setup import (
    owner_workspace_reference,
    previous_portfolio_owners,
    previous_revocation_owner,
    workspace_state_lock,
)
from prajna_core.workspace.storage import validate_private_directory
from prajna_core.workspace.upgrade import safe_directory

PORTFOLIO_DISCOVERY_FIELDS = ("etf_close", "etf_open", "suspended")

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
    if (record.keys() != {"grant", "revoked"} or type(record["revoked"]) is not bool or digest(grant) != key
            or grant.keys() != {"scope", "data_kind", "purpose", "allow_l3", "archive_reference", "version_id",
                                "workspace_ref", "issued_at", "expires_at", "selection"}
            or grant["scope"] != "etf_research_grant_v1"):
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
    return owner == workspace or (_portfolio_scope(grant) and owner in previous_portfolio_owners(roots))


def permitted(roots, key, *, source_deadline=None, consumer_deadline=None, portfolio=False):
    """Use one instant for owner, source, and any narrower delegated expiry."""
    workspace = _workspace(roots)
    record = _read(_directory(roots), key)
    grant = record["grant"]
    if not portfolio or not _portfolio_owner(roots, grant, workspace):
        _owner(record, workspace)
    now = datetime.now(UTC)
    expiry = grant_expiry(grant)
    if record["revoked"] or (expiry is not None and now >= expiry):
        raise ResearchBuildError("ETF research grant expired or revoked")
    require_current_evidence(source_deadline, now)
    if consumer_deadline is not None and now >= consumer_deadline:
        raise ResearchBuildError("Expired dependent ETF grant")
    return grant


def require_saved_report_grant(roots, key, owner, *, source_deadline=None):
    """Check original custody/revocation for a saved report, without authorizing market data."""
    current = _workspace(roots)
    if current != owner and not previous_revocation_owner(roots, owner):
        raise ResearchBuildError("Cannot verify original ETF report workspace lineage")
    record = _read(_directory(roots), key)
    _owner(record, owner)
    expiry = grant_expiry(record["grant"])
    now = datetime.now(UTC)
    if record["revoked"] or (expiry is not None and now >= expiry):
        raise ResearchBuildError("ETF research grant expired or revoked")
    require_current_evidence(source_deadline, now)
    return record["grant"]


def discovery_grants(roots, fields, *, symbols=None, key=None):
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
            matches = (selection["fields"] == sorted(fields)
                       and (basket is None or selection["symbols"] == basket))
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            damaged = True
            continue
        if (not record["revoked"] and (expiry is None or datetime.now(UTC) < expiry)
                and grant["purpose"] == "historical_discovery"
                and matches
                and _portfolio_owner(roots, grant, owner)):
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
    if any(original[k] != current[k] for k in current.keys() - {"workspace_ref", "issued_at", "expires_at"}):
        raise ResearchBuildError("ETF grant renewal does not match the exact original authority")


def record_grant(roots, args, inspect):
    workspace = _workspace(roots)
    aim = args.research_purpose
    ongoing = getattr(args, "confirm_source_until_revoked", False) is True
    expiry = None if ongoing else package_instant(args.expires_at, "grant expiry")
    now = datetime.now(UTC)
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
    selection = daily_selection({"universe": {"symbols": plan["etf_symbols"]}, "fields": fields,
                                 "interval": plan["interval"], "as_of": ceiling.isoformat()},
                                symbols=requested["universe"]["symbols"], **requested["interval"], fields=fields)
    grant = {
        "scope": "etf_research_grant_v1", "data_kind": plan["data_kind"], "purpose": aim, "allow_l3": args.allow_l3,
        "archive_reference": plan["archive_reference"], "version_id": version, "workspace_ref": workspace,
        "issued_at": now.isoformat(), "expires_at": expiry.isoformat() if expiry else None, "selection": selection,
    }
    _check_use(grant)
    grant_expiry(grant)
    key = digest(grant)
    base = _directory(roots, create=True)
    with legacy_v1.writer_lock(base):
        checkpoint()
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
