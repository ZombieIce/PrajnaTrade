"""Trusted single-cut Development materialization; no sealed V1 partitions."""

import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from prajna_core.contracts import DataSnapshot, DateRange, DevDataProjection, SplitDescriptor
from prajna_core.contracts.schema import canonical_json, digest, session
from prajna_core.market.pit import (
    available_by,
    observed_signal_clock,
    observed_signal_cutoff,
    session_cutoff,
)

DEVELOPMENT_EXECUTION_EVIDENCE_V1 = "development-execution-evidence-v1"
OBSERVED_AXIS = "observed_union"
OBSERVED_LIMITS = (
    "observed_axis_is_not_an_exchange_calendar",
    "all_symbols_missing_same_day_is_undetectable",
    "opening_fill_eligibility_unverified",
    "backward_adjustment_is_retrospective_only",
)


def projection_digest(calendar: Sequence[str], tables: Mapping, quality: Mapping) -> str:
    return digest({"calendar": tuple(calendar), "tables": tables, "quality": quality})


def arrow_table(rows: Sequence[Mapping]) -> pa.Table:
    columns = sorted({key for row in rows for key in row}) or ["date", "symbol"]
    return pa.table({
        key: pa.array([row.get(key) for row in rows]) if rows else pa.array([], type=pa.string())
        for key in columns
    })


def scalar_fields(row: Mapping, fields: Sequence[str]) -> dict:
    result = {key: row[key] for key in fields if key in row}
    if any(value is not None and type(value) not in (str, bool, int, float)
           for value in result.values()):
        raise ValueError("Development fields must be scalar, not embedded source metadata")
    canonical_json(result)
    return result


def visible_rows(
    rows: Sequence[Mapping], calendar: Sequence[str], *, daily: bool, include_status: bool = True,
    observed_clock: Mapping | None = None,
) -> list[dict]:
    """Require row-level availability; never inherit a full-Build timestamp."""
    allowed = set(calendar)
    result = []
    for row in rows:
        day = session(row["date"], "row date")
        if day not in allowed:
            continue
        cutoff = (observed_signal_cutoff(day, observed_clock) if daily and observed_clock is not None
                  else session_cutoff(day if daily else calendar[-1]))
        stamps = [row["available_at"]]
        stamps.extend(
            row[key] for key in ("close_available_at", "status_available_at")
            if row.get(key) is not None and (include_status or key != "status_available_at")
        )
        if all(available_by(stamp, cutoff) for stamp in stamps):
            result.append(dict(row))
    return result



def dividend_disclosures(rows: Sequence[Mapping], ends: str, *, after: str | None = None) -> list[dict]:
    """Return disclosures visible by the endpoint, or the newly visible delta after a cut."""
    cutoff = session_cutoff(ends)
    prior_cutoff = None if after is None else session_cutoff(after)
    return [
        dict(row) for row in rows
        if session(row["date"], "disclosure date") <= ends
        and _has_availability_evidence(row)
        and available_by(row["available_at"], cutoff)
        and (prior_cutoff is None or row["date"] > after or not available_by(row["available_at"], prior_cutoff))
    ]


def _has_availability_evidence(row: Mapping) -> bool:
    evidence = row.get("availability_evidence")
    return isinstance(evidence, str) and bool(evidence.strip())


def project_dividend_disclosures(rows: list[dict]) -> list[dict]:
    # Reference only Dev-local evidence. Preserve stable link equivalence
    # without exposing the original article, raw archive or cross-cut metadata.
    return [
        {
            **scalar_fields(row, (
                "date", "symbol", "available_at", "event_id", "stage",
                "source_role", "security_class", "currency", "amount", "amount_unit",
                "cash_per_share_cny", "record_date", "ex_date", "pay_date",
            )),
            "source": "development_dividend_disclosure",
            "availability_evidence": "development_dividend_disclosure",
            **({"implementation_reference": digest({"reference": row["implementation_reference"]})}
               if row.get("implementation_reference") else {}),
        }
        for row in rows
    ]


