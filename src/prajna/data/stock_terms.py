"""Reviewed issuer disclosures and exchange price bands. No simulation or order policy."""

import json
import math
import os
import stat
from datetime import UTC, date, datetime
from functools import cache, partial
from hashlib import sha256
from zoneinfo import ZoneInfo

from prajna.contracts.schema import canonical_json, digest
from prajna.data.daily_lake import DailyLake
from prajna.data.daily_parquet import require_object
from prajna.data.stock_term_objects import checked_index, folder_path, store_term, term_digest

SH = ZoneInfo("Asia/Shanghai")


def open_existing_directory(path):
    path = path.absolute()
    if ".." in path.parts:
        raise ValueError("Expected direct evidence directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_local_packet_at(parent: int, name: str, label: str) -> bytes:
    """Bound a direct child read under an already pinned directory."""
    limit = 32 * 1024 * 1024
    if name in ("", ".", "..") or "/" in name:
        raise ValueError("Invalid named packet or limit")
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(name, flags, dir_fd=parent), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise ValueError
            raw = stream.read(limit + 1)
    except (OSError, ValueError):
        raise ValueError(f"Expected a direct, unlinked local {label} file") from None
    if len(raw) > limit:
        raise ValueError(f"Invalid {label} size")
    return raw


def require_receipt(public, received, approved, decision):
    """Fail closed after picking an effective public revision, never search earlier values."""
    if (
        any(t is None or t.utcoffset() is None for t in (public, received, approved, decision))
        or not max(public, received) <= approved <= decision
    ):
        raise ValueError("Required revision not received and approved by decision")


def review_key(symbol, days, proof, facts):
    """Bind the reviewed evidence to the exact sessions and full notice set, including zero."""
    return _review(symbol, days, proof, {digest(row) for row in facts if row["symbol"] == symbol})


def _review(symbol, days, proof, ids):
    return digest([symbol, list(map(str, days)), term_digest(proof), sorted(ids)])


def publish(lake, symbols, days, coverage, facts, permit, *, limits=None, evidence=None, authority=None):
    return _publish_review(lake, symbols, days, coverage, facts, permit, limits=limits, evidence=evidence,
                          authority=authority)


def _publish_review(lake, symbols, days, coverage, facts, permit, *, limits=None, evidence=None, authority=None,
                   retained=None, intake=None, unchanged=None):
    """Caller holds the single Data writer. Publish immutable objects and their index together."""
    facts = tuple(facts)
    if not days or tuple(days) != tuple(sorted(set(days))) or not symbols:
        raise ValueError("Invalid stock term range")
    if coverage is None and not facts and limits is not None:
        coverage = {}
    elif coverage is None or set(coverage) != set(symbols):
        raise ValueError("Missing issuer coverage")
    retained = retained or {}
    attested = {s: _review(s, days, h, {digest(r) for r in facts if r["symbol"] == s}
                           | {k for k, v in retained.items() if v[0] == s}) for s, h in coverage.items()}

    if unchanged:
        attested.update(unchanged)

    def verify():
        if limits is not None:
            for symbol in symbols:
                if permit("price_limits", symbol, term_digest(evidence)) is not True:
                    raise PermissionError("Price limit evidence unavailable")
        for s, h in attested.items():
            if permit("cash-coverage", s, h) is not True:
                raise PermissionError("Issuer review unavailable")
        for symbol, *_, evidence_id, _size in retained.values():
            if permit("issuer_announcement", symbol, evidence_id) is not True:
                raise PermissionError("Notice access revoked")
        for row in facts:
            if (
                permit(
                    "issuer_announcement", row["symbol"], term_digest(row["availability_evidence"])
                )
                is not True
            ):
                raise PermissionError("Notice access revoked")

    verify()
    entries = dict(retained)
    events = {}
    latest = {}
    originals = {fields[-2] for fields in retained.values()}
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
            or row["security_class"] != ("listed_etf" if len(s) == 6 and s.isdigit() else "A_share")
            or row["currency"] != "CNY"
            or row["amount_unit"] not in ("per_share", "per_10_shares")
            or type(amount) not in (int, float)
            or not math.isfinite(amount)
            or (amount != 0 if row["stage"] == "cancellation" else amount <= 0)
            or rec not in days and not (intake and rec > days[-1])
            or ex not in days and not (intake and ex > days[-1])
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
            prior = events.get(identity)
            fields = ("record_date", "ex_date", "pay_date", "implementation_reference")
            detail = (
                "missing=prior implementation"
                if prior is None
                else "mismatched=" + ", ".join(
                    name for name, before, after in zip(fields, prior, terms, strict=True)
                    if before != after
                )
            )
            raise ValueError(
                f"Unlinked or changed entitlement dates: symbol={s!r}, "
                f"event_id={row['event_id']!r}, {detail}"
            )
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
    if intake is not None:
        info["intake"] = intake
    if authority is not None:
        if (authority["mode"] not in ("shadow", "validation") or not authority["name"]
                or datetime.fromisoformat(authority["approved"]) > now
                or permit("term_scope", authority["name"], term_digest(authority["evidence"])) is not True):
            raise PermissionError("Unavailable advance authorization")
        if "reference" in authority and (
                authority["mode"] != "shadow" or not isinstance(authority["reference"], str)
                or not authority["reference"] or authority["reference"] == authority["name"]
                or permit("term_scope", authority["reference"], term_digest(authority["evidence"])) is not True):
            raise PermissionError("Unapproved reference terms")
        info["authority"] = authority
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
        version = lake.latest_snapshot(c)
    return dict(id=key, snapshot=version)


_BAND_FIELDS = ("lower", "upper")


def _store_limits(lake, pairs):
    """One row group per authorized session. Share identical immutable payloads."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from prajna.data.daily_parquet import market_index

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


def publish_etf_reviews(lake, control, terms, symbols, dates, approved, permit):
    """One historical ETF intake; callers cannot supply raw retained entries."""
    from prajna import etf_window

    if terms.keys() - {"reviews", "base"}:
        raise ValueError("Do not mix offline disclosure reviews with other term declarations")
    days = list(map(str, dates))
    source = None
    base = None
    if prior := terms.get("base"):
        source = etf_window.load_window(control.path.parents[2], prior)
        if (source["symbols"] != symbols or source.get("data_kind", "real") != control["admission"]["data_kind"]
                or not source.get("stock_terms") or prior == control["name"]
                or datetime.fromisoformat(source["approved"]) > approved):
            raise PermissionError("Incompatible named ETF disclosure base")
        base = term_digest(source["stock_terms"])
    request = digest([control["admission"]["data_kind"], symbols, days, approved.isoformat(), terms, base])

    def live(*args):
        if source is not None:
            source.check()
        if permit(*args) is not True:
            raise PermissionError("Unavailable ETF disclosure authority")
        return True

    live()
    old = None
    with lake.connect() as c:
        if "stock_terms" in {r[0] for r in c.execute("show tables").fetchall()}:
            hits = c.execute("select id,metadata from stock_terms where json_extract_string(metadata,'$.intake')=?",
                             [request]).fetchall()
            if hits:
                key, raw = hits[0]
                if checked_index(key, raw)["intake"] != request:
                    raise ValueError("Changed offline disclosure index")
                live()
                return key
            if base:
                v = source["snapshot"]
                frozen = c.execute(f"select metadata from stock_terms at (version => {v}) where id=?", [base]).fetchone()
                if frozen:
                    old = checked_index(base, frozen[0])
    if base and (not old or "authority" in old or set(old["coverage"]) != set(symbols)
                 or old["sessions"] != source["warmup"] + source["development"]
                 or old["sessions"] != days[:len(old["sessions"])]):
        raise PermissionError("Missing or incompatible base disclosure version")
    live()
    dates_by_symbol = {s: set(old["sessions"] if old else []) for s in symbols}
    proofs = {s: [] for s in symbols}
    requests = {}
    for review in terms["reviews"]:
        s, span = review["symbol"], review["days"]
        if (s not in proofs or not span or span[0] not in days
                or span != days[days.index(span[0]):days.index(span[0])+len(span)]):
            raise PermissionError("Outside disclosure review coverage")
        if not isinstance(review.get("notices"), list):
            raise ValueError("Expected an explicit notice list (empty means reviewed zero)")
        dates_by_symbol[s].update(span)
        proofs[s].append(digest([span, term_digest(review["evidence"]), review["notices"]]))
        for item in review["notices"]:
            key = s, term_digest(item["sha256"])
            value = item, span[0], span[-1]
            if key in requests and requests[key] != value:
                raise ValueError("Conflicting notice declaration")
            requests[key] = value
    gaps = []
    for symbol, covered in dates_by_symbol.items():
        missing = [day for day in days if day not in covered]
        if missing:
            gaps.append(f"{symbol}: {len(missing)}/{len(days)} sessions missing "
                        f"(first={missing[0]}, last={missing[-1]})")
    if gaps:
        raise ValueError("Missing reviewed ETF disclosure coverage: " + "; ".join(gaps))
    facts = {}
    if requests:
        fd = open_existing_directory(control.path.parent)
        try:
            for (s, sha), (item, start, end) in requests.items():
                converted = "format" in item
                if converted:
                    from prajna.data.etf_disclosure import NOTICE_FORMATS, reviewed_notice

                    if item["format"] not in NOTICE_FORMATS:
                        raise ValueError("Unknown issuer notice format")
                    live("issuer_announcement", s, term_digest(item["availability_evidence"]))
                elif {"source", "available_at", "collected_at", "availability_evidence"} & item.keys():
                    raise ValueError("Missing issuer notice format")
                live()
                raw = read_local_packet_at(fd, item["path"], "issuer notice")
                if sha256(raw).hexdigest() != sha:
                    raise ValueError("Changed issuer notice source")
                if converted:
                    try:
                        row = reviewed_notice(raw, item, s)
                    except ValueError as exc:
                        raise ValueError(f"{exc}: symbol={s!r}, source_sha256={sha}") from exc
                else:
                    row = json.loads(raw)
                public, collected = (datetime.fromisoformat(row[k]) for k in ("available_at", "collected_at"))
                if (row["symbol"] != s or not start <= row["date"] <= end or not public <= collected <= approved):
                    raise PermissionError("Outside reviewed issuer receipt")
                facts[digest(row)] = row
        finally:
            os.close(fd)
    changed = {r["symbol"] for r in facts.values()}
    retained = {}
    if old and old["entries"]:
        fd = open_existing_directory(folder_path(lake))
        try:
            for h, fields in old["entries"].items():
                for field, label in ((1, "record date"), (2, "ex-date")):
                    if fields[field] <= days[-1] and fields[field] not in dates_by_symbol[fields[0]]:
                        raise ValueError(f"Announced {label} is missing from the extended calendar")
                if fields[0] not in changed:
                    retained[h] = fields
                elif h not in facts:
                    live()
                    raw = read_local_packet_at(fd, term_digest(h)+".json", "issuer notice")
                    if len(raw) != fields[-1] or sha256(raw).hexdigest() != h:
                        raise ValueError("Changed prior issuer notice")
                    facts[h] = json.loads(raw)
        finally:
            os.close(fd)
    coverage = {s: digest([old["coverage"][s] if old else None, sorted(set(proofs[s]))]) for s in symbols}
    unchanged = {s: old["coverage"][s] for s in symbols if old and old["sessions"] == days and not proofs[s]}
    return _publish_review(lake, symbols, dates, coverage, facts.values(), live,
                                       retained=retained, intake=request, unchanged=unchanged)["id"]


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
        if forward and "intake" in info:
            raise PermissionError("Historical ETF disclosure reviews cannot serve forward decisions")
        if forward and notices:
            # A superseded snapshot can be inspected historically. It cannot
            # provide an older cash amount in a current forward decision.
            known = set(info["entries"])
            for (h,) in c.execute(
                """
                select e.key from stock_terms t, json_each(t.metadata, '$.entries') e
                where json_extract_string(t.metadata,'$.intake') is null
                and (e.value->>0) in (select unnest(?))
                and (e.value->>4)::timestamptz <= ?
                and (e.value->>1) between ? and ?
            """,
                [symbols, as_of, info["sessions"][0], info["sessions"][-1]],
            ).fetchall():
                if h not in known:
                    raise PermissionError("Newer issuer evidence requires a current snapshot")
        return info, row[1]


def reviewed_symbols(lake, window):
    """Return only the reviewed members in the pinned historical terms index."""
    info, _ = _index(lake, window, False, None, window["symbols"], False)
    if info["sessions"] != window["warmup"] + window["development"]:
        raise ValueError("Mismatched term sessions")
    return set(info["coverage"])


def historical_reader(lake, window):
    """Lazily load only the fixed version's checked index, not its future disclosure bodies."""
    @cache
    def fixed():
        return _index(lake, window, False, None, (), False)

    def frozen_index(_lake, _window, forward, *_):
        if forward:
            raise PermissionError("Fixed historical index is not forward evidence")
        return fixed()

    return partial(_read, lake, window, load_index=frozen_index)


def read(root, window, symbols, days, *, forward, **options):
    return _read(root, window, symbols, days, forward=forward, load_index=_index, **options)


def _read(
    root, window, symbols, days, *, load_index, as_of, forward=False, check, limits=True, notices=True, since=None
):
    """Only the requested terms in a live, admitted window. No inference from missing facts."""

    from prajna.data.daily_parquet import read_groups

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
        and as_of > datetime.now(UTC)
    ):
        raise PermissionError("Invalid stock term scope or clock")
    if since is not None and (since.utcoffset() is None or since >= as_of or not notices):
        raise ValueError("Expected a prior decision cutoff")
    lake = root if isinstance(root, DailyLake) else DailyLake(root, lambda *_: False)
    info, admitted = load_index(lake, window, forward, as_of, symbols, notices)
    if forward and datetime.fromisoformat(window["approved"]) > as_of:
        auth = info.get("authority")
        study = window.get("study", {})
        primary = study.get("reference_of")
        expected = "reference" if primary else "name"
        if (not auth or auth.get(expected) != window["name"] or auth["mode"] != study.get("mode")
                or primary and auth["name"] not in (primary, primary + "-" + days[0].replace("-", ""))
                or datetime.fromisoformat(auth["approved"]) > as_of):
            raise PermissionError("No prior term authority")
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
