"""Acquire sparse mixed-basket bars without treating vendor dates as authority."""

from bisect import bisect_right
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from prajna_core.adapters import a_stock_data, legacy_v1
from prajna_core.contracts.data import CN_MARKETS, DataRequirement, DateRange
from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.acquisition_progress import AcquisitionTask, acquisition_progress
from prajna_core.data.history_build import (
    archive_references,
    publish_history_build,
    read_history_build,
)
from prajna_core.data.observed_archive import (
    ObservedArchive,
    Range,
    missing_windows,
    overlaps,
    requested_range,
)
from prajna_core.data.provider_build import ProviderBuildWriter, provider_build_writer

DATE_AXIS = "observed_union"
_OBSERVED_BUILD_VERSION = 3
# A finite search floor for the supported modern Shanghai/Shenzhen securities,
# not a listing date and not proof of coverage from the vendor.
PROBE_START = "1990-01-01"
_LIMITS = ["all_symbols_missing_same_day_is_undetectable"]


def _security(symbol: str) -> tuple[str, bool]:
    for etf in (True, False):
        for exchange in ("SSE", "SZSE"):
            try:
                legacy_v1.stock_code(exchange, symbol, etf=etf)
            except ValueError:
                continue
            return exchange, etf
    raise ValueError(f"{symbol!r} is outside the supported Shanghai/Shenzhen stocks and ETFs.")


def _span(days: list[str]) -> dict | None:
    return {"start": days[0], "end": days[-1], "sessions": len(days)} if days else None


def _report(requirement: DataRequirement, collected_at: str, data_kind: str) -> dict:
    if (
        requirement.date_axis != DATE_AXIS or requirement.market not in CN_MARKETS
        or requirement.frequency not in ("1d", "daily") or requirement.price_basis != "unadjusted"
        or "bars" not in requirement.data_kinds or "fundamentals" in requirement.data_kinds
    ):
        raise ValueError("Observed history requires daily raw bars for supported Shanghai/Shenzhen securities.")
    settled = legacy_v1.latest_settled_day(
        legacy_v1.evidence_instant(collected_at, "collected_at").astimezone(legacy_v1.CN_TZ),
    )
    auto = requirement.history_range == "auto"
    target = DateRange(PROBE_START, settled) if auto else requirement.history_range
    if target.end > settled:
        raise ValueError("Observed query end exceeds the settled bound.")
    symbols = {}
    for symbol in requirement.universe:
        exchange, etf = _security(symbol)
        symbols[symbol] = {"exchange": exchange, "security_type": "etf" if etf else "stock", "history": None}
    return {
        "scope": "observed", "data_kind": data_kind, "date_axis": DATE_AXIS,
        "query_interval": target.to_json(), "query_basis": "provider_probe" if auto else "explicit",
        "query_is_coverage_evidence": False, "settled_through": settled, "collected_at": collected_at,
        "limits": list(_LIMITS), "symbols": symbols, "common_interval": None, "nav_start": None,
        "formal_validation_eligible": False,
    }


def preview_observed_history(requirement: DataRequirement, *, collected_at: str) -> dict:
    """Preview the query boundaries without a market request or local writes."""
    data_kind = "synthetic" if legacy_v1.provider_test_url() else "real"
    return {"status": "planned", **_report(requirement, collected_at, data_kind)}


def _available_at(day: str, *, etf: bool) -> str:
    # Explicit approximation for the first observation, not an authoritative
    # publication timestamp. Recovered or changed values need later evidence.
    hour = legacy_v1.FINALIZATION.isoformat() if etf else "15:00:00"
    return f"{day}T{hour}+08:00"


