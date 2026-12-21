"""Explicit operator intake of dividend evidence. Discovery reads an immutable scoped summary, never fetches."""

import base64
import fcntl
import json
import os
import re
import stat
from contextlib import contextmanager
from datetime import datetime
from functools import partial
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from prajna_core.adapters import legacy_v1
from prajna_core.adapters.sina_fund_income import acquire_income, source_urls
from prajna_core.contracts.schema import canonical_json, digest, session, sha256_text
from prajna_core.data.etf_income_research import SCOPE, compile_asset, select_basket
from prajna_core.data.local_evidence import read_local_packet, read_local_packet_at
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.workspace.setup import owner_workspace_reference
from prajna_core.workspace.storage import open_existing_directory

_SCHEMA = "personal-etf-income-v1"


class IncomeScopeError(ValueError):
    """Operator-safe diagnostic; never disclose another scope or its files."""


def register(commands, single):
    parser = commands.add_parser("etf-income", allow_abbrev=False,
                                 help="Prepare a scoped personal Discovery distribution-evidence version")
    parser.add_argument("--workspace", action=single)
    parser.add_argument("--packet", required=True, type=Path, action=single,
                        help="Explicit operator packet (outside the workspace); never a general data directory")
    parser.add_argument("--sha256", required=True, action=single)
    parser.add_argument("--fetch-sina", action="store_true", help="Fetch two public distribution sources per named ETF")


def _scope(roots, symbols, first, last, kind):
    validate_market_roots(roots)
    return {"schema": _SCHEMA, "scope": SCOPE, "data_kind": kind, "owner": owner_workspace_reference(roots),
            "symbols": sorted(symbols), "from": first, "through": last}


def _require_private(fd):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("Expected owner-only PrajnaData trusted storage; check prajna-setup verify")


