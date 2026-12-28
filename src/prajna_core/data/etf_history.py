"""Personal, owner-side ETF history operations over native daily acquisitions."""

import fcntl
import os
from argparse import Namespace
from datetime import date, datetime, timedelta

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import sha256_text
from prajna_core.data.acquisition import acquire_daily, replay_etf_precision
from prajna_core.data.etf_evidence_refs import PURPOSE
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE, personal_field_scope
from prajna_core.data.etf_handoff import (
    UnsafeETFDateView,
    member_inputs,
    preflight_personal_shards,
    publish_personal_history,
    read_etf_handoff,
    verified_closed_interval,
)
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.data.market_versions import (
    market_lake,
    personal_etf_inventory,
    precision_successor_manifests,
    read_daily_version_header,
    unreceipted_personal_acquisitions,
)
from prajna_core.data.standard_selection import selected_etf_symbols
from prajna_core.workspace.storage import open_existing_directory

FUNDS = ["511260", "513300", "518880"]


class HistoryError(ValueError):
    """Safe operator diagnostics only."""


def add_options(command, once):
    command.allow_abbrev = False
    for flag in ("--start", "--end"):
        command.add_argument(flag, action=once, required=True, help="Inclusive Shanghai date, YYYY-MM-DD")
    command.add_argument("--symbols", nargs="+", action=once,
                         help="Authorized Shanghai/Shenzhen ETF codes; omit for the original three")
    mode = command.add_mutually_exclusive_group(required=True)
    for name in ("preview", "execute", "offline"):
        mode.add_argument("--" + name, dest="mode", action="store_const", const=name)
    command.add_argument("--personal-research", action="store_true",
                         help="Confirm local private use. Execute also indexes exact complete legacy hits. "
                              "Offline version replay remains read-only")
    command.add_argument("--dataset", action=once, metavar="NAME",
                         help="Pin a new source. Offline with exact symbols and dates organizes the existing frozen dataset. Add --version to derive a strict parent subset")
    command.add_argument("--version", action=once, help="Exact published ETF history (offline); with --dataset, the frozen parent source")
    command.add_argument("--organize-source", action="store_true",
                         help="Data maintenance only. Offline, verify and organize one original archive version")
    command.add_argument("--independent-history", action="store_true",
                         help="Metadata-only preview of independent history within an exact frozen parent")
    command.add_argument("--effective-start", action=once,
                         help="Independent history: exact first session of the continuous warmup and Development suffix")
    command.add_argument("--confirm-independent-history", action=once, metavar="PREVIEW_ID",
                         help="Offline: confirm the exact independent history preview")
    command.add_argument("--replay-precision", action=once, metavar="ORIGINAL_VERSION",
                         help="Offline: publish a precision successor from retained SDK results only")


def _capture(roots, part, *, offline=False, batch=None):
    args = Namespace(mode="preview", asset="etf", profile="minimal", market=None,
                     synthetic_sdk=None, synthetic_sha256=None, archive_reference=None,
                     confirm_private_archive=None, closed_calendar=True, **part)
    preview = acquire_daily(roots, args)
    args.mode = "offline" if offline else "execute"
    args.archive_reference = PERSONAL_ARCHIVE
    args.confirm_private_archive = preview["plan_id"]
    return acquire_daily(roots, args, personal_history=True, batch=batch)


def _view_coverage(values, physical, logical, sessions):
    """Keep the receipt's native evidence intact; display only the owner's logical dates."""
    first, last = max(physical["start"], logical["start"]), min(physical["end"], logical["end"])
    if first == physical["start"] and last == physical["end"]:
        return values
    days = [d for d in sessions if first <= d <= last]
    missing = set(values["missing_dates"])
    quoted = [d for d in days if d >= values["listing"] and (values["delisting"] is None or d < values["delisting"])
              and d not in missing]
    return {**values, "calendar_starts_after_listing": first > values["listing"],
            "latest_settled_session": days[-1] if days else None,
            "first_quote": min(quoted, default=None), "last_quote": max(quoted, default=None),
            "first_settled_quote": min(quoted, default=None), "last_settled_quote": max(quoted, default=None),
            **{key: [d for d in values[key] if first <= d <= last]
               for key in ("missing_dates", "suspended_dates", "zero_volume_dates")}}