def _symbol_rows(
    writer: ProviderBuildWriter, refs: list[dict], symbol: str, target: Range, *, exchange: str, etf: bool,
    namespace: str, data_kind: str,
) -> tuple[list[dict], list[dict]]:
    rows, visits = [], []
    host_urls = {host + "/appstock/app/fqkline/get" for host in legacy_v1.TENCENT_HOSTS}
    seen_through = ""
    for ref in sorted(refs, key=requested_range):
        first, last = requested_range(ref)
        request = ref["request"]
        if (ref["scope"] != "observed" or ref["data_kind"] != data_kind or ref["namespace"] != namespace
                or ref["kind"] != "observed_prices" or ref["provider"] != legacy_v1.TENCENT
                or ref["source"] not in host_urls or (request["exchange"], request["symbol"]) != (exchange, symbol)
                or first > last or first <= seen_through):
            raise ValueError("Invalid or overlapping observed price-window provenance.")
        seen_through = last
        if not overlaps((first, last), target):
            raise ValueError("Observed Build includes an unrelated price window.")
        prices = a_stock_data.parse_tencent_window(
            writer.archived(ref), exchange, symbol, request["start"], request["end"], etf=etf,
        )
        lo, hi = max(first, target[0]), min(last, target[1])
        selected = [row for row in prices if lo <= row["date"] <= hi]
        visits.append({"start": lo, "end": hi, "rows": len(selected), "outcome": "success" if selected else "empty"})
        for row in selected:
            day = row["date"]
            assumed_at = _available_at(day, etf=etf)
            if legacy_v1.evidence_instant(assumed_at, "settled_at") > legacy_v1.evidence_instant(
                ref["collected_at"], "collected_at",
            ):
                raise ValueError("Observed raw bar was acquired before settlement.")
            late = _recovered_at(ref, day)
            rows.append({
                **row, "symbol": symbol, "trading_status": "unknown", "price_sha256": ref["sha256"],
                "available_at": late or assumed_at,
                "availability_basis": "observed_at_collection" if late else "assumed_initial_settlement",
            })
    return rows, visits


def _adjusted(
    rows: list[dict], factors: list[dict], factor_receipt: dict, *,
    etf: bool, build_version: int = _OBSERVED_BUILD_VERSION,
) -> list[dict]:
    effective = [row["date"] for row in factors]
    adjusted = []
    for row in rows:
        choice = bisect_right(effective, row["date"]) - 1
        if choice < 0:
            continue
        terms = factors[choice]
        multiplier = terms["split"] if etf else terms["factor"]
        offset = terms["dividend"] if etf else 0.0
        close = (row["close"] + offset) * multiplier
        if 0 < close < float("inf"):
            opening = (row["open"] + offset) * multiplier
            adjusted.append({
                "symbol": row["symbol"], "date": row["date"], "adjusted_close": close,
                **({"adjusted_open": opening} if build_version >= 3 and 0 < opening < float("inf") else {}),
                "price_basis": "backward_adjusted", "role": "retrospective_valuation_only",
                "factor_effective_date": terms["date"], "factor_sha256": factor_receipt["sha256"],
                "available_at": max(
                    (factor_receipt["collected_at"], row["available_at"]),
                    key=lambda stamp: legacy_v1.evidence_instant(stamp, "adjusted close availability"),
                ),
            })
    return adjusted


def _factor_url(exchange: str, symbol: str, *, etf: bool) -> str:
    prefix = legacy_v1.stock_code(exchange, symbol, etf=etf)
    return f"https://finance.sina.com.cn/realstock/company/{prefix}/hfq.js"


def _parse_factors(writer, ref, exchange, symbol, *, etf, namespace, data_kind):
    if (ref["scope"] != "observed" or ref["data_kind"] != data_kind or ref["namespace"] != namespace
            or ref["kind"] != "adjustment_factors" or ref["provider"] != "sina"
            or ref["source"] != _factor_url(exchange, symbol, etf=etf)
            or ref["request"] != {"exchange": exchange, "symbol": symbol, "kind": "hfq"}):
        raise ValueError("Invalid observed factor-response provenance.")
    return a_stock_data.parse_sina_factors(writer.archived(ref), exchange, symbol, "hfq", etf=etf)


