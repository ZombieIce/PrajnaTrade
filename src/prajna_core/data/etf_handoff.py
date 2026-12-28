"""Operator-only, fixed Minimal ETF shard references. Never a Build or a data grant."""

from argparse import Namespace
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, timedelta
from typing import NamedTuple

from prajna_core.adapters.baostock_daily import confirmed_closure
from prajna_core.contracts.data import DateRange
from prajna_core.contracts.schema import canonical_json, digest, session, sha256_text
from prajna_core.data.acquisition import (
    acquire_daily,
    plan_archive_permission,
    plan_daily_acquisition,
    verify_minimal_capture,
)
from prajna_core.data.calendar_preview import settlement_bound
from prajna_core.data.daily_package import check_publication_origin, decode_daily
from prajna_core.data.etf_evidence_refs import PURPOSE as FIELD_EVIDENCE_PURPOSE
from prajna_core.data.etf_evidence_refs import SCOPE as FIELD_HANDOFF_SCOPE
from prajna_core.data.etf_evidence_refs import (
    FieldEvidencePermissionError,
    evidence_deadline,
    evidence_plan,
    evidence_receipts,
    evidence_summary,
    recorded_evidence,
    require_current_evidence,
    require_evidence_scope,
    verify_precision_parent,
)
from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE, personal_field_scope
from prajna_core.data.etf_personal_fixture import (
    FIXTURE_ARCHIVE,
    FIXTURE_EVIDENCE_PURPOSE,
    FIXTURE_NAME,
    fixture_sha256,
    fixture_shards,
    fixture_symbols,
    fixture_windows,
)
from prajna_core.data.etf_research_preferences import PERSONAL_FIELDS
from prajna_core.data.market_objects import file_identity, market_key, market_object
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.data.market_versions import (
    ACQUISITION_BINDINGS,
    acquired_version,
    acquired_version_id,
    acquisition_link,
    acquisition_request,
    archive_pack_receipt,
    archive_pack_receipt_locked,
    archived_pack,
    is_acquisition_receipt,
    market_lake,
    member_source,
    read_daily_version_header,
    read_market_object,
    read_native_etf_partition,
    read_pack_receipt,
    reject_etf_precision_outside_history,
    require_retained_parquet_refs,
    source_assurance,
    verify_native_partitions,
)
from prajna_core.data.minimal_etf import summarize_etfs
from prajna_core.data.standard_handoff import audit_daily_rows
from prajna_core.data.standard_selection import selected_etf_symbols
from prajna_core.workspace.setup import owner_workspace_reference, previous_overlap_owners

_SCOPE = "etf_input_handoff_v1"
_DATE_VIEW_SCOPE = "etf_discovery_date_view_v1"
ETF_OBSERVATION_FIELDS = ("amount", "close", "high", "low", "open", "previous_close", "suspended", "volume")


class ETFHandoffError(ValueError):
    """Operator-safe diagnostic with no payload text or paths."""


class UnsafeETFDateView(ETFHandoffError):
    """A bounded operator diagnostic, never an upstream exception or local path."""


@contextmanager
def _native_view_check(plan, pin):
    try:
        yield
    except (ValueError, OSError) as exc:
        logical = plan["interval"]
        if not _date_view_allowed(plan) or logical["start"] <= pin.start <= pin.end <= logical["end"]:
            raise
        raise UnsafeETFDateView(
            f"Cannot verify ETF {','.join(pin.symbols)} shard {pin.version} ({pin.start}..{pin.end}) "
            f"for logical dates {logical['start']}..{logical['end']}; restore the original archive"
        ) from exc


def _selection(symbols, start, end, expected_data_kind, archive_reference):
    if expected_data_kind not in ("real", "synthetic") or not isinstance(archive_reference, str) or not archive_reference:
        raise ETFHandoffError("Supply the expected ETF evidence kind and current private archive reference")
    return {"scope": _SCOPE, "etf_symbols": selected_etf_symbols(symbols), "interval": DateRange(start, end).to_json(),
            "data_kind": expected_data_kind, "archive_reference": archive_reference}


class _Pin(NamedTuple):
    start: str
    end: str
    version: str
    symbols: list[str]
    meta: dict


def _personal_acquisition(meta):
    return personal_field_scope(meta["acquisition"]["plan"], meta["license"]["reference"])


def _check_inventory(meta):
    bound = meta["acquisition"]
    capture = sha256_text(bound["capture_sha256"], "SDK capture")
    package = sha256_text(meta["package_sha256"], "normalized package")
    keys = {"plan", "plan_id", "request_id", "capture_bytes", "capture_sha256", "coverage", "normalized_bytes"}
    if "precision_replay_of" in bound:
        keys.update(("precision_replay_of", "precision_parent_receipt"))
        sha256_text(bound["precision_replay_of"], "precision predecessor")
        sha256_text(bound.get("precision_parent_receipt"), "precision predecessor receipt")
    if ("precision_replay_of" in bound or bound["coverage"].get("precision_warnings")) and not (
        _personal_acquisition(meta) and bound["coverage"].get("precision_warnings")
    ):
        raise ETFHandoffError("ETF precision evidence requires native personal custody")
    if (bound.keys() != keys
            or capture == package or meta["source_sha256s"] != sorted([capture, package])
            or (meta["data_kind"] == "synthetic" and capture != bound["plan"]["fixture_sha256"])
            or any(type(bound[k]) is not int or not 0 < bound[k] <= 32 * 1024 * 1024
                   for k in ("capture_bytes", "normalized_bytes"))):
        raise ETFHandoffError("Expected only the native Minimal ETF capture and normalized package")
    # Updates, clock sidecars and reassembled histories have different provenance.
    extra = {"etf_storage"} if member_source(meta) else set()
    if (meta.keys() != extra | {"schema", "scope", "interval", "frequency", "price_basis", "timezone", "data_kind",
                       "license", "source", "collected_at", "units", "counts", "package_sha256",
                       "source_sha256s", "acquisition", "partitions"}):
        raise ETFHandoffError("Expected an original Minimal ETF version, not a revision")
    counts = dict.fromkeys(("calendar", "securities", "daily", "status"), 0)
    seen = set()
    for part in meta["partitions"]:
        table, day = key = part["table"], part["date"]
        if (part.keys() != {"table", "date", "count", "sha256"} or table not in counts or key in seen
                or type(part["count"]) is not int or part["count"] < 1):
            raise ETFHandoffError("Unexpected native ETF partition")
        sha256_text(part["sha256"], "partition")
        if table in ("daily", "status"):
            if not meta["interval"]["start"] <= session(day, "partition") <= meta["interval"]["end"]:
                raise ETFHandoffError("ETF partition outside its native interval")
        elif day is not None:
            raise ETFHandoffError("Unexpected date on an ETF directory or calendar")
        seen.add(key)
        counts[table] += part["count"]
    if digest(counts) != digest(meta["counts"]) or digest(counts) != digest(bound["coverage"]["counts"]):
        raise ETFHandoffError("Inconsistent native ETF counts")


def _check_acquisition_links(data, request_id, version):
    linked = {r for group in ACQUISITION_BINDINGS if (r := acquisition_link(data, group, request_id)) is not None}
    if linked != {version}:
        raise ETFHandoffError("ETF acquisition does not match the native plan, grant and version")