def _status_fields(row: Mapping, *, project_execution: bool, execution_evidence: bool) -> dict:
    status = scalar_fields(row, (
        "date", "symbol", "trading_status", "available_at", "is_st",
        "limit_up", "limit_down", "open_available_at", "close_available_at",
        "status_available_at", "previous_close", "previous_close_available_at",
        "ex_right_reference", "execution_price_band_required",
    ))
    if row.get("previous_close_available_at") and not available_by(
        row["previous_close_available_at"], session_cutoff(row["date"], opening=True),
    ):
        status["previous_close"] = None
        status.pop("previous_close_available_at", None)
    if project_execution:
        # Retain only Development-local facts; no identifiers for source archives
        # that may also cover dates across the cut. Older projections without
        # this explicit execution policy keep their original wire identities.
        status.update(scalar_fields(row, ("execution_blocker", "valuation_basis")))
        for field in ("open_conflict", "close_conflict", "status_conflict"):
            if row.get(field):
                status[field] = True
        if row.get("status_evidence_id"):
            status["has_status_evidence"] = True
        opening = row.get("open_source")
        if isinstance(opening, Mapping) and opening.get("source") and opening.get("evidence_id"):
            status["has_opening_evidence"] = True
    if execution_evidence and _has_availability_evidence(row):
        status["has_availability_evidence"] = True
    if row.get("halt"):
        status["halt"] = scalar_fields(row["halt"], ("start", "end"))
    if row.get("price_limits"):
        status["price_limits"] = scalar_fields(row["price_limits"], ("lower", "upper"))
        if project_execution and row["price_limits"].get("evidence"):
            status["has_price_band_evidence"] = True
    return status


@dataclass(frozen=True)
class MaterializedDevelopment:
    """Keep the trusted descriptor in the orchestrator, never in ``path``."""

    snapshot: DataSnapshot
    projection: DevDataProjection
    path: Path


def materialize_dev_build(
    data_root: Path, *, build_id: str, dev_snapshots: Path,
    history_range: DateRange, as_of: str,
) -> MaterializedDevelopment:
    # Lazy: sandboxed Discovery imports this module but may not read frozen V1 code.
    from prajna_core.adapters.legacy_v1 import read_full_build

    receipt, payload = read_full_build(data_root, build_id)
    if payload["raw_price_basis"] != "unadjusted":
        raise ValueError("Development requires point-in-time unadjusted bars")
    return materialize_dev_projection(
        {
            **{name: payload[name] for name in ("calendar", "raw_bars", "corporate_actions", "derived")},
            **({"dividend_facts": payload["dividend_facts"]} if payload.get("dividend_facts") else {}),
        },
        dev_snapshots=dev_snapshots, build_id=receipt["build_id"], snapshot_id=receipt["sha256"],
        history_range=history_range, as_of=as_of, data_kind=receipt["data_kind"],
    )


def research_cut(calendar: Sequence[str]) -> int:
    """One floor 70/30 cut of an eligible calendar, never a second split of Discovery."""
    cut = len(calendar) * 70 // 100
    if not 0 < cut < len(calendar):
        raise ValueError("70/30 needs nonempty Development and Trailing segments")
    return cut