def _summary(report, release):
    funds = {}
    for shard in release["shards"]:
        for code, values in shard["securities"].items():
            values = _view_coverage(values, shard["interval"], report["interval"], release["exchange_sessions"])
            if code not in funds:
                funds[code] = values.copy()
                continue
            summary = funds[code]
            for field in ("first_quote", "first_settled_quote"):
                summary[field] = min((v for v in (summary[field], values[field]) if v is not None), default=None)
            for field in ("last_quote", "last_settled_quote", "latest_settled_session"):
                summary[field] = max((v for v in (summary[field], values[field]) if v is not None), default=None)
            for field in ("missing_dates", "suspended_dates", "zero_volume_dates"):
                summary[field] = summary[field] + values[field]
    missing = [{"symbols": [g["symbol"]], "start": g["start"], "end": g["end"]}
               for g in release["gaps"] if g["code"] == "uncovered_interval"]
    for code, summary in funds.items():
        # A complementary shard can now cover a previously empty session.
        summary["missing_dates"] = sorted(set(summary["suspended_dates"]) |
                                          {q["session"] for q in release["quarantined"] if q["symbol"] == code} |
                                          {m["start"] for m in missing if code in m["symbols"]})
    return {
        **report, "status": release["status"], "securities": funds, "gaps": release["gaps"],
        "coverage_status": release["coverage_status"], "quarantined": release["quarantined"],
        **({"precision_warnings": release["precision_warnings"]} if "precision_warnings" in release else {}),
        **({"status": "partial", "reason": "amount_volume_inconsistent"} if release["quarantined"] else {}),
        "units": release["shards"][0]["units"], "etf_handoff_version": release.get("etf_handoff_version"),
        "calendar_sha256": release.get("calendar_sha256"), "missing_intervals": missing,
        "exchange_sessions": release["exchange_sessions"],
        "grade": "L3", "restriction": "discovery_exploration_only",
        "assumption": "daily_bar_after_close_for_exploration", "original_publication": None,
        "same_session_system_replay": False, "receipts": [
            {k: item[k] for k in ("version_id", "system", "source_requests", "source_rows", "reused", "presence_counts")}
            for item in release["field_evidence"]
        ],
    }


def history(roots, args):
    try:
        effective_start = getattr(args, "effective_start", None)
        confirmation = getattr(args, "confirm_independent_history", None)
        if (effective_start is not None or confirmation is not None) and not getattr(args, "independent_history", False):
            raise HistoryError("Independent ETF history options require the independent entry")
        if getattr(args, "organize_source", False):
            from prajna_core.data.etf_personal_dataset import organize_named_source

            if (args.mode != "offline" or not args.personal_research or not args.dataset or not args.version
                    or not args.symbols or args.replay_precision is not None or args.independent_history):
                raise HistoryError("Expected the exact original offline personal ETF archive selection")
            return organize_named_source(roots, args.dataset, args.version, args.symbols, DateRange(args.start, args.end))
        if getattr(args, "independent_history", False):
            from prajna_core.data.etf_personal_dataset import (
                DatasetIntakeError,
                preview_independent_history,
                record_independent_history,
            )

            if (not args.personal_research or not args.dataset or not args.version or not args.symbols
                    or args.replay_precision is not None
                    or not (args.mode == "preview" and confirmation is None
                            or args.mode == "offline" and confirmation is not None)):
                raise HistoryError("Choose the exact independent ETF preview or offline confirmation and personal permission")
            try:
                if confirmation is not None:
                    return record_independent_history(roots, args.dataset, args.version, args.symbols,
                                                      DateRange(args.start, args.end), effective_start=effective_start,
                                                      confirm=confirmation)
                return preview_independent_history(roots, args.dataset, args.version, args.symbols,
                                                   DateRange(args.start, args.end), effective_start=effective_start)
            except DatasetIntakeError as exc:
                raise HistoryError(str(exc)) from None
        if getattr(args, "dataset", None) is None:
            return _history(roots, args)

        from prajna_core.data.etf_personal_dataset import (
            DatasetIntakeError,
            begin_dataset_intake,
            organize_named_history,
            record_dataset_source,
            record_offline_subset,
            verify_named_dataset_intake,
        )

        try:
            if args.mode == "offline" and args.version is None:
                if not args.personal_research or not args.symbols or args.replay_precision is not None:
                    raise HistoryError("Select the exact frozen ETF dataset, symbols and personal history interval")
                return organize_named_history(roots, args.dataset, args.symbols, DateRange(args.start, args.end))
            if args.mode == "offline" and args.version is not None:
                if not args.personal_research or not args.symbols or args.replay_precision is not None:
                    raise HistoryError("Choose explicit ETF symbols, --personal-research and the frozen parent --version")
                return record_offline_subset(roots, args.dataset, args.version, args.symbols, DateRange(args.start, args.end))
            request = begin_dataset_intake(roots, args, symbols=FUNDS if args.symbols is None else args.symbols)
            report = _history(roots, args, before_sync=lambda: verify_named_dataset_intake(request))
            if report["status"] in {"recorded", "completed"} and report.get("etf_handoff_version"):
                report["dataset_source"] = record_dataset_source(request, report["etf_handoff_version"])
            return report
        except DatasetIntakeError as exc:
            raise HistoryError(str(exc)) from None
    except UnsafeETFDateView as exc:
        raise HistoryError(str(exc)) from None