def _preflight(roots, version, selection, *, direct_binding=False, header_pin=None, bind_links=None):
    meta = (read_daily_version_header(roots.data, version, pin=header_pin) if header_pin is not None
            else read_daily_version_header(roots.data, version))
    check_publication_origin(meta, selection["data_kind"])
    if not _personal(selection):
        reject_etf_precision_outside_history(meta)
    _check_inventory(meta)
    bound = meta["acquisition"]
    plan = bound["plan"]
    symbols = [code[3:] for code in plan["codes"]]
    target = selection["interval"]
    interval = DateRange(**meta["interval"])
    if (not set(symbols) <= set(selection["etf_symbols"])
            or interval.end < target["start"] or interval.start > target["end"]
            or (not _date_view_allowed(selection) and not target["start"] <= interval.start <= interval.end <= target["end"])):
        raise ETFHandoffError("ETF version outside approved symbols or interval")
    native = plan_daily_acquisition(Namespace(
        mode="preview", asset="etf", profile="minimal", market=None, symbols=symbols,
        start=interval.start, end=interval.end, synthetic_sha256=plan["fixture_sha256"], synthetic_sdk=None,
        archive_reference=None, confirm_private_archive=None,
    ))
    grant = plan_archive_permission(native, Namespace(
        mode="offline", archive_reference=selection["archive_reference"], confirm_private_archive=native["plan_id"],
    ))
    parent = bound.get("precision_replay_of")
    if (digest(meta) != version or plan != native["plan"] or native["plan_id"] != bound["plan_id"]
            or meta["license"] != grant
            or any(meta[key] != plan[key] for key in ("source", "data_kind", "price_basis", "units", "frequency", "timezone"))
            or acquisition_request(plan, grant, parent) != bound["request_id"]):
        raise ETFHandoffError("ETF acquisition does not match the native plan, grant and version")
    if direct_binding:
        if bind_links is not None:
            for group in ACQUISITION_BINDINGS:
                bind_links(group, bound["request_id"])
        # The narrow Build route must not fall back to scanning unrelated receipts.
        _check_acquisition_links(roots.data, bound["request_id"], version)
    elif acquired_version_id(roots.data, bound["request_id"]) != version:
        raise ETFHandoffError("ETF acquisition does not match the native plan, grant and version")
    if parent is not None:
        if bind_links is not None:
            # A precision replay uses the same plan and grant as its predecessor.
            # Bind both witnesses before verifying the legacy one-or-two link rule.
            bind_links("daily_versions", parent)
            bind_links("pack_receipts", bound["precision_parent_receipt"])
            for group in ACQUISITION_BINDINGS:
                bind_links(group, acquisition_request(plan, grant))
        _preflight(roots, verify_precision_parent(roots.data, meta), selection, direct_binding=direct_binding)
    return _Pin(interval.start, interval.end, version, symbols, meta)


def read_acquired_etf_day(roots, version, receipt_id, *, day, symbols, expected_data_kind,
                          archive_reference, before_read, expected_parts=None, physical_pins=None):
    """Trusted operator only. The caller independently scopes and checks current use.

    Verify the published receipt and exact native day. Do not run an acquisition,
    open another session, or derive a new right from a private archive.
    """
    before_read()
    validate_market_roots(roots)
    owner = owner_workspace_reference(roots)
    pins = physical_pins or {}
    receipt = read_pack_receipt(roots.data, receipt_id, pin=pins.get("receipt_id"))
    if (not is_acquisition_receipt(receipt) or receipt.get("version_id") != version
            or receipt.get("data_kind") != expected_data_kind or digest(receipt) != receipt_id):
        raise ETFHandoffError("Expected the exact committed Minimal ETF receipt")
    plan = receipt["plan"]
    selection = _selection(symbols, **plan["interval"], expected_data_kind=expected_data_kind,
                           archive_reference=archive_reference)
    day = session(day, "requested ETF day")
    if not selection["interval"]["start"] <= day <= selection["interval"]["end"]:
        raise ETFHandoffError("Requested ETF day outside publication")
    before_read()
    pin = _preflight(roots, version, selection, direct_binding=True, header_pin=pins.get("version_id"))
    meta = pin.meta
    if (member_source(meta) or sorted(pin.symbols) != selection["etf_symbols"]
            or receipt["retention"] != meta["license"] or receipt["collected_at"] != meta["collected_at"]
            or receipt["package_sha256"] != meta["package_sha256"]
            or any(receipt.get(k) != v for k, v in meta["acquisition"].items())):
        raise ETFHandoffError("Incompatible ETF receipt, membership or storage")
    fields = {"daily": ["open", "close", "previous_close", "volume"], "status": ["suspended"]}
    parts = {p["table"]: p for p in meta["partitions"] if p["date"] == day and p["table"] in fields}
    if parts.keys() != fields.keys() or any(p["count"] != len(pin.symbols) for p in parts.values()):
        raise ETFHandoffError(f"Missing complete ETF day or status partition for {day}")
    if expected_parts is not None and expected_parts != {k: p["sha256"] for k, p in parts.items()}:
        raise ETFHandoffError("Authorized ETF partition binding differs")
    require_retained_parquet_refs(roots.data, [p["sha256"] for p in parts.values()])

    def current():
        if owner_workspace_reference(roots) != owner:
            raise ETFHandoffError("ETF workspace changed during day read")
        before_read()

    # _check_inventory already proved uniqueness. Keep the verified header
    # only for this call and only expose the two selected partitions.
    # As in Discovery, the header itself is not read again. The payload
    # checkpoint still runs immediately before each real partition access.
    index = {version: (meta, {(table, day): [part] for table, part in parts.items()})}
    result = {}
    for table, columns in fields.items():
        rows = read_native_etf_partition(roots.data, version, day, table, pin.symbols,
                                         ["date", "symbol", "available_at", *columns],
                                         current, expected_data_kind, index, discovery_cached_header=True,
                                         physical_pin=pins.get(table))
        if (sorted(row["symbol"] for row in rows) != selection["etf_symbols"]
                or any(row["date"] != day or row["available_at"] != meta["collected_at"] for row in rows)):
            raise ETFHandoffError("Native ETF day, receipt or members differ")
        result[table] = rows
    current()
    return result


def _personal(selection):
    return (selection["scope"] == FIELD_HANDOFF_SCOPE and selection["data_kind"] == "real"
            and selection["archive_reference"] == PERSONAL_ARCHIVE)


def _date_view_allowed(selection):
    # Exercise the same immutable narrow-view contract through approved fixtures.
    # This does not widen any real non-personal handoff or grant.
    return _personal(selection) or (selection["scope"] == FIELD_HANDOFF_SCOPE and selection["data_kind"] == "synthetic")


def verified_closed_interval(roots, key):
    """Verify a content-addressed, positive all-closed SDK calendar response."""
    proof = read_pack_receipt(roots.data, sha256_text(key, "closed calendar"))
    plan = proof["plan"]
    bounds = DateRange(**plan["interval"])
    if not personal_field_scope(plan, PERSONAL_ARCHIVE) or len(plan["codes"]) != 1:
        raise ETFHandoffError("Invalid closed-calendar source")
    preview = acquire_daily(roots, Namespace(
        mode="preview", asset="etf", profile="minimal", market=None, symbols=[plan["codes"][0][3:]],
        start=bounds.start, end=bounds.end, synthetic_sha256=None, synthetic_sdk=None,
        archive_reference=None, confirm_private_archive=None,
    ))
    grant = plan_archive_permission(preview, Namespace(
        mode="offline", archive_reference=PERSONAL_ARCHIVE, confirm_private_archive=preview["plan_id"],
    ))
    raw = canonical_json({"calendar": proof["calendar"]})
    if (settlement_bound(proof["collected_at"])[1] < bounds.end
            or digest({"scope": "etf_calendar_closed_v1", "data_kind": "real", "plan": preview["plan"],
                       "retention": grant, "plan_id": preview["plan_id"], "verified_calendar_requests": 1,
                       "calendar": confirmed_closure(raw, bounds.to_json()), "collected_at": proof["collected_at"]}) != key):
        raise ETFHandoffError("Invalid closed-calendar proof")
    return bounds


