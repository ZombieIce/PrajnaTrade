"""Pinned Development projections from sealed annual files and dated TDX packets."""

import json
import os
import re
import shutil
from contextlib import contextmanager
from copy import deepcopy
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir

import duckdb
import pyarrow as pa

from prajna.contracts.schema import digest
from prajna.data.daily_lake import TDX, DailyLake, sql_literal
from prajna.data.stock_month import read_stocks, select_market

_SOURCE = "quark-stock-1d"
_FIELDS = ("open_e4", "close_e4", "volume")


def _direct(path, *, directory=False):
    st = path.lstat()
    if (path.resolve() != path or st.st_uid != os.geteuid()
            or (not path.is_dir() if directory else not path.is_file() or st.st_nlink != 1)):
        raise PermissionError("Expected direct owner storage")
    return st


def _mode(window):
    mode = window.get("study", {}).get("mode", "discovery")
    if mode not in ("discovery", "validation", "shadow"):
        raise PermissionError("Unknown window purpose")
    return mode


class _Window(dict):
    """A single opened owner declaration. Detect revocation without reparsing it."""

    grant = None

    def check(self):
        if self.grant is not None:
            self.grant.check()
        if (self != self.original or _mode(self) != self.mode or _identity(self.path) != self.identity
                or self.get("expires") and datetime.fromisoformat(self["expires"]) <= datetime.now(UTC)):
            raise PermissionError("Changed Development window")


def _name(name):
    if not re.fullmatch("[a-z][a-z0-9_-]{0,63}", name):
        raise ValueError("Invalid Development name")