def _history(roots, args, *, before_sync=None):
    replay = getattr(args, "replay_precision", None)
    if replay is not None:
        if args.mode != "offline" or args.version is not None:
            raise HistoryError("Precision replay requires --offline and one original version")
        sha256_text(replay, "original ETF version")
    if args.version is not None:
        if args.mode != "offline":
            raise HistoryError("Select a pinned release only with --offline")
        sha256_text(args.version, "ETF version")
    requested = getattr(args, "symbols", None)
    symbols = selected_etf_symbols(FUNDS if requested is None else requested)
    validate_market_roots(roots)
    interval = DateRange(args.start, args.end)
    if date.fromisoformat(interval.end) >= datetime.now(legacy_v1.CN_TZ).date():
        raise HistoryError("Only settled history through yesterday is supported")
    if args.mode != "preview" and not args.personal_research:
        raise HistoryError("Confirm permission for personal local research before acquiring or reading history")
    if args.mode != "execute" and replay is None:
        return _sync(roots, args, interval, symbols)
    # Serialize diff + transfer on the same private lake across workspaces.
    # The ordinary writer lock is acquired independently by each publication.
    lock = open_existing_directory(market_lake(roots.data, create=args.mode == "execute"))
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if before_sync is not None:
            before_sync()
        if replay is not None:
            return _replay_precision(roots, interval, replay, symbols)
        return _sync(roots, args, interval, symbols, checkpoint=before_sync)
    finally:
        os.close(lock)


def _member_candidates(receipt, symbols):
    return {member_inputs(receipt, symbol): pin for symbol, pin in receipt.get("member_indexes", {}).items()
            if symbol in symbols}