def _with_closures(plan, refs):
    if not refs:
        return plan
    if not _personal(plan) or not isinstance(refs, list) or refs != sorted(set(refs)):
        raise ETFHandoffError("Invalid closed calendar references")
    return {**plan, "closed_calendar_refs": refs}


def _closed_days(roots, plan, before_read=None):
    closed = set()
    for key in plan.get("closed_calendar_refs", []):
        if before_read:
            before_read()
        interval = verified_closed_interval(roots, key)
        left, right = max(interval.start, plan["interval"]["start"]), min(interval.end, plan["interval"]["end"])
        if left > right or (not _personal(plan) and (left, right) != (interval.start, interval.end)):
            raise ETFHandoffError("Closed calendar outside authorized dates")
        first, last = date.fromisoformat(left), date.fromisoformat(right)
        closed.update(first + timedelta(days=i) for i in range((last - first).days + 1))
    return closed


def _personal_sessions(pins, interval):
    statuses = {}
    for pin in pins:
        sessions = set(pin.meta["acquisition"]["coverage"]["personal_daily"]["exchange_sessions"])
        day = date.fromisoformat(max(pin.start, interval["start"]))
        while day.isoformat() <= min(pin.end, interval["end"]):
            key = day.isoformat()
            if statuses.setdefault(key, key in sessions) != (key in sessions):
                raise ETFHandoffError("Conflicting personal daily calendars")
            day += timedelta(days=1)
    return sorted(key for key, active in statuses.items() if active)


def _view_findings(pins, interval, key):
    return [row for pin in pins for row in pin.meta["acquisition"]["coverage"].get(key, ())
            if interval["start"] <= row["session"] <= interval["end"]]


def _personal_holes(selection, pins, closed):
    """Allow complementary observations only, never two statuses for the same ETF/day."""
    interval = selection["interval"]
    calendar = set(closed)
    sessions = _personal_sessions(pins, interval)
    if any(date.fromisoformat(day) in closed for day in sessions):
        raise ETFHandoffError("Inconsistent exchange closure")
    observed, listings = set(), {}
    for pin in pins:
        symbol, = pin.symbols
        info = pin.meta["acquisition"]["coverage"]["personal_daily"]
        listing = info["listings"][symbol]
        if listings.setdefault(symbol, listing) != listing:
            raise ETFHandoffError("Inconsistent ETF listing")
        first = date.fromisoformat(max(pin.start, interval["start"]))
        last = date.fromisoformat(min(pin.end, interval["end"]))
        calendar.update(first + timedelta(days=i) for i in range((last - first).days + 1))
        for partition in pin.meta["partitions"]:
            if partition["table"] == "status" and interval["start"] <= partition["date"] <= interval["end"]:
                point = symbol, partition["date"]
                if point in observed:
                    raise ETFHandoffError("Conflicting ETF observations")
                observed.add(point)
    span = date.fromisoformat(interval["end"]) - date.fromisoformat(interval["start"])
    if len(calendar) != span.days + 1 or set(selection["etf_symbols"]) != listings.keys():
        return [{"code": "unverified_exchange_calendar_or_listings"}]
    return [{"code": "uncovered_interval", "symbol": code, "start": day, "end": day}
            for code in selection["etf_symbols"] for day in sessions
            if day >= listings[code] and (code, day) not in observed]


def _holes(selection, pins, closed=()):
    # Calendar dates, not a union of quote dates: a missing calendar cannot
    # be interpreted as a holiday. Different funds may share a date range.
    interval = selection["interval"]
    if _personal(selection):
        return _personal_holes(selection, pins, closed)
    gaps = []
    for code in selection["etf_symbols"]:
        cursor = date.fromisoformat(interval["start"])
        for pin in pins:
            if code not in pin.symbols:
                continue
            first = date.fromisoformat(pin.start)
            if cursor > first:
                raise ETFHandoffError("Resolve overlapping ETF versions for the same symbol")
            if cursor < first:
                gaps.append({"code": "uncovered_interval", "symbol": code, "start": cursor.isoformat(),
                             "end": (first - timedelta(days=1)).isoformat()})
            cursor = date.fromisoformat(pin.end) + timedelta(days=1)
        if cursor.isoformat() <= interval["end"]:
            gaps.append({"code": "uncovered_interval", "symbol": code,
                         "start": cursor.isoformat(), "end": interval["end"]})
    return gaps


def _plan(versions, selection):
    bound = 1024 if (selection["archive_reference"] == PERSONAL_ARCHIVE and selection["data_kind"] == "real") else 64
    if not 1 <= len(versions) <= bound or len(set(versions)) != len(versions):
        raise ETFHandoffError(f"Select 1–{bound} distinct Minimal ETF price versions")
    return {**selection, "approval_scope": "verified_observation_references_only",
            "versions": sorted(sha256_text(v, "ETF version") for v in versions)}


_INCREMENT_AUDITS = ContextVar("etf_increment_audits", default=None)


@contextmanager
def incremental_shard_checks():
    """Share static facts only inside one synchronous update, never across jobs."""
    facts = {}
    token = _INCREMENT_AUDITS.set(facts)
    try:
        yield
    finally:
        facts.clear()
        _INCREMENT_AUDITS.reset(token)


def _normalized_package(root, meta, before_read):
    if before_read is not None:
        before_read()
    normalized = archived_pack(root, meta["package_sha256"])
    if not normalized:
        raise ETFHandoffError("Missing normalized Minimal ETF input")
    return normalized


def _verified_rows(root, meta, before_read):
    # A valid digest per file does not prove that the pinned partitions
    # actually represent the normalized capture verified by acquisition.
    normalized = _normalized_package(root, meta, before_read)
    warnings = meta["acquisition"]["coverage"].get("precision_warnings", ())
    expected, records = decode_daily(normalized, precision_warnings=warnings)
    if digest({k: meta[k] for k in expected}) != digest(expected):
        raise ETFHandoffError("ETF version does not match the authorized SDK evidence")
    verify_native_partitions(root, meta, records, before_read=before_read)
    return records


