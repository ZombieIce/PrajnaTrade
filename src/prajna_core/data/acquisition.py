"""Operator-only, bounded single-source plans. Never a Discovery or strategy route."""

import re
from argparse import Namespace
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path

from prajna_core.adapters import legacy_v1
from prajna_core.adapters.baostock_collector import (
    ETF_ATTEMPT_SECONDS,
    MAIN_BOARD_COMMAND_SECONDS,
    collect_sdk,
)
from prajna_core.adapters.baostock_daily import COLUMNS, confirmed_closure, normalize_sdk
from prajna_core.contracts.acquisition import AcquisitionIssue, AcquisitionRejected
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.daily_package import (
    DailyValidationError,
    check_local_origin,
    daily_units,
    recorded_precision_policy,
    transient_daily_rows,
)
from prajna_core.data.etf_field_evidence import (
    PERSONAL_ARCHIVE,
    field_contract,
    personal_field_cells,
    personal_field_scope,
    personal_metadata,
    readback_observation,
)
from prajna_core.data.etf_personal_fixture import fixture_capture, fixture_plan_recipe
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.market_versions import (
    acquired_version,
    acquired_version_id,
    acquisition_request,
    archive_pack_receipt,
    archived_pack,
    import_pack,
    personal_etf_inventory,
    precision_successor_manifests,
    read_daily_version_header,
    read_market_version,
    reject_etf_precision_outside_history,
    source_assurance,
    version_report,
)
from prajna_core.data.minimal_etf import minimal_etf, transient_etf_gaps
from prajna_core.workspace.roots import contains_root


def add_options(command, once, *, selected_etfs_only=False):
    command.allow_abbrev = False
    for name in ("--start", "--end"):
        command.add_argument(name, action=once, required=not selected_etfs_only,
                             help="Inclusive Shanghai date (required for acquisition)")
    if selected_etfs_only:
        command.set_defaults(asset="etf", profile="minimal", market=None, include_etf_gaps=True)
        command.add_argument("--no-retry", action="store_true",
                             help="At most one source attempt (live --preview or --execute only)")
        command.add_argument("--symbol", action="append", dest="symbols", metavar="SYMBOL", required=True,
                             help="ETF code; repeat for each fund")
    else:
        command.add_argument("--asset", action=once, choices=("stock", "etf"), required=True)
        command.add_argument(
            "--profile", action=once, choices=("minimal", "standard", "full"), required=True
        )
        scope = command.add_mutually_exclusive_group(required=True)
        scope.add_argument("--symbols", nargs="+", action=once)
        scope.add_argument("--market", choices=("cn_main_board",), action=once)
    command.add_argument(
        "--synthetic-sdk", type=Path, action=once, help="Invented local result sets only"
    )
    command.add_argument("--synthetic-sha256", action=once, help="Synthetic-only fixture digest")
    command.add_argument(
        "--archive-reference", action=once, help="Verified non-secret data license ID"
    )
    command.add_argument(
        "--confirm-private-archive",
        action=once,
        help="Plan ID covering SDK and normalized archives",
    )
    mode = command.add_mutually_exclusive_group(required=True)
    for action, description in (
        ("preview", "Estimate scope without requesting data"),
        ("execute", "Collect the selected scope; no retention without an archive grant"),
        ("offline", "Verify and reuse only an exact authorized acquisition"),
        ("check-isolation", "Probe the source sandbox on loopback, without a provider request"),
    ):
        mode.add_argument("--" + action, dest="mode", action="store_const", const=action, help=description)
    return mode


def acquire_selected_etfs(roots, args, *, shared_budget=None):
    """Run the same source plan, then consume only its exact verified publication."""
    if any(v is not None for v in (args.source, args.license_reference, args.expect_data_kind, args.sha256)):
        raise AcquisitionRejected(AcquisitionIssue.PLAN_REJECTED)
    report = acquire_daily(roots, args, shared_budget=shared_budget)
    if args.mode == "check-isolation":
        return report
    if report["status"] == "recorded":
        pinned = minimal_etf(roots.data, args.symbols, None, None, report["version_id"])
        return {**report, **pinned}
    return {**report, "scope": "minimal_etf"}