def _inventory(roots, interval, symbols, *, recover):
    versions, releases, listings, windows = {}, {}, {}, {}
    required, observed = {}, {}
    required_closed, closed = set(), {}
    expected, actual = set(), set()
    selected_symbols = set(symbols)
    candidates = {}
    for key, receipt in personal_etf_inventory(roots.data, PERSONAL_ARCHIVE):
        plan = receipt["plan"]
        if "date_view" in plan:
            continue  # A bounded Discovery reference is not a native history replay pin.
        if receipt["scope"] == "etf_calendar_closed_v1":
            span = plan["interval"]
            if span["start"] <= interval.end and interval.start <= span["end"]:
                closed[key] = verified_closed_interval(roots, key)
            continue
        if receipt["scope"] != "daily_acquisition":
            span = plan["interval"]
            if selected_symbols.isdisjoint(plan["etf_symbols"]):
                continue
            if span == interval.to_json():
                if plan["etf_symbols"] == symbols:
                    releases[key] = set(plan["versions"])
                for inputs, pin in _member_candidates(receipt, selected_symbols).items():
                    if candidates.setdefault(inputs, pin) != pin:
                        candidates[inputs] = None  # Incompatible historical encodings are not interchangeable.
            if span["end"] >= interval.start and span["start"] <= interval.end:
                if interval.start <= span["start"] <= span["end"] <= interval.end:
                    required_closed.update(plan.get("closed_calendar_refs", []))
                matching = {s["version_id"] for s in receipt["shards"] if not selected_symbols.isdisjoint(s["securities"])}
                for ref in plan["field_references"]:
                    if ref["version_id"] not in matching:
                        continue
                    if required.setdefault(ref["receipt_id"], ref) != ref:
                        raise HistoryError("Conflicting ETF publication references")
            continue
        if not personal_field_scope(plan, PERSONAL_ARCHIVE) or len(plan["codes"]) != 1:
            continue
        ref = {"receipt_id": key, "version_id": receipt["version_id"], "field_evidence_id": receipt["field_evidence_id"]}
        observed[key] = ref
        if plan["codes"][0][3:] not in symbols:
            continue
        bounds = plan["interval"]
        if bounds["end"] < interval.start or bounds["start"] > interval.end:
            continue
        symbol = plan["codes"][0][3:]
        listing = receipt["coverage"]["personal_daily"]["listings"][symbol]
        if listings.setdefault(symbol, listing) != listing:
            raise HistoryError("Conflicting listing dates in ETF custody")
        window = (symbol, bounds["start"], bounds["end"])
        alternatives = windows.setdefault(window, {})
        previous = alternatives.get(ref["version_id"])
        if previous is None or key < previous[0]["receipt_id"]:
            alternatives[ref["version_id"]] = ref, receipt
    successors = {}
    for window, alternatives in windows.items():
        ref, receipt = _select_native_window(alternatives)
        versions[window] = ref
        if parent := receipt.get("precision_replay_of"):
            successors[parent] = ref["version_id"]
        for cell in receipt["field_evidence"]["cells"]:
            if cell["field"] == "suspended" and interval.start <= cell["session"] <= interval.end:
                point = window[0], cell["session"]
                expected.add(point)
                if cell["presence"] == "present":
                    if point in actual:
                        raise HistoryError("Conflicting observations in ETF custody")
                    actual.add(point)
    # A lost receipt is not a date gap. Never replace published lineage by
    # fetching a differently shaped shard from the same provider.
    if not required_closed <= closed.keys() or any(observed.get(key) != ref for key, ref in required.items()):
        raise HistoryError("Restore the original ETF publication receipts before extending history")
    recovered = False
    known = {ref["version_id"] for ref in observed.values()}
    for version, plan in unreceipted_personal_acquisitions(roots.data, PERSONAL_ARCHIVE, known):
        if not personal_field_scope(plan, PERSONAL_ARCHIVE) or len(plan["codes"]) != 1:
            continue
        bounds = plan["interval"]
        if plan["codes"][0][3:] not in symbols or bounds["end"] < interval.start or bounds["start"] > interval.end:
            continue
        pending = read_daily_version_header(roots.data, version)["acquisition"]
        if "precision_replay_of" in pending:
            raise HistoryError("Restore the exact committed precision receipt before continuing")
        if not recover or not interval.start <= bounds["start"] <= bounds["end"] <= interval.end:
            raise HistoryError("Interrupted private publication; execute the original interval to recover offline")
        result = _capture(roots, {**bounds, "symbols": [plan["codes"][0][3:]]}, offline=True)
        if not result.get("reused") or result["requests"] != 0 or result.get("version_id") != version:
            raise HistoryError("Restore the previous private ETF acquisition before continuing")
        recovered = True
    if recovered:
        return _inventory(roots, interval, symbols, recover=False)
    selected = {ref["version_id"] for ref in versions.values()}
    current = [key for key, refs in releases.items() if refs == selected]
    if len(current) > 1 or any({successors.get(v, v) for v in refs} != selected for refs in releases.values()):
        raise HistoryError("Conflicting ETF releases; use an explicit version offline")
    return versions, next(iter(current), None), listings, expected - actual, closed, candidates


def _select_native_window(alternatives):
    if len(alternatives) == 1:
        ref, receipt = next(iter(alternatives.values()))
        if "precision_replay_of" not in receipt:
            return ref, receipt
        raise HistoryError("Restore original ETF acquisition receipt before using a precision successor")
    if len(alternatives) == 2:
        for ref, receipt in alternatives.values():
            parent = receipt.get("precision_replay_of")
            if parent != ref["version_id"] and parent in alternatives:
                _, original = alternatives[parent]
                keys = ("plan", "retention", "capture_sha256", "capture_bytes", "collected_at")
                if (not original.get("precision_replay_of")
                        and original["coverage"].get("quarantined") and receipt["coverage"].get("precision_warnings")
                        and all(original[k] == receipt[k] for k in keys)):
                    return ref, receipt
    raise HistoryError("Conflicting ETF versions; inspect the exact publication")