def _compose(roots, plan, before_read, *, members=None, bind_members=False):
    pins = sorted(_preflight(roots, v, plan) for v in plan["versions"])
    closed = _closed_days(roots, plan, before_read)
    gaps = _holes(plan, pins, closed)
    headers = {pin.version: pin.meta for pin in pins}
    evidence = evidence_receipts(roots.data, plan, headers, before_read)
    compact = any(member_source(meta) for meta in headers.values())
    if compact and not _personal(plan):
        raise ETFHandoffError("Expected a personal ETF field handoff")
    if compact and bind_members:
        members = {}
    refs = {ref["version_id"]: ref for ref in plan.get("field_references", [])}
    shards, calendar, identities, field_summaries = [], {d.isoformat(): [] for d in closed}, {}, []
    deadline = evidence_deadline(evidence.values())

    def checkpoint():
        require_current_evidence(deadline)
        if before_read is not None:
            before_read()

    # All headers first; then rederive every package digest before following
    # even one normalized package or partition reference.
    for pin in pins:
        checkpoint()
        with _native_view_check(plan, pin):
            cells = verify_minimal_capture(roots.data, pin.meta)
        if pin.version in refs:
            field_summaries.append(evidence_summary(
                pin.meta, refs[pin.version], evidence[pin.version], cells, purpose=plan["evidence_purpose"],
            ))
    # _preflight has re-established the exact version digest, current grant,
    # selection and acquisition binding. Every SDK capture was checked above.
    # Reuse only ordinary full-shard facts, never a prior permission or read.
    audits = _INCREMENT_AUDITS.get() if members is None and plan["scope"] == _SCOPE else None
    for pin in pins:
        version, symbols = pin.version, pin.symbols
        meta = pin.meta
        reuse = audits is not None and not member_source(meta)
        repeated = reuse and version in audits
        if repeated:
            # Exact same normalized and Parquet bytes as the first verified
            # decode. Reopen in the original order with each live checkpoint.
            _normalized_package(roots.data, meta, checkpoint)
            lake = market_lake(roots.data)
            for part in meta["partitions"]:
                checkpoint()
                read_market_object(lake, "daily_parquet", part["sha256"])
            proof, days, local, securities, funds = audits[version]
        else:
            with _native_view_check(plan, pin):
                rows = _verified_rows(roots.data, meta, checkpoint)
            if members is not None:
                from prajna_core.data.etf_members import collect
                collect(members, rows, plan)
            local = []
            proof, days, active = audit_daily_rows(meta, rows, version, "etf", local)
            if _personal(plan):
                # The release checks the union of authenticated status partitions
                # above. Only ignore precisely the empty slots already accounted for.
                absent = sum(map(len, active.values())) - len(rows["status"])
                quarantined = meta["acquisition"]["coverage"].get("quarantined", [])
                if absent or quarantined:
                    fields = {"daily": absent + len(quarantined)}
                    if absent:
                        fields["suspended"] = absent
                    local = [item for item in local if item != {
                        "code": "missing_daily_fields", "version_id": version, "fields": fields,
                    }]
            securities = rows["securities"]
        gaps.extend(local)
        for day, markets in days.items():
            if not plan["interval"]["start"] <= day <= plan["interval"]["end"]:
                continue
            if calendar.setdefault(day, markets) != markets:
                raise ETFHandoffError("Inconsistent ETF calendar")
        if sorted(item["symbol"] for item in securities) != sorted(symbols):
            raise ETFHandoffError("Unexpected ETF identity")
        for item in securities:
            if identities.setdefault(item["symbol"], item) != item:
                raise ETFHandoffError("Inconsistent ETF identity across shards")
        if not repeated:
            funds = summarize_etfs(symbols, pin.start, meta["collected_at"], rows)
            if reuse:
                audits[version] = proof, days, local, securities, funds
        shards.append({**proof, "securities": funds, "acquisition_plan_id": meta["acquisition"]["plan_id"],
                       "package_sha256": meta["package_sha256"], "source_assurance": source_assurance(meta)})
    context = {"scope": plan["scope"], "requests": 0, "data_kind": plan["data_kind"], "decision_ready": False,
               "formal_validation_eligible": False, "historical_coverage_verified": False, "gaps": gaps}
    if _personal(plan):
        context["exchange_sessions"] = _personal_sessions(pins, plan["interval"])
        context["quarantined"] = _view_findings(pins, plan["interval"], "quarantined")
        if warnings := _view_findings(pins, plan["interval"], "precision_warnings"):
            context["precision_warnings"] = warnings
        context["coverage_status"] = "partial" if gaps or context["quarantined"] else "complete"
        if context["exchange_sessions"] != sorted(d for d, opened in calendar.items() if opened):
            raise ETFHandoffError("ETF calendar differs from native custody")
    if refs:
        require_current_evidence(deadline)
        context.update(field_evidence=field_summaries, shadow_eligible=False)
    if gaps:
        return {**context, "status": "partial", "shards": shards, "selection": plan,
                "recovery": "Verify missing prices independently and preview a new set of authorized versions"}
    result = {**context, "status": "recorded", "plan": plan, "plan_id": digest(plan),
              "calendar_sha256": digest(calendar), "shards": shards}
    if compact and bind_members:
        from prajna_core.data.etf_layout_component import supported_target
        from prajna_core.data.etf_members import publish

        checkpoint()
        result["member_indexes"] = publish(roots.data, members, column_layout=supported_target())
        checkpoint()
    if members is not None and plan.get("evidence_purpose") == FIXTURE_EVIDENCE_PURPOSE:
        from prajna_core.data.etf_personal_fixture import fixture_member_coverage

        result["coverage_status"] = fixture_member_coverage(result, headers, evidence)
    return result


def _stored_plan(roots, version, selection, evidence_purpose=None, *, stored=None):
    if evidence_purpose is not None:
        require_evidence_scope(evidence_purpose, selection)
    if stored is None:
        stored = read_pack_receipt(roots.data, sha256_text(version, "ETF handoff version"))
    plan = _plan(stored["plan"]["versions"], selection)
    if evidence_purpose is not None:
        plan = evidence_plan(plan, evidence_purpose, stored["plan"].get("field_references"))
        plan = _with_closures(plan, stored["plan"].get("closed_calendar_refs"))
    if stored["scope"] != plan["scope"] or stored["plan"] != plan or stored["plan_id"] != digest(plan):
        raise ETFHandoffError("ETF grant or scope does not match the requested handoff")
    return plan, stored


def _check_shard_header(pin, shard, identities):
    """Check only claims derivable from immutable receipt/header metadata, never open a partition."""
    meta = pin.meta
    capture = meta["acquisition"]
    coverage = capture["coverage"]
    clock = settlement_bound(meta["collected_at"])[0].isoformat()
    status = {p["date"]: p["count"] for p in meta["partitions"] if p["table"] == "status"}
    daily = {p["date"]: p["count"] for p in meta["partitions"] if p["table"] == "daily"}
    expected_status, expected_daily = Counter(), Counter()
    funds, counts = {}, {}
    zeros = 0
    for code in capture["plan"]["codes"]:
        symbol = code[3:]
        summary = shard["securities"][symbol]
        listing = session(summary["listing"], "listing")
        if "personal_daily" in coverage and listing != coverage["personal_daily"]["listings"][symbol]:
            raise ETFHandoffError("Personal ETF listing differs from native custody")
        end = summary["delisting"]
        if end is not None:
            session(end, "delisting")
        if identities.setdefault(symbol, (listing, end)) != (listing, end):
            raise ETFHandoffError("Inconsistent ETF identities in update base")
        # The Minimal adapter uses one calendar for both exchanges. A complete
        # handoff has one status per active fund and one price unless halted.
        active = sorted(d for d in status if listing <= d and (end is None or d < end))
        absent = []
        if "personal_daily" in coverage:
            absent = [d for d in coverage["personal_daily"]["exchange_sessions"]
                      if listing <= d and (end is None or d < end) and d not in status]
        halted = sorted(set(summary["suspended_dates"]))
        isolated = {r["session"] for r in coverage.get("quarantined", []) if r["symbol"] == symbol}
        quoted = sorted(set(active) - set(halted) - isolated)
        zero = sorted(set(summary["zero_volume_dates"]))
        if not quoted or not set(halted) <= set(active) or not set(zero) <= set(quoted):
            raise ETFHandoffError("Invalid ETF observation coverage")
        expected_status.update(active)
        expected_daily.update(quoted)
        zeros += len(zero)
        funds[symbol] = {
            "exchange": "SSE" if code.startswith("sh.") else "SZSE", "listing": listing, "delisting": end,
            "calendar_starts_after_listing": pin.start > listing, "latest_settled_session": coverage["latest_settled"],
            "first_quote": quoted[0], "last_quote": quoted[-1], "first_settled_quote": quoted[0],
            "last_settled_quote": quoted[-1], "missing_dates": sorted(halted + absent + list(isolated)), "suspended_dates": halted,
            "zero_volume_dates": zero,
        }
        counts[symbol] = {"in_scope_sessions": len(active) + len(absent), "settled_quotes": len(quoted),
                          "status_only_halts": len(halted)}
    halts = expected_status.total() - expected_daily.total() - len(coverage.get("quarantined", []))
    proof = {
        **{k: meta[k] for k in ("interval", "data_kind", "source", "license", "price_basis", "collected_at",
                                "units", "package_sha256")},
        "version_id": pin.version, "acquisition_plan_id": capture["plan_id"], "source_assurance": source_assurance(meta),
        "clock_basis": capture["plan"]["clock"], "last_evidence_at": dict.fromkeys(ETF_OBSERVATION_FIELDS, clock),
        "first_observation": coverage["first_observation"], "last_observation": coverage["available_through"],
        "identities": len(funds), "active_identities": len(funds), "status_only_halts": halts,
        "dated_delisting_identities": sum(item["delisting"] is not None for item in funds.values()),
        "securities": funds, "etf_coverage": counts,
    }
    if (expected_status != status or expected_daily != daily or halts != coverage["suspended_rows"]
            or zeros != coverage["zero_volume_rows"] or digest(shard) != digest(proof)):
        raise ETFHandoffError("ETF update base does not match original shard evidence")