def materialize_dev_projection(
    content: Mapping[str, Sequence[Mapping]], *, dev_snapshots: Path,
    build_id: str, snapshot_id: str, history_range: DateRange, as_of: str,
    data_kind: str,
    execution_evidence_version: str | None = DEVELOPMENT_EXECUTION_EVIDENCE_V1,
    observed_symbols: Sequence[str] | None = None,
    observed_clock: Mapping | None = None,
) -> MaterializedDevelopment:
    """Publish Dev-only evidence; None reproduces a historical non-executable projection."""
    if execution_evidence_version not in (None, DEVELOPMENT_EXECUTION_EVIDENCE_V1):
        raise ValueError("Unsupported Development execution-evidence version")
    execution_evidence = execution_evidence_version is not None
    root = dev_snapshots.resolve()
    if any((parent / ".git").exists() for parent in (root, *root.parents)):
        raise ValueError("Development materialization must stay outside Git")
    if data_kind not in {"synthetic", "real"}:
        raise ValueError("data_kind must explicitly label synthetic or real data")
    session(as_of, "as_of")
    calendar = tuple(row["date"] for row in content["calendar"])
    if not calendar or calendar != tuple(sorted(set(calendar))):
        raise ValueError("calendar must contain unique ordered trading sessions")
    if calendar[0] != history_range.start or calendar[-1] != history_range.end:
        raise ValueError("Supply the full authorized history_range, not a legacy partition")
    if calendar[-1] > as_of:
        raise ValueError("authorized calendar cannot follow as_of")
    cut = research_cut(calendar)
    dev_calendar = calendar[:cut]
    dev_end = dev_calendar[-1]
    observed = observed_symbols is not None
    if observed:
        observed_clock = observed_signal_clock(observed_clock)
    elif observed_clock is not None:
        raise ValueError("Only observed projections define an observed signal clock")
    # The canonical daily table feeds date-indexed feature and price
    # adapters: it must never contain bars first recovered after their session.
    # Late halt evidence must not hide an independently available real price.
    visible_bars = visible_rows(
        content["raw_bars"], dev_calendar, daily=True, include_status=False, observed_clock=observed_clock,
    )

    def bar_fields(row: Mapping) -> dict:
        return {
            **scalar_fields(row, (
                "date", "symbol", "open", "high", "low", "close", "volume", "available_at",
                *(("availability_basis",) if observed else ()),
            )),
            # Keep the close's own proof independent of the status table.
            # A later halt update must neither certify nor hide that price.
            **(scalar_fields(row, ("close_available_at", "close_conflict")) if execution_evidence else {}),
            **(scalar_fields(row, ("valuation_basis",)) if execution_evidence and not row.get("status_conflict")
               else {}),
            **({"has_availability_evidence": True} if execution_evidence and _has_availability_evidence(row) else {}),
        }

    bars = [bar_fields(row) for row in visible_bars]
    raw_statuses = [] if observed else visible_rows(content["raw_bars"], dev_calendar, daily=True)
    project_execution = execution_evidence or any(row.get("execution_price_band_required") for row in raw_statuses)
    statuses = [
        _status_fields(row, project_execution=project_execution, execution_evidence=execution_evidence)
        for row in raw_statuses
    ]
    disclosures = dividend_disclosures(content.get("dividend_facts", ()), dev_end)
    actions = [
        {
            **scalar_fields(row, (
                "date", "symbol", "type", "sequence", "cash_per_share", "available_at",
                "record_date", "pay_date", "ratio", "settlement_basis",
                *(("event_id",) if disclosures else ()),
            )),
            **({"has_availability_evidence": True} if execution_evidence and _has_availability_evidence(row) else {}),
        }
        for row in visible_rows(content["corporate_actions"], dev_calendar, daily=False)
    ]
    visible_tables = {"bars": bars, "trading_status": statuses, "corporate_actions": actions}
    if observed:
        timely_keys = {(row["date"], row["symbol"]) for row in bars}
        recovered = [
            bar_fields(row)
            for row in visible_rows(content["raw_bars"], dev_calendar, daily=False, include_status=False)
            if (row["date"], row["symbol"]) not in timely_keys
        ]
        if recovered:
            visible_tables["recovered_bars"] = recovered
        visible_keys = timely_keys | {(row["date"], row["symbol"]) for row in recovered}
        # Adjustment levels are retrospective valuation inputs only, not
        # decision data. Omit factor time/archives and all cross-cut rows.
        visible_tables["adjusted_marks"] = [
            scalar_fields(row, ("date", "symbol", "adjusted_close", "adjusted_open"))
            for row in content["derived"]
            if (row["date"], row["symbol"]) in visible_keys
            and row.get("role") == "retrospective_valuation_only"
        ]
        if statuses or actions or disclosures:
            raise ValueError("Observed projections cannot claim authoritative execution evidence")
    if disclosures:
        visible_tables["dividend_facts"] = project_dividend_disclosures(disclosures)
    if "valuation_marks" in content:
        visible_days = set(dev_calendar)
        observed_marks = {(bar["symbol"], bar["date"]): bar for bar in visible_bars}
        visible_tables["valuation_marks"] = []
        for mark in content["valuation_marks"]:
            day, source = mark["date"], mark["source_date"]
            anchor = observed_marks.get((mark["symbol"], source))
            if day not in visible_days or anchor is None or source >= day:
                continue
            stamp = anchor.get("close_available_at") or anchor["available_at"]
            if (
                mark["price"] == anchor.get("close") and mark.get("source_available_at") in (None, stamp)
                and available_by(stamp, session_cutoff(day))
            ):
                visible_tables["valuation_marks"].append(scalar_fields(
                    {**mark, "source_available_at": stamp},
                    ("date", "symbol", "price", "basis", "source_date", "source_available_at"),
                ))
    tables = {
        name: arrow_table(sorted(rows, key=canonical_json)).to_pylist()
        for name, rows in visible_tables.items()
    }
    quality = {
        "scope": "development", "data_kind": data_kind,
        "row_counts": {name: len(rows) for name, rows in tables.items()},
        **({"execution_evidence_version": execution_evidence_version} if execution_evidence else {}),
        **({"date_axis": OBSERVED_AXIS, "symbols": list(observed_symbols),
            "formal_validation_eligible": False, "limits": list(OBSERVED_LIMITS),
            "observed_signal_clock": observed_clock}
           if observed else {}),
    }
    if observed:
        if len(observed_symbols) != len(set(observed_symbols)):
            raise ValueError("Observed research requires unique declared symbols")
        raw_counts = {
            symbol: sum(row["symbol"] == symbol for row in tables["bars"]) for symbol in observed_symbols
        }
        adjusted_counts = {
            symbol: sum(
                row["symbol"] == symbol and (row["date"], symbol) in timely_keys
                for row in tables["adjusted_marks"]
            ) for symbol in observed_symbols
        }
        quality["observed_gaps"] = {
            symbol: {
                "missing_bars": len(dev_calendar) - raw_counts[symbol],
                "missing_adjustment_on_observed_bars": raw_counts[symbol] - adjusted_counts[symbol],
            }
            for symbol in observed_symbols
        }
    dev_digest = projection_digest(dev_calendar, tables, quality)
    projection = DevDataProjection(
        dev_snapshot_id=dev_digest, dev_slice_digest=dev_digest,
        dev_calendar=dev_calendar, dev_as_of=dev_end,
        trading_status=tables["trading_status"], corporate_actions=tables["corporate_actions"],
        quality_metadata=quality,
    )
    descriptor = SplitDescriptor(
        development=DateRange(calendar[0], dev_end),
        trailing=DateRange(calendar[cut], calendar[-1]),
        development_hash=dev_digest,
        trailing_hash=digest({
            name: dividend_disclosures(rows, calendar[-1], after=dev_end) if name == "dividend_facts"
            else [dict(row) for row in rows if row["date"] in calendar[cut:]]
            for name, rows in content.items()
        }),
    )
    snapshot = DataSnapshot(
        build_id=build_id, snapshot_id=snapshot_id, trading_calendar=calendar,
        as_of=as_of, split_descriptor=descriptor,
    )
    root.mkdir(parents=True, exist_ok=True)
    destination = root / projection.dev_snapshot_id
    with tempfile.TemporaryDirectory(dir=root, prefix=".staging-") as temporary:
        staged = Path(temporary)
        for name, rows in tables.items():
            pq.write_table(arrow_table(rows), staged / f"{name}.parquet")
        (staged / "projection.json").write_bytes(canonical_json(projection.to_json()).encode("ascii"))
        if destination.exists():
            if any(
                (destination / path.name).read_bytes() != path.read_bytes()
                for path in staged.iterdir()
            ):
                raise ValueError("Existing Development artifact differs from its identity")
        else:
            staged.rename(destination)
    return MaterializedDevelopment(snapshot, projection, destination)