def _code(symbol):
    if not symbol.isascii():
        raise ValueError("Expected ASCII ETF codes")
    exchange = "SSE" if symbol.startswith("5") else "SZSE"
    code = legacy_v1.stock_code(exchange, symbol, etf=True)
    return code[:2] + "." + code[2:]


def _plan(args):
    interval = DateRange(args.start, args.end)
    end = date.fromisoformat(interval.end)
    width = (end - date.fromisoformat(interval.start)).days + 1
    if end >= datetime.now(legacy_v1.CN_TZ).date():
        raise ValueError("Select history through yesterday, not an unsettled or future day")
    funds = args.asset == "etf"
    if funds:
        if (
            not args.symbols
            or not 1 <= len(set(args.symbols)) == len(args.symbols) <= 16
            or width > 366
        ):
            raise ValueError("Select 1-16 distinct ETFs and at most 366 calendar dates")
    elif not args.market or args.profile == "minimal" or width > 5:
        raise ValueError("Select cn_main_board, standard/full, at most five calendar dates")
    codes = sorted(map(_code, args.symbols or ()))
    fixture = args.synthetic_sha256
    no_retry = getattr(args, "no_retry", False)
    if no_retry and (
        not funds or args.profile != "minimal" or fixture is not None
        or args.mode not in ("preview", "execute")
    ):
        raise ValueError("--no-retry is only valid on a live Minimal ETF preview or execution")
    if fixture is not None:
        sha256_text(fixture, "synthetic capture")
    if args.synthetic_sdk is not None and (not fixture or args.mode != "execute"):
        raise ValueError("--synthetic-sdk requires --execute and --synthetic-sha256")
    plan = {
        "source": "synthetic-baostock-sdk" if fixture else "baostock-public-daily",
        "data_kind": "synthetic" if fixture else "real",
        "fixture_sha256": fixture,
        "archive_scope": "private_research_and_archive",
        "policy": "sdk-result-and-daily-private-v1",
        "clock": "actual_receipt_only",
        "frequency": "1d",
        "columns": {k: COLUMNS[k] for k in ("calendar", "directory", args.asset)},
        "endpoint": "local_invented" if fixture else "public-api.baostock.com:10030",
        "adapter": "baostock-sdk-0.9.4-v1",
        "asset": args.asset,
        "profile": args.profile,
        "market": args.market,
        "codes": codes,
        "interval": interval.to_json(),
        "upstream": "exact_etfs" if funds else "all_security_directory_and_daily_all_a",
        "units": daily_units({args.asset}),
        "price_basis": "unadjusted",
        "scope": "daily_shard_only",
        "timezone": "Asia/Shanghai",
    }
    return {
        "scope": "daily_acquisition",
        "data_kind": plan["data_kind"],
        "status": "planned",
        "plan": plan,
        "plan_id": digest(plan),
        "retention": "none",
        "requests": 0,
        "estimate": {
            "queries": 1 + 2 * len(codes) if funds else 2 + width,
            "max_pages_per_attempt": 1 + 2 * len(codes) if funds else 17 + width,
            "capture_bytes_limit": 32 * 1024 * 1024,
            # Execution budget, not data scope or archival authority.
            "attempt_limit": 1 if no_retry else 2,
            **(
                {"seconds_per_attempt": ETF_ATTEMPT_SECONDS}
                if funds
                else {"command_budget_seconds": MAIN_BOARD_COMMAND_SECONDS}
            ),
        },
        "formal_validation_eligible": False,
    }


def _fixture(roots, args, plan):
    if getattr(args, "bundled_personal_etf_fixture", False):
        recipe = fixture_plan_recipe(plan)
        if args.synthetic_sdk is not None or recipe is None:
            raise ValueError("Expected the exact bundled personal ETF fixture")
        return fixture_capture(**plan["interval"], recipe=recipe, symbols=tuple(code[3:] for code in plan["codes"]))
    if args.synthetic_sdk is None:
        raise ValueError("Missing synthetic fixture")
    protected = (
        roots.data,
        roots.strategies,
        roots.environment,
        roots.state_path.parent,
        roots.root / "PrajnaUniverse",
    )
    if any(contains_root(root, args.synthetic_sdk) for root in protected):
        raise ValueError("Keep synthetic input outside managed assets")
    raw = read_local_packet(args.synthetic_sdk, "synthetic SDK capture")
    if sha256(raw).hexdigest() != plan["fixture_sha256"]:
        raise ValueError("Synthetic digest mismatch")
    return raw