def preflight_etf_increment(roots, version, *, through, additions, as_of, **scope):
    """Validate every source header before payload access. Returns only IDs, never read authority."""
    validate_market_roots(roots)
    selection = _selection(**scope)
    now, bound = settlement_bound(as_of)
    end = selection["interval"]["end"]
    if not end <= session(through, "through") <= bound:
        raise ETFHandoffError("Extend only to an authorized settled date")
    base, stored = _stored_plan(roots, version, selection)
    # A new hash for a modified receipt is not a native publication. Require
    # the exact envelope and strict JSON types (false is not a request count).
    envelope = {"scope": _SCOPE, "requests": 0, "data_kind": selection["data_kind"], "status": "recorded",
                "decision_ready": False, "formal_validation_eligible": False, "historical_coverage_verified": False,
                "gaps": [], "plan": base, "plan_id": digest(base), "shards": stored["shards"],
                "calendar_sha256": sha256_text(stored["calendar_sha256"], "calendar")}
    if digest(envelope) != version or not isinstance(stored["shards"], list):
        raise ETFHandoffError("Invalid ETF update base receipt")
    target = {**selection, "interval": DateRange(selection["interval"]["start"], through).to_json()}
    plan = _plan([*base["versions"], *additions], target)
    pins = []
    for key in plan["versions"]:
        pin = _preflight(roots, key, selection if key in base["versions"] else target)
        if key in additions and pin.start <= end:
            raise ETFHandoffError("Overlapping ETF updates and corrections require a separate verified replacement")
        collected, settled = settlement_bound(pin.meta["collected_at"])
        if collected > now or pin.end > settled:
            raise ETFHandoffError("ETF evidence is outside the authorized clock")
        pins.append(pin)
    ordered = sorted(pins)
    _holes(plan, ordered)
    original = [pin for pin in ordered if pin.version in base["versions"]]
    if _holes(base, original):
        raise ETFHandoffError("Incomplete ETF update base")
    identities = {}
    for pin, shard in zip(original, stored["shards"], strict=True):
        _check_shard_header(pin, shard, identities)
    # When at least one ETF is active throughout, the adapter's shared SSE/SZSE
    # calendar is also determined by the complete status partition index.
    # Outside listed lifetimes only the full capture can attest open days.
    start = base["interval"]["start"]
    if any(listing <= start and (not out or out > end) for listing, out in identities.values()):
        days = {part["date"] for pin in original for part in pin.meta["partitions"] if part["table"] == "status"}
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        dates = ((first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1))
        if digest({d: ["SSE", "SZSE"] if d in days else [] for d in dates}) != stored["calendar_sha256"]:
            raise ETFHandoffError("ETF update base calendar does not match the status index")
    return plan["versions"]


def read_field_handoff_headers(roots, version, before_read, *, purpose=FIELD_EVIDENCE_PURPOSE, price_bindings=None):
    """Authenticated operator metadata only. Never recompose an unsplit payload."""
    before_read()
    version = sha256_text(version, "ETF field handoff")
    if price_bindings is not None:
        lake = market_lake(roots.data)
        receipt_pin = _object_binding(lake, "pack_receipts", version)
        stored = read_pack_receipt(roots.data, version, pin=receipt_pin)
    else:
        stored = read_pack_receipt(roots.data, version)
    bind_links = None
    if price_bindings is not None and "member_indexes" not in stored:
        from prajna_core.data.etf_members import layout

        plan = stored["plan"]
        parents = plan.get("date_view", {}).get("parents", [version])
        if len(parents) == 1 and layout(roots.data, parents[0]) is not None:
            price_bindings["pack_receipts", version] = receipt_pin
            if parents[0] != version:
                price_bindings["pack_receipts", parents[0]] = _object_binding(lake, "pack_receipts", parents[0])
            bind_links = _bind_price_plan(lake, plan, price_bindings)
    if "date_view" in stored["plan"]:
        if purpose != FIELD_EVIDENCE_PURPOSE:
            raise ETFHandoffError("Expected the exact bundled ETF fixture handoff")
        return _read_date_view_headers(roots, stored, before_read, bind_links=bind_links)
    return _read_recorded_headers(roots, stored, before_read, purpose=purpose, bind_links=bind_links)


def _read_recorded_headers(roots, stored, before_read, *, purpose=FIELD_EVIDENCE_PURPOSE,
                           date_view=None, bind_links=None):
    plan = stored["plan"]
    selected = _selection(plan["etf_symbols"], **plan["interval"], expected_data_kind=plan["data_kind"],
                          archive_reference=plan["archive_reference"])
    expected = evidence_plan(_plan(plan["versions"], selected), purpose, plan.get("field_references"))
    expected = _with_closures(expected, plan.get("closed_calendar_refs"))
    if date_view is not None:
        expected["date_view"] = date_view
    if (stored["scope"] != FIELD_HANDOFF_SCOPE or stored["data_kind"] != plan["data_kind"] or plan != expected
            or stored["status"] != "recorded" or stored["gaps"] != []
            or digest(plan) != stored["plan_id"] or stored["decision_ready"] is not False
            or stored["formal_validation_eligible"] is not False
            or stored["historical_coverage_verified"] is not False or stored["shadow_eligible"] is not False
            or type(stored["requests"]) is not int or stored["requests"] != 0):
        raise ETFHandoffError("A recorded native ETF field handoff is required")
    sha256_text(stored["calendar_sha256"], "calendar")
    pins = []
    for v in plan["versions"]:
        before_read()
        bind = bind_links.get(v) if bind_links is not None else None
        pins.append(_preflight(roots, v, plan, direct_binding=True, bind_links=bind))
    pins.sort()
    if _personal(plan) and (stored["exchange_sessions"] != _personal_sessions(pins, plan["interval"])
                            or stored["quarantined"] != _view_findings(pins, plan["interval"], "quarantined")
                            or stored.get("precision_warnings", []) != _view_findings(pins, plan["interval"], "precision_warnings")
                            or stored["coverage_status"] != ("partial" if _view_findings(pins, plan["interval"], "quarantined") else "complete")):
        raise ETFHandoffError("ETF calendar differs from native custody")
    bare = {pin.version: pin.meta for pin in pins}
    if any(member_source(meta) for meta in bare.values()) and "member_indexes" not in stored:
        raise ETFHandoffError("Missing ETF member publication")
    if _holes(plan, pins, _closed_days(roots, plan, before_read)) or [pin.version for pin in pins] != [item["version_id"] for item in stored["shards"]]:
        raise ETFHandoffError("Incomplete native ETF field handoff")
    identities = {}
    for pin, shard in zip(pins, stored["shards"], strict=True):
        _check_shard_header(pin, shard, identities)
    receipts, summaries = recorded_evidence(roots.data, plan, bare, before_read)
    if digest(summaries) != digest(stored["field_evidence"]):
        raise ETFHandoffError("Frozen ETF evidence summaries do not match their references")
    if date_view is not None:
        # The frozen projection hashes facts in _derive_date_view's shard
        # order. Field references alone are sorted by version ID.
        receipts = {pin.version: receipts[pin.version] for pin in pins}
    return stored, bare, receipts


