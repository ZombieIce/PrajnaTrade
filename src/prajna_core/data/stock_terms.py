"""Reviewed issuer disclosures and exchange price bands. No simulation or order policy."""

import json
import math
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.daily_lake import DailyLake
from prajna_core.data.daily_parquet import require_object
from prajna_core.data.event_visibility import require_receipt
from prajna_core.data.local_evidence import read_local_packet_at
from prajna_core.data.stock_term_objects import checked_index, folder_path, store_term, term_digest
from prajna_core.workspace.storage import open_existing_directory

SH = ZoneInfo("Asia/Shanghai")


def review_key(symbol, days, proof, facts):
    """Bind the reviewed evidence to the exact sessions and full notice set, including zero."""
    return digest(
        [
            symbol,
            list(map(str, days)),
            term_digest(proof),
            sorted({digest(row) for row in facts if row["symbol"] == symbol}),
        ]
    )


def publish(lake, symbols, days, coverage, facts, permit, *, limits=None, evidence=None):
    """Caller holds the single Data writer. Publish immutable objects and their index together."""
    facts = tuple(facts)
    if not days or tuple(days) != tuple(sorted(set(days))) or not symbols:
        raise ValueError("Invalid stock term range")
    if coverage is None and not facts and limits is not None:
        coverage = {}
    elif coverage is None or set(coverage) != set(symbols):
        raise ValueError("Missing issuer coverage")
    attested = {s: review_key(s, days, h, facts) for s, h in coverage.items()}

    def verify():
        if limits is not None:
            for symbol in symbols:
                if permit("price_limits", symbol, term_digest(evidence)) is not True:
                    raise PermissionError("Price limit evidence unavailable")
        for s, h in attested.items():
            if permit("cash-coverage", s, h) is not True:
                raise PermissionError("Issuer review unavailable")
        for row in facts:
            if (
                permit(
                    "issuer_announcement", row["symbol"], term_digest(row["availability_evidence"])
                )
                is not True
            ):
                raise PermissionError("Notice access revoked")

    verify()
    entries = {}
    events = {}
    latest = {}
    originals = set()
    now = datetime.now(UTC)
    for row in sorted(facts, key=lambda r: (datetime.fromisoformat(r["available_at"]), digest(r))):
        s = row["symbol"]
        rec, ex, pay = (date.fromisoformat(row[k]) for k in ("record_date", "ex_date", "pay_date"))
        public = datetime.fromisoformat(row["available_at"])
        actual = datetime.fromisoformat(row["collected_at"])
        amount = row["amount"]
        if (
            s not in coverage
            or row["stage"] not in ("implementation", "correction", "cancellation")
            or row["source_role"] != "issuer_announcement"
            or any(
                not isinstance(row[k], str) or not row[k].strip() or row[k].strip() != row[k]
                for k in ("source", "event_id", "implementation_reference")
            )
            or (row["record_date"], row["ex_date"], row["pay_date"], row["date"])
            != (str(rec), str(ex), str(pay), str(public.astimezone(SH).date()))
            or row["security_class"] != "A_share"
            or row["currency"] != "CNY"
            or row["amount_unit"] not in ("per_share", "per_10_shares")
            or type(amount) not in (int, float)
            or not math.isfinite(amount)
            or (amount != 0 if row["stage"] == "cancellation" else amount <= 0)
            or rec not in days
            or ex not in days
            or not rec < ex <= pay
            or public.utcoffset() is None
            or actual.utcoffset() is None
            or max(public, actual) > now
            or row["stage"] == "implementation"
            and public.astimezone(SH).date() > rec
            or "cash_per_share_cny" in row
        ):
            raise ValueError("Invalid cash implementation")
        h = digest(row)
        if h in entries:
            continue
        identity = (s, row["event_id"])
        if row["availability_evidence"] in originals or (
            identity in latest and public <= latest[identity]
        ):
            raise ValueError("Ambiguous cash revision")
        originals.add(row["availability_evidence"])
        latest[identity] = public
        terms = (rec, ex, pay, row["implementation_reference"])
        if row["stage"] == "implementation":
            if identity in events or (s, terms[-1]) in {(a, t[-1]) for (a, _), t in events.items()}:
                raise ValueError("Conflicting implementation")
            events[identity] = terms
        elif events.get(identity) != terms:
            raise ValueError("Unlinked or changed entitlement dates")
        raw = canonical_json(row).encode()
        stored, _ = store_term(lake, raw, ".json", lambda _: None)
        if h != stored:
            raise ValueError("Changed cash evidence")
        entries[h] = [
            s,
            str(rec),
            str(ex),
            str(pay),
            row["available_at"],
            row["event_id"],
            row["stage"],
            row["availability_evidence"],
            len(raw),
        ]
    bands = {}
    if limits is not None:
        if len(limits) != len(symbols) * len(days):
            raise ValueError("Incomplete price limits")
        for symbol in symbols:
            pairs = [limits[symbol, t] for t in days]
            if not all(0 < lo < hi and math.isfinite(hi) for lo, hi in pairs):
                raise ValueError("Invalid price limits")
            bands[symbol] = _store_limits(lake, pairs)
    verify()
    info = dict(
        coverage=attested,
        entries=entries,
        bands=bands,
        sessions=list(map(str, days)),
        evidence=term_digest(evidence) if bands else None,
    )
    key = digest(info)
    with lake.connect() as c:
        c.execute("begin")
        c.execute(
            "create table if not exists stock_terms (id varchar, metadata varchar, admitted timestamptz)"
        )
        if not c.execute("select 1 from stock_terms where id=?", [key]).fetchone():
            c.execute(
                "insert into stock_terms values (?, ?, ?)",
                [key, canonical_json(info), datetime.now(UTC)],
            )
        verify()
        c.execute("commit")
        version = c.execute("select max(snapshot_id) from dl.snapshots()").fetchone()[0]
    return dict(id=key, snapshot=version)