def _archive(writer, descriptor, raw, stamp, *, namespace, data_kind):
    # A live response may arrive long after the operator started the task.
    # Only isolated providers may use a simulated collection clock.
    if data_kind == "real":
        stamp = datetime.now(UTC).isoformat()
    descriptor = {**descriptor, "scope": "observed", "data_kind": data_kind, "namespace": namespace}
    return {**descriptor, **writer.archive(descriptor, raw, stamp), "collected_at": stamp}


def _recovered_at(ref, day):
    if any(start <= day <= end for start, end in ref["retried_bounds"]):
        return ref["collected_at"]
    return ref.get("recovered_at", {}).get(day)


def _changes(previous, fresh):
    before = {row["date"]: row for row in previous}
    after = {row["date"]: row for row in fresh}
    return sorted(day for day in before.keys() | after.keys() if before.get(day) != after.get(day))


def _acquire_prices(writer, task, index, symbol, exchange, target, collected_at, *, etf, transport, namespace, data_kind):
    def archive(descriptor, raw, stamp):
        return _archive(writer, descriptor, raw, stamp, namespace=namespace, data_kind=data_kind)

    saved = {requested_range(ref): ref for ref in index.windows if overlaps(requested_range(ref), target)}
    planned = {(max(start, target[0]), min(end, target[1])): ref for (start, end), ref in saved.items()}
    planned.update(dict.fromkeys(missing_windows(target, saved)))
    failures = []
    for (start, end), old in sorted(planned.items()):
        bounds = (start, end)
        refresh = index.needs_refresh(bounds, task.refresh_id)
        retry = index.retries(bounds) if not old or refresh else 0
        task.begin(symbol, "tencent", bounds, retry)
        if old:
            request = old["request"]
            prices = a_stock_data.parse_tencent_window(
                writer.archived(old), exchange, symbol, request["start"], request["end"], etf=etf,
            )
            previous = [row for row in prices if start <= row["date"] <= end]
            if not refresh:
                task.record(receipt=old, rows=len(previous), reused=True)
                continue
        prior_failure = index.failed(bounds)
        index.start_window(bounds)
        try:
            (descriptor, raw, prices), = a_stock_data.acquire_tencent_daily(
                exchange, symbol, start, end, collected_at, etf=etf, transport=transport, archive=archive,
            )
        except (ValueError, OSError) as error:
            outcome = "suspected_truncation" if isinstance(error, a_stock_data.TencentWindowError) else "failed"
            task.record(outcome=outcome)
            failures.append({"symbol": symbol, "kind": "prices", "start": start, "end": end,
                             "outcome": outcome, "reason": str(error)})
            continue
        evidence = {**descriptor, "kind": "observed_prices", "retried_bounds": prior_failure}
        changed = []
        if old:
            changed = _changes(previous, prices)
            # A bounded correction does not re-date unchanged rows, including earlier backfills.
            evidence["retried_bounds"] = [[day, day] for day in changed]
            evidence["recovered_at"] = {
                row["date"]: stamp for row in previous
                if row["date"] not in changed and (stamp := _recovered_at(old, row["date"]))
            }
        ref = archive(evidence, raw, collected_at)
        index.finish_window(ref, old=old, changed_dates=changed, refresh_id=task.refresh_id)
        task.record(receipt=ref, rows=len(prices))
    return [ref for ref in index.windows if overlaps(requested_range(ref), target)], failures


def _acquire_factor(writer, task, index, symbol, exchange, target, collected_at, *, etf, transport, namespace, data_kind):
    through = target[1]
    record = index.factors
    reused = record and record["through"] >= through and not index.needs_refresh("sina", task.refresh_id)
    task.begin(symbol, "sina", target, 0 if reused else index.factor_retries)

    def parse(ref):
        return _parse_factors(writer, ref, exchange, symbol, etf=etf, namespace=namespace, data_kind=data_kind)

    if reused:
        ref = record["receipt"]
        parsed = parse(ref)
        task.record(receipt=ref, rows=len(parsed), reused=True)
    else:
        index.start_factors()
        url = _factor_url(exchange, symbol, etf=etf)
        raw = transport(url, {}, "https://finance.sina.com.cn/")
        received = _archive(writer, {
            "kind": "adjustment_factors", "provider": "sina", "source": url,
            "request": {"exchange": exchange, "symbol": symbol, "kind": "hfq"},
        }, raw, collected_at, namespace=namespace, data_kind=data_kind)
        parsed = parse(received)
        changed = _changes(parse(record["receipt"]), parsed) if record else []
        ref = record["receipt"] if record and not changed else received
        through = max(through, record["through"]) if record else through
        index.finish_factors({"through": through, "receipt": ref}, refresh_id=task.refresh_id, changed_dates=changed)
        task.record(receipt=received, rows=len(parsed))
    return ref, parsed