def _date_view_parents(sources):
    parents = sorted(sha256_text(key, "parent ETF handoff") for key in sources)
    if not 1 <= len(parents) <= 64 or len(parents) != len(set(parents)):
        raise ETFHandoffError("Select distinct recorded ETF parent handoffs")
    return parents


def check_date_view_owner(roots, owner):
    """Check the exact current or proven predecessor owner of a bounded read."""
    if owner_workspace_reference(roots) == owner:
        return
    if owner not in (previous_overlap_owners(roots) or ()):
        raise ETFHandoffError("Cannot verify the original ETF date-view owner")


def _date_view_checkpoint(roots, owner, before_read, *, allow_previous=False):
    def checkpoint():
        if before_read is not None:
            before_read()
        if allow_previous:
            check_date_view_owner(roots, owner)
        elif owner_workspace_reference(roots) != owner:
            raise ETFHandoffError("ETF date view requires the current owner to publish")
    return checkpoint


def _date_view_parent(roots, key, checkpoint, bind_links):
    try:
        original = read_pack_receipt(roots.data, key)
        if "date_view" in original["plan"] or not _personal(original["plan"]):
            raise ETFHandoffError("Not an original fully verified personal handoff")
        return _read_recorded_headers(roots, original, checkpoint, bind_links=bind_links)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError):
        raise ETFHandoffError(f"Cannot verify ETF date-view parent {key}; restore the original custody") from None


def _overlaps(left, right):
    return left["start"] <= right["end"] and right["start"] <= left["end"]


def _derive_date_view(roots, selected, sources, owner, before_read, *, allow_previous=False, bind_links=None):
    """Verify prior custody metadata only. Never check current raw package integrity here."""
    parents = _date_view_parents(sources)
    if (selected["data_kind"], selected["archive_reference"]) != ("real", PERSONAL_ARCHIVE):
        raise ETFHandoffError("ETF date views require recorded personal local market custody")
    checkpoint = _date_view_checkpoint(roots, owner, before_read, allow_previous=allow_previous)
    logical = selected["interval"]
    wanted = set(selected["etf_symbols"])
    members, closures, outside_objects = {}, set(), set()
    for key in parents:
        checkpoint()
        original, headers, receipts = _date_view_parent(roots, key, checkpoint, bind_links)
        parent_plan = original["plan"]
        refs = {r["version_id"]: r for r in parent_plan["field_references"]}
        summaries = {r["version_id"]: r for r in original["field_evidence"]}
        contributes = False
        for shard in original["shards"]:
            version = shard["version_id"]
            native = headers[version]["interval"]
            symbols = set(shard["securities"])
            outside_objects.update(p["sha256"] for p in headers[version]["partitions"]
                                   if p["date"] is None or not logical["start"] <= p["date"] <= logical["end"])
            if not symbols & wanted or not _overlaps(native, logical):
                continue
            start, end = max(native["start"], logical["start"]), min(native["end"], logical["end"])
            limit = parent_plan["interval"]
            if not symbols <= wanted or not limit["start"] <= start <= end <= limit["end"]:
                raise ETFHandoffError(
                    f"ETF {','.join(sorted(symbols))} shard {version} has no approved date view for {start}..{end}"
                )
            member = (headers[version], receipts[version], refs[version], shard, summaries[version])
            if members.setdefault(version, member) != member:
                raise ETFHandoffError("Conflicting ETF parent evidence for the exact shard")
            contributes = True
        if not contributes:
            raise ETFHandoffError("ETF parent does not cover any requested member and dates")
        for ref in parent_plan.get("closed_calendar_refs", ()):
            checkpoint()
            span = verified_closed_interval(roots, ref).to_json()
            if _overlaps(span, logical):
                closures.add(ref)
    pins = sorted(_Pin(meta["interval"]["start"], meta["interval"]["end"], version,
                               sorted(shard["securities"]), meta)
                  for version, (meta, _, _, shard, _) in members.items())
    for pin in pins:
        for part in pin.meta["partitions"]:
            day = part["date"]
            if day and logical["start"] <= day <= logical["end"] and part["sha256"] in outside_objects:
                raise ETFHandoffError(
                    f"ETF {','.join(pin.symbols)} shard {pin.version} cannot separate the native object on {day}"
                )
    plan = evidence_plan(_plan(list(members), selected), FIELD_EVIDENCE_PURPOSE,
                                 [r for _, _, r, _, _ in members.values()])
    plan = _with_closures(plan, sorted(closures))
    fields = list(PERSONAL_FIELDS)
    if all("etf_volume" in pin.meta["acquisition"]["coverage"]["personal_daily"].get("development_fields", ())
           for pin in pins):
        fields = sorted([*fields, "etf_volume"])
    plan["date_view"] = {"scope": _DATE_VIEW_SCOPE, "parents": parents, "owner": owner, "fields": fields}
    closed = _closed_days(roots, plan, checkpoint)
    gaps = _holes(plan, pins, closed)
    if gaps:
        gap = gaps[0]
        if gap["code"] == "uncovered_interval":
            raise ETFHandoffError(f"ETF date view has no observation for {gap['symbol']} on {gap['start']}")
        raise ETFHandoffError(f"ETF date view lacks a verified calendar or listing for {logical['start']}..{logical['end']}")
    if isolated := _view_findings(pins, logical, "quarantined"):
        item = isolated[0]
        raise ETFHandoffError(f"ETF {item['symbol']} has quarantined observations on {item['session']}")
    open_days = _personal_sessions(pins, logical)
    if not open_days:
        raise ETFHandoffError("ETF date view contains no open sessions")
    opened = set(open_days)
    first, last = (date.fromisoformat(logical[k]) for k in ("start", "end"))
    days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    calendar = {day: ["SSE", "SZSE"] if day in opened else [] for day in days}
    checkpoint()
    report = {
        "scope": plan["scope"], "requests": 0, "data_kind": "real", "status": "recorded", "plan": plan,
        "plan_id": digest(plan), "calendar_sha256": digest(calendar), "exchange_sessions": open_days,
        "coverage_status": "complete", "quarantined": [], "gaps": [], "historical_coverage_verified": False,
        "decision_ready": False, "formal_validation_eligible": False, "shadow_eligible": False,
        "shards": [members[p.version][3] for p in pins], "field_evidence": [members[p.version][4] for p in pins],
        "verification": {"source": "prior_full_handoff", "market_payload_reads": 0},
    }
    if warnings := _view_findings(pins, logical, "precision_warnings"):
        report["precision_warnings"] = warnings
    return report, {p.version: members[p.version][0] for p in pins}, {p.version: members[p.version][1] for p in pins}


def _object_binding(lake, group, key):
    path = market_object(lake, market_key(group, key))
    try:
        return file_identity(path.lstat())
    except FileNotFoundError:
        # Older intakes may have only one witness. Bind absence too, so the
        # original pair cannot silently degrade or change during this run.
        if group in ACQUISITION_BINDINGS:
            return None
        raise


def _bind_price_plan(lake, plan, bindings):
    """Keep only the selected dependencies when the full parent is verified."""
    def bind(group, key):
        identity = _object_binding(lake, group, key)
        if bindings.setdefault((group, key), identity) != identity:
            raise ETFHandoffError("Changed admitted ETF source object")

    for ref in plan["field_references"]:
        bind("daily_versions", ref["version_id"])
        bind("pack_receipts", ref["receipt_id"])
    for key in plan.get("closed_calendar_refs", ()):
        bind("pack_receipts", key)
    return dict.fromkeys(plan["versions"], bind)