def plan_archive_permission(report, args):
    """Validate the exact native plan's independently checked grant before acquisition."""
    reference = args.archive_reference
    if reference is None and args.confirm_private_archive is None:
        return None
    if (
        args.mode == "preview"
        or args.confirm_private_archive != report["plan_id"]
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", reference or "")
    ):
        raise ValueError("Confirm the exact plan ID and its independent license reference")
    if (report["data_kind"] == "synthetic") != (reference.casefold() == "fixture-v1"):
        raise ValueError("Synthetic and real archive rights are separate")
    plan = report["plan"]
    license_info = {"reference": reference, "scope": plan["archive_scope"]}
    check_local_origin(
        {
            "source": plan["source"],
            "license": license_info,
            "data_kind": report["data_kind"],
            "collected_at": datetime.now(legacy_v1.CN_TZ).isoformat(),
        },
        plan["source"],
        reference,
        report["data_kind"],
    )
    return license_info


def _checked(issue, check, *args, **kwargs):
    try:
        return check(*args, **kwargs)
    except AcquisitionRejected:
        raise
    except ValueError:
        raise AcquisitionRejected(issue) from None


def _inspect(plan, raw, collected, *, successful_requests=None, board_range=None, personal=False, precision=False):
    try:
        return normalize_sdk(plan, raw, collected, successful_requests=successful_requests, board_range=board_range,
                             **({"personal": True} if personal else {}), **({"precision": precision} if precision else {}))
    except AcquisitionRejected:
        raise
    except ValueError as error:
        if personal and isinstance(error, DailyValidationError):
            raise AcquisitionRejected(error.issue) from None
        raise AcquisitionRejected(AcquisitionIssue.NORMALIZATION_REJECTED) from None
    except Exception as error:
        if plan["asset"] == "stock":
            raise AcquisitionRejected(AcquisitionIssue.UNKNOWN) from None
        if isinstance(error, (KeyError, TypeError, RecursionError, OverflowError)):
            raise AcquisitionRejected(AcquisitionIssue.NORMALIZATION_REJECTED) from None
        raise


def _archive_failure(report):
    # Do not claim custody if publication, readback or the final receipt failed.
    return {**report, "status": "partial", "reason": AcquisitionIssue.ARCHIVE_REJECTED.value,
            "etf_failure_stage": "archive"}


def acquire_daily(roots, args, *, board_range=None, shared_budget=None, personal_history=False, batch=None):
    """A producer for exactly one daily shard; only trusted callers share a source budget."""
    return _acquire_daily(roots, args, write_receipt=True, board_range=board_range, shared_budget=shared_budget,
                          personal_history=personal_history, batch=batch)


def read_acquired_daily(roots, args, *, board_range=None):
    """Recheck one exact archived handoff without fetching or writing a receipt."""
    if args.mode != "offline":
        raise AcquisitionRejected(AcquisitionIssue.PLAN_REJECTED)
    return _acquire_daily(roots, args, write_receipt=False, board_range=board_range)


def read_minimal_etf_handoff(roots, version, *, expected_plan_id=None, expected_retention=None):
    """Replay an exact Minimal acquisition, not a local or lookalike price version."""
    manifest = read_daily_version_header(roots.data, version)
    try:
        handoff = manifest["acquisition"]
        plan = handoff["plan"]
        reject_etf_precision_outside_history(manifest)
        if (manifest["schema"] != "cn-daily-v1" or manifest["units"] != daily_units({"etf"})
                or plan["asset"] != "etf" or plan["profile"] != "minimal"
                or plan["upstream"] != "exact_etfs" or plan["market"] is not None):
            raise ValueError("Expected an approved Minimal ETF acquisition")
        if ((expected_plan_id is not None and handoff["plan_id"] != expected_plan_id)
                or (expected_retention is not None and manifest["license"] != expected_retention)):
            raise ValueError("Minimal ETF acquisition is outside the requested source plan or grant")
        args = Namespace(
            asset="etf", profile="minimal", market=None, mode="offline", synthetic_sdk=None,
            symbols=[code.split(".", 1)[1] for code in plan["codes"]],
            start=plan["interval"]["start"], end=plan["interval"]["end"],
            synthetic_sha256=plan["fixture_sha256"], archive_reference=manifest["license"]["reference"],
            confirm_private_archive=handoff["plan_id"],
        )
        verified = read_acquired_daily(roots, args)
        if verified.get("version_id") != version or verified.get("plan") != plan:
            raise ValueError("Cannot verify the exact Minimal ETF acquisition")
        return verified
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise ValueError("Expected an approved Minimal ETF acquisition") from exc