def _control(root, name, folder, limit):
    """Only inspect named, private, pre-existing Development controls."""
    _name(name)
    folder = root / ".prajna" / folder
    for directory in (folder.parent, folder):
        if _direct(directory, directory=True).st_mode & 0o077:
            raise PermissionError("Expected private Development directories")
    path = folder / (name + ".json")
    info = _direct(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if (info.st_mode & 0o777 != 0o600 or info.st_size > limit or os.fstat(stream.fileno()) != info):
            raise PermissionError("Invalid owner control")
        w = _Window(json.load(stream))
        if _direct(path).st_ctime_ns != info.st_ctime_ns:
            raise PermissionError("Changed Development control")
    w.mode = _mode(w)
    w.path = path
    w.identity = (info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns)
    w.original = deepcopy(dict(w))
    if w["active"] is not True or w["name"] != name:
        raise PermissionError("Inactive owner control")
    return w


def bound_window(root, name, folder, source, fields, limit, mode):
    w = _control(root, name, folder, limit)
    if "intake" in w:
        w.grant = _control(root, name, "intake", 32 << 20)
        if digest(w.grant) != w["intake"]:
            raise PermissionError("Changed intake authority")
    if w.mode != mode or _direct(root / "PrajnaData", directory=True).st_mode & 0o077:
        raise PermissionError("Wrong window purpose or storage")
    now = datetime.now(UTC)
    if (w["scope"] != "development"
            or w["source"] not in ((source,) if isinstance(source, str) else source) or w["fields"] != list(fields) or w.get("observations_only")
            or datetime.fromisoformat(w["approved"]) > now
            or (w["expires"] is not None and datetime.fromisoformat(w["expires"]) <= now)):
        raise PermissionError("Unavailable Development window")
    days = w["warmup"] + w["development"]
    if (type(w.get("snapshot")) is not int or w["snapshot"] <= 0 or not w["warmup"] or not w["development"]
            or days != sorted(set(days)) or not w["symbols"] or w["symbols"] != sorted(set(w["symbols"]))
            or not isinstance(w["objects"], list) or not w["objects"]
            or not all(re.fullmatch("[0-9a-f]{64}", sha) for sha in w["objects"])
            or len(set(w["objects"])) != len(w["objects"])):
        raise ValueError("Invalid frozen Development window")
    return w


def selection(root, window, folder, symbols, days):
    if not isinstance(window, _Window) or window.path.parent != root / ".prajna" / folder:
        raise PermissionError("Expected an opened Development window")
    window.check()
    calendar = window["warmup"] + window["development"]
    days = calendar if days is None else days
    symbols = window["symbols"] if symbols is None else symbols
    for selected, approved in ((symbols, window["symbols"]), (days, calendar)):
        if (not isinstance(selected, list) or not selected or not all(isinstance(v, str) for v in selected)
                or len(set(selected)) != len(selected) or not set(selected) <= set(approved)):
            raise PermissionError("Outside approved Development window")
    return calendar, symbols, days


def _key(day, sources):
    return day if day in sources else day[:4]


def load_window(root, name, *, mode="discovery"):
    w = bound_window(root, name, "stock-windows", _SOURCE, _FIELDS, 32 << 20, mode)
    days = w["warmup"] + w["development"]
    if set(w["sources"]) != {_key(day, w["sources"]) for day in days}:
        raise ValueError("Invalid frozen stock window")
    for i, day in enumerate(days):
        if day in w["sources"]:
            record = w["sources"][day]
            if (not w.get("market") or record["source"] != TDX
                    or i and record["previous_session"] != days[i-1]):
                raise ValueError("Incomplete previous stock session")
    return w


def _select_terms(root, window, symbols, days):
    folder = "price-windows" if window.get("source") in ("tencent-etf-1d", "archive-etf-price") else "stock-windows"
    selection(root, window, folder, symbols, days)


def read_terms(root, window, symbols, days, *, check, forward=False, **options):
    from prajna.data.stock_terms import read

    _select_terms(root, window, symbols, days)
    lake = _ReadOnlyLake(root / "PrajnaData", lambda *_: False)
    with offline(lake, root, window) as current:
        def verify():
            current()
            return check()

        return read(lake, window, symbols, days, check=verify, forward=forward, **options)


@contextmanager
def historical_terms(root, window):
    """One fixed historical Discovery command. Cache metadata, never facts or permissions."""
    from prajna.data.stock_terms import historical_reader

    folder = window.path.parent
    study = window.get("study", {})
    etf_trial = (folder == root / ".prajna/price-windows" and study.get("pricing") == "income_trial"
                 and window.get("source") in ("archive-etf-price", "tencent-etf-1d"))
    if (window.mode != "discovery" or study.get("time_basis") != "historical_replay"
            or (folder != root / ".prajna/stock-windows" and not etf_trial)):
        raise PermissionError("Expected a fixed historical Discovery window")
    window.check()
    lake = _ReadOnlyLake(root / "PrajnaData", lambda *_: False)
    with offline(lake, root, window) as current:
        read = historical_reader(lake, window)
        active = True
        snapshot = _identity(lake.catalog)

        def still_current(check):
            current()
            if _identity(lake.catalog) != snapshot:
                raise PermissionError("Historical catalog copy changed")
            return check()

        def selected(workspace, opened, symbols, days, *, check, **options):
            if not active or workspace != root or opened is not window or options.get("forward", False) is not False:
                raise PermissionError("Outside the fixed historical command")
            _select_terms(root, window, symbols, days)
            return read(symbols, days, check=lambda: still_current(check), **options)

        try:
            yield selected
        finally:
            active = False


def _publish(root, folder, declaration, *, load, reuse=False, intake=None):
    """Install a new, complete owner control without overwriting an existing grant."""
    if intake is not None:
        intake.check()
        declaration["intake"] = digest(intake)
    mode = _mode(declaration)
    folder = root / ".prajna" / folder
    for directory in (folder.parent, folder):
        directory.mkdir(mode=0o700, exist_ok=True)
        if _direct(directory, directory=True).st_mode & 0o077:
            raise PermissionError("Expected private Development directories")
    with TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp) / "window"
        path.touch(mode=0o600)
        encoded = json.dumps(declaration, allow_nan=False, sort_keys=True).encode()
        if len(encoded) > (1 << 20 if folder.name == "price-windows" else 32 << 20):
            raise ValueError("Window exceeds control size")
        path.write_bytes(encoded)
        try:
            os.link(path, folder / (declaration["name"] + ".json"))
        except FileExistsError:
            if reuse is not True:
                raise
    current = load(root, declaration["name"], mode=mode)
    if json.dumps(current, allow_nan=False, sort_keys=True).encode() != encoded:
        raise FileExistsError("Different named Development window")
    return current