def read_migrated_view(roots, version, parent, current):
    """Admit only the exact shards named by a sealed single-parent date view."""
    lake = market_lake(roots.data)
    current()
    bindings = {("pack_receipts", version): _object_binding(lake, "pack_receipts", version)}
    child = read_pack_receipt(roots.data, version)
    plan = child["plan"]
    view = plan["date_view"]
    if (not _personal(plan) or view["scope"] != _DATE_VIEW_SCOPE or view["parents"] != [parent]
            or not set(PERSONAL_FIELDS) <= set(view["fields"])):
        raise ETFHandoffError("Expected the exact personal ETF date view")
    check_date_view_owner(roots, view["owner"])
    current()
    bindings["pack_receipts", parent] = _object_binding(lake, "pack_receipts", parent)
    original = read_pack_receipt(roots.data, parent)
    base = original["plan"]
    if ("date_view" in base or not _personal(base) or base["interval"] != plan["interval"]
            or digest(base) != original["plan_id"] or original["status"] != "recorded"
            or not set(plan.get("closed_calendar_refs", ())) <= set(base.get("closed_calendar_refs", ()))):
        raise ETFHandoffError("Invalid original ETF archive binding")
    # The receipt digests commit to the complete intake checks. A sibling's
    # historical capture is not an input to this basket's price projection.
    wanted = set(plan["etf_symbols"])
    selected = [row for row in original["shards"] if wanted.intersection(row["securities"])]
    refs = {row["version_id"]: row for row in base["field_references"]}
    if selected != child["shards"] or any(refs.get(r["version_id"]) != r for r in plan["field_references"]):
        raise ETFHandoffError("Changed original ETF shard selection")
    bind_links = _bind_price_plan(lake, plan, bindings)
    result = _read_recorded_headers(roots, child, current, date_view=view, bind_links=bind_links)
    current()
    pins = tuple(bindings.items())
    check_view_bindings(roots, pins, result[1], plan)
    return result, original, pins


def check_view_bindings(roots, bindings, headers, plan):
    """Observe admitted objects and live acquisition links, without decoding archives again."""
    lake = market_lake(roots.data)
    for (group, key), identity in bindings:
        if _object_binding(lake, group, key) != identity:
            raise ETFHandoffError("Changed admitted ETF source object")
    for key, header in headers.items():
        acquisition = header["acquisition"]
        if acquisition.get("precision_replay_of") is not None:
            # Also recheck predecessor evidence and its current use conditions.
            _preflight(roots, key, plan, direct_binding=True)
        else:
            _check_acquisition_links(roots.data, acquisition["request_id"], key)


def read_independent_headers(roots, version, parent, before_read):
    """Require the exact one-parent date view before deriving its headers."""
    before_read()
    stored = read_pack_receipt(roots.data, version)
    if stored["plan"].get("date_view", {}).get("parents") != [parent]:
        raise ETFHandoffError("Independent ETF history requires the exact direct parent")
    return _read_date_view_headers(roots, stored, before_read)


def _read_date_view_headers(roots, stored, before_read, *, bind_links=None):
    plan = stored["plan"]
    view = plan["date_view"]
    selected = _selection(plan["etf_symbols"], **plan["interval"], expected_data_kind=plan["data_kind"],
                                  archive_reference=plan["archive_reference"])
    report, headers, receipts = _derive_date_view(roots, selected, view["parents"], view["owner"], before_read,
                                                 allow_previous=True, bind_links=bind_links)
    if digest(report) != digest(stored):
        raise ETFHandoffError("ETF date view no longer matches its exact approved custody")
    return report, headers, receipts


def publish_frozen_subset_reference(roots, symbols, dates, parent, checkpoint):
    """Only prior handoff metadata is used; no acquisition, repair or payload-read fallback."""
    selected = _selection(symbols, **dates.to_json(), expected_data_kind="real", archive_reference=PERSONAL_ARCHIVE)
    owner = owner_workspace_reference(roots)
    report, _, _ = _derive_date_view(roots, selected, [parent], owner, checkpoint)
    return archive_pack_receipt(roots.data, report, before_write=_date_view_checkpoint(roots, owner, checkpoint))


def publish_frozen_subset_reference_locked(roots, symbols, dates, parent, checkpoint):
    """Publish the same exact custody receipt under an already acquired writer lock."""
    selected = _selection(symbols, **dates.to_json(), expected_data_kind="real", archive_reference=PERSONAL_ARCHIVE)
    owner = owner_workspace_reference(roots)
    report, _, _ = _derive_date_view(roots, selected, [parent], owner, checkpoint)
    return archive_pack_receipt_locked(market_lake(roots.data), report,
                                       before_write=_date_view_checkpoint(roots, owner, checkpoint))


def _initialize_date_view(roots, args, selection, before_read):
    if (not (args.preview or args.execute) or args.etf_evidence_purpose is not None or args.source is not None
            or args.etf_field_references is not None or (args.preview and args.confirm_private_archive is not None)):
        raise ETFHandoffError("Preview or confirm an exact ETF date view with recorded parents only")
    owner = owner_workspace_reference(roots)
    report, _, _ = _derive_date_view(roots, selection, args.derive_etf_date_view, owner, before_read)
    if args.preview:
        return {**report, "status": "planned", "estimate": {"requests": 0, "market_payload_reads": 0}}
    if report["plan_id"] != args.confirm_private_archive:
        raise ETFHandoffError("Confirm the exact ETF date view plan")
    version = archive_pack_receipt(roots.data, report, before_write=_date_view_checkpoint(roots, owner, before_read))
    return {**report, "etf_handoff_version": version}


def read_etf_handoff(roots, version, *, symbols, start, end, expected_data_kind, archive_reference, before_read=None,
                     evidence_purpose=None, allow_metadata_date_view=False, legacy_members=None):
    """Verify the complete handoff, or explicitly reread an owner-local metadata view."""

    validate_market_roots(roots)
    selection = _selection(symbols, start, end, expected_data_kind, archive_reference)
    try:
        if evidence_purpose is not None:
            require_evidence_scope(evidence_purpose, selection)
        stored = read_pack_receipt(roots.data, sha256_text(version, "ETF handoff version"))
        if "date_view" in stored["plan"]:
            if not allow_metadata_date_view:
                raise ETFHandoffError("A Discovery date view is not a full ETF archive replay")
            plan = stored["plan"]
            if any(plan[name] != selection[name] for name in ("etf_symbols", "interval", "archive_reference", "data_kind")):
                raise ETFHandoffError("ETF date view does not match the exact approved scope")
            if evidence_purpose not in (None, FIELD_EVIDENCE_PURPOSE):
                raise ETFHandoffError("ETF date view is for historical Discovery only")
            expected, _, _ = _read_date_view_headers(roots, stored, before_read)
            return {**expected, "etf_handoff_version": version}
        plan, _ = _stored_plan(roots, version, selection, evidence_purpose, stored=stored)
        members = {} if "member_indexes" in stored else legacy_members
        expected = _compose(roots, plan, before_read, members=members)
        if "member_indexes" in stored:
            from prajna_core.data.etf_members import verify_members

            verify_members(roots.data, stored["member_indexes"], members, before_read)
            expected["member_indexes"] = stored["member_indexes"]
        elif any(member_source(read_daily_version_header(roots.data, v)) for v in plan["versions"]):
            raise ETFHandoffError("Missing ETF member publication")
        if digest(expected) != version:
            raise ETFHandoffError("ETF handoff no longer matches its verified evidence")
        return {**expected, "etf_handoff_version": version}
    except FieldEvidencePermissionError as exc:
        raise ETFHandoffError(str(exc)) from None
    except (KeyError, AttributeError, TypeError, RecursionError) as exc:
        raise ETFHandoffError("Invalid ETF handoff receipt") from exc