def _personal_cells(candidate, coverage, capture):
    rows = transient_daily_rows(candidate, precision_warnings=coverage.get("precision_warnings", ()))
    return personal_field_cells(rows, candidate, capture, coverage.get("quarantined", ()))


def _normalized_input(report, license_info, request_id, raw, candidate, coverage, *, precision_origin=None):
    plan = report["plan"]
    candidate.update(source=plan["source"], data_kind=plan["data_kind"], license=license_info)
    check_local_origin(candidate, plan["source"], license_info["reference"], plan["data_kind"])
    normalized = canonical_json(candidate).encode("ascii")
    fingerprint = sha256(normalized).hexdigest()
    binding = {
        "plan": plan,
        "request_id": request_id,
        "plan_id": report["plan_id"],
        "capture_bytes": len(raw),
        "capture_sha256": sha256(raw).hexdigest(),
        "coverage": coverage,
        "normalized_bytes": len(normalized),
    }
    if precision_origin is not None:
        binding.update(precision_replay_of=precision_origin["version_id"],
                       precision_parent_receipt=precision_origin["receipt_id"])
    if personal_field_scope(plan, license_info["reference"]):
        cells = _personal_cells(candidate, coverage, binding["capture_sha256"])
        binding["coverage"] = {**coverage, "personal_daily": personal_metadata(candidate, cells)}
    return normalized, fingerprint, binding


def verify_minimal_capture(data_root, manifest):
    """Authenticate the package from the permitted SDK capture; return its optional synthetic field facts."""
    bound = manifest["acquisition"]
    raw = archived_pack(data_root, bound["capture_sha256"])
    if not raw or len(raw) != bound["capture_bytes"]:
        raise AcquisitionRejected(AcquisitionIssue.ARCHIVE_REJECTED)
    personal = personal_field_scope(bound["plan"], manifest["license"]["reference"])
    if personal:
        from prajna_core.data.etf_history_components import verify_components

        verify_components(data_root, bound["plan"], raw)
    candidate, coverage, _, cells = _inspect(
        bound["plan"], raw, manifest["collected_at"], personal=personal,
        precision=recorded_precision_policy(bound["coverage"].get("precision_warnings")),
    )
    _, fingerprint, expected = _normalized_input(
        bound, manifest["license"], bound["request_id"], raw, candidate, coverage,
        precision_origin={"version_id": bound["precision_replay_of"], "receipt_id": bound["precision_parent_receipt"]}
        if "precision_replay_of" in bound else None,
    )
    if digest(expected) != digest(bound) or fingerprint != manifest["package_sha256"]:
        raise AcquisitionRejected(AcquisitionIssue.ARCHIVE_REJECTED)
    return _personal_cells(candidate, coverage, bound["capture_sha256"]) if personal else cells