def declaration_dates(name, symbols, warmup, development, snapshot, approved, expires, data_kind, study):
    days = list(warmup) + list(development)
    if (not re.fullmatch("[a-z][a-z0-9_-]{0,63}", name) or not symbols
            or len(set(symbols)) != len(symbols) or not warmup or not development
            or days != sorted(set(days)) or type(snapshot) is not int or snapshot <= 0
            or study is not None and not isinstance(study, dict)
            or data_kind not in ("synthetic", "real") or approved.utcoffset() is None or approved > datetime.now(UTC)
            or expires is not None and (expires.utcoffset() is None or expires <= datetime.now(UTC))):
        raise ValueError("Invalid Development declaration")
    dates = tuple(map(date.fromisoformat, days))
    if days != list(map(str, dates)):
        raise ValueError("Expected ISO sessions")
    return dates


def publish(root, name, *, symbols, warmup, development, snapshot, approved, permit,
            expires=None, stock_terms=None, evidence=None, data_kind="real", study=None, reuse=False, intake=None):
    """Trusted operator admission. Resolve only previously published market metadata."""
    dates = declaration_dates(name, symbols, warmup, development, snapshot, approved, expires, data_kind, study)
    plan = dict.fromkeys(sorted(symbols), dates)
    lake = _ReadOnlyLake(root / "PrajnaData", permit)
    with offline(lake, root, None):
        _, _, _, rows, narrow, receipts = select_market(lake, plan, _FIELDS, as_of=approved, version=snapshot)
        state, precise = lake.select_coverage(plan, _FIELDS, approved, snapshot)
        if any(day in narrow for absent in state.missing.values() for day in absent):
            raise ValueError("Missing precise stock projection")
        for row in precise:
            receipt = receipts[row[1]]
            if (row[0], row[9], row[11], row[12]) != (
                receipt["source"], receipt["origin"], datetime.fromisoformat(receipt["received"]),
                datetime.fromisoformat(receipt["approved"]),
            ):
                raise ValueError("Unbound precise stock projection")
        objects = {row[1] for row in rows if row[0] not in narrow}
        objects.update(row[2] for row in precise)
        sources = {}
        for i, day in enumerate(dates):
            record = receipts[day]
            daily = record["source"] == TDX
            if daily and i and record["previous_session"] != str(dates[i-1]):
                raise ValueError("Incomplete previous stock session")
            key = str(day) if daily else str(day.year)
            if sources.setdefault(key, record) != record:
                raise ValueError("Ambiguous stock receipt")
            for symbol in plan:
                if permit(record["source"], symbol, day, _FIELDS) is not True:
                    raise PermissionError("Stock access revoked")
    return _publish(root, "stock-windows", dict(
        name=name, source=_SOURCE, market=True, fields=list(_FIELDS), symbols=sorted(symbols),
        warmup=list(warmup), development=list(development), snapshot=snapshot, sources=sources,
        objects=sorted(objects), active=True, scope="development", data_kind=data_kind,
        approved=approved.isoformat(), expires=expires.isoformat() if expires else None,
        stock_terms=stock_terms, evidence=evidence, **({"study": study} if study is not None else {})), load=load_window, reuse=reuse, intake=intake)