def _parts(first, last, code):
    # One symbol per physical partition permits independent omission of
    # unavailable fields, without decoding unrelated or ineligible observations.
    # Balanced rolling windows avoid stranding a holiday at either side
    # of a year boundary. The native adapter permits at most 366 dates.
    while first <= last:
        size = (last - first).days + 1
        windows = (size + 365) // 366
        end = first + timedelta(days=(size - 1) // windows)
        yield {"start": first.isoformat(), "end": end.isoformat(), "symbols": [code]}
        first = end + timedelta(days=1)


def _missing(interval, versions, listings, absent, closed, symbols):
    for code, day in sorted(absent):
        yield {"start": day, "end": day, "symbols": [code]}
    for code in symbols:
        cursor = date.fromisoformat(interval.start)
        if code in listings:
            earliest = min((start for s, start, _ in versions if s == code), default=listings[code])
            cursor = max(cursor, date.fromisoformat(min(earliest, listings[code])))
        covered = set(versions) | {(code, span.start, span.end) for span in closed.values()}
        for symbol, start, end in sorted(covered):
            if symbol != code:
                continue
            first = date.fromisoformat(start)
            yield from _parts(cursor, first - timedelta(days=1), code)
            cursor = max(cursor, date.fromisoformat(end) + timedelta(days=1))
        yield from _parts(cursor, date.fromisoformat(interval.end), code)


def _unverified_prefix(interval, versions, listings, closed, symbols):
    """Listing evidence exempts bars, never the independent exchange calendar."""
    if len(listings) < len(symbols):
        return []
    cursor = date.fromisoformat(interval.start)
    stop = date.fromisoformat(min(listings.values()))
    spans = {(start, end) for _, start, end in versions}
    spans.update((span.start, span.end) for span in closed.values())
    gaps = []
    for first, last in sorted(spans):
        if cursor >= stop:
            break
        edge = min(stop, date.fromisoformat(first))
        if cursor < edge:
            gaps.append({"start": cursor.isoformat(), "end": (edge - timedelta(days=1)).isoformat(), "symbols": []})
        cursor = max(cursor, date.fromisoformat(last) + timedelta(days=1))
    if cursor < stop:
        gaps.append({"start": cursor.isoformat(), "end": (stop - timedelta(days=1)).isoformat(), "symbols": []})
    return gaps


def _history_report(interval, symbols):
    return {
        "scope": "etf_history_v1", "data_kind": "real", "symbols": symbols,
        "interval": interval.to_json(), "requests": 0, "transfers": [], "source": "baostock-public-daily",
        "price_basis": "unadjusted", "formal_validation_eligible": False, "shadow_eligible": False,
    }


def _interrupted_history(report, result, completed, missing):
    isolated = result.get("coverage", {}).get("quarantined", [])
    reason = result.get("reason", "incomplete_provider_response")
    if isolated and result.get("etf_failure_stage") != "archive":
        reason = "amount_volume_inconsistent"
    attempts = result.get("source_progress") or ()
    site = attempts[-1].get("etf_failure_site", {}) if attempts else {}
    paused = result["status"] == "paused"
    retryability = ("wait_for_operator" if paused else "bounded_transport_policy"
                    if reason in {"timeout", "disconnected"} else "not_automatic")
    stage = result.get("etf_failure_stage")
    failure = {"stage": stage or site.get("stage", "unknown"), "category": reason,
               "sdk_code": None if stage else site.get("sdk_code"), "retryability": retryability}
    return {**report, "status": "partial", "reason": reason, "paused": paused, "failure": failure,
            "quarantined": isolated, "completed_intervals": completed, "missing_intervals": missing}


def _replay_precision(roots, interval, predecessor, symbols):
    prior = _read_release(roots, interval, predecessor, symbols)
    plan = prior["plan"]
    if not prior["quarantined"]:
        return _summary(_history_report(interval, symbols), prior)
    # Check the entire request while holding the history lock, before a
    # later conflicting receipt could strand earlier unpublished shards.
    originals = plan["field_references"]
    manifests = precision_successor_manifests(roots.data, {ref["version_id"] for ref in originals})
    sources = [(ref, replay_etf_precision(roots, ref, preflight_only=True, successor_manifests=manifests))
               for ref in originals]
    refs, changed = [], False
    for ref, existing in sources:
        result = existing if existing is not None else replay_etf_precision(roots, ref, successor_manifests=manifests)
        if result is not None:
            changed = True
            ref = {k: result[k] for k in ("version_id", "receipt_id", "field_evidence_id")}
        refs.append(ref)
    if not changed:
        return _summary(_history_report(interval, symbols), prior)
    new = publish_personal_history(roots, refs, interval.start, interval.end, plan.get("closed_calendar_refs", ()),
                                   symbols=symbols, candidates=_member_candidates(prior, symbols))
    return _summary(_history_report(interval, symbols), new)


def _read_release(roots, interval, version, symbols, *, legacy_members=None):
    return read_etf_handoff(
        roots, version, symbols=symbols, start=interval.start, end=interval.end, expected_data_kind="real",
        archive_reference=PERSONAL_ARCHIVE, evidence_purpose=PURPOSE, legacy_members=legacy_members,
    )


def _sync(roots, args, interval, symbols, *, checkpoint=None):
    report = _history_report(interval, symbols)
    versions, published, listings, absent, closed, candidates = {}, args.version, {}, set(), {}, {}
    if not published and args.personal_research:
        versions, published, listings, absent, closed, candidates = _inventory(
            roots, interval, symbols, recover=args.mode == "execute",
        )
    if not published and (prefix := _unverified_prefix(interval, versions, listings, closed, symbols)):
        return {**report, "status": "partial", "reason": "unverified_prelisting_calendar",
                "missing_intervals": prefix}
    # Start with the latest period to learn actual listings from the approved
    # directory response. Do not fetch annual shards before a fund existed.
    missing = [] if published else sorted(
        _missing(interval, versions, listings, absent, closed, symbols), key=lambda part: part["end"], reverse=True,
    )
    report["missing_intervals"] = missing
    if args.mode == "preview":
        return {**report, "status": "planned", "etf_handoff_version": published}
    if published:
        from prajna_core.data.etf_members import organize
        from prajna_core.data.native_cycle_guard import PERSONAL_DATASET_RECORDS

        managed = os.path.lexists(roots.state_path.parent / PERSONAL_DATASET_RECORDS)
        convert = args.mode == "execute" and (checkpoint is not None or not managed)
        members = {} if convert else None
        release = _read_release(roots, interval, published, symbols, legacy_members=members)
        if members and release["coverage_status"] == "complete":
            organize(roots.data, published, members, checkpoint or (lambda: None))
        return _summary(report, release)
    if not missing and not versions and closed:
        return {**report, "status": "partial", "reason": "no_open_session"}
    if args.mode == "offline":
        return {**report, "status": "partial", "reason": "missing_history" if missing else "pending_publication"}
    refs = list(versions.values())
    completed = [{"start": max(start, interval.start), "end": min(end, interval.end), "symbols": [code]}
                 for code, start, end in sorted(versions)]
    if refs and missing:
        preflight_personal_shards(roots, refs, interval.start, interval.end, symbols=symbols)
    batch = None
    if getattr(args, "dataset", None) is not None:
        from prajna_core.data.etf_history_components import ETFHistoryBatch

        batch = ETFHistoryBatch(roots.data)
    for index, part in enumerate(missing):
        code, = part["symbols"]
        if code in listings and part["end"] < listings[code]:
            continue
        if code in listings:
            part = {**part, "start": max(part["start"], listings[code])}
        if any(span.start <= part["start"] and span.end >= part["end"] for span in closed.values()):
            continue
        result = _capture(roots, part, **({"batch": batch} if batch is not None else {}))
        trusted = all(p.get("etf_failure_site", {}).get("count_trusted", True)
                      for p in result.get("source_progress", ()))
        requests = result["requests"] if trusted else None
        counts = (report["requests"], requests)
        report["requests"] = None if None in counts else sum(counts)
        if requests != 0:
            report["transfers"].append({**part, "requests": requests, "attempts": result.get("attempts"),
                                        "rows": result.get("coverage", {}).get("upstream_daily_rows")})
        if "calendar_receipt" in result:
            key = result["calendar_receipt"]
            try:
                closed[key] = verified_closed_interval(roots, key)
            except (ValueError, OSError):
                return _interrupted_history(report, {**result, "reason": "archive_rejected",
                                                     "etf_failure_stage": "archive"}, completed, missing[index:])
            continue
        if result["status"] != "recorded":
            return _interrupted_history(report, result, completed, missing[index:])
        if batch is not None:
            try:
                batch.remember(result, warm=index + 1 < len(missing))
            except (ValueError, OSError, TypeError, KeyError):
                return _interrupted_history(report, {**result, "reason": "archive_rejected",
                                                     "etf_failure_stage": "archive"}, completed, missing[index:])
        listing = result["coverage"]["personal_daily"]["listings"][code]
        if listings.setdefault(code, listing) != listing:
            raise HistoryError("Provider changed ETF listing dates; retain original history")
        refs.append({k: result[k] for k in ("version_id", "receipt_id", "field_evidence_id")})
        completed.append(part)
    if not refs:
        return {**report, "status": "partial", "reason": "no_open_session", "missing_intervals": []}
    return _summary(report, publish_personal_history(
        roots, refs, interval.start, interval.end, closed, symbols=symbols, candidates=candidates,
    ))