def replay_etf_precision(roots, origin, *, preflight_only=False, successor_manifests=None):
    """Check exact existing custody; only the write pass may re-normalize a new shard."""
    predecessor = origin["version_id"]
    source = read_daily_version_header(roots.data, predecessor)
    binding = source["acquisition"]
    plan, license_info = binding["plan"], source["license"]
    if (not personal_field_scope(plan, license_info["reference"]) or len(plan["codes"]) != 1
            or "precision_replay_of" in binding or not binding["coverage"].get("quarantined")):
        return None
    request_id = acquisition_request(plan, license_info, predecessor)
    version_id = acquired_version_id(roots.data, request_id)
    if successor_manifests is None:
        successor_manifests = precision_successor_manifests(roots.data, {predecessor})
    if successor_manifests.get(predecessor) != version_id:
        raise ValueError("Restore the exact precision acquisition binding before replay")
    if version_id is not None:
        matched, required = {}, {}
        for key, receipt in personal_etf_inventory(roots.data, PERSONAL_ARCHIVE):
            if receipt.get("request_id") == request_id:
                if (receipt.get("precision_replay_of") != predecessor
                        or receipt.get("precision_parent_receipt") != origin["receipt_id"]):
                    raise ValueError("Precision successor is tied to a different original receipt")
                matched[key] = receipt
            for ref in receipt["plan"].get("field_references", ()):
                if ref["version_id"] == version_id:
                    expected = ref["field_evidence_id"]
                    if required.setdefault(ref["receipt_id"], expected) != expected:
                        raise ValueError("Conflicting ETF precision publication receipts")
        if not matched or any(matched.get(key, {}).get("field_evidence_id") != value for key, value in required.items()):
            raise ValueError("Restore the exact committed precision receipt before replay")
        key = min(matched)
        receipt = matched[key]
        published = acquired_version(roots.data, request_id, allow_personal_precision=True,
                                     expected_precision_receipt=origin["receipt_id"])
        if not published or published["version_id"] != receipt["version_id"]:
            raise AcquisitionRejected(AcquisitionIssue.ARCHIVE_REJECTED)
        return {**receipt, "receipt_id": key}
    if preflight_only:
        return None

    args = Namespace(
        asset="etf", profile="minimal", market=None, mode="offline", synthetic_sdk=None,
        symbols=[plan["codes"][0][3:]], **plan["interval"], synthetic_sha256=None,
        archive_reference=PERSONAL_ARCHIVE, confirm_private_archive=binding["plan_id"],
    )
    return _acquire_daily(roots, args, write_receipt=True, board_range=None, precision_origin=origin)


def _check_precision_replay(original, revised):
    def points(items):
        return {(item["symbol"], item["session"]) for item in items}

    before = points(original.get("precision_warnings", ()))
    after = points(revised.get("precision_warnings", ()))
    excluded = points(original["quarantined"])
    remaining = points(revised.get("quarantined", ()))
    if not before <= after or not remaining <= excluded or after - before != excluded - remaining:
        raise AcquisitionRejected(AcquisitionIssue.ARCHIVE_REJECTED)
    return bool(after - before)