def _symbol_summary(summary, rows, windows, adjusted, *, factors_available):
    return {
        **summary, "history": _span([row["date"] for row in rows]), "windows": windows,
        "adjustment": ("backward_adjusted" if factors_available else "missing" if rows else "not_observed"),
        **({"adjusted_rows": len(adjusted), "unadjusted_only_rows": len(rows) - len(adjusted)}
           if factors_available else {}),
    }


def _assemble(
    requirement: DataRequirement, report: dict, bars: list[dict], derived: list[dict], *,
    price_refs: list[dict], factors: dict, namespace: str, build_version: int = _OBSERVED_BUILD_VERSION,
) -> tuple[dict, dict] | None:
    histories = [row["history"] for row in report["symbols"].values()]
    common = []
    if all(histories):
        lo = max(item["start"] for item in histories)
        hi = min(item["end"] for item in histories)
        common = sorted({row["date"] for row in bars if lo <= row["date"] <= hi})
    adjusted_on = {(row["symbol"], row["date"]) for row in derived}
    nav_start = next((day for day in common if all((s, day) in adjusted_on for s in requirement.universe)), None)
    report.update(common_interval=_span(common), nav_start=nav_start)
    if not common or nav_start is None:
        return None
    rows = {
        "calendar": [{"date": day, "basis": "observed"} for day in common],
        "raw_bars": sorted(bars, key=lambda row: (row["date"], row["symbol"])),
        "corporate_actions": [], "dividend_facts": [],
        "derived": sorted(derived, key=lambda row: (row["date"], row["symbol"])),
    }
    snapshot = {
        "scope": "observed", "data_kind": report["data_kind"], "date_axis": DATE_AXIS,
        "universe": list(requirement.universe), "calendar": common, "nav_start": nav_start,
        "formal_validation_eligible": False,
    }
    build = {
        "schema_version": build_version, "scope": "observed", "data_kind": report["data_kind"], "namespace": namespace,
        "requirement": requirement.to_json(), "query_interval": report["query_interval"],
        "coverage": report["symbols"], "limits": report["limits"], "snapshot_id": digest(snapshot),
        "evidence": [], "authority_raw": [],
        "observed_raw": sorted(price_refs, key=lambda ref: (ref["request"]["symbol"], requested_range(ref))),
        "factors": factors, "rows": rows,
    }
    return build, snapshot


