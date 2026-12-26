"""Data-only exact daily raw preparation operator commands (no Shadow authority)."""

from prajna_core.contracts.acquisition import AcquisitionRejected
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.workspace.roots import resolve_workspace

from . import etf_delayed_raw_daily as raw
from .etf_delayed_raw_provider import MEMBERS, RealRawProviderUnavailable


def register(commands, single):
    command = commands.add_parser("etf-raw-daily", allow_abbrev=False,
                                  help="Prepare one explicitly authorized settled ETF day; never enable B tracking")
    actions = command.add_subparsers(dest="raw_action", required=True)
    for action in ("preview", "authorize", "execute", "readback", "revoke"):
        parser = actions.add_parser(action, allow_abbrev=False)
        parser.add_argument("--workspace", required=True, action=single)
        parser.add_argument("--day", required=True, action=single)
        parser.add_argument("--symbols", nargs="+", required=True, action=single)
        if action != "preview":
            parser.add_argument("--authorization-id", required=True, action=single)
        if action == "authorize":
            for field in ("approved-by", "expires-at", "confirm-plan-id"):
                parser.add_argument("--" + field, required=True, action=single)
        if action == "revoke":
            parser.add_argument("--confirm", required=True, action="store_true")


def _preview_metadata(report):
    fields = ("status", "data_kind", "plan", "plan_id", "estimate", "raw_scope_digest",
              "actual_forward", "b_ready", "permission_verified")
    return {key: report[key] for key in fields}


def _grant_metadata(grant):
    fields = ("purpose", "data_kind", "authorization_id", "approved_at", "expires_at", "raw_scope_digest")
    return {"status": "authorized", **{key: grant[key] for key in fields}, "grant_digest": digest(grant),
            "actual_forward": False, "b_ready": False}


def _receipt_metadata(receipt):
    fields = ("data_kind", "purpose", "day", "symbols", "plan_id", "receipt_digest", "raw_scope_digest",
              "raw_status", "incomplete_members", "b_ready", "b_missing", "actual_forward",
              "formal_validation_eligible", "shadow_eligible", "request_count", "request_count_basis",
              "request_started_at", "received_at", "first_verified_readback_at", "current_verified_readback_at",
              "clock_basis", "per_symbol_query_times", "reused", "new_upstream_requests")
    return {"status": receipt["raw_status"], **{key: receipt[key] for key in fields},
            "capture_sha256": receipt["capture"]["sha256"], "normalized_sha256": receipt["normalized"]["sha256"]}


def dispatch(args):
    """Return operator-safe metadata only; no source body, physical pin or private path."""
    action = args.raw_action
    try:
        if len(args.symbols) != len(MEMBERS) or set(args.symbols) != set(MEMBERS):
            raise ValueError("Expected exact original 12 ETF members")
        roots = resolve_workspace(args.workspace)
        options = {"day": args.day, "symbols": list(MEMBERS)}
        if action == "preview":
            result = _preview_metadata(raw.preview_delayed_raw_daily(roots, **options))
        elif action == "authorize":
            result = _grant_metadata(raw.authorize_delayed_raw_daily(
                roots, **options, authorization_id=args.authorization_id, approved_by=args.approved_by,
                expires_at=args.expires_at, confirm_plan_id=args.confirm_plan_id))
        elif action in ("execute", "readback"):
            result = _receipt_metadata(raw.update_delayed_raw_daily(
                roots, **options, authorization_id=args.authorization_id, read_only=action == "readback"))
        else:
            result = raw.revoke_delayed_raw_daily(roots, **options, authorization_id=args.authorization_id, confirm=args.confirm)
    except (raw.RawDailyUnavailable, RealRawProviderUnavailable, AcquisitionRejected):
        print(canonical_json({"status": "hold", "stage": action, "actual_forward": False, "b_ready": False,
                              "error": "Current independent provider permission, complete receipt or verified transfer unavailable"}))
        return 3
    except (ValueError, KeyError, TypeError, OSError, RuntimeError, ArithmeticError):
        print(canonical_json({"status": "error", "stage": action, "actual_forward": False, "b_ready": False,
                              "error": "Check the exact day, member scope, owner, plan and current authorization"}))
        return 2
    print(canonical_json(result))
    return 3 if result["status"] == "partial" else 0
