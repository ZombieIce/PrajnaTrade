"""Explicit operator intake of dividend evidence. Discovery reads an immutable scoped summary, never fetches."""

import base64
import json
from datetime import datetime
from functools import partial
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

from prajna_core.adapters import legacy_v1
from prajna_core.adapters.sina_fund_income import acquire_income, source_urls
from prajna_core.contracts.schema import digest, session, sha256_text
from prajna_core.data.etf_income_research import SCOPE, compile_asset, select_basket
from prajna_core.data.etf_income_store import IncomeScopeError as IncomeScopeError
from prajna_core.data.etf_income_store import income_store
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.workspace.setup import owner_workspace_reference

_SCHEMA = "personal-etf-income-v1"


def register(commands, single):
    parser = commands.add_parser("etf-income", allow_abbrev=False,
                                 help="Prepare a scoped personal Discovery distribution-evidence version")
    parser.add_argument("--workspace", action=single)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--packet", type=Path, action=single,
                        help="Explicit operator packet (outside the workspace); never a general data directory")
    target.add_argument("--dataset", action=single, help="Prepare income for a verified named Discovery dataset")
    parser.add_argument("--sha256", action=single)
    parser.add_argument("--fetch-sina", action="store_true", help="Fetch two public distribution sources per named ETF")
    parser.add_argument("--score-start", action=single, help="Named dataset scoring start; requires --score-end")
    parser.add_argument("--score-end", action=single, help="Named dataset scoring end; requires --score-start")


def _scope(roots, symbols, first, last, kind):
    validate_market_roots(roots)
    return {"schema": _SCHEMA, "scope": SCOPE, "data_kind": kind, "owner": owner_workspace_reference(roots),
            "symbols": sorted(symbols), "from": first, "through": last}


def _capture(item, key):
    return base64.b64decode(item[key], validate=True)


def _verify_attachment(documents, key):
    raw = base64.b64decode(documents[key], validate=True) if key in documents else b""
    if not raw or sha256(raw).hexdigest() != key:
        raise ValueError("issuer_document_bytes_not_verified")


def prepare(roots, args):
    bounds = (getattr(args, "score_start", None), getattr(args, "score_end", None))
    if dataset := getattr(args, "dataset", None):
        if args.packet is not None or args.sha256 is not None or args.fetch_sina or (any(bounds) and not all(bounds)):
            raise IncomeScopeError("Named preparation does not accept packet, digest or fetch options; supply both scoring bounds")
        from prajna_core.data.etf_named_income import prepare_named

        return prepare_named(roots, dataset, score_start=bounds[0], score_end=bounds[1])
    if args.packet is None or args.sha256 is None or any(bounds):
        raise ValueError("Explicit income preparation requires packet and digest, not named scoring options")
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
    with income_store(roots, scope, write=True):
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
    with income_store(roots, scope, write=True) as store:
        key = store.publish(snapshot)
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
        with income_store(roots, scope) as store:
            try:
                snapshot = store.read(version)
            except IncomeScopeError as exc:
                raise ValueError("Income version differs from the selected personal Discovery scope") from exc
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