def sync_observed_history(
    data_root: Path, requirement: DataRequirement, *, collected_at: str | None = None,
    cycle_clock: dict | None = None, new_cycle: bool = False,
    strategy_id: str | None = None, resume: str | None = None, refresh: bool = False,
    coverage_only: bool = False, transport: a_stock_data.Transport = legacy_v1.fetch_provider_response,
) -> dict:
    """Archive independent windows and publish only a completed, coherent observed Build."""
    collected_at = collected_at or datetime.now(UTC).isoformat()
    fixture = legacy_v1.provider_test_url()
    injected = transport is not legacy_v1.fetch_provider_response
    data_kind = "synthetic" if fixture or injected else "real"
    # A custom injected transport has no durable provider identity; do not
    # trust a different test's cache or the production lake in that case.
    origin = uuid4().hex if injected else fixture or "tencent+sina"
    namespace = digest({"scope": "observed", "origin": origin, "data_kind": data_kind})
    report = _report(requirement, collected_at, data_kind)
    if refresh and (not coverage_only or requirement.history_range == "auto"):
        raise ValueError("Revision checks must be bounded shared archive requests.")
    request = {"namespace": namespace, "requirement": requirement.to_json(),
               "coverage_only": coverage_only, "refresh": refresh}
    if new_cycle:
        if coverage_only or cycle_clock is None or strategy_id is None:
            raise ValueError("New cycles require a full observed strategy request.")
        request["new_cycle_clock"] = cycle_clock
    report["revisions"] = []
    if resume:
        previous = acquisition_progress(data_root, resume)
        if (previous["state"] not in {"cancelled", "interrupted", "retryable_failure", "error"}
                or previous["request"] != request or previous["strategy_id"] != strategy_id):
            raise ValueError("Task is not resumable with this strategy, source or request.")
        if previous["query_interval"]["end"] > report["settled_through"]:
            raise ValueError("Cannot resume before the original query was settled.")
        report["query_interval"] = previous["query_interval"]
    target = tuple(report["query_interval"][key] for key in ("start", "end"))
    with provider_build_writer(data_root / "market_data") as writer:
        task = AcquisitionTask(writer.root, report, request=request, strategy_id=strategy_id, resume=resume)
        if refresh:
            task.refresh_id = previous["refresh_id"] if resume else task.task_id
            task.detail["refresh_id"] = task.refresh_id
        if new_cycle:
            task.detail["cycle_request_id"] = previous["cycle_request_id"] if resume else task.task_id
        report["task_id"] = task.task_id
        with task.active():
            result = _collect(writer, task, requirement, report, target, coverage_only, transport, namespace, data_kind,
                              collected_at, cycle_clock)
            if "cycle_id" in result:
                task.detail["cycle_id"] = result["cycle_id"]
            task.finish(result["status"])
            return result
        return {"status": "cancelled", **report}


def _collect(writer, task, requirement, report, target, coverage_only, transport, namespace, data_kind,
             collected_at, cycle_clock):
    bars, derived, failures, price_refs, factors = [], [], [], [], {}
    for symbol, summary in report["symbols"].items():
        exchange, etf = summary["exchange"], summary["security_type"] == "etf"
        index = ObservedArchive(writer.root, origin=namespace, data_kind=data_kind,
                                exchange=exchange, symbol=symbol, etf=etf)
        refs, missing = _acquire_prices(
            writer, task, index, symbol, exchange, target, collected_at,
            etf=etf, transport=transport, namespace=namespace, data_kind=data_kind,
        )
        failures.extend(missing)
        symbol_rows, windows = _symbol_rows(
            writer, refs, symbol, target, exchange=exchange, etf=etf, namespace=namespace, data_kind=data_kind,
        )
        windows = sorted(windows + [{**{key: item[key] for key in ("start", "end", "outcome")}, "rows": 0}
                                    for item in missing], key=lambda row: row["start"])
        bars.extend(symbol_rows)
        price_refs.extend(refs)
        adjusted, factor = [], None
        if symbol_rows:
            try:
                factor, terms = _acquire_factor(
                    writer, task, index, symbol, exchange, target, collected_at,
                    etf=etf, transport=transport, namespace=namespace, data_kind=data_kind,
                )
            except (ValueError, OSError) as error:
                task.record()
                failures.append({"symbol": symbol, "kind": "adjustment_factors", "reason": str(error)})
            else:
                adjusted = _adjusted(symbol_rows, terms, factor, etf=etf)
                factors[symbol] = {"receipts": [factor]}
                derived.extend(adjusted)
        # Factors effective before the query can still change every adjusted mark in it.
        report["revisions"].extend(
            change for change in index.revisions
            if any(day <= target[1] and (change["source"] == "sina" or target[0] <= day)
                   for day in change["changed_dates"])
        )
        report["symbols"][symbol] = _symbol_summary(
            summary, symbol_rows, windows, adjusted, factors_available=factor is not None,
        )

    task.checkpoint(publishing=True)
    assembled = _assemble(requirement, report, bars, derived, price_refs=price_refs, factors=factors,
                          namespace=namespace)
    report["failures"] = failures
    if failures:
        return {"status": "retryable_failure", **report}
    if coverage_only and task.refresh_id:
        return {"status": "coverage_updated", **report}
    if assembled is None:
        return {"status": "blocked",
                "reason": "no_common_interval" if report["common_interval"] is None else "no_nav_anchor", **report}
    if coverage_only:
        return {"status": "coverage_updated", **report}
    if cycle_clock is not None:
        from prajna_core.data.research_cycles import publish_cycle

        frozen = publish_cycle(
            writer.root, assembled, report, strategy_id=task.detail["strategy_id"], clock=cycle_clock,
            cycle_request_id=task.detail.get("cycle_request_id"),
        )
        return {"status": "observed_ready", **report, **frozen}
    build_id = publish_history_build(writer.root, *assembled, observed=True)
    return {"status": "observed_ready", "build_id": build_id, **report}