def initialize_etf_handoff(roots, args, emit, *, before_read=None):
    if any(getattr(args, name) is not None for name in (
        "profile", "pack", "collector_port", "timeout", "market", "synthetic_sha256", "synthetic_sdk",
        "input_source", "directory_version", "reported_version", "sha256", "resume_history",
        "share_event_versions", "share_report_versions", "etf_price_versions",
    )):
        raise ETFHandoffError("Select only Minimal ETF versions, scope and archive grant")
    scope = dict(symbols=args.etf_symbols, start=args.start, end=args.end, expected_data_kind=args.expect_data_kind,
                 archive_reference=args.archive_reference)
    if getattr(args, "derive_etf_date_view", None) is not None:
        return _initialize_date_view(roots, args, _selection(**scope), before_read)
    purpose = getattr(args, "etf_evidence_purpose", None)
    if purpose == FIXTURE_EVIDENCE_PURPOSE:
        raise ETFHandoffError("Use the named personal ETF fixture intake")
    field_refs = getattr(args, "etf_field_references", None)
    if args.etf_handoff_version is not None:
        if not args.offline or args.confirm_private_archive is not None or field_refs is not None:
            raise ETFHandoffError("Use the exact ETF handoff offline")
        return read_etf_handoff(roots, args.etf_handoff_version, **scope, before_read=before_read,
                                evidence_purpose=purpose, allow_metadata_date_view=True)
    if not (args.preview or args.execute):
        raise ETFHandoffError("Preview or approve the exact ETF handoff")
    try:
        plan = _plan(args.publish_etf, _selection(**scope))
        if purpose is not None or field_refs is not None:
            plan = evidence_plan(plan, purpose, field_refs)
        if args.confirm_private_archive != (None if args.preview else digest(plan)):
            raise ETFHandoffError("Confirm the exact ETF handoff plan")
        result = _compose(roots, plan, before_read, bind_members=args.execute)
    except FieldEvidencePermissionError as exc:
        raise ETFHandoffError(str(exc)) from None
    except (KeyError, AttributeError, TypeError, RecursionError) as exc:
        raise ETFHandoffError("Expected a Minimal ETF acquisition") from exc
    if result["status"] != "recorded":
        return result
    estimate = {"requests": 0, "new_market_versions": 0, "shards": len(args.publish_etf)}
    if args.preview:
        return {**result, "status": "planned", "estimate": estimate}
    emit({"event": "estimate", "scope": plan["scope"], **estimate})
    version = archive_pack_receipt(roots.data, result)
    return {**result, "etf_handoff_version": version}


def preflight_personal_shards(roots, refs, start, end, *, symbols):
    """Before a transfer verify all selected old bindings, receipts and retained bytes."""
    selected = _selection(symbols, start, end, "real", PERSONAL_ARCHIVE)
    plan = evidence_plan(_plan([r["version_id"] for r in refs], selected), FIELD_EVIDENCE_PURPOSE, refs)
    pins = [_preflight(roots, v, plan, direct_binding=True) for v in plan["versions"]]
    evidence_receipts(roots.data, plan, {pin.version: pin.meta for pin in pins})
    for pin in pins:
        with _native_view_check(plan, pin):
            bound = acquired_version(roots.data, pin.meta["acquisition"]["request_id"], allow_personal_precision=True)
            if not bound or bound["version_id"] != pin.version:
                raise ETFHandoffError("Restore the previously approved ETF acquisition")


def member_inputs(report, symbol):
    """Same member, logical window and exact physical source and evidence references."""
    plan = report["plan"]
    versions = {shard["version_id"] for shard in report["shards"] if symbol in shard["securities"]}
    refs = sorted((ref["version_id"], ref["receipt_id"], ref["field_evidence_id"])
                  for ref in plan["field_references"] if ref["version_id"] in versions)
    return symbol, plan["interval"]["start"], plan["interval"]["end"], tuple(refs)


def publish_personal_history(roots, refs, start, end, closed=(), *, symbols, candidates=None):
    """Run the same physical and evidence checks as an approved manual handoff."""
    selected = _selection(symbols, start, end, "real", PERSONAL_ARCHIVE)
    plan = evidence_plan(_plan([r["version_id"] for r in refs], selected), FIELD_EVIDENCE_PURPOSE, refs)
    from prajna_core.data.etf_members import publish

    members = {}
    report = _compose(roots, _with_closures(plan, sorted(closed)), None, members=members)
    if report["status"] == "recorded":
        from prajna_core.data.etf_layout_component import supported_target

        contiguous = supported_target()
        # Candidate indexes are hints. Recheck against the newly authenticated
        # rows before accepting a single pin. Never re-encode unchanged history.
        retained = {}
        if candidates:
            from prajna_core.data.etf_members import verify_members

            for symbol in members:
                pin = candidates.get(member_inputs(report, symbol))
                if pin is not None:
                    retained[symbol] = pin
            if retained:
                verify_members(roots.data, retained, {s: members[s] for s in retained}, for_publication=True)
        changed = {s: days for s, days in members.items() if s not in retained}
        report["member_indexes"] = {**retained, **publish(roots.data, changed, column_layout=contiguous)}
        report["etf_handoff_version"] = archive_pack_receipt(roots.data, report)
    return report


def _acquire_fixture_window(roots, start, end, recipe, symbols):
    options = Namespace(
        mode="preview", asset="etf", profile="minimal", market=None, symbols=list(symbols),
        start=start, end=end, synthetic_sha256=fixture_sha256(start, end, recipe=recipe, symbols=symbols),
        synthetic_sdk=None, bundled_personal_etf_fixture=True, archive_reference=None, confirm_private_archive=None,
    )
    planned = acquire_daily(roots, options)
    options.mode = "execute"
    options.archive_reference = FIXTURE_ARCHIVE
    options.confirm_private_archive = planned["plan_id"]
    captured = acquire_daily(roots, options)
    if (captured["status"] != "recorded" or captured["data_kind"] != "synthetic" or captured["requests"] != 0):
        raise ETFHandoffError("Bundled ETF fixture did not complete its offline acquisition")
    return {key: captured[key] for key in ("version_id", "receipt_id", "field_evidence_id")}


def publish_personal_fixture(roots, *, before_read, recipe=FIXTURE_NAME):
    """Publish only the package's fixed synthetic windows, under the owner's current rights."""
    windows = fixture_windows(recipe)
    refs = []
    for start, end, symbols in fixture_shards(recipe):
        before_read()
        refs.append(_acquire_fixture_window(roots, start, end, recipe, symbols))
    selected = _selection(fixture_symbols(recipe), windows[0][0], windows[-1][1], "synthetic", FIXTURE_ARCHIVE)
    plan = evidence_plan(_plan([ref["version_id"] for ref in refs], selected), FIXTURE_EVIDENCE_PURPOSE, refs)
    from prajna_core.data.etf_members import publish

    members = {}
    report = _compose(roots, plan, before_read, members=members)
    if report["status"] != "recorded":
        raise ETFHandoffError("Bundled ETF fixture did not complete its offline handoff")
    before_read()
    import os

    from prajna_core.data.etf_personal_fixture import TWELVE_FIXTURE_NAME

    experiment = recipe == TWELVE_FIXTURE_NAME and os.environ.get("PRAJNA_TEST_LAYOUT430") == "1"
    report["member_indexes"] = publish(roots.data, members, column_layout=experiment)
    before_read()
    return {**report, "etf_handoff_version": archive_pack_receipt(roots.data, report)}