class _ReadOnlyLake(DailyLake):
    @contextmanager
    def connect(self):
        _direct(self.catalog)
        if self.data.resolve() != self.data:
            raise PermissionError("Unsafe lake path")
        with duckdb.connect(config={"threads": 1, "autoinstall_known_extensions": False}) as c:
            c.execute(f"""load sqlite; load ducklake;
                attach {sql_literal("ducklake:sqlite:" + str(self.catalog))} as dl
                (read_only, data_path {sql_literal(str(self.data) + "/")}, override_data_path true);
                use dl""")
            yield c


def _identity(path):
    info = _direct(path)
    return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns


def _offline(path):
    if any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise PermissionError("Stock catalog must be offline")
    return _identity(path)


def read_window(root, window, *, before_read, symbols=None, days=None, fields=_FIELDS[:2]):
    """Read admitted precise shards. The owner is responsible for prior usage registration."""
    if not fields or not set(fields) <= set(_FIELDS):
        raise PermissionError("Unapproved Development fields")
    requested = fields
    _, symbols, days = selection(root, window, "stock-windows", symbols, days)
    days = tuple(map(date.fromisoformat, sorted(days)))
    plan = dict.fromkeys(sorted(symbols), days)
    sources = {day: window["sources"][_key(str(day), window["sources"])] for day in days}

    def allowed(source, symbol, day, fields):
        return (symbol in plan and day in sources and fields == requested
                and source == sources[day].get("source", _SOURCE))

    lake = _ReadOnlyLake(root / "PrajnaData", allowed)
    with offline(lake, root, window) as check:
        table = _read(lake, window, plan, sources, check, before_read, fields)
        return table.append_column("available_at", pa.array([sources[d]["approved"] for d in table["session"].to_pylist()]))


@contextmanager
def offline(lake, root, window):
    if _direct(root / "PrajnaData", directory=True).st_mode & 0o077:
        raise PermissionError("Expected private Data storage")
    catalog = lake.catalog
    frozen = _offline(catalog)

    def check():
        if window is not None:
            window.check()
        if _offline(catalog) != frozen:
            raise PermissionError("Development catalog changed while reading")

    # DuckLake read-only attachment may create SQLite sidecars. Isolate metadata only.
    parent = Path(gettempdir()).resolve()
    if parent.is_relative_to(root):
        raise PermissionError("Expected external scratch")
    with TemporaryDirectory(dir=parent) as scratch:
        private = Path(scratch).resolve()
        if _direct(private, directory=True).st_mode & 0o077:
            raise PermissionError("Expected private scratch outside the approved workspace")
        lake.catalog = private / catalog.name
        lake.catalog.touch(mode=0o600, exist_ok=False)
        with os.fdopen(os.open(catalog, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src, lake.catalog.open("wb") as dst:
            shutil.copyfileobj(src, dst)
        try:
            check()
            yield check
            check()
        finally:
            lake.catalog = catalog


def _read(lake, window, plan, sources, check, before_read, fields):
    snapshot = window["snapshot"]
    ceiling = datetime.fromisoformat(window["approved"])
    pins = {}

    def pin(path):
        if path.stem not in window["objects"]:
            raise PermissionError("Unapproved stock object")
        pins[path] = _identity(path)
        if before_read(path) is False:
            raise PermissionError("Stock read denied")
        check()

    if window.get("market"):
        table = read_stocks(lake, plan, fields, version=snapshot, as_of=ceiling, before_read=pin,
                            receipts=sources)
    else:
        origins = {day: (_SOURCE, info["origin"]) for day, info in sources.items()}
        clocks = {day: (datetime.fromisoformat(info["received"]), datetime.fromisoformat(info["approved"]))
                  for day, info in sources.items()}
        table = lake.read_pool(plan, fields, version=snapshot, as_of=ceiling, before_read=pin,
                               stock_origins=origins, stock_clocks=clocks)
    if any(_identity(path) != info for path, info in pins.items()):
        raise PermissionError("Stock inputs changed")
    return table