_BAND_FIELDS = ("lower", "upper")


def _store_limits(lake, pairs):
    """One row group per authorized session. Share identical immutable payloads."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from prajna_core.data.daily_parquet import market_index

    sink = pa.BufferOutputStream()
    table = pa.table(
        {
            k: pa.array(v, type=pa.float64())
            for k, v in zip(_BAND_FIELDS, zip(*pairs, strict=True), strict=True)
        }
    )
    pq.write_table(table, sink, row_group_size=1, write_statistics=False)
    data = sink.getvalue().to_pybytes()
    h, index = store_term(lake, data, ".parquet", lambda p: market_index(p, _BAND_FIELDS))
    return [h, len(data), *index]


def _index(lake, window, forward, as_of, symbols, notices):
    v = window["snapshot"]
    if type(v) is not int or v < 1:
        raise ValueError("Invalid terms snapshot")
    key = term_digest(window["stock_terms"])
    with lake.connect() as c:
        row = c.execute(
            f"select metadata,admitted from stock_terms at (version => {v}) where id=?", [key]
        ).fetchone()
        if not row or forward and row[1] > as_of:
            raise PermissionError("Unavailable published terms")
        info = checked_index(key, row[0])
        if forward and notices:
            # A superseded snapshot can be inspected historically. It cannot
            # provide an older cash amount in a current forward decision.
            known = set(info["entries"])
            for (h,) in c.execute(
                """
                select e.key from stock_terms t, json_each(t.metadata, '$.entries') e
                where (e.value->>0) in (select unnest(?))
                and (e.value->>4)::timestamptz <= ?
                and (e.value->>1) between ? and ?
            """,
                [symbols, as_of, info["sessions"][0], info["sessions"][-1]],
            ).fetchall():
                if h not in known:
                    raise PermissionError("Newer issuer evidence requires a current snapshot")
        return info, row[1]


def read(
    root, window, symbols, days, *, as_of, forward, check, limits=True, notices=True, since=None
):
    """Only the requested terms in a live, admitted window. No inference from missing facts."""
    import os

    from prajna_core.data.daily_parquet import read_groups

    def live():
        now = datetime.now(UTC)
        if (
            check() is not True
            or window["active"] is not True
            or window["scope"] != "development"
            or datetime.fromisoformat(window["approved"]) > now
            or window.get("expires") is not None
            and datetime.fromisoformat(window["expires"]) <= now
        ):
            raise PermissionError("Stock terms unavailable")

    live()
    sessions = window["warmup"] + window["development"]
    if (
        not symbols
        or not days
        or not (limits or notices)
        or as_of.utcoffset() is None
        or days[-1] > str(as_of.astimezone(SH).date())
        or type(forward) is not bool
        or tuple(days) != tuple(sorted(set(days)))
        or len(set(symbols)) != len(symbols)
        or not set(symbols) <= set(window["symbols"])
        or not set(days) <= set(sessions)
        or forward
        and (datetime.fromisoformat(window["approved"]) > as_of or as_of > datetime.now(UTC))
    ):
        raise PermissionError("Invalid stock term scope or clock")
    if since is not None and (since.utcoffset() is None or since >= as_of or not notices):
        raise ValueError("Expected a prior decision cutoff")
    lake = DailyLake(root, lambda *_: False)
    info, admitted = _index(lake, window, forward, as_of, symbols, notices)
    if info["sessions"] != sessions:
        raise ValueError("Mismatched term sessions")
    for s in symbols:
        if (limits and s not in info["bands"]) or (notices and s not in info["coverage"]):
            raise ValueError(f"Missing reviewed terms for {s}")
    folder = folder_path(lake)
    bands = {}
    if limits:
        if info["evidence"] != window["evidence"]:
            raise ValueError("Wrong limit evidence")
        indexes = {d: i for i, d in enumerate(info["sessions"])}
        for symbol in symbols:
            live()
            h, n, length, footer, groups = info["bands"][symbol]
            selected = {indexes[d]: json.loads(groups[indexes[d]]) for d in days}
            data = read_groups(
                folder / (term_digest(h) + ".parquet"), n, length, footer, selected, _BAND_FIELDS
            )
            for day, pair in zip(days, data.to_pylist(), strict=True):
                bands[symbol, day] = dict(pair, evidence=info["evidence"])
    facts = []
    if notices and info["entries"]:
        fd = open_existing_directory(folder)
        try:
            # A correction may arrive after payment. Select the visible chain
            # before opening any disclosure, including for one-session reads.
            eligible = []
            affected = set()
            wanted = set(days)
            # Use the same half-open decision interval for a batch and one session.
            local = as_of.astimezone(SH)
            i = info["sessions"].index(days[0])
            if i:
                previous = date.fromisoformat(info["sessions"][i - 1])
                if since is None:
                    since = datetime.combine(previous, local.timetz())
                elif since.astimezone(SH).date() != previous:
                    raise ValueError("Outside incremental window")
            for h, fields in info["entries"].items():
                s, rec, ex, pay, published, event, stage, _, _ = fields
                stamp = datetime.fromisoformat(published)
                if s not in symbols or stamp > as_of:
                    continue
                eligible.append((stamp, h, fields))
                if wanted.intersection((rec, ex, pay)):
                    affected.add((s, event))
                if stage != "implementation" and (since is None or since < stamp):
                    affected.add((s, event))
            for _, h, fields in sorted(eligible):
                if (fields[0], fields[5]) not in affected:
                    continue
                live()
                name = term_digest(h) + ".json"
                require_object(folder / name, fields[-1])
                row = json.loads(read_local_packet_at(fd, name, "issuer notice"))
                if (
                    digest(row) != h
                    or [
                        row["symbol"],
                        row["record_date"],
                        row["ex_date"],
                        row["pay_date"],
                        row["available_at"],
                        row["event_id"],
                        row["stage"],
                        row["availability_evidence"],
                    ]
                    != fields[:-1]
                ):
                    raise ValueError("Changed issuer notice")
                if row["stage"] == "cancellation":
                    raise ValueError("Cancelled issuer event")
                if forward:
                    require_receipt(
                        datetime.fromisoformat(row["available_at"]),
                        datetime.fromisoformat(row["collected_at"]),
                        admitted,
                        as_of,
                    )
                facts.append(row)
        finally:
            os.close(fd)
    live()
    return bands, facts
