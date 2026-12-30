"""Prepare only the requested shared stock projection and its supporting facts."""

import json
import re
from contextlib import contextmanager
from datetime import UTC, datetime

import pyarrow.parquet as pq

from prajna_core.data.daily_lake import (
    TDX,
    DailyLake,
    annual_paths,
    file_digest,
    packets_at,
    permit_annual,
    require_object,
)
from prajna_core.data.daily_parquet import FIELDS as all_fields
from prajna_core.data.stock_month import read_stocks
from prajna_core.data.stock_year import SOURCE, select_stock

FIELDS = ("open_e4", "close_e4", "volume")


@contextmanager
def prepare_window(
    root,
    symbols,
    days,
    terms,
    evidence,
    *,
    permit,
    current,
    cash_coverage=None,
    notices=(),
    retain_limits=False,
    tdx=None,
):
    """Yield a pinned snapshot and the rows. The caller decides research eligibility."""
    if (
        not days
        or not symbols
        or sorted(set(symbols)) != list(symbols)
        or days != tuple(sorted(set(days)))
        or not re.fullmatch("[0-9a-f]{64}", evidence)
    ):
        raise ValueError("Invalid selection")
    current()
    keys = {(s, d) for s in symbols for d in days}
    tdx = {} if tdx is None else dict(tdx)
    if (tdx and sorted(tdx) != list(days[-len(tdx) :])) or (
        terms is None and (not tdx or retain_limits)
    ):
        raise ValueError("Invalid packet dates")
    if terms is not None and set(terms) != keys:
        raise ValueError("Missing approved status or price limits")
    lake = DailyLake(
        root,
        lambda src, s, d, f: (
            src == (TDX if d in tdx else SOURCE) and (s, d) in keys and set(f) <= set(all_fields)
        ),
    )
    sources = {}

    def authorized(*items):
        current()
        return permit(*items)

    def check_packets():
        for day, sha in tdx.items():
            if (
                authorized(TDX, str(day), sha) is not True
                or authorized(TDX, f"{day}/universe", sources[str(day)]["evidence"]) is not True
            ):
                raise PermissionError("No authorized TDX session")

    if tdx:
        with lake.connect() as c:
            head = c.execute("select max(snapshot_id) from dl.snapshots()").fetchone()[0]
            packets = packets_at(c, head, tdx)
        for day, sha in tdx.items():
            if day not in packets or packets[day][0] != sha:
                raise ValueError("Missing or different approved packet")
            _, _, received, approved, proof, prev = packets[day]
            if day != days[0] and prev != days[days.index(day) - 1]:
                raise ValueError("Incomplete packet session interval")
            sources[str(day)] = dict(
                origin=sha,
                source=TDX,
                received=received.isoformat(),
                approved=approved.isoformat(),
                evidence=proof,
            )
        check_packets()
        missing = lake.inspect(
            dict.fromkeys(symbols, tuple(sorted(tdx))), FIELDS, as_of=datetime.now(UTC)
        ).missing
        if missing:
            from prajna_core.data.tdx_daily import select_packet

            for day in sorted({d for sessions in missing.values() for d in sessions}):
                required = [s for s, dates in missing.items() if day in dates]
                select_packet(lake, day, tdx[day], required, permit=authorized)
    audits = []
    for y in range(days[0].year, days[-1].year + 1):
        sessions = tuple(d for d in days if d.year == y and d not in tdx)
        if not sessions and any(d.year == y for d in tdx):
            continue
        with lake.connect() as c:
            row = c.execute(
                "select manifest,objects,assessment,received,approved from stock_intake where yr=?",
                [y],
            ).fetchone()
        if not row:
            raise ValueError("Missing authorized year")
        manifest, objects, assessment, received, approved = row
        stats = json.loads(assessment)
        audits.append((y, manifest, stats))
        permit_annual(authorized, y, manifest, stats)
        sha, size = json.loads(objects)[1]
        cal = annual_paths(lake)[1] / (sha + ".parquet")
        require_object(cal, size)
        if file_digest(cal) != sha:
            raise ValueError("Changed calendar")
        calendar = (
            pq.ParquetFile(cal).read(columns=["date", "is_open"], use_threads=False).to_pylist()
        )
        if not sessions or list(sessions) != sorted(
            r["date"]
            for r in calendar
            if r["is_open"]
            and r["date"] not in tdx
            and r["date"].year == y
            and days[0] <= r["date"] <= days[-1]
        ):
            raise ValueError("Incomplete session interval")
        sources[str(y)] = dict(
            manifest=manifest,
            origin=json.loads(objects)[0][0],
            received=received.isoformat(),
            approved=approved.isoformat(),
        )
        missing = lake.inspect(
            dict.fromkeys(symbols, sessions), FIELDS, as_of=datetime.now(UTC)
        ).missing
        for interval in set(missing.values()):
            batch = {s: dd for s, dd in missing.items() if dd == interval}
            select_stock(lake, y, batch, permit=authorized, bounded=True)
        current()
    scope = dict.fromkeys(symbols, days)
    with lake.writer():
        now = datetime.now(UTC)
        state = lake.inspect(scope, FIELDS, as_of=now)
        if state.missing or any(
            (v[0], v[1], v[4].isoformat())
            != (TDX if d in tdx else SOURCE, info["origin"], info["approved"])
            for (_, d), v in state.origins.items()
            for info in [sources[str(d) if d in tdx else str(d.year)]]
        ):
            raise ValueError("Unexpected stock projection")
        with lake.connect() as c:
            seen = {
                r[0]
                for r in c.execute(
                    f"""select distinct sha from coverage at (version => {state.version})
                where symbol in (select unnest(?)) and session in (select unnest(?))""",
                    [symbols, days],
                ).fetchall()
            }

        def admit_file(p):
            current()
            seen.add(p.stem)

        records = read_stocks(
            lake,
            scope,
            FIELDS,
            version=state.version,
            as_of=now,
            before_read=admit_file,
        )
        window = dict(
            source=SOURCE if not tdx else TDX if len(tdx) == len(days) else "session_sources",
            fields=list(FIELDS),
            symbols=list(symbols),
            evidence=evidence,
            snapshot=state.version,
            sources=sources,
            objects=sorted(seen),
            approved=now.isoformat(),
        )
        if cash_coverage is not None or notices or retain_limits:
            from prajna_core.data import stock_terms

            published = stock_terms.publish(
                lake,
                symbols,
                days,
                cash_coverage,
                notices,
                authorized,
                limits=terms if retain_limits else None,
                evidence=evidence,
            )
            window["stock_terms"] = published["id"]
            window["snapshot"] = published["snapshot"]
            window["approved"] = datetime.now(UTC).isoformat()
        for audit in audits:
            permit_annual(authorized, *audit)
        current()
        check_packets()
        yield window, records