def _private_child(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        _require_private(fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _mkdir(parent, name):
    try:
        os.mkdir(name, mode=0o700, dir_fd=parent)
    except FileExistsError:
        pass


@contextmanager
def _directory(roots, scope, *, create=False):
    """Pin trusted_store and its private descendants, including the final publication parent."""
    fd = open_existing_directory(roots.data)
    try:
        _require_private(fd)
        for name in ("trusted_store", "etf-income-research", digest(scope)):
            if create and name != "trusted_store":
                _mkdir(fd, name)
            child = _private_child(fd, name)
            try:
                if create:
                    # Ensure each child entry is durable under the actual parent.
                    # Retry must repeat the barrier even if the entry now exists.
                    os.fsync(fd)
            except BaseException:
                os.close(child)
                raise
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _snapshot_lock(parent, *, write=False):
    # As with the workspace state lock, serialize on the already validated
    # directory inode. No separately created lock file can race first intake.
    fcntl.flock(parent, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
    try:
        yield
    finally:
        fcntl.flock(parent, fcntl.LOCK_UN)


def _ready_snapshot(slot):
    markers = [name for name in os.listdir(slot) if name.startswith(".ready-")]
    if not markers:
        return None
    if len(markers) != 1 or not re.fullmatch(r"\.ready-[a-f0-9]{32}", markers[0]):
        raise ValueError("Invalid ETF income snapshot readiness")
    ready = _private_child(slot, markers[0])
    try:
        if os.listdir(ready):
            raise ValueError("Invalid ETF income snapshot readiness")
    finally:
        os.close(ready)
    generation = _private_child(slot, ".generation-" + markers[0].removeprefix(".ready-"))
    try:
        return read_local_packet_at(generation, "snapshot.json", "ETF research income", private=True)
    finally:
        os.close(generation)


def _publish_snapshot(parent, key, snapshot):
    """Write an unlinked generation, then atomically publish an exclusive ready witness."""
    _mkdir(parent, key)
    slot = _private_child(parent, key)
    try:
        os.fsync(parent)
        existing = _ready_snapshot(slot)
        if existing is None:
            generation_id = uuid4().hex
            name = ".generation-" + generation_id
            os.mkdir(name, mode=0o700, dir_fd=slot)
            generation = _private_child(slot, name)
            try:
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                fd = os.open("snapshot.json", flags, 0o600, dir_fd=generation)
                with os.fdopen(fd, "wb") as f:
                    f.write(snapshot)
                    f.flush()
                    os.fsync(f.fileno())
                os.fsync(generation)
            finally:
                os.close(generation)
            os.fsync(slot)
            # The immutable slot is reserved by digest. Its scoped lock
            # serializes cooperative writers. Without a ready witness, a
            # stopped generation is invisible; a retry may publish a new one.
            os.mkdir(".ready-" + generation_id, mode=0o700, dir_fd=slot)
            existing = _ready_snapshot(slot)
        os.fsync(slot)
        if existing != snapshot:
            raise ValueError("Conflicting income evidence snapshot")
    finally:
        os.close(slot)


def _read_snapshot(parent, version):
    slot = _private_child(parent, version)
    try:
        ready = _ready_snapshot(slot)
        if ready is None:
            raise ValueError("ETF income snapshot publication not complete")
        try:
            # A previous writer can stop after creating the witness but
            # before its final sync. A reader must finish that barrier on the
            # same directory inode before exposing the immutable version.
            os.fsync(slot)
        except OSError:
            raise ValueError("ETF income snapshot readiness could not be synchronized") from None
        return json.loads(ready)
    finally:
        os.close(slot)


def _capture(item, key):
    return base64.b64decode(item[key], validate=True)


def _verify_attachment(documents, key):
    raw = base64.b64decode(documents[key], validate=True) if key in documents else b""
    if not raw or sha256(raw).hexdigest() != key:
        raise ValueError("issuer_document_bytes_not_verified")


def prepare(roots, args):
    from prajna_core.workspace.roots import contains_root

    original = args.packet.absolute()
    if any(contains_root(root, original) for root in (roots.root, roots.data, roots.strategies)):
        raise ValueError("Supply an external operator evidence packet, not a protected workspace object")
    raw = read_local_packet(original, "ETF income input", limit=16 * 1024 * 1024)
    if sha256(raw).hexdigest() != sha256_text(args.sha256, "income source packet"):
        raise ValueError("ETF income packet digest mismatch")
    packet = json.loads(raw)
    kind, collected = packet["data_kind"], session(packet["collected_on"], "source acquisition")
    first, last = (session(packet[key], "income scope") for key in ("from", "through"))
    assets = packet["assets"]
    if (args.fetch_sina and legacy_v1.provider_test_url() or packet["schema"] != _SCHEMA or kind not in ("synthetic", "real") or not first <= last <= collected
            or not isinstance(assets, dict) or not 1 <= len(assets) <= 16
            or (args.fetch_sina and kind != "real") or (kind == "real" and (
                packet.get("permission") != "personal_local_distribution_research"
                or collected > datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()
                or (not args.fetch_sina and packet.get("capture_rights") != "local_private_replay_allowed")))):
        raise ValueError("Invalid income source kind, dates, scope or personal-use permission")
    scope = _scope(roots, assets, first, last, kind)
    for sym, item in assets.items():
        source_urls(sym, item["exchange"])
        reuse = item.get("reuse_reviewed_zero_segment", False)
        if type(reuse) is not bool or reuse and (kind != "real" or args.fetch_sina):
            raise ValueError("Reviewed zero coverage may only supplement a licensed real offline evidence packet")
        if args.fetch_sina and ("capture" in item or collected != datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()):
            raise ValueError("A live request needs today's acquisition date and no supplied capture")
    # Reject an unsafe destination before any explicit online transport.
    with _directory(roots, scope, create=True):
        pass
    verify_document = partial(_verify_attachment, packet["documents"])
    results = {}
    for sym, item in sorted(assets.items()):
        try:
            if args.fetch_sina:
                captured = acquire_income(sym, item["exchange"], partial(legacy_v1.fetch_provider_response, max_retries=1))
            else:
                captured = {key: _capture(item["capture"], key) for key in ("history", "hfq")}
        except (ValueError, KeyError, OSError, RuntimeError):
            captured = {}  # A missing response can never establish zero.
        result = compile_asset(sym, first, last, collected, {k: v for k, v in item.items() if k != "capture"}, captured,
                               reuse_reviewed_zero=item.get("reuse_reviewed_zero_segment", False),
                               verify_document=verify_document)
        if args.fetch_sina:
            # This command never persists remote originals or re-fetches to prove old bytes.
            # A hash is traceable, not replayable evidence, and cannot drive an income ledger.
            result = {**result, "status": "incomplete", "notices": [],
                      "reasons": [*result["reasons"], "online_originals_not_retained"],
                      "source_replay": "not_available", "period_checks": []}
        else:
            result["source_replay"] = "externally_retained_operator_packet_required"
        results[sym] = result
    snapshot = {"scope": scope, "assets": results, "attested_packet_sha256": args.sha256,
                "report_interpretation": "operator_attested_documents_not_automatic_pdf_extraction"}
    key = digest(snapshot)
    with _directory(roots, scope, create=True) as parent, _snapshot_lock(parent, write=True):
        _publish_snapshot(parent, key, canonical_json(snapshot).encode("ascii"))
    return {"status": "recorded", "income_version": key, "scope": SCOPE, "data_kind": kind,
            "tier": "personal_research_only", "from": first, "through": last,
            "coverage": {s: {k: r[k] for k in ("status", "reasons", "source_replay")}
                         for s, r in results.items()}}


def load_income(roots, symbols, days, kind, key):
    if key is None:
        return select_basket({}, symbols, days, kind, None)
    # Choose the authorized scope *before* opening even the summarized asset data.
    scope = _scope(roots, symbols, days[0], days[-1], kind)
    version = sha256_text(key, "income version")
    try:
        with _directory(roots, scope) as parent, _snapshot_lock(parent):
            snapshot = _read_snapshot(parent, version)
    except FileNotFoundError:
        raise IncomeScopeError("No verified income version for this basket and interval. Use its actual warmup "
                               "start through scoring end to prepare personal research evidence.") from None
    except OSError:
        raise ValueError("No private income snapshot for the selected Discovery scope") from None
    if (digest(snapshot) != version or snapshot["scope"] != scope or set(snapshot["assets"]) != set(symbols)):
        raise ValueError("Income version differs from the selected personal Discovery scope")
    return select_basket(snapshot["assets"], symbols, days, kind, version)


def resolve_income(roots, mode, version, symbols, days, kind):
    """Resolve the operator's chosen evidence independently of the Discovery entry point."""
    if mode == "research":
        return load_income(roots, symbols, days, kind, version)
    if version is not None:
        raise ValueError("--income-version is only valid with --dividends research")
    if mode == "reviewed":
        from prajna_core.data.etf_income import reviewed_income

        return reviewed_income(symbols, days)
    if mode is not None:
        raise ValueError("Unknown ETF distribution evidence tier")
    return None
