"""Trusted single-cut Development materialization; no sealed V1 partitions."""

import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

from prajna_core.contracts import DataSnapshot, DateRange, DevDataProjection, SplitDescriptor
from prajna_core.contracts.schema import canonical_json, digest, session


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
) -> list[dict]:
    """Require row-level availability; never inherit a full-Build timestamp."""
    allowed = set(calendar)
    result = []
    for row in rows:
        day = session(row["date"], "row date")
        if day not in allowed:
            continue
        cutoff = datetime.combine(
            datetime.fromisoformat(day if daily else calendar[-1]).date(),
            time.max, ZoneInfo("Asia/Shanghai"),
        )
        stamps = [row["available_at"]]
        stamps.extend(
            row[key] for key in ("close_available_at", "status_available_at")
            if row.get(key) is not None and (include_status or key != "status_available_at")
        )
        instants = [datetime.fromisoformat(stamp) for stamp in stamps]
        if any(stamp.tzinfo is None for stamp in instants):
            raise ValueError("row availability must include a timezone")
        if max(instants) <= cutoff:
            result.append(dict(row))
    return result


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
        {name: payload[name] for name in ("calendar", "raw_bars", "corporate_actions", "derived")},
        dev_snapshots=dev_snapshots, build_id=receipt["build_id"], snapshot_id=receipt["sha256"],
        history_range=history_range, as_of=as_of, data_kind=receipt["data_kind"],
    )


def materialize_dev_projection(
    content: Mapping[str, Sequence[Mapping]], *, dev_snapshots: Path,
    build_id: str, snapshot_id: str, history_range: DateRange, as_of: str,
    data_kind: str,
) -> MaterializedDevelopment:
    """Cut the full authorized calendar once, then publish only Dev-derived bytes."""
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
    cut = len(calendar) * 70 // 100
    if not 0 < cut < len(calendar):
        raise ValueError("70/30 needs nonempty Development and Trailing segments")
    dev_calendar = calendar[:cut]
    dev_end = dev_calendar[-1]
    # Late halt evidence must not hide an independently available real price;
    # it remains unavailable as a trading-status signal until its own timestamp.
    visible_bars = visible_rows(content["raw_bars"], dev_calendar, daily=True, include_status=False)
    bars = [
        scalar_fields(row, (
            "date", "symbol", "open", "high", "low", "close", "volume", "available_at",
        ))
        for row in visible_bars
    ]
    statuses = [
        scalar_fields(row, (
            "date", "symbol", "trading_status", "available_at", "is_st",
            "limit_up", "limit_down", "open_available_at", "close_available_at",
            "status_available_at", "previous_close", "ex_right_reference", "execution_price_band_required",
        )) | (
            {"halt": scalar_fields(row["halt"], ("start", "end"))}
            if row.get("halt") else {}
        ) | (
            {"price_limits": scalar_fields(row["price_limits"], ("lower", "upper"))}
            if row.get("price_limits") else {}
        )
        for row in visible_rows(content["raw_bars"], dev_calendar, daily=True)
    ]
    actions = [
        scalar_fields(row, (
            "date", "symbol", "type", "sequence", "cash_per_share", "available_at",
            "record_date", "pay_date", "ratio", "settlement_basis",
        ))
        for row in visible_rows(content["corporate_actions"], dev_calendar, daily=False)
    ]
    visible_tables = {"bars": bars, "trading_status": statuses, "corporate_actions": actions}
    if "valuation_marks" in content:
        visible_days = set(dev_calendar)
        visible_tables["valuation_marks"] = [
            scalar_fields(row, ("date", "symbol", "price", "basis", "source_date"))
            for row in content["valuation_marks"]
            if row["date"] in visible_days and row["source_date"] in visible_days and row["source_date"] < row["date"]
        ]
    tables = {
        name: arrow_table(sorted(rows, key=canonical_json)).to_pylist()
        for name, rows in visible_tables.items()
    }
    quality = {
        "scope": "development", "data_kind": data_kind,
        "row_counts": {name: len(rows) for name, rows in tables.items()},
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
            name: [dict(row) for row in rows if row["date"] in calendar[cut:]]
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