def _acquire_daily(roots, args, *, write_receipt, board_range, shared_budget=None, precision_origin=None,
                   personal_history=False, batch=None):
    report = _checked(AcquisitionIssue.PLAN_REJECTED, _plan, args)
    plan = report["plan"]
    license_info = _checked(AcquisitionIssue.PERMISSION_REJECTED, plan_archive_permission, report, args)
    if args.mode == "preview":
        return report
    if args.mode == "check-isolation":
        if license_info or plan["fixture_sha256"] or shared_budget is not None:
            raise AcquisitionRejected(AcquisitionIssue.PLAN_REJECTED)
        return collect_sdk(roots, report, probe=True)
    if shared_budget is not None and args.mode == "execute" and not license_info:
        return {**report, "status": "partial", "reason": "archive_permission_required"}
    precision_base, precision_replay_of = None, None
    if precision_origin is not None:
        precision_replay_of = precision_origin["version_id"]
        precision_base = read_daily_version_header(roots.data, precision_replay_of)
        if (args.mode != "offline" or not license_info or not personal_field_scope(plan, license_info["reference"])
                or plan != precision_base["acquisition"]["plan"] or license_info != precision_base["license"]):
            raise AcquisitionRejected(AcquisitionIssue.PERMISSION_REJECTED)
    request_id = acquisition_request(plan, license_info, precision_replay_of)
    successful_requests = None
    borrowed = {}
    compatible_directory_depths = None
    cached = None
    inspected = None
    collected = None
    private_precision = bool((personal_history or precision_base is not None) and license_info
                             and personal_field_scope(plan, license_info["reference"]))
    if license_info:
        cached = _checked(AcquisitionIssue.ARCHIVE_REJECTED, acquired_version, roots.data, request_id,
                          allow_personal_precision=private_precision,
                          expected_precision_receipt=precision_origin["receipt_id"] if precision_origin else None)
    if cached:
        if precision_origin is not None:
            raise ValueError("Restore the exact committed precision receipt before replay")
        collected = cached["collected_at"]
        raw = _checked(
            AcquisitionIssue.ARCHIVE_REJECTED, archived_pack, roots.data,
            cached["acquisition"]["capture_sha256"],
        )
        if not raw or (
            plan["fixture_sha256"] and sha256(raw).hexdigest() != plan["fixture_sha256"]
        ):
            raise AcquisitionRejected(AcquisitionIssue.ARCHIVE_REJECTED)
    elif precision_base is not None:
        original = precision_base["acquisition"]
        collected = precision_base["collected_at"]
        raw = _checked(AcquisitionIssue.ARCHIVE_REJECTED, archived_pack, roots.data, original["capture_sha256"])
        if not raw or len(raw) != original["capture_bytes"]:
            raise AcquisitionRejected(AcquisitionIssue.ARCHIVE_REJECTED)
    elif args.mode == "offline":
        return {**report, "status": "partial", "reason": "no_authorized_exact_handoff"}
    else:
        if plan["fixture_sha256"]:
            raw = _checked(AcquisitionIssue.FIXTURE_REJECTED, _fixture, roots, args, plan)
        else:
            if shared_budget is None:
                if getattr(args, "closed_calendar", False) and license_info and personal_field_scope(plan, license_info["reference"]):
                    report["closed_calendar"] = True
                try:
                    if batch is not None and personal_history and private_precision:
                        try:
                            borrowed = batch.offer(plan)
                        except (ValueError, OSError, TypeError, KeyError):
                            return _archive_failure(report)
                        if borrowed:
                            report["_verified_components"] = borrowed
                    transfer = collect_sdk(roots, report)
                except AcquisitionRejected as error:
                    if not personal_history or error.issue not in {
                        AcquisitionIssue.WORKER_INCOMPLETE, AcquisitionIssue.WORKER_ENVELOPE_INVALID,
                        AcquisitionIssue.WORKER_COUNT_INVALID, AcquisitionIssue.WORKER_TRANSFER_REJECTED,
                    }:
                        raise
                    return {**report, "status": "partial", "requests": None, "reason": error.issue.value,
                            "etf_failure_stage": "unknown"}
                finally:
                    report.pop("_verified_components", None)
            else:
                def verify_capture(raw, requests):
                    nonlocal inspected, collected
                    collected = datetime.now(legacy_v1.CN_TZ).isoformat()
                    inspected = _inspect(plan, raw, collected, successful_requests=requests, board_range=board_range)

                transfer = collect_sdk(roots, report, shared_budget=shared_budget, verify_capture=verify_capture)
            if transfer is None:
                return report
            raw, successful_requests, compatible_directory_depths = transfer
        if collected is None:
            collected = datetime.now(legacy_v1.CN_TZ).isoformat()
    if inspected is None:
        personal = bool(license_info and personal_field_scope(plan, license_info["reference"]))
        if (personal and "calendar" not in borrowed and successful_requests == 1
                and report.pop("closed_calendar", False) and write_receipt):
            try:
                table = confirmed_closure(raw, plan["interval"])
            except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
                return {**report, "status": "partial", "reason": "normalization_rejected",
                        **({"etf_failure_stage": "parse"} if personal_history else {})}
            proof = {"scope": "etf_calendar_closed_v1", "data_kind": "real", "plan": plan,
                     "retention": license_info, "plan_id": report["plan_id"], "calendar": table,
                     "collected_at": collected, "verified_calendar_requests": 1}
            try:
                receipt = archive_pack_receipt(roots.data, proof)
            except (ValueError, OSError):
                if not personal_history or args.mode != "execute":
                    raise
                return _archive_failure(report)
            return {**report, "status": "partial", "reason": "no_open_session",
                    "calendar_receipt": receipt, "coverage": {"upstream_daily_rows": 0}}
        report.pop("closed_calendar", None)
        policy = recorded_precision_policy(cached["acquisition"]["coverage"].get("precision_warnings")) if cached else True
        try:
            if personal:
                from prajna_core.data.etf_history_components import verify_components

                verify_components(roots.data, plan, raw, expected=borrowed if successful_requests is not None else None)
            inspected = _inspect(plan, raw, collected, successful_requests=successful_requests,
                                 board_range=board_range, personal=personal,
                                 precision=private_precision and policy)
        except (ValueError, OSError, KeyError, TypeError) as error:
            if not personal or cached or precision_base is not None:
                raise
            issue = error.issue.value if isinstance(error, AcquisitionRejected) else "normalization_rejected"
            # A shortened success schedule is confirmed only by validating
            # the reused tables and normalized capture together.
            if borrowed or (batch is not None and isinstance(error, AcquisitionRejected)
                            and error.issue == AcquisitionIssue.WORKER_COUNT_INVALID):
                report["requests"] = None
            return {**report, "status": "partial", "reason": issue,
                    **({"etf_failure_stage": "parse"} if personal_history else {})}
    candidate, coverage, directory_depth, cells = inspected
    # Given the verified total, a stock directory depth fixes the exact
    # calendar/directory/all-A schedule. ETF has only one planned schedule.
    # The sanitizer's depths already account for every accepted marker, not
    # just the last one. Display evidence never gates a valid transfer.
    if compatible_directory_depths is not None and directory_depth not in compatible_directory_depths:
        report["source_progress"][-1] = {
            "attempt": report["attempts"], "outcome": "transferred", "last_observation": None,
        }
    report.update(coverage=coverage, collected_at=collected, reused=bool(cached or precision_base))
    if precision_base is not None:
        if not _check_precision_replay(precision_base["acquisition"]["coverage"], coverage):
            return None
    if not license_info or not candidate["daily"]:
        if getattr(args, "include_etf_gaps", False) and plan["asset"] == "etf":
            report.update(securities=transient_etf_gaps(candidate), units=plan["units"])
        reason = "archive_permission_required" if not license_info else "no_publishable_daily_rows"
        return {**report, "status": "partial", "reason": reason}
    normalized, fingerprint, binding = _normalized_input(
        report, license_info, request_id, raw, candidate, coverage, precision_origin=precision_origin,
    )
    if cached:
        if (
            binding != cached["acquisition"]
            or fingerprint != cached["package_sha256"]
            or cached["license"] != license_info
            or cached["source"] != plan["source"]
            or cached["data_kind"] != plan["data_kind"]
        ):
            raise AcquisitionRejected(AcquisitionIssue.ARCHIVE_REJECTED)
        version = cached
    else:
        scope = {
            key: candidate[key]
            for key in ("schema", "units", "data_kind", "calendar", "securities")
        }
        try:
            version = import_pack(
                roots.data,
                normalized,
                name="etf" if plan["codes"] else "daily",
                source=plan["source"],
                data_kind=plan["data_kind"],
                scope_sha256=digest(scope),
                expected_sha256=fingerprint,
                acquisition=binding,
                capture=raw,
                personal_history=private_precision,
            )
        except (ValueError, OSError):
            if not personal_history or args.mode != "execute":
                raise
            return _archive_failure(report)
    report.update(
        status="recorded",
        retention=license_info,
        source_assurance=source_assurance(version),
        package_sha256=fingerprint,
        version_id=version["version_id"],
        **binding,
    )
    if write_receipt and personal_field_scope(plan, license_info["reference"]):
        cells = _personal_cells(candidate, coverage, binding["capture_sha256"])
    if cells is not None and write_receipt:
        try:
            if "etf_storage" in version:
                version_report(roots.data, version["version_id"])
            else:
                read_market_version(roots.data, version["version_id"], symbols=args.symbols, use_threads=False,
                                    allow_personal_precision=private_precision)
        except (ValueError, OSError):
            if not personal_history or args.mode != "execute":
                raise
            return _archive_failure(report)
        contract = field_contract(report, cells)
        stamp = datetime.now(legacy_v1.CN_TZ).isoformat()
        report.update(
            field_evidence=contract, field_evidence_id=digest(contract),
            field_evidence_observation=readback_observation(contract, collected, stamp),
        )
    if not write_receipt or (shared_budget is not None and cached):
        return report
    if batch is not None and successful_requests is not None:
        from prajna_core.data.etf_history_components import fetched_components

        report["fetched_components"] = fetched_components(plan, raw)
    # Transient worker observations are display-only, including on a
    # licensed publication. They are neither evidence nor a stored receipt.
    receipt = {k: v for k, v in report.items() if k != "source_progress"}
    try:
        return {**report, "receipt_id": archive_pack_receipt(roots.data, receipt)}
    except (ValueError, OSError):
        if not personal_history or args.mode != "execute":
            raise
        return _archive_failure(report)