def rebuild_observed_history(source: Path, replay_root: Path, build_id: str) -> dict:
    """Re-parse the original acquisitions and reproduce the frozen Build offline."""
    frozen, snapshot = read_history_build(source, build_id, observed=True)
    fields = dict(frozen["requirement"])
    if isinstance(fields["history_range"], dict):
        fields["history_range"] = DateRange(**fields["history_range"])
    requirement = DataRequirement(**fields)
    target = tuple(frozen["query_interval"][key] for key in ("start", "end"))
    namespace, data_kind = frozen["namespace"], frozen["data_kind"]
    build_version = frozen["schema_version"]
    if build_version not in (2, _OBSERVED_BUILD_VERSION):
        raise ValueError("Unsupported observed history Build version.")
    report = {"query_interval": frozen["query_interval"], "data_kind": data_kind,
              "limits": list(_LIMITS), "symbols": {}}
    reader = ProviderBuildWriter(source)
    bars, derived, refs, factors = [], [], [], {}
    for symbol in requirement.universe:
        exchange, etf = _security(symbol)
        sources = [ref for ref in frozen["observed_raw"] if ref["request"]["symbol"] == symbol]
        if list(missing_windows(target, [requested_range(ref) for ref in sources])):
            raise ValueError("Frozen observed request is incomplete.")
        price_rows, windows = _symbol_rows(
            reader, sources, symbol, target, exchange=exchange, etf=etf, namespace=namespace, data_kind=data_kind,
        )
        factor, = frozen["factors"][symbol]["receipts"]
        terms = _parse_factors(reader, factor, exchange, symbol, etf=etf, namespace=namespace, data_kind=data_kind)
        adjusted = _adjusted(price_rows, terms, factor, etf=etf, build_version=build_version)
        bars.extend(price_rows)
        derived.extend(adjusted)
        refs.extend(sources)
        factors[symbol] = {"receipts": [factor]}
        report["symbols"][symbol] = _symbol_summary(
            {"exchange": exchange, "security_type": "etf" if etf else "stock"},
            price_rows, windows, adjusted, factors_available=True,
        )
    rebuilt = _assemble(
        requirement, report, bars, derived, price_refs=refs, factors=factors, namespace=namespace,
        build_version=build_version,
    )
    if rebuilt != (frozen, snapshot):
        raise ValueError("Replayed evidence did not reproduce the immutable observed Build.")
    with provider_build_writer(replay_root / "market_data") as destination:
        for ref in archive_references(frozen):
            legacy_v1.archive_raw(destination.root, reader.archived(ref), ref["archive_path"])
        rebuilt_id = publish_history_build(destination.root, *rebuilt, observed=True)
        receipt = {"status": "reproduced", "scope": "replay", "source_scope": "observed", "date_axis": DATE_AXIS,
                   "data_kind": data_kind, "build_id": rebuilt_id, "snapshot_id": frozen["snapshot_id"],
                   "formal_validation_eligible": False}
        legacy_v1.write_text_atomic(destination.root / "observed_history" / "replays" / f"{rebuilt_id}.json",
                                    canonical_json(receipt) + "\n", mode=0o600)
    return receipt
