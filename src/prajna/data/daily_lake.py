"""Independent daily intake. Only the trusted orchestrator can supply live scope."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Callable
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby
from pathlib import Path

import duckdb
import pyarrow as pa

from prajna.data.daily_parquet import (
    A_SHARE,
    FIELDS,
    PRICE_FIELDS,
    file_digest,
    index_shard,
    provided,
    read_groups,
    require_object,
)
from prajna.data.price_columns import ETF_SOURCES, PRICE_SQL, physical

TDX = "tdx-g4day-v1"

Scope = Callable[[str, str, date, tuple[str, ...]], bool]


@dataclass(frozen=True)
class Coverage:
    version: int
    missing: dict
    origins: dict
    block_trades: frozenset = frozenset()
    lot_checks: frozenset = frozenset()


@dataclass(frozen=True)
class Shard:
    source: str
    part: str
    symbol: str
    sessions: tuple[date, ...]
    size: int
    sha256: str
    public: datetime | None
    received: datetime
    approved: datetime
    origin: str | None = None


def _allow(scope, source, symbol, sessions, fields):
    if not all(scope(source, symbol, d, fields) is True for d in sessions):
        raise PermissionError("Daily access denied")


def sql_literal(path):
    return "'" + str(path).replace("'", "''") + "'"


def annual_paths(lake):
    return lake.data / "main" / "stock_years", lake.data / "annual_reference"


STOCK_CASH_RULE = "source-decimal-half-up-cent"


def excluded_stock_keys(stats):
    if stats.get("cash_rule") != STOCK_CASH_RULE:
        raise ValueError("Refresh annual stock intake before publishing new projections")
    return {
        (s, date.fromisoformat(d)) for s, d in stats["quarantined"] + stats.get("prelisting", [])
    }


def annual_checks(stats):
    trades = stats.get("block_trades", [])
    # Both lists are ordered by symbol and session at intake.
    block_rows = {
        (s, date.fromisoformat(d)): ("block_trade", digest)
        for (s, d, *_), digest in zip(trades, stats["block_rows"], strict=True)
    }
    block_rows.update(
        {
            (s, date.fromisoformat(d)): ("lot_check", digest)
            for s, d, digest in stats.get("lot_rows", [])
        }
    )
    return block_rows


def _check_standalone_stocks(c, items):
    if any(p.public is None for p, _ in items):
        raise ValueError("Mixed annual and standalone stocks")
    if "stock_intake" not in {r[0] for r in c.execute("show tables").fetchall()}:
        return
    origins = {p.origin or p.sha256 for p, _ in items}
    years = {d.year for p, _ in items for d in p.sessions}
    for year, objects, assessment in c.execute(
        "select yr,objects,assessment from stock_intake"
    ).fetchall():
        if json.loads(objects)[0][0] in origins:
            raise ValueError("Cannot substitute a sealed annual delivery")
        if year not in years:
            continue
        stats = json.loads(assessment)
        reserved = excluded_stock_keys(stats) | {
            (s, date.fromisoformat(d))
            for s, d, *_ in stats["block_trades"] + stats.get("lot_checks", [])
        }
        if any((p.symbol, d) in reserved for p, _ in items for d in p.sessions):
            raise ValueError("Cannot substitute a sealed annual delivery")


ANNUAL_EVIDENCE = ("block_trades", "lot_checks", "full_day_halts", "resumptions")


def permit_annual(permit, year, manifest, assessment):
    if permit is None or permit("quark-stock-1d", str(year), manifest) is not True:
        raise PermissionError("No whole-year intake permission")
    for name in ANNUAL_EVIDENCE:
        if evidence := assessment.get(name):
            proof = hashlib.sha256(json.dumps([manifest, evidence]).encode()).hexdigest()
            if permit("quark-stock-1d", f"{year}/" + name.replace("_", "-"), proof) is not True:
                raise PermissionError("Unverified " + name.replace("_", " "))


def packets_at(c, version, days=None):
    if "tdx_packets" not in {r[0] for r in c.execute("show tables").fetchall()}:
        return {}
    try:
        return {
            r[0]: r[1:]
            for r in c.execute(
                f"select session,origin,bytes,received,approved,evidence,previous_session from tdx_packets at (version => {int(version)})"
                + (" where session in (select unnest(?))" if days is not None else ""),
                [list(days)] if days is not None else [],
            ).fetchall()
        }
    except duckdb.CatalogException as exc:
        if "tdx_packets" in str(exc) and "does not exist" in str(exc):
            return {}
        raise


def _audit_market(lake, c, origins, permit, rights):
    raw = lake.data / "main" / "tdx_packets"
    packets = set()
    folder = lake.data / "main" / "market"
    checked = set()
    verified = set()
    for (version,) in c.execute(
        "select snapshot_id from dl.snapshots() where snapshot_id>0 order by 1"
    ).fetchall():
        try:
            rows = c.execute(
                f"""select session,sha,bytes,members,origin,sha256(members)=member_sha
                    from market_days at (version => {version}) order by session"""
            ).fetchall()
        except duckdb.CatalogException as exc:
            if "market_days" in str(exc) and "does not exist" in str(exc) and not checked:
                continue
            raise
        files = c.execute(
            "select data_file from ducklake_list_files('dl','market', snapshot_version=>?)",
            [version],
        ).fetchall()
        if {str(folder / (r[1] + ".parquet")) for r in rows} != {p for (p,) in files}:
            raise ValueError("Unexpected stock month files")
        # Identical immutable day groups recur across snapshots of unrelated tables.
        fresh = []
        daily = packets_at(c, version)
        if daily.keys() - {r[0] for r in rows}:
            raise ValueError("Missing packet market days")
        for day, sha, size, members, origin, valid in rows:
            if day in daily:
                packet, n, _, _, evidence, _ = daily[day]
                grants = {(TDX, str(day), packet), (TDX, f"{day}/universe", evidence)}
                if permit is None or not all(permit(*g) is True for g in grants):
                    raise PermissionError("No TDX backup authority")
                rights.update(grants)
                if packet != origin:
                    raise ValueError("Changed packet origin")
                if packet not in packets:
                    securities = c.execute(
                        f"select symbol,status from tdx_facts at (version => {version}) where session=?",
                        [day],
                    ).fetchall()
                    priced = {
                        s
                        for s, state in securities
                        if state == "priced" and re.fullmatch(A_SHARE, s)
                    }
                    if sorted(priced) != json.loads(members):
                        raise ValueError("Invalid TDX membership")
                    for symbol, _ in securities:
                        _allow(lake.scope, TDX, symbol, (day,), FIELDS)
                    path = raw / (packet + ".zip")
                    require_object(path, n)
                    if file_digest(path) != packet:
                        raise ValueError("Changed TDX packet")
                    packets.add(packet)
            elif origins.get(version, {}).get(day.year) != origin:
                raise ValueError("Unknown stock month origin")
            if not valid:
                raise ValueError("Invalid market membership")
            key = (day, sha, size, hashlib.sha256(members.encode()).digest())
            if key in verified:
                continue
            fresh.append((day, members))
            verified.add(key)
            for symbol in json.loads(members):
                _allow(
                    lake.scope, TDX if day in daily else "quark-stock-1d", symbol, (day,), FIELDS
                )
        for _, sha, size, _, _, _ in rows:
            if sha not in checked:
                path = folder / (sha + ".parquet")
                require_object(path, size)
                if file_digest(path) != sha:
                    raise ValueError("Changed stock month")
                checked.add(sha)
        if [r[0] for r in rows] != [
            r[0]
            for r in c.execute(
                f"select distinct session from market at (version => {version}) order by session"
            ).fetchall()
        ]:
            raise ValueError("Unexpected market sessions")
        if not fresh:
            continue
        keys = c.execute(
            f"""select session,to_json(list(symbol order by symbol)) from market at (version => {version})
            where session in (select unnest(?::date[])) group by session order by session""",
            [[d for d, _ in fresh]],
        ).fetchall()
        for row, (day, codes) in zip(fresh, keys, strict=True):
            if row != (day, codes):
                raise ValueError("Unexpected market members")
            for s in json.loads(codes):
                _allow(lake.scope, TDX if day in daily else "quark-stock-1d", s, (day,), FIELDS)
    return {folder: checked, raw: packets}


def audit_archive(lake, permit):
    from prajna.data.stock_term_objects import audit as audit_terms
    from prajna.data.tracked_minutes import audit as audit_tracked

    stock, refs = annual_paths(lake)
    objects = {stock: set(), refs: set()}
    origins = {}
    permissions = set()
    with lake.connect() as c:
        folder, seen, term_rights = audit_terms(lake, c, permit)
        objects[folder] = seen
        folder, seen = audit_tracked(lake, c)
        objects[folder] = seen
        if "stock_intake" in {r[0] for r in c.execute("show tables").fetchall()}:
            for (v,) in c.execute(
                "select snapshot_id from dl.snapshots() where snapshot_id>0 order by 1"
            ).fetchall():
                try:
                    years = c.execute(
                        f"select yr,manifest,objects,assessment from stock_intake at (version => {v})"
                    ).fetchall()
                except duckdb.CatalogException as exc:
                    if (
                        "stock_intake" in str(exc)
                        and "does not exist" in str(exc)
                        and not objects[stock]
                    ):
                        continue
                    raise
                active = set()
                origins[v] = {}
                for y, m, items, stats in years:
                    quality = json.loads(stats)
                    permit_annual(permit, y, m, quality)
                    permissions.add(
                        (
                            y,
                            m,
                            json.dumps({k: quality.get(k) for k in ANNUAL_EVIDENCE}),
                        )
                    )
                    mp = refs / (m + ".json")
                    if m not in objects[refs]:
                        require_object(mp, mp.stat().st_size)
                        if file_digest(mp) != m:
                            raise ValueError("Changed archive manifest")
                        objects[refs].add(m)
                    for i, (sha, size) in enumerate(json.loads(items)):
                        base = refs if i else stock
                        path = base / (sha + ".parquet")
                        if not i:
                            active.add(str(path))
                            origins[v][y] = sha
                        if sha not in objects[base]:
                            require_object(path, size)
                            if file_digest(path) != sha:
                                raise ValueError("Changed annual archive")
                            objects[base].add(sha)
                files = c.execute(
                    "select data_file from ducklake_list_files('dl','stock_years',snapshot_version=>?)",
                    [v],
                ).fetchall()
                if active != {p for (p,) in files}:
                    raise ValueError("Unexpected annual files")
        if "market_days" in {r[0] for r in c.execute("show tables").fetchall()}:
            objects.update(_audit_market(lake, c, origins, permit, term_rights))
    for year, manifest, evidence in permissions:
        permit_annual(permit, year, manifest, json.loads(evidence))
    if not all(permit(*right) is True for right in term_rights):
        raise PermissionError("Stock term rights changed during backup")
    return objects


class DailyLake:
    _table, _coverage, _sql_type = "daily", "coverage", "date"
    _type = date
    _fields = FIELDS
    _columns = "open_e4 bigint, high_e4 bigint, low_e4 bigint, close_e4 bigint, volume bigint, amount_e4 bigint"

    @staticmethod
    def closed(d):
        return datetime.combine(d, time(15), timezone(timedelta(hours=8)))

    def __init__(self, root: Path, scope: Scope):
        if root.is_symlink():
            raise ValueError("Expected a dedicated daily root")
        self.root = root.resolve(strict=True)
        self.catalog = self.root / "catalog.sqlite"
        self.data = self.root / "facts"
        self.scope = scope

    @classmethod
    def create(cls, root, scope):
        root.mkdir(mode=0o700, exist_ok=True)
        lake = cls(root, scope)
        info = root.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise PermissionError("Expected an owner-private lake directory")
        with lake.writer():
            if any(root.iterdir()):
                raise FileExistsError("Cannot initialize a nonempty directory")
            lake._initialize()
        return lake

    def _initialize(self):
        with self.connect(create=True) as c:
            c.execute("begin")
            for layout in (DailyLake, MinuteLake, PriceLake):
                c.execute(f"""
                create table {layout._table} (symbol varchar, session {layout._sql_type}, {layout._columns});
                create table {layout._coverage} (source varchar, part varchar, symbol varchar, session {layout._sql_type},
                    sha varchar, bytes bigint, footer_size bigint, footer_hash varchar, rg integer,
                    chunks varchar, published timestamptz, received timestamptz, approved timestamptz, origin varchar);
                """)
            c.execute("commit")

    @contextmanager
    def connect(self, *, create=False):
        if not create and (
            not self.catalog.is_file()
            or self.catalog.is_symlink()
            or self.catalog.stat().st_nlink != 1
        ):
            raise FileNotFoundError(self.catalog)
        if self.data.resolve() != self.data:
            raise ValueError("Unexpected lake path")
        with duckdb.connect(config={"threads": 1, "autoinstall_known_extensions": False}) as c:
            c.execute(f"""load sqlite; load ducklake;
                attach {sql_literal("ducklake:sqlite:" + str(self.catalog))} as dl
                (data_path {sql_literal(str(self.data) + "/")}, override_data_path true, meta_journal_mode 'WAL');
                use dl""")
            yield c

    @contextmanager
    def writer(self):
        fd = os.open(self.root, os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    @property
    def _shards(self):
        return self.data / "main" / self._table

    def object_path(self, sha):
        if not re.fullmatch("[a-f0-9]{64}", sha):
            raise ValueError("Bad shard digest")
        return self._shards / (sha + ".parquet")

    def verify_object(self, sha, size):
        path = self.object_path(sha)
        require_object(path, size)
        if file_digest(path) != sha:
            raise ValueError("Stored object mismatch")

    def _own(self, part, incoming, block_rows):
        return self.store_object(
            self.object_path(part.sha256),
            incoming,
            part.size,
            part.sha256,
            lambda path: index_shard(
                path, part.symbol, part.sessions, part.source, block_rows=block_rows, approved=part.approved
            ),
        )

    def store_object(self, target, incoming, size, sha, inspect):
        target.parent.mkdir(exist_ok=True, parents=True)
        if target.parent.resolve() != target.parent:
            raise ValueError("Unexpected shard path")
        if target.exists():
            require_object(target, size)
            if file_digest(target) != sha:
                raise ValueError("Stored object mismatch")
            return target, inspect(target)
        with tempfile.TemporaryDirectory(dir=self.root) as staging:
            candidate = Path(staging) / "incoming"
            if isinstance(incoming, bytes):
                candidate.write_bytes(incoming)
            else:
                if not incoming.is_file() or incoming.is_symlink() or incoming.stat().st_size != size:
                    raise ValueError("Invalid source object")
                shutil.copyfile(incoming, candidate)
            candidate.chmod(0o400)
            if file_digest(candidate) != sha or candidate.stat().st_size != size:
                raise ValueError("Source digest mismatch")
            index = inspect(candidate)
            with candidate.open("rb") as f:
                os.fsync(f.fileno())
            candidate.rename(target)
            fd = os.open(target.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        return target, index

    @staticmethod
    def latest_snapshot(c):
        return c.execute("select max(snapshot_id) from dl.snapshots()").fetchone()[0]

    @classmethod
    def resolve_snapshot(cls, c, version):
        if version is None:
            version = cls.latest_snapshot(c)
        if type(version) is not int or version < 1 or not c.execute(
            "select 1 from dl.snapshots() where snapshot_id=?", [version]
        ).fetchone():
            raise ValueError("Invalid snapshot")
        return version

    @property
    def coverage_table(self):
        return self._coverage

    def publish(self, part: Shard, incoming: Path, *, replaces=None):
        return self.publish_batch([(part, incoming)], replaces=replaces)

    def publish_batch(self, items, *, replaces=None, permit=None):
        with self.writer(), self.connect() as c:
            c.execute("begin")
            self.stage_batch(c, items, replaces=replaces, permit=permit)
            c.execute("commit")
            return self.latest_snapshot(c)

    def stage_batch(self, c, items, *, replaces=None, permit):
        """Validate and stage a delivery in a writer-owned transaction."""
        items = tuple(items)
        if not items:
            raise ValueError("Empty delivery")
        for part, _ in items:
            self._validate(part)
        head = items[0][0]
        if any((p.source, p.origin) != (head.source, head.origin) for p, _ in items):
            raise ValueError("Mixed source delivery")
        annual = head.source == "quark-stock-1d" and head.public is None
        block_rows = None
        if (
            self._table == "daily"
            and head.source != TDX
            and "tdx_facts" in {r[0] for r in c.execute("show tables").fetchall()}
        ):
            codes, dates = zip(*((p.symbol, d) for p, _ in items for d in p.sessions), strict=True)
            if c.execute(
                """select 1 from tdx_facts join
                    (select unnest(?) as symbol,unnest(?::date[]) as session) using(symbol,session)
                    limit 1""",
                [list(codes), list(dates)],
            ).fetchone():
                raise ValueError("Daily key reserved by TDX packet")
        if head.source == TDX:
            day = head.sessions[0]
            packet = c.execute(
                "select origin,received,approved,exact,evidence from tdx_packets where session=?",
                [day],
            ).fetchone()
            if (
                not packet
                or not permit
                or permit(TDX, f"{day}/universe", packet[4]) is not True
                or permit(TDX, str(day), packet[0]) is not True
            ):
                raise PermissionError("Missing TDX packet authority")
            sealed = json.loads(packet[3])
            if not isinstance(sealed, dict) or any(
                (p.origin, p.received, p.approved) != packet[:3]
                or sealed.get(p.symbol) != p.sha256
                or p.sessions != (day,)
                or p.part != f"{day}/{p.symbol}"
                or p.public is not None
                for p, _ in items
            ):
                raise ValueError("Unbound TDX projection")
        if annual:
            year = head.sessions[0].year
            if permit is None:
                raise PermissionError("Missing annual authority")
            manifest, objects, received, approved, assessment = c.execute(
                "select manifest,objects,received,approved,assessment from stock_intake where yr=?",
                [year],
            ).fetchone()
            stats = json.loads(assessment)
            permit_annual(permit, year, manifest, stats)
            if (
                any(
                    p.public is not None
                    or p.part not in (f"{year}/{p.symbol}", f"{year}@{p.sessions[0]}/{p.symbol}")
                    or p.sessions[-1].year != year
                    or p.sessions[0].year != year
                    or (p.received, p.approved) != (received, approved)
                    for p, _ in items
                )
                or head.origin != json.loads(objects)[0][0]
            ):
                raise ValueError("Conflicting annual delivery")
            blocked = excluded_stock_keys(stats)
            if any((p.symbol, d) in blocked for p, _ in items for d in p.sessions):
                raise ValueError("Quarantined annual exception")
            block_rows = annual_checks(stats)
        elif head.source == "quark-stock-1d":
            _check_standalone_stocks(c, items)
        if head.origin and replaces is not None:
            existing = c.execute(
                f"select distinct part from {self._coverage} where source=? and origin in (?,?)",
                [head.source, head.origin, replaces],
            ).fetchall()
            if existing and {r[0] for r in existing} != {part.part for part, _ in items}:
                raise ValueError("Incomplete revision")
        for part, path in items:
            self._stage(c, part, path, replaces, block_rows)
        for part, _ in items:
            self.verify_object(part.sha256, part.size)
            _allow(self.scope, part.source, part.symbol, part.sessions, provided(part.source))
        if annual:
            # The authorized manifest binds the raw digest and block evidence checked above.
            permit_annual(permit, year, manifest, stats)
        elif (
            permit is not None
            and permit(head.source, head.part.rsplit("/", 1)[0], head.origin) is not True
        ):
            raise PermissionError("Original-file permission expired")

    def _validate(self, part):
        if not (
            re.fullmatch("[a-f0-9]{64}", part.sha256)
            and re.fullmatch("[a-f0-9]{64}", part.origin or part.sha256)
            and part.size > 0
            and part.part.strip()
            and part.source.strip()
            and (self._table == "etf_prices") == (part.source in ETF_SOURCES)
            and re.fullmatch(r"(INDEX:)?[0-9]{6}\.(XSHE|XSHG|XBSE)", part.symbol)
            and part.sessions
            and tuple(sorted(set(part.sessions))) == part.sessions
            and all(type(d) is self._type for d in part.sessions)
            and part.received.utcoffset() is not None
            and part.approved.utcoffset() is not None
            and self.closed(part.sessions[-1]) <= part.received <= part.approved
            and (
                (
                    part.public is None
                    and part.origin
                    and part.source in {"archive-etf-price", "quark-stock-1d", TDX}
                )
                or (
                    part.public is not None
                    and part.public.utcoffset() is not None
                    and self.closed(part.sessions[-1]) <= part.public <= part.received
                )
            )
        ):
            raise ValueError("Invalid daily manifest")
        _allow(self.scope, part.source, part.symbol, part.sessions, provided(part.source))

    def _stage(self, c, part, incoming, replaces, block_rows):
        origin = part.origin or part.sha256
        ident = [part.source, part.part]
        previous = c.execute(
            f"""select symbol,session,sha,bytes,published,received,approved,origin
            from {self._coverage} where source=? and part=? order by session""",
            ident,
        ).fetchall()
        if previous and previous[0][2] == part.sha256 and previous[0][7] == origin:
            if previous != [
                (
                    part.symbol,
                    d,
                    part.sha256,
                    part.size,
                    part.public,
                    part.received,
                    part.approved,
                    origin,
                )
                for d in part.sessions
            ]:
                raise ValueError("Conflicting source manifest")
            self.verify_object(part.sha256, part.size)
            return
        if previous:
            if part.source == "quark-stock-1d" and (previous[0][4] is None or part.public is None):
                raise ValueError("Sealed stock origin cannot be replaced")
            if (
                previous[0][7] != replaces
                or previous[0][0] != part.symbol
                or tuple(r[1] for r in previous) != part.sessions
                or part.approved < previous[0][6]
            ):
                raise ValueError("Expected exact previous revision and coverage")
            self.verify_object(previous[0][2], previous[0][3])
            if previous[0][2] == part.sha256:
                c.execute(
                    f"""update {self._coverage} set published=?,received=?,approved=?,origin=?
                    where source=? and part=?""",
                    [part.public, part.received, part.approved, origin, *ident],
                )
                return
        elif replaces is not None:
            raise ValueError("Unknown previous revision")
        if c.execute(
            f"""select 1 from {self._coverage} where symbol=? and session in (select unnest(?))
            and not (source=? and part=?) limit 1""",
            [part.symbol, list(part.sessions), *ident],
        ).fetchone():
            raise ValueError("Daily key overlap")
        target, (length, sha, index) = self._own(part, incoming, block_rows)
        if previous:
            c.execute(
                f"delete from {self._table} where symbol=? and session in (select unnest(?))",
                [part.symbol, list(part.sessions)],
            )
            c.execute(f"delete from {self._coverage} where source=? and part=?", ident)
        c.execute(f"call ducklake_add_data_files('dl','{self._table}',?)", [str(target)])
        c.execute(
            f"""insert into {self._coverage}
               select ?, ?, ?, unnest(?::{self._sql_type}[]), ?, ?, ?, ?,
                      unnest(range(?)), unnest(?::varchar[]), ?, ?, ?, ?""",
            [
                part.source,
                part.part,
                part.symbol,
                list(part.sessions),
                part.sha256,
                part.size,
                length,
                sha,
                len(index),
                index,
                part.public,
                part.received,
                part.approved,
                origin,
            ],
        )

    def read(self, symbol, sessions, fields, *, as_of, version=None):
        return self.read_pool({symbol: sessions}, fields, as_of=as_of, version=version).drop(
            ["symbol", "origin"]
        )

    def select_coverage(self, plan, fields, as_of, version, *, connection=None):
        """All requested keys must be eligible at the same snapshot before reading any price."""
        if (
            not fields
            or len(set(fields)) != len(fields)
            or not set(fields) <= set(self._fields)
            or not plan
            or any(
                not days
                or tuple(sorted(set(days))) != days
                or any(
                    type(d) is not self._type or (isinstance(d, datetime) and d.utcoffset() is None)
                    for d in days
                )
                for days in plan.values()
            )
            or as_of.utcoffset() is None
        ):
            raise ValueError("Expected an ordered nonempty daily selection")
        keys = [(symbol, d) for symbol, days in plan.items() for d in days]
        with (self.connect() if connection is None else nullcontext(connection)) as c:
            version = self.resolve_snapshot(c, version)
            symbols, dates = zip(*keys, strict=True)
            rows = c.execute(
                f"""with request as (select unnest(?::varchar[]) symbol,unnest(?::{self._sql_type}[]) as session,unnest(range(?)) seq)
                select source,session,sha,bytes,footer_size,footer_hash,rg,chunks,symbol,origin,published,received,approved
                from {self._coverage} at (version => {version}) join request using(symbol,session)
                order by seq""",
                [symbols, dates, len(keys)],
            ).fetchall()
        origins = {}
        for r in rows:
            _allow(self.scope, r[0], r[8], [r[1]], fields)
            if not set(fields) <= set(provided(r[0])):
                raise ValueError("Unavailable source field")
            key = r[8], r[1]
            if key in origins or r[12] > as_of:
                raise ValueError("Ambiguous or unavailable coverage")
            origins[key] = (r[0], r[9], r[10], r[11], r[12])
        missing = {}
        for symbol, d in keys:
            if (symbol, d) not in origins:
                missing.setdefault(symbol, []).append(d)
        blocks, checks = set(), set()
        if "volume" in fields and "amount_e4" in fields:
            for r in rows:
                if r[0] == "quark-stock-1d":
                    metadata = json.loads(r[7])
                    if metadata.get("block_trade"):
                        blocks.add((r[8], r[1]))
                    if metadata.get("lot_check"):
                        checks.add((r[8], r[1]))
        return Coverage(
            version,
            {k: tuple(v) for k, v in missing.items()},
            origins,
            frozenset(blocks),
            frozenset(checks),
        ), rows

    def inspect(self, plan, fields, *, as_of, version=None):
        state, _ = self.select_coverage(plan, fields, as_of, version)
        return state

    def read_pool(
        self,
        plan,
        fields,
        *,
        as_of,
        version=None,
        update=None,
        before_read=None,
        stock_origins=None,
        stock_clocks=None,
        include_evidence=True,
    ):
        state, rows = self.select_coverage(plan, fields, as_of, version)
        if state.missing:
            if stock_origins is not None:
                code = next(iter(state.missing))
                raise ValueError(
                    f"Incomplete stock coverage for {code} on {state.missing[code][0]}"
                )
            if update is None or version is not None:
                raise ValueError("Incomplete daily coverage")
            published = update(state.missing)
            if type(published) is not int or published <= state.version:
                raise ValueError("Expected newly published coverage")
            return self.read_pool(
                plan,
                fields,
                as_of=as_of,
                version=published,
                before_read=before_read,
                stock_origins=stock_origins,
                stock_clocks=stock_clocks,
                include_evidence=include_evidence,
            )
        if stock_origins is not None and any(stock_origins[r[1]] != (r[0], r[9]) for r in rows):
            raise ValueError("Unexpected stock projection origin")
        if stock_clocks is not None and any(stock_clocks[r[1]] != (r[11], r[12]) for r in rows):
            raise ValueError("Stock clock differs from the bound window")
        out = []
        for sha, group in groupby(rows, key=lambda r: r[2]):
            block = list(group)
            source, _, _, size, n, footer, _, _, symbol, origin, *_ = block[0]
            groups = {r[6]: json.loads(r[7]) for r in block}
            if before_read is not None:
                before_read(self.object_path(sha))
            _allow(self.scope, source, symbol, [r[1] for r in block], fields)
            columns = physical(fields) if self._table == "etf_prices" else fields
            if self._table == "etf_prices":
                if not include_evidence:
                    columns = tuple(k for k in columns if not k.endswith("_evidence"))
                if any(not set(columns) <= chunks.keys() for chunks in groups.values()):
                    raise ValueError("Expected typed ETF snapshot, legacy archive requires its original reader")
            table = read_groups(self.object_path(sha), size, n, footer, groups, columns)
            table = table.append_column("session", pa.array([r[1] for r in block]))
            for key, value in (("source", source), ("symbol", symbol), ("origin", origin)):
                table = table.append_column(key, pa.array([value] * len(block)))
            out.append(table)
        for r in rows:
            _allow(self.scope, r[0], r[8], [r[1]], fields)
        return pa.concat_tables(out).replace_schema_metadata(
            {b"snapshot": str(state.version).encode()}
        )

    def _audit(self):
        """Offline maintenance only. Check every retained snapshot before copying."""
        checked = set()
        with self.connect() as c:
            for (version,) in c.execute(
                "select snapshot_id from dl.snapshots() where snapshot_id>0"
            ).fetchall():
                refs = c.execute(f"""select source,symbol,session,sha,bytes from {self._coverage}
                                  at (version => {version})""").fetchall()
                for source, symbol, day, _, _ in refs:
                    _allow(self.scope, source, symbol, [day], provided(source))
                paths = {str(self.object_path(r[3])) for r in refs}
                files = c.execute(
                    f"""select data_file from ducklake_list_files('dl','{self._table}',
                                     snapshot_version=>?)""",
                    [version],
                ).fetchall()
                if paths != {r[0] for r in files}:
                    raise ValueError("Snapshot files differ from coverage")
                for _, _, _, sha, size in refs:
                    if sha not in checked:
                        self.verify_object(sha, size)
                        checked.add(sha)
                keys = c.execute(
                    f"select symbol,session from {self._table} at (version => {version})"
                ).fetchall()
                if sorted(keys) != sorted((r[1], r[2]) for r in refs):
                    raise ValueError("Snapshot daily keys differ from coverage")
        return checked

    def backup(self, destination: Path, *, annual_permit=None):

        destination = destination.resolve()
        if destination.exists() or destination.is_relative_to(self.root):
            raise ValueError("Expected a new independent destination")
        with self.writer(), tempfile.TemporaryDirectory(dir=destination.parent) as temp:
            stage = Path(temp) / "copy"
            stage.mkdir(mode=0o700)
            tables = [cls(self.root, self.scope) for cls in (DailyLake, MinuteLake, PriceLake)]
            objects = {table._shards: table._audit() for table in tables}
            objects.update(audit_archive(self, annual_permit))
            with (
                closing(sqlite3.connect(self.catalog.as_uri() + "?mode=ro", uri=True)) as src,
                closing(sqlite3.connect(stage / "catalog.sqlite")) as dst,
            ):
                src.backup(dst)
            for path in self.data.rglob("*"):
                if path.is_symlink():
                    raise ValueError("Unexpected symlink")
                if path.is_file():
                    if path.parent in objects and path.stem not in objects[path.parent]:
                        continue
                    target = stage / path.relative_to(self.root)
                    target.parent.mkdir(exist_ok=True, parents=True)
                    shutil.copyfile(path, target)
                    target.chmod(0o400)
            for table in tables:
                type(table)(stage, self.scope)._audit()
            audit_archive(DailyLake(stage, self.scope), annual_permit)
            stage.rename(destination)

    @classmethod
    def restore(cls, backup, destination, scope, *, annual_permit=None):
        cls(backup, scope).backup(destination, annual_permit=annual_permit)
        return cls(destination, scope)


class MinuteLake(DailyLake):
    """The same writer, catalog, snapshots and physical checks for closed minute bars."""

    _table, _coverage, _sql_type = "minutes", "minute_coverage", "timestamptz"
    _type = datetime

    @staticmethod
    def closed(d):
        return d


class PriceLake(DailyLake):
    """Historical observations with explicit field clocks, status and missing values."""

    _table, _coverage = "etf_prices", "etf_coverage"
    _fields = PRICE_FIELDS
    _columns = PRICE_SQL
