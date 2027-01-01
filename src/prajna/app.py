"""Owner-managed named research. Only visible closes cross into the strategy."""
import argparse
import json
import os
import sqlite3
from contextlib import ExitStack, closing, suppress
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from prajna.contracts.schema import canonical_json, digest
from prajna.engine import books, entitlements, portfolio_complete
from prajna.market.pit import available_by, session_cutoff

MODES = ("discovery", "validation", "shadow")


def provision(root, name, grant):
    """Trusted intake only. Never initialize missing usage history on a run."""
    from .engine import initial

    try:
        opening = initial(**grant.get("account", {}))
    except TypeError as error:
        raise ValueError("Invalid account configuration") from error
    grant = dict(grant, account=dict(cash=opening["cash"], **opening["rules"]))
    _initialize(root, name, grant)


def _owner(root):
    """One trusted directory per data owner, independent of account backups."""
    configured = os.environ.get("PRAJNA_DATA_DIR")
    if not configured:
        raise PermissionError("Missing PRAJNA_DATA_DIR")
    directory = Path(configured)
    _private(directory, directory=True)
    if directory.is_relative_to(root) or root.is_relative_to(directory):
        raise PermissionError("Separate account and trusted data directories required")
    return directory / "owner.sqlite"


def _initialize(root, name=None, grant=None):
    _private(root, directory=True)
    owner = _owner(root)
    account = root / "state.sqlite"
    fresh = not account.exists()
    new_owner = not owner.exists()
    if fresh:
        if new_owner:
            owner.touch(mode=0o600, exist_ok=False)
        account.touch(mode=0o600, exist_ok=False)
    with closing(_open(root)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if new_owner:
            db.execute("CREATE TABLE owner.grants(name TEXT PRIMARY KEY, body TEXT NOT NULL, active INTEGER NOT NULL)")
            db.execute("CREATE TABLE owner.usage(mode TEXT, symbol TEXT, day TEXT, fields INTEGER NOT NULL, "
                       "PRIMARY KEY(mode,symbol,day))")
            db.execute("CREATE TABLE owner.requests(name TEXT PRIMARY KEY, binding TEXT NOT NULL, "
                       "request TEXT NOT NULL, status TEXT NOT NULL)")
        if grant is not None:
            body = canonical_json(grant)
            db.execute("INSERT OR IGNORE INTO owner.grants VALUES (?,?,1)", (name, body))
            if db.execute("SELECT body,active FROM owner.grants WHERE name=?", (name,)).fetchone() != (body, 1):
                raise PermissionError("Changed or revoked research")
        db.commit()
        if fresh:
            db.execute("BEGIN IMMEDIATE")
            _account_schema(db)


def revoke(root, name):
    """Revocation survives restoring or replacing the account."""
    with closing(_open(root)) as db, db:
        if db.execute("UPDATE owner.grants SET active=0 WHERE name=?", (name,)).rowcount != 1:
            raise PermissionError("Unknown research")


def _private(path, *, directory=False):
    info = path.lstat()
    if (path.resolve() != path or info.st_uid != os.getuid() or info.st_mode & 0o077
            or (not path.is_dir() if directory else not path.is_file() or info.st_nlink != 1)):
        raise PermissionError("Unsafe owner storage")
    return info.st_dev, info.st_ino


def _identity(root):
    files = _private(root / "state.sqlite"), _private(_owner(root))
    if files[0] == files[1]:
        raise PermissionError("Account and usage storage must be separate")
    return _private(root, directory=True), *files


def _account_schema(db):
    db.execute("""CREATE TABLE main.runs(name TEXT, mode TEXT, binding TEXT, kind TEXT, head TEXT,
                  checkpoint TEXT, definitions TEXT, PRIMARY KEY(name,mode))""")
    db.execute("""CREATE TABLE main.phases(name TEXT, mode TEXT, seq INTEGER, body TEXT, head TEXT,
                  PRIMARY KEY(name,mode,seq))""")


def _phase(grant, seq, body, head, parent):
    row = json.loads(body)
    days = grant["calendar"]
    index = grant["period"] + seq // 2
    if (not isinstance(row, dict) or index >= len(days) or row.get("day") != days[index]
            or row.get("phase") != ("open", "close")[seq % 2]
            or body != canonical_json(row) or digest([parent, row]) != head):
        raise ValueError("Invalid phase history")
    return row


def _open(root):
    identity = _identity(root)
    db = sqlite3.connect((root / "state.sqlite").as_uri() + "?mode=rw", uri=True)
    try:
        if db.execute("PRAGMA main.journal_mode=WAL").fetchone() != ("wal",):
            raise ValueError("Account requires WAL")
        db.execute("PRAGMA main.synchronous=FULL")
        db.execute("ATTACH DATABASE ? AS owner", (_owner(root).as_uri() + "?mode=rw",))
        if identity != _identity(root):
            raise PermissionError("Storage changed while opening")
        return db
    except BaseException:
        db.close()
        raise


def _grant(db, name, mode):
    row = db.execute("SELECT body FROM owner.grants WHERE name=? AND active=1", (name,)).fetchone()
    if not row:
        raise PermissionError("Unknown or revoked research")
    grant = json.loads(row[0])
    fields = (["etf_open", "etf_close", "suspended"] if grant["source"] == "invented-etf"
              else ["open_e4", "close_e4"])
    if (mode not in MODES or type(grant["modes"]) is not list or not set(grant["modes"]) <= set(MODES)
            or (mode == "validation" and (grant.get("observations_only")
                                          or grant.get("date_axis", "authority") != "authority"))
            or mode not in grant["modes"] or grant["kind"] != "synthetic"
            or grant.get("source") not in ("invented-daily", "invented-etf")
            or grant["fields"] != fields or grant.get("clock") not in (None, "wall")
            or datetime.fromisoformat(grant["expires"]) <= datetime.now(UTC)):
        raise PermissionError("Unapproved research scope")
    days = grant["calendar"]
    if (not grant["symbols"] or grant["symbols"] != sorted(set(grant["symbols"]))
            or days != sorted(set(days)) or type(grant["period"]) is not int or len(days) <= grant["period"]
            or grant["period"] < 1 or type(grant["version"]) is not int or grant["version"] <= 0):
        raise ValueError("Invalid calendar or version")
    if mode == "shadow" and "validation_name" in grant:
        viewed = db.execute("SELECT request FROM owner.requests JOIN owner.grants USING(name) "
                            "WHERE name=? AND status='viewed' AND active=1 AND body=request",
                            (grant["validation_name"],)).fetchone()
        def frozen(spec):
            return {k: v for k, v in spec.items() if k not in ("validation_name", "clock", "modes")}

        if not viewed or frozen(json.loads(viewed[0])) != frozen(grant):
            raise PermissionError("A matching reviewed Validation is required")
    return grant


def _identity_code(symbol):
    if len(symbol) == 6 and symbol.isdigit() and symbol[0] in "15":
        from .data.daily_parquet import qualified

        return qualified(symbol)
    return symbol


# Stable field bits let an expanded window add coverage without overwriting prior use.
_BITS = {"open_e4": 1, "close_e4": 2, "etf_open": 4, "etf_close": 8, "suspended": 16,
         "price_limits": 32, "dividends": 64, "opening_capacity": 128}


def _mask(fields):
    return sum(_BITS[f] for f in set(fields))


def _scope(grant):
    fields = grant["fields"]
    warm = [f for f in fields if f in ("etf_close", "close_e4", "suspended")]
    # Archive ETF evidence is delivered as whole three-field rows, including warmup.
    if "etf_open" in fields and grant["source"] != "invented-etf":
        warm = fields
    for symbol in grant["symbols"]:
        code = _identity_code(symbol)
        for index, day in enumerate(grant["calendar"]):
            yield code, day, _mask(warm if index < grant["period"] else fields)


def _record_usage(db, mode, grant):
    db.executemany("INSERT INTO owner.usage VALUES (?,?,?,?) ON CONFLICT(mode,symbol,day) "
                   "DO UPDATE SET fields=fields | excluded.fields",
                   ((mode, *cell) for cell in _scope(grant)))


def _reserve(db, key, grant, binding):
    name, mode = key
    kind = mode
    if mode == "validation":
        db.execute("INSERT OR IGNORE INTO owner.requests VALUES (?,?,?,'reserved')",
                   (name, binding, canonical_json(grant)))
        if db.execute("SELECT binding FROM owner.requests WHERE name=?", (name,)).fetchone() != (binding,):
            raise PermissionError("Changed frozen Validation request")
        kind = "revalidation" if any(db.execute(
            "SELECT 1 FROM owner.usage WHERE symbol=? AND day=? AND fields & ?", cell).fetchone()
            for cell in _scope(grant)) else "unverified"
    if mode != "shadow" or grant["source"].startswith("invented-"):
        _record_usage(db, mode, grant)
    # Never expose data until this owner-only transaction is durable. If the
    # account write fails, a retry sees the prior exposure and cannot erase it.
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    db.execute("INSERT OR IGNORE INTO main.runs(name,mode,binding,kind,head) VALUES (?,?,?,?,?)",
               (*key, binding, kind, digest([binding, kind])))


def _registered(db, mode, symbol, day, fields):
    mask = fields if isinstance(fields, int) else _mask(fields)
    return db.execute("SELECT 1 FROM owner.usage WHERE mode=? AND symbol=? AND day=? AND fields & ? = ?",
                      (mode, _identity_code(symbol), day, mask, mask)).fetchone() is not None


def _versions(db):
    return db.execute("PRAGMA main.data_version").fetchone(), db.execute("PRAGMA owner.data_version").fetchone()


def _phase_book(state, account):
    """The immutable account terms are already bound into the first head."""
    record = state.copy()
    if record.pop("rules") != {k: v for k, v in account.items() if k != "cash"}:
        raise ValueError("Account rules changed")
    return record


_TRIAL_NOTE = ("研究含息试算：全部计分日开盘均未模拟涨跌停限制；"
               "策略、月度等权、买入持有三账的模拟成交、份额、权益、现金及净值"
               "均受该假设影响，不能据此证明实际可成交。")


def _dividend_journal(rows):
    """Project event transitions from the verified ledger; never reprice holdings."""
    events, previous, nav, recorded = [], {}, {}, {}
    for row in rows:
        for role in ("state", "benchmark", "buy_hold"):
            book = row[role]
            for stage in ("locked", "receivables", "settled_claims"):
                for claim in book.get(stage, ()):
                    key = (role, claim["symbol"], claim["event_id"])
                    current = (stage, Decimal(claim["amount"]))
                    last = previous.get(key)
                    if last == current:
                        continue
                    if stage == "locked":
                        recorded.setdefault(key, row["day"])
                    settled = stage == "settled_claims"
                    old_paid = last[1] if last and last[0] == "settled_claims" else Decimal(0)
                    events.append(dict(account=role, symbol=claim["symbol"], event_id=claim["event_id"],
                                       day=row["day"], phase=row["phase"], stage=stage,
                                       correction=last is not None and last[1] != current[1],
                                       record_date=recorded.get(key), quantity=claim["quantity"],
                                       amount=claim["amount"], previous_amount=str(last[1]) if last else None,
                                       ex=claim["ex"], pay=claim["pay"],
                                       simulated_payment=str((current[1] if settled else Decimal(0)) - old_paid),
                                       cash=book["cash"], previous_nav=nav.get(role), nav=book["nav"]))
                    previous[key] = current
            nav[role] = book["nav"]
    return events


def _restore(db, key, binding, grant, *, tail, single=False):
    saved = db.execute("SELECT binding,kind,head,checkpoint FROM main.runs WHERE name=? AND mode=?", key).fetchone()
    if not saved or saved[0] != binding:
        raise ValueError("Missing or changed approval")
    kinds = ("unverified", "revalidation") if key[1] == "validation" else (key[1],)
    if saved[1] not in kinds:
        raise ValueError("Missing usage or invalid mode")
    head, rows = digest([binding, saved[1]]), []
    count, previous = 0, None
    raw = saved[3]
    if single and raw is None and saved[2] == head:
        return saved[1], head, rows, count, previous
    if single and raw is not None:
        checkpoint = json.loads(raw)
        if not isinstance(checkpoint, list) or len(checkpoint) != 3:
            raise ValueError("Invalid checkpoint")
        size, parent, row = checkpoint
        if type(size) is not int or size < 1 or (size == 1 and parent != head):
            raise ValueError("Invalid checkpoint")
        count, head = size - 1, parent
        history = [(count, canonical_json(row), saved[2])]
    else:
        cold = tail or (raw is None and saved[2] != head)
        if cold and db.execute("PRAGMA main.integrity_check").fetchall() != [("ok",)]:
            raise ValueError("Account integrity check failed")
        history = db.execute("SELECT seq,body,head FROM main.phases WHERE name=? AND mode=? ORDER BY seq", key)
    for seq, body, stamp in history:
        if seq != count:
            raise ValueError("Invalid phase history")
        row = _phase(grant, count, body, stamp, head)
        if tail:
            rows.clear()
        rows.append(row)
        count += 1
        previous, head = head, stamp
    if head != saved[2]:
        raise ValueError("Missing phase")
    if raw is not None and not single and (not rows or raw != canonical_json([count, previous, rows[-1]])):
        raise ValueError("Invalid checkpoint")
    return saved[1], head, rows, count, previous


class _PhaseAlreadyPassed(ValueError):
    """A racing close may have overtaken a pending opening call."""


class _CommittedElsewhere(Exception):
    """The exact next phase committed while this request was computing."""


def first_use(root, name, *, workspace, admission, etf=False, **options):
    """Trusted offline intake only. Strategies receive no publication capability."""
    if etf:
        from .etf_window import publish
    else:
        from .stock_window import publish

    publish(workspace, name, **(admission | {"reuse": True}))
    return execute(root, name, **{"etf_workspace" if etf else "workspace": workspace}, **options)


def execute(root, name, **options):
    try:
        return _execute(root, name, **options)
    except _CommittedElsewhere as event:
        # Reopen read-only, retaining the original prior head. Never rerun a decision.
        return _execute(root, name, **(options | dict(expected_head=event.args[0], replay=True)))


def check_shadow_phase(root, name, *, pair, advance, workspace=None, etf_workspace=None,
                       expected_head=None, settle_day=False):
    """Read-only phase admission; only a ceiling-based settlement may be overtaken."""
    options = dict(mode="shadow", pair=pair, show=True, workspace=workspace, etf_workspace=etf_workspace,
                   expected_head=expected_head)
    try:
        return _execute(root, name, True, advance=advance, **options)
    except _PhaseAlreadyPassed:
        if not settle_day or expected_head is not None or advance[1] != "open":
            raise
        # An overlapping after-close can commit the opening and its close before
        # this call checks its original tip. Recheck that same day's exact close.
        return _execute(root, name, True, advance=(advance[0], "close"), **options)


def opening_capacity(study, day, symbols):
    if "opening_capacity" not in study:
        return None
    capacity = study["opening_capacity"].get(day, {})
    for symbol in symbols:
        limit = capacity.get(symbol, {})
        if not limit.get("evidence") or not available_by(limit.get("visible"), session_cutoff(day, opening=True)):
            raise PermissionError("Missing point-in-time auction capacity")
    return {s: capacity[s]["shares"] for s in symbols}


def _stock_panel(workspace, window, grant, db, current, count, limit, pin=None):
    from .clock import cutoff
    from .stock_window import read_window

    days, pool, period = grant["calendar"], grant["symbols"], grant["period"]

    def check(path):
        if path is not None and pin is not None:
            pin(path)
        if not current():
            raise PermissionError("Changed Development account")

    # Read only prior closes for the first decision and no future close at an opening stop.
    first, stop = period + (count + 1) // 2, period + limit // 2
    panel = {}
    for selected, fields in (
        (days[count // 2:first] if count // 2 < limit // 2 else [], ("close_e4",)),
        (days[first:stop], ("open_e4", "close_e4")),
        (days[stop:stop+1] if limit % 2 else [], ("open_e4",)),
    ):
        if not selected:
            continue
        check(None)
        if not all(_registered(db, grant.get("modes", ["discovery"])[0], s, d, fields) for s in pool for d in selected):
            raise PermissionError("Missing Development usage")
        table = read_window(workspace, window, days=selected, symbols=pool, fields=fields, before_read=check)
        for row in table.to_pylist():
            key = row["symbol"], str(row["session"])
            if (grant.get("time_basis") == "point_in_time"
                    and not available_by(row.get("available_at"), cutoff(key[1], "open" if "open_e4" in fields else "close"))):
                raise PermissionError("Stock receipt not visible at the decision cutoff")
            if key in panel:
                raise ValueError("Ambiguous or unavailable stock fact")
            prices = tuple(Decimal(row[f]) / 10000 if f in fields else None for f in ("open_e4", "close_e4"))
            if any(p is not None and p <= 0 for p in prices):
                raise ValueError("Invalid stock price")
            panel[key] = (*prices, row.get("available_at")) if grant.get("factor") else prices
        if not all((s, d) in panel for s in pool for d in selected):
            raise ValueError("Incomplete Development pool")
    return panel


def _named_window(workspace, label, *, mode, etf, read_only=False):
    if read_only:
        if etf:
            from .etf_window import load_window
        else:
            from .stock_window import load_window
        return load_window(workspace, label, mode=mode)
    if mode == "shadow":
        from .shadow.daily import prepare_day

        return prepare_day(workspace, label, etf=etf)
    from .data.maintenance import prepare

    return prepare(workspace, label, mode=mode, etf=etf)


def start_shadow_pair(root, names, **options):
    from .shadow.update import check_pair

    if len(names) != 2 or names[0] == names[1]:
        raise ValueError("Expected a distinct reference")
    check_pair(root, *names, initialize=True, **options)
    return {n: execute(root, n, mode="shadow", start_shadow=True, pair=tuple(names), **options) for n in names}


def _tip(db, name):
    """A missing checkpoint can locate the next request, never authorize it."""
    saved = db.execute("SELECT checkpoint FROM runs WHERE name=? AND mode='shadow'", (name,)).fetchone()
    if saved is None:
        return None
    if saved[0]:
        count, _, row = json.loads(saved[0])
        return count, row
    last = db.execute("SELECT seq,body FROM phases WHERE name=? AND mode='shadow' ORDER BY seq DESC LIMIT 1",
                      (name,)).fetchone()
    return (last[0]+1, json.loads(last[1])) if last else (0, {})


def after_close(root, names, day, *, paired=False, **options):
    """Treat day as a ceiling. Settle only the earliest uncommitted session."""
    from .clock import cutoff
    from .shadow.daily import PendingDay
    from .shadow.update import check_pair, run_each

    if not names or len(names) != len(set(names)) or (paired and len(names) != 2):
        raise ValueError("Expected distinct accounts")
    source = options.get("workspace") or options.get("etf_workspace")
    etf = bool(options.get("etf_workspace"))
    if not day or datetime.fromisoformat(day).date().isoformat() != day:
        raise ValueError("Expected an ISO session ceiling")

    def next_day(name):
        if not source:
            return day
        base = _named_window(source, name, mode="shadow", etf=etf, read_only=True)
        calendar = base["study"].get("shadow_calendar", base["development"])
        with closing(_open(root)) as db:
            tip = _tip(db, name)
            if tip is None:
                raise PermissionError("Explicit new Shadow required")
            count = tip[0]
        if count and calendar[(count-1)//2] > day:
            raise ValueError("Requested cutoff conflicts with committed state")
        if count//2 < len(calendar) and calendar[count//2] <= day:
            return calendar[count//2]
        return calendar[(count-1)//2] if count else None

    def settle(name):
        requested = common if paired else next_day(name)
        if requested is None or (source and datetime.now(UTC) < cutoff(requested, "open")):
            return dict(status="waiting")
        with closing(_open(root)) as db:
            saved = _tip(db, name)
            last = saved[1] if saved else {}
        args = dict(options, mode="shadow", pair=tuple(names) if paired and source else None)
        try:
            if last.get("day") != requested:
                # A racing invocation can already be at the close. Recheck that exact phase below.
                with suppress(_PhaseAlreadyPassed):
                    opened = execute(root, name, advance=(requested, "open"), **args)
                    if opened["status"] == "waiting":
                        return opened
            return execute(root, name, advance=(requested, "close"), **args)
        except PendingDay as exc:
            return dict(status="waiting", day=requested, source=exc.source, reason=exc.reason, retry_at=exc.retry_at.isoformat())

    if paired:
        tips = [next_day(n) for n in names]
        common = min(tips) if all(tips) else None
        if common and (not source or datetime.now(UTC) >= cutoff(common, "open")):
            try:
                waiting = check_pair(root, *names, requested=(common, "close"), settle_day=True, **options)
                if waiting:
                    return waiting
            except PendingDay as exc:
                return {n: dict(status="waiting", day=common, source=exc.source, reason=exc.reason, retry_at=exc.retry_at.isoformat()) for n in names}
    return run_each(names, settle, paired)


def _execute(root, name, check_phase=False, /, *, start_shadow=False, pair=None, horizons=(), factor_id=None, favorite=None, rating=None, clear=False, replay=False,
            research=False, compare=False, definitions=None, mode="discovery", stop_after_open=None, show=False, preview=False,
            start=None, end=None, symbols=None, period=None, strategy=None,
            advance=None, expected_head=None, audit=False, workspace=None, etf_workspace=None, parameters=None, environment_lock=None):
    if ((favorite is not None or rating is not None or clear) and
            (not (show and compare and favorite) or (clear and (factor_id or rating is not None)))):
        raise ValueError("Use favorite actions with show --comparison and a name")
    annotate = favorite is not None and (factor_id is not None or rating is not None or clear)
    if compare and (parameters is not None or environment_lock is not None
                    or (workspace is None and etf_workspace is None) or mode != "discovery"
                    or (factor_id and not show) or (definitions is not None and show) or research
                    or strategy or audit or advance or stop_after_open):
        raise ValueError("Factor comparison requires a Development window")
    if preview and (not etf_workspace or mode != "discovery" or any((show, audit, compare, advance, research,
                                                                      start_shadow, pair, factor_id, stop_after_open))):
        raise ValueError("Preview requires a named ETF Discovery study")
    if pair is not None and (mode != "shadow" or name not in pair or len(pair) != 2):
        raise PermissionError("Unexpected tracking pair")
    if not compare and (definitions is not None or horizons):
        raise ValueError("Definitions require compare")
    if research and (workspace is None or not show or audit or advance or stop_after_open is not None):
        raise ValueError("Research requires a completed Development stock window")
    if audit and stop_after_open is not None:
        raise ValueError("Recovery audit requires the whole account")
    if check_phase and not (show and advance and pair and (workspace or etf_workspace) and mode == "shadow"):
        raise ValueError("Expected a read-only named pair preflight")
    if advance is not None and (not isinstance(advance, tuple) or len(advance) != 2
                                or mode != "shadow" or (show and not check_phase) or audit or stop_after_open is not None):
        raise ValueError("Advance requires one Shadow phase")
    if expected_head is not None and not advance:
        raise ValueError("A prior head requires an explicit phase")
    show = show or audit or replay
    key = name, mode
    pinned = {}

    def pin(path):
        info = path.lstat()
        pinned.setdefault(path, (info.st_dev, info.st_ino, info.st_ctime_ns))

    rolling = False
    stock = workspace is not None
    etf = etf_workspace is not None
    if environment_lock is not None and not etf:
        raise ValueError("An environment lock requires an external ETF package")
    if parameters is not None and (not etf or not isinstance(parameters, dict)):
        raise ValueError("Expected a named ETF package and parameters object")
    if stock and etf:
        raise ValueError("Expected one Development workspace")
    if start_shadow and (mode != "shadow" or advance or show or not (stock or etf)):
        raise ValueError("Start requires a new named Shadow window")
    if stock or etf:
        if mode != "discovery" and (research or compare or any(v is not None for v in (
                start, end, symbols, period, strategy, parameters, environment_lock, factor_id, stop_after_open))):
            raise PermissionError("Frozen study required")

        if etf:
            from .portfolio import frozen_package, require_study_range

            workspace = etf_workspace

        if (workspace.resolve() != workspace or root.resolve() != root
                or root.is_relative_to(workspace) or workspace.is_relative_to(root)):
            raise PermissionError("Independent Development output required")

        def source_window(label):
            return _named_window(workspace, label, mode=mode, etf=etf, read_only=show or preview)

        window = source_window(name)

        def pin_window(value):
            pin(value.path)
            if getattr(value, "grant", None) is not None:
                pin(value.grant.path)

        pin_window(window)
        study = window.get("study")
        if not study:
            # A separately maintained research definition cannot change the admitted data scope.
            path = _owner(root).with_name(name + ".json")
            if mode != "discovery" or not path.exists():
                raise ValueError("Expected a declared study")
            _private(path)
            pin(path)
            study = json.loads(path.read_text())
            if study.get("mode", "discovery") != mode:
                raise PermissionError("Unexpected study purpose")
        rolling = mode == "shadow" and "shadow_calendar" in study
        if rolling:
            calendar = study["shadow_calendar"]
            if (not calendar or sorted(set(calendar)) != calendar or window["development"] != calendar[:1]
                    or calendar[0] <= window["warmup"][-1]):
                raise ValueError("Expected a consecutive approved Shadow schedule")
        if mode != "discovery":
            if window.get("data_kind") != "synthetic" and (
                    study["pricing"] != "standard" or study.get("time_basis") != "point_in_time"):
                raise PermissionError("A timely standard study is required")
            if window.get("data_kind") != "synthetic" and mode == "shadow" and not rolling:
                raise PermissionError("Forward tracking requires immutable daily receipts")
            if mode == "shadow" and not (show or start_shadow or advance):
                raise PermissionError("Explicit Shadow phase required")
            parameters, environment_lock = study.get("parameters"), study.get("environment_lock")
        if not compare:
            factor_id = factor_id or study.get("factor_id")
        if stock and factor_id and strategy is not None:
            raise ValueError("Choose either a stock strategy or a fixed factor")
        if not compare and "factor" in study and not factor_id:
            raise ValueError("A fixed definition requires its digest")
        if etf:
            strategy = study.get("strategy") if strategy is None else strategy
            if (not strategy and not compare) or stop_after_open is not None:
                raise ValueError("Expected an ETF strategy and complete sessions")
        elif period is None:
            period = study.get("period", len(window["warmup"])) if compare else study["period"]
        standard = study.get("pricing") == "standard"
        trial = study.get("pricing") == "income_trial"
        if not compare:
            if trial and (not etf or mode != "discovery"
                          or study.get("time_basis") != "historical_replay" or "opening_capacity" in study):
                raise PermissionError("Income trial requires a historical ETF Discovery")
            if standard or trial:
                if not preview and (not window.get("stock_terms") or (standard and not window.get("evidence"))):
                    raise PermissionError("Regular stock accounting requires reviewed bands and dividends"
                                          if standard else "Income trial requires reviewed dividends")
                if not {"lot", "min_commission", "sell_tax_rate", "fee_rate", "cash"} <= study["account"].keys():
                    raise ValueError("Regular account costs are incomplete")
            elif study.get("pricing") != "raw" or "opening_capacity" in study:
                raise ValueError("Unknown or incomplete accounting basis")
        if preview:
            from .etf_window import reviewed_symbols
            from .selection import narrow

            calendar = window["warmup"] + window["development"]
            pool = window["symbols"] if symbols is None else sorted(symbols)
            if not set(pool) <= set(window["symbols"]):
                raise PermissionError("Outside ETF pool")
            package, params, lookback = frozen_package(workspace, pool, strategy, parameters, environment_lock)
            package.verified_library()
            warm = study.get("period", max(lookback, 1)) if period is None else period
            if type(warm) is not int or warm < lookback:
                raise ValueError("Insufficient declared ETF history")
            chosen = narrow(dict(modes=[mode], period=len(window["warmup"]), calendar=calendar,
                                 symbols=window["symbols"]), start=start, end=end, symbols=pool, period=warm)
            days = chosen["calendar"]
            require_study_range(package, days, warm)
            covered = reviewed_symbols(workspace, window) if standard or trial else set()
            window.check()
            return dict(name=name, scope=window["scope"], data_kind=window.get("data_kind", "real"),
                        pricing=study["pricing"], version=window["snapshot"], strategy=strategy,
                        parameters=params, symbols=pool, warmup=days[:warm], development=days[warm:],
                        coverage={s: ("reviewed" if s in covered else "unknown") for s in pool}
                        if standard or trial else None, price_limits_simulated=standard,
                        **({"execution_note": _TRIAL_NOTE} if trial else {}))
        if not show and not root.exists():
            root.mkdir(mode=0o700)
            _initialize(root)
    identity = _identity(root)
    with closing(_open(root)) as db, ExitStack() as stack:
        if show and (mode == "shadow" or compare) and not annotate:
            db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN" if show else "BEGIN IMMEDIATE")
        versions = _versions(db)
        if stock or etf:
            from .engine import initial

            grant = dict(source=window["source"], version=window["snapshot"], origin=digest(dict(window, expires=None)),
                         calendar=window["warmup"] + (calendar if rolling else window["development"]), period=len(window["warmup"]),
                         symbols=window["symbols"], kind=window.get("data_kind", "real"), modes=[mode],
                         fields=list(window["fields"] if etf else ("open_e4", "close_e4")))
            if not compare:
                opening = initial(**study["account"])
                grant["account"] = dict(cash=opening["cash"], **opening["rules"])
            if "study" not in window:
                grant["study"] = digest(study)
            if stock or standard or trial or compare:
                grant["time_basis"] = study.get("time_basis", "point_in_time" if standard and not compare else "historical_replay")
                if grant["time_basis"] not in ("historical_replay", "point_in_time"):
                    raise ValueError("Unknown Development time basis")
            if compare and window["source"] == "archive-etf-price":
                grant["time_basis"] = "historical_replay"
            if stock and "strategy" in study:
                grant["strategy"] = study["strategy"]
            if trial and not compare:
                grant["fields"].append("dividends")
            if standard and not compare:
                grant["fields"] += ["price_limits", "dividends"]
                if "opening_capacity" in study:
                    grant["fields"].append("opening_capacity")
            if etf and not compare:
                pool = grant["symbols"] if symbols is None else sorted(symbols)
                if not pool or len(set(pool)) != len(pool) or not set(pool) <= set(grant["symbols"]):
                    raise PermissionError("Outside ETF pool")
                package_key = "package/" + digest([grant["origin"], pool, strategy, parameters or {}, environment_lock])
                package_record = db.execute("SELECT body FROM owner.grants WHERE name=? AND active=1", (package_key,)).fetchone()
                if not show or check_phase:
                    package, params, lookback = frozen_package(workspace, pool, strategy, parameters, environment_lock)
                    package.verified_library()
                    directory = Path(os.getenv("PRAJNA_STRATEGIES_DIR", workspace / "PrajnaStrategies")) / package.manifest.strategy_id
                    pin(directory)
                    for source in package.sources:
                        pin(directory / source)
                    sealed = canonical_json([package.identity(params).to_json(), lookback])
                    if package_record is None and not check_phase:
                        db.execute("INSERT INTO owner.grants VALUES (?,?,1)", (package_key, sealed))
                        package_record = (sealed,)
                    elif not package_record or package_record[0] != sealed:
                        raise PermissionError("Frozen ETF package changed")
                if not package_record:
                    raise ValueError("Missing package binding")
                package_id, lookback = json.loads(package_record[0])
                grant.update(strategy=strategy, package=package_id)
                if period is None:
                    period = study.get("period", max(lookback, 1))
                if type(period) is not int or period < lookback:
                    raise ValueError("Insufficient declared ETF history")
            approved = grant
            expires = datetime.fromisoformat(window["expires"]) if window["expires"] else datetime.max.replace(tzinfo=UTC)
            if mode == "discovery":
                key = digest([name, grant]), mode
            else:
                if not isinstance(period, int) or not 1 <= period <= grant["period"]:
                    raise ValueError("Invalid frozen period")
                grant["calendar"] = grant["calendar"][grant["period"]-period:]
                grant["period"] = period
                period = None
                if mode == "shadow":
                    if "reference_of" not in study:
                        grant["clock"] = "wall"
                    elif not pair or pair != (study["reference_of"], name) or pair[0] == name:
                        raise PermissionError("Use the paired entry for an independent reference")
                    else:
                        from .shadow.update import matching

                        partner = _named_window(workspace, pair[0], mode=mode, etf=etf, read_only=True)
                        matching(partner, window, pair[0])
                        if partner["expires"]:
                            expires = min(expires, datetime.fromisoformat(partner["expires"]))
                        pin_window(partner)
                        live = _tip(db, pair[0])
                        if live is None or (advance and not check_phase and (live[1].get("day") != advance[0]
                                                       or advance[1] == "close" and live[1]["phase"] != "close")):
                            raise PermissionError("Missing matched tracking phase")
                    reviewed = study["validation_name"]
                    validation = _named_window(workspace, reviewed, mode="validation", etf=etf, read_only=True)
                    pin_window(validation)
                    if validation["expires"]:
                        expires = min(expires, datetime.fromisoformat(validation["expires"]))
                    saved = db.execute("SELECT request FROM owner.requests WHERE name=? AND status='viewed'",
                                       (reviewed,)).fetchone()
                    prior = json.loads(saved[0]) if saved else {}
                    if (prior.get("kind") == "real" and prior["calendar"][-1] >= grant["calendar"][grant["period"]]):
                        raise PermissionError("Shadow must begin after Validation")
                    if (prior.get("origin") != digest(dict(validation, expires=None))
                            or validation["study"].get("mode") != "validation"
                            or any(prior.get(k) != grant.get(k) for k in (
                                "kind", "period", "account", "strategy", "package", "symbols", "fields", "time_basis"))
                            or validation["study"].get("factor_id") != factor_id):
                        raise PermissionError("Matching viewed Validation required")
                    if not show and not start_shadow and not db.execute(
                            "SELECT 1 FROM runs WHERE name=? AND mode=?", key).fetchone():
                        raise PermissionError("Explicit new Shadow required")
        else:
            approved = grant = _grant(db, *key)
            expires = datetime.fromisoformat(approved["expires"])
        if any(value is not None for value in (start, end, symbols, period)):
            from .selection import narrow

            if mode != "discovery":
                raise PermissionError("Only Discovery permits changing scope")
            grant = narrow(approved, start=start, end=end, symbols=symbols, period=period)
        frozen = approved.get("strategy", "momentum")
        if strategy is not None and mode != "discovery" and strategy != frozen:
            raise PermissionError("Frozen strategy required")
        strategy = frozen if strategy is None else strategy
        if (not show or check_phase) and not compare:
            from .engine import initial
            from .factor import STRATEGIES

            try:
                if not stock and not etf:
                    opening = initial(**grant["account"])
            except TypeError as error:
                raise ValueError("Invalid account configuration") from error
            if not etf and strategy not in STRATEGIES:
                raise ValueError("Unknown strategy")
        if grant != approved or strategy != frozen:
            key = (digest([name, grant, strategy]), mode)
        factor = None
        if factor_id and not compare:
            if not (stock or etf):
                raise PermissionError("A factor requires a named window")
            fixed = study.get("factor")
            if fixed is not None and digest(fixed) != factor_id:
                raise ValueError("Changed fixed definition")
            factor = fixed or next((d for saved, in db.execute(
                "SELECT definitions FROM runs WHERE mode='discovery' AND definitions IS NOT NULL")
                           for d in json.loads(saved) if digest(d) == factor_id), None)
            if factor is None:
                raise ValueError("Unknown stored factor")
            from .features.comparison import check_inputs

            check_inputs([factor], (), etf=etf, history=(lookback if etf else grant["period"]) + 1)
            grant = dict(grant, factor=factor)
            if mode == "discovery":
                key = digest([key, factor_id]), mode
        if compare:
            from .features.comparison import check_inputs

            check_inputs(definitions, horizons, etf=etf)
            grant = dict(grant, fields=grant["fields"][:3] if etf else ["close_e4"])
            key = digest(["comparison", name, grant]), mode
        binding = digest([strategy, "rank-v1", "next-open-v2", name, mode, grant])
        period = grant["period"]
        days = grant["calendar"]
        total = 2 * (len(days) - period)
        if etf and (not show or check_phase) and not compare:
            require_study_range(package, days, period)
        limit = 0 if start_shadow else total
        if stop_after_open is not None or advance:
            requested, phase = advance or (stop_after_open, "open")
            try:
                limit = 2 * (days.index(requested, period) - period) + ("open", "close").index(phase) + 1
            except ValueError:
                raise ValueError("Outside approved sessions") from None
        if show and compare and not db.execute("SELECT 1 FROM main.runs WHERE name=? AND mode=?", key).fetchone():
            raise ValueError("No saved comparison for this window")
        if not show and not db.execute("SELECT 1 FROM main.runs WHERE name=? AND mode=?", key).fetchone():
            if advance and limit != 1:
                raise ValueError("Requested cutoff conflicts with committed state")
            if expected_head is not None and expected_head != digest([binding, mode]):
                raise ValueError("Conflicting prior head")
            _reserve(db, key, grant, binding)
        single = bool(advance or (mode == "validation" and not show))
        kind, head, rows, count, previous = _restore(db, key, binding, grant, tail=single or audit, single=single)
        if audit and not (mode == "shadow" and (stock or etf)) and not all(
                _registered(db, mode, *cell) for cell in _scope(grant)):
            raise ValueError("Incomplete usage in recovery audit")
        if count > limit:
            raise _PhaseAlreadyPassed("Requested cutoff conflicts with committed state")
        if (advance and limit > count + 1) or (replay and count != limit):
            raise ValueError("Requested cutoff conflicts with committed state")
        if expected_head is not None and expected_head != (previous if limit == count else head):
            raise ValueError("Conflicting prior head")
        db.commit()

        def current(candidate=None):
            nonlocal versions
            if _identity(root) != identity or datetime.now(UTC) >= expires:
                return False
            for path, frozen_identity in pinned.items():
                now = path.lstat()
                if (now.st_dev, now.st_ino, now.st_ctime_ns) != frozen_identity:
                    return False
            observed = _versions(db)
            if observed[1] != versions[1]:
                if stock or etf:
                    window.check()
                    if etf and not compare and db.execute("SELECT body FROM owner.grants WHERE name=? AND active=1",
                                          (package_key,)).fetchone() != package_record:
                        return False
                elif _grant(db, name, mode) != approved:
                    return False
            if observed[0] != versions[0]:
                _, latest, _, size, parent = _restore(db, key, binding, grant, tail=True, single=single)
                if _versions(db) != observed:
                    return False
                if advance and advance[1] == "open" and size == limit + 1 and not show:
                    # The new close links to the competing open. Never hide a computed disagreement.
                    if (candidate is not None and parent != candidate) or (count == limit and parent != head):
                        raise ValueError("Conflicting phase result")
                    raise _PhaseAlreadyPassed("Requested cutoff conflicts with committed state")
                if advance and not show and size == limit == count + 1 and parent == head:
                    if candidate is not None and latest != candidate:
                        raise ValueError("Conflicting phase result")
                    raise _CommittedElsewhere(head)
                if size != count or latest != head:
                    return False
            versions = observed
            return True

        def visible(symbol, day):
            fields = ["etf_" + phase, "suspended"] if grant["source"] == "invented-etf" else [phase + "_e4"]
            return current() and _registered(db, mode, symbol, day, fields)

        if compare:
            from .features import compare as evaluate
            from .features import definition
            from .features import reports as stored

            if not current() or not all(_registered(db, mode, *cell) for cell in _scope(grant)):
                raise PermissionError("Missing comparison usage")
            build = stored.code_build()
            scope = digest([binding, build, list(horizons)])
            summary = dict(name=name, scope=window["scope"], data_kind=grant["kind"], version=grant["version"],
                           build=build, pricing="price_only", time_basis=grant["time_basis"],
                           symbols=grant["symbols"], warmup=days[:period], development=days[period:])
            envelope = dict(summary, requested_horizons=list(horizons))
            if show:
                with db:
                    db.execute("BEGIN IMMEDIATE" if annotate else "BEGIN")
                    note = (stored.favorite(db, scope, favorite, factor=factor_id, rating=rating, clear=clear)
                            if favorite is not None else None)
                    reports = stored.reopen(db, scope, envelope, note["factor_id"] if note else factor_id)
                    window.check()
                    if not current():
                        raise PermissionError("Changed comparison scope")
                return dict(summary, reports=reports, **({"favorite": note} if note else {}))
            saved, = db.execute("SELECT definitions FROM runs WHERE name=? AND mode=?", key).fetchone()
            # Old favorites were keyed by normalized trading rules as well as the exact window.
            # Recover only their definitions, never their results, usage or authority.
            prior_saved = saved
            if not saved and "account" in study and db.execute(
                    "SELECT 1 FROM runs WHERE definitions IS NOT NULL LIMIT 1").fetchone():
                with suppress(ValueError, TypeError, ArithmeticError):
                    old = initial(**study["account"])
                    legacy = dict(grant, account=dict(cash=old["cash"], **old["rules"]))
                    if stock or standard:
                        legacy["time_basis"] = study.get("time_basis", "point_in_time" if standard else "historical_replay")
                    else:
                        del legacy["time_basis"]
                    record = db.execute("SELECT definitions FROM runs WHERE name=? AND mode=? AND binding=?",
                                        (digest(["comparison", name, legacy]), mode,
                                         digest([strategy, "rank-v1", "next-open-v2", name, mode, legacy]))).fetchone()
                    prior_saved = record[0] if record else None
            previous = json.loads(prior_saved) if prior_saved else []
            if definitions is None:
                definitions = previous or [definition(s, period, etf=etf) for s in ("momentum", "reversal")]
            definitions = list({digest(d): d for d in previous + definitions}.values())
            field = "etf_close" if etf else "close"
            panels = {s: dict(fields={field: []}, available_at={field: []}) for s in grant["symbols"]}
            if etf:
                from .etf_window import read_window

                data = read_window(workspace, window, before_read=pin, days=days, symbols=grant["symbols"])
                cells = {(r["symbol"], r["session"]): r for r in data["observations"] if r["field"] == field}
                for symbol, panel in panels.items():
                    for day in days:
                        cell = cells.get((symbol, day), {})
                        panel["fields"][field].append(float(cell["value"]) if "value" in cell else None)
                        panel["available_at"][field].append(cell.get("available_at"))
            else:
                from .stock_window import read_window

                table = read_window(workspace, window, days=days, symbols=grant["symbols"],
                                    fields=("close_e4",), before_read=pin)
                for row in table.to_pylist():
                    panel = panels[row["symbol"]]
                    close = panel["fields"][field]
                    if str(row["session"]) != days[len(close)]:
                        raise ValueError("Misaligned factor projection")
                    close.append(row["close_e4"] / 10000)
                    panel["available_at"][field].append(row["available_at"])
            reports = evaluate(definitions, days, panels, start=days[period], horizons=horizons)
            with db:
                db.execute("BEGIN IMMEDIATE")
                window.check()
                if not current() or db.execute(
                        "UPDATE runs SET definitions=? WHERE name=? AND mode=? AND definitions IS ?",
                        (canonical_json([r["definition"] for r in reports]), *key, saved)).rowcount != 1:
                    raise PermissionError("Changed comparison scope or definitions")
                stored.save(db, scope, envelope, reports)
            return dict(summary, reports=reports)
        if research:
            from .research import ML4TResearchAdapter

            if count != total:
                raise ValueError("Incomplete Development account")
            panel = _stock_panel(workspace, window, grant, db, current, 0, total, pin)
            window.check()
            if not current():
                raise PermissionError("Changed Development account")
            bars = (dict(symbol=s, date=d, close=float(prices[1])) for (s, d), prices in panel.items())
            return ML4TResearchAdapter(bars, days, warmup=period, time_basis=grant["time_basis"])
        from .clock import cutoff, due

        if check_phase and not current():
            raise PermissionError("Changed Shadow window")
        if advance and (not show or check_phase) and mode == "shadow" and (stock or etf) and count < limit:
            if due(grant, datetime.now(UTC), *advance) == "wait":
                return dict(name=name, mode=mode, status="waiting", head=head, rows=[], phases=count, complete=False,
                            data_kind=grant["kind"])

        if check_phase:
            return None  # Existing grant, checkpoint and clock only; no daily preparation or account write.
        base = window if stock or etf else None

        def daily(index):
            nonlocal expires
            label = days[index]
            part = base if index == period else source_window(name + "-" + label.replace("-", ""))
            if (part["study"] != study or part["development"] != [label]
                    or part["warmup"][-period:] != days[index-period:index]
                    or any(part.get(k) != base.get(k) for k in ("source", "symbols", "fields", "data_kind"))):
                raise PermissionError("Changed daily Shadow scope")
            if "reference_of" in study and index != period:
                partner = _named_window(workspace, pair[0] + "-" + label.replace("-", ""),
                                        mode=mode, etf=etf, read_only=True)
                matching(partner, part, pair[0])
                if partner["expires"]:
                    expires = min(expires, datetime.fromisoformat(partner["expires"]))
                pin_window(partner)
            pin_window(part)
            if part["expires"]:
                expires = min(expires, datetime.fromisoformat(part["expires"]))
            return part

        if rolling and show and not audit and not advance:
            for index, row in enumerate(rows[::2], period):
                part = daily(index)
                if row["receipt"] != digest(dict(part, expires=None)):
                    raise PermissionError("Changed daily Shadow receipt")
        if rolling and advance:
            window = daily(period + (limit-1)//2)
            if rows and rows[-1]["day"] == requested and rows[-1]["receipt"] != digest(dict(window, expires=None)):
                raise PermissionError("Changed daily Shadow receipt")
        if (stock or etf) and advance and count < limit and not show:
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not current():
                    raise PermissionError("Changed Shadow window")
                _record_usage(db, mode, dict(grant, calendar=days[count//2:period + count//2+1]))
        if stock and ((audit and count and not rolling) or (not show and count < limit)):
            panel = _stock_panel(workspace, window, grant, db, current, 0 if audit else count, count if audit else limit, pin)
        portfolio = etf or (grant["source"] == "invented-etf" and "lot" in grant["account"])
        weighted = not portfolio and "lot" in grant["account"]
        def read_etf(selected, opening_only):
            from .etf_window import read_window
            from .portfolio import Portfolio

            if not current() or not all(_registered(db, mode, s, d, window["fields"])
                                        for s in grant["symbols"] for d in selected):
                raise PermissionError("Missing ETF usage")

            def before_read(path):
                pin(path)
                return current()

            projection = read_window(workspace, window, before_read=before_read, days=selected,
                                     symbols=grant["symbols"], opening=opening_only)
            if mode != "discovery" and not projection.get(
                    "shadow_eligible" if mode == "shadow" else "formal_validation_eligible"):
                raise PermissionError("ETF evidence restricted to Discovery")
            return Portfolio(grant, projection, days=selected, opening=opening_only)

        if etf and ((audit and count and not rolling) or (not show and count < limit)):
            from prajna.market.pit import observed_signal_clock, observed_signal_cutoff
            from prajna.registry.runner import RestrictedRunner

            from .decision import decide as allocate
            from .decision import settled

            stop = count if audit else limit
            selected = days[count//2 if advance else 0:period + (stop+1)//2]
            panel = read_etf(selected, bool(stop % 2))
            if not audit:
                callback = stack.enter_context(RestrictedRunner().replay(
                    package, params, expected_identity=package.identity(params), observed_sparse_bars=True))

        history_terms = None

        def economics(index, phase):
            nonlocal history_terms
            if (stock or etf) and (standard or trial):
                opening_phase = phase == "open"
                if trial and opening_phase:
                    return {}
                terms = {}
                day = days[index]
                if etf:
                    from .etf_window import read_terms
                else:
                    from .stock_window import read_terms

                instant = session_cutoff(day, opening=True) if opening_phase else cutoff(day, phase)
                pool = grant["symbols"]
                required = ["price_limits"] if opening_phase else ["dividends"]
                if opening_phase and "opening_capacity" in study:
                    required.append("opening_capacity")
                if not all(_registered(db, mode, s, day, required) for s in pool):
                    raise PermissionError("Missing usage for stock economics")
                if ((stock or trial) and mode == "discovery" and grant["time_basis"] == "historical_replay"
                        and (window.get("study") or {}).get("time_basis") == "historical_replay"):
                    from .stock_window import historical_terms

                    if history_terms is None:
                        history_terms = stack.enter_context(historical_terms(workspace, window))
                    read_terms = history_terms
                bands, facts = read_terms(workspace, window, pool, [day], as_of=instant, check=current,
                                          forward=grant["time_basis"] == "point_in_time",
                                          limits=opening_phase, notices=not opening_phase)
                if opening_phase:
                    terms["price_limits"] = {s: bands[s, day] for s in pool}
                    terms["fill_limits"] = opening_capacity(study, day, pool)
                else:
                    # A fresh, cash-only Discovery window has no rights from before its first scored day.
                    if etf and mode == "discovery" and not any(
                        opening.get(k) for k in ("positions", "locked", "receivables", "settled_claims")
                    ):
                        facts = [f for f in facts if f["stage"] != "correction" or f["record_date"] >= days[period]]
                    terms.update(entitlements(facts, instant, cutoff(days[index-1], "close") if index > period else None))
                return terms
            return {}

        if audit and rolling:
            for seq, body in db.execute("SELECT seq,body FROM phases WHERE name=? AND mode=? ORDER BY seq", key):
                index = period + seq//2
                if not seq % 2:
                    window = daily(index)
                    stop = min(seq + 2, count)
                    if etf:
                        read_etf(days[index-period:index+1], bool(stop % 2))
                    else:
                        _stock_panel(workspace, window, grant, db, current, seq, stop, pin)
                if digest(dict(window, expires=None)) != json.loads(body)["receipt"]:
                    raise PermissionError("Changed daily receipt during recovery")
                economics(index, ("open", "close")[seq % 2])
        elif audit and (stock or etf) and (standard or trial):
            for seq in range(count):
                economics(period + seq // 2, ("open", "close")[seq % 2])

        isolated = None
        for seq in range(count, count if show else limit):
            index = period + seq // 2
            day, phase = days[index], ("open", "close")[seq % 2]
            from .data import prices

            def gate(day=day, phase=phase):
                if mode != "shadow":
                    return "ready" if phase == "close" else "settle"
                now = datetime.now(UTC) if grant.get("clock") == "wall" else cutoff(day, phase)
                return due(grant, now, day, phase)

            action = gate()
            if action == "wait":
                break
            sessions = days[index-period:index+1] if action == "ready" else [day]
            if etf:
                values = {s: [panel.quotes.get((day, s), (None, None))[seq % 2]] for s in panel.symbols}
            elif stock:
                values = {s: [panel[s, d][seq % 2] for d in sessions] for s in grant["symbols"]}
            else:
                values = prices(root, grant, sessions, phase, visible)
            prior = rows[-1] if rows else {}
            marks = {s: v[-1] for s, v in values.items() if v[-1] is not None}
            halted = {}
            for symbol in values.keys() - marks.keys():
                if etf:
                    halted[symbol] = panel.suspended[day, symbol]
                    continue
                if symbol not in prior.get("valuation", {}):
                    if prior and any(symbol in prior[r]["positions"] or prior[r]["pending"] == symbol
                                     for r in ("state", "benchmark")):
                        raise ValueError("Suspension requires a prior mark")
                    continue
                halted[symbol] = prior["valuation"][symbol]
            # A last mark values a position only. Never fill a return window with it.
            eligible = action == "ready" and all(None not in history for history in values.values())
            scores, target = {}, None
            if gate() != action or not current():
                raise PermissionError("Changed phase or authorization")
            if (weighted or portfolio) and seq == total - 1:
                eligible = False
            if portfolio and prior and (prior["state"].get("remaining") or prior["state"].get("paused")):
                eligible = False
            if eligible and not etf:
                closes = {s: list(map(float, v)) for s, v in values.items()}
                if stock and (factor or mode != "discovery") and isolated is None:
                    from .worker import session

                    isolated = stack.enter_context(session())
                if factor:
                    visible_closes = {s: dict(fields={"close": prices}, available_at={
                        "close": [panel[s, d][2] for d in sessions]}) for s, prices in closes.items()}
                    scores, target = isolated({}, factor=factor, sessions=sessions, panels=visible_closes)
                elif stock and mode == "discovery":
                    from .factor import rank_returns, select

                    scores = rank_returns(closes, period, strategy)
                    target = select(scores)
                elif stock:
                    scores, target = isolated(closes, period, strategy)
                else:
                    from .worker import decide

                    scores, target = decide(closes, period, strategy)
                if weighted:
                    from .decision import stock_target

                    target = stock_target(scores, target)
                elif portfolio:
                    target = {target: "1"}
            row = dict(day=day, phase=phase, scores=scores, target=target)
            if rolling:
                row["receipt"] = digest(dict(window, expires=None))
            terms = economics(index, phase)
            results = books(prior, opening, day, phase, marks, halted, target, portfolio=portfolio,
                            stock=weighted, eligible=eligible, ready=action == "ready", seq=seq,
                            total=total, previous_day=days[index-1] if index > period else None,
                            symbols=grant["symbols"], splits=panel.splits.get(day) if etf and phase == "open" else None, **terms)
            for role, result in results.items():
                if etf and role == "state":
                    memory = prior.get("decision")
                    if phase == "open":
                        memory = settled(memory, result)
                    elif action == "ready" and not result.get("paused") and not result.get("remaining") and seq < total - 1:
                        signal_time = observed_signal_cutoff(day, observed_signal_clock())
                        choice, memory = allocate(panel, index-period, signal_time, lookback, result, callback, memory, factor=factor)
                        if choice is not None:
                            result.pop("no_decision", None)
                            result["pending"] = row["target"] = choice
                    row["decision"] = memory
                row[role] = result if weighted and role == "benchmark" else _phase_book(result, grant["account"])
            if grant["source"] == "invented-etf":
                row["valuation"] = {**halted, **{s: str(value) for s, value in marks.items()}}
            if etf and seq == total - 1:
                latest, normalized, _ = frozen_package(workspace, pool, strategy, parameters, environment_lock)
                if latest.identity(normalized).to_json() != grant["package"]:
                    raise PermissionError("Changed ETF strategy")
            stamp = digest([head, row])
            with db:
                db.execute("BEGIN IMMEDIATE")
                if not current(stamp) or gate() != action:
                    raise PermissionError("Changed authority or missing usage")
                if db.execute(
                        "UPDATE main.runs SET head=?, checkpoint=? "
                        "WHERE name=? AND mode=? AND head=? AND binding=? AND kind=?",
                        (stamp, canonical_json([seq + 1, head, row]), *key, head, binding, kind)).rowcount != 1:
                    raise PermissionError("Conflicting prior head")
                db.execute("INSERT INTO main.phases VALUES (?,?,?,?,?)",
                           (*key, seq, canonical_json(row), stamp))
            if single:
                rows.clear()
            count += 1
            head = stamp
            rows.append(row)
        db.execute("BEGIN")
        saved = db.execute("SELECT binding,kind,head FROM main.runs WHERE name=? AND mode=?", key).fetchone()
        if not current() or saved != (binding, kind, head):
            raise PermissionError("Changed authority or account")
        if stock or etf:
            window.check()
        if audit:
            result = dict(name=name, mode=mode, data_kind=grant["kind"], verified_phases=count)
            if stock or etf:
                result.update(verified_snapshot=grant["version"],
                              verified_sessions=period + (count+1)//2 if count else 0)
            return result
        complete = count == total and (not portfolio or portfolio_complete(rows[-1]))
        if mode == "validation":
            from .validation import summary

            evidence = summary(name, kind, grant["kind"], complete, rows[-1]["state"]["nav"] if complete else None)
            if complete:
                if db.execute("UPDATE owner.requests SET status=CASE WHEN status='viewed' THEN status ELSE ? END "
                              "WHERE name=? AND binding=?", ("viewed" if show else "completed", name, binding)).rowcount != 1:
                    raise PermissionError("Missing frozen Validation request")
                db.commit()
            if (stock or etf) and not show:
                evidence.pop("final_nav")
            return evidence
        waiting = bool(advance and count < limit)
        return dict(name=name, mode=mode, kind=kind, data_kind=grant["kind"], version=grant["version"],
                    time_basis=grant.get("time_basis", "observed" if etf else "synthetic"),
                    pricing=study["pricing"] if stock or etf else "synthetic",
                    scope="development" if mode == "discovery" else mode,
                    head=head, rows=[] if waiting else rows, status="waiting" if waiting else (
                        "partial" if count == total and not complete else "committed"),
                    complete=complete, strategy=factor["name"] if stock and factor else strategy,
                    phases=count, account=grant["account"],
                    **({"price_limits_simulated": False,
                        "execution_note": _TRIAL_NOTE, "dividend_journal": _dividend_journal(rows)} if (stock or etf) and trial else {}),
                    **({"factor_id": factor_id} if factor else {}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    maintenance = ("update", "month", "backup", "restore", "minutes")
    parser.add_argument("operation", choices=("run", "show", "preview", "advance", "audit", "board", "compare",
                                               "start-shadow", "after-close", *maintenance))
    parser.add_argument("name")
    parser.add_argument("--environment-lock")
    parser.add_argument("--stock-workspace", type=Path)
    parser.add_argument("--etf-workspace", type=Path)
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument("--stop-after-open")
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--symbols", nargs="+")
    parser.add_argument("--period", type=int)
    parser.add_argument("--strategy")
    parser.add_argument("--parameters", type=json.loads, help="ETF package parameters as a JSON object")
    parser.add_argument("--definitions", type=json.loads)
    parser.add_argument("--horizons", type=int, nargs="+", default=[])
    parser.add_argument("--factor-id")
    parser.add_argument("--comparison", action="store_true", help="Show a saved comparison in this window, without recomputing")
    parser.add_argument("--html", action="store_true", help="Print an offline comparison page instead of JSON")
    parser.add_argument("--favorite", metavar="NAME", help="Reopen a named report; add --factor-id to bookmark it")
    parser.add_argument("--rating", type=int, choices=range(1, 6), help="Personal favorite rating, not a signal")
    parser.add_argument("--clear-favorite", action="store_true", help="Remove only the named bookmark and rating")
    parser.add_argument("--as-of", type=datetime.fromisoformat)
    parser.add_argument("--estimate", action="store_true", help="Read one local Shadow board valuation and exit")
    parser.add_argument("--day")
    parser.add_argument("--phase", choices=("open", "close"))
    parser.add_argument("--expected-head")
    parser.add_argument("--paired-with", metavar="REFERENCE")
    parser.add_argument("--also", nargs="+", help="Additional Shadow accounts (track/reference pairs on a paired board)")
    args = parser.parse_args()
    if (args.operation == "minutes") != (args.as_of is not None):
        parser.error("Use --as-of with minutes only")
    if args.operation in ("start-shadow", "after-close", "minutes"):
        if args.mode not in (None, "shadow"):
            parser.error("Expected Shadow mode")
        args.mode = "shadow"
    args.mode = args.mode or "discovery"
    if args.html and not (args.operation == "compare" or (args.operation == "show" and args.comparison)):
        parser.error("Use --html only for comparisons")
    if (args.favorite is not None or args.rating is not None or args.clear_favorite) and not (
            args.operation == "show" and args.comparison and args.favorite):
        parser.error("Use favorite actions with show --comparison --favorite NAME")
    if args.comparison and args.operation != "show":
        parser.error("Use --comparison only with show")
    if (args.definitions is not None or (args.horizons and not args.comparison)) and args.operation != "compare":
        parser.error("Use --definitions with compare, --horizons with compare or show --comparison")
    if (args.operation == "advance" and not (args.day and args.phase)
            or args.operation == "after-close" and (not args.day or args.phase)
            or args.operation not in ("advance", "after-close") and (args.day or args.phase)):
        parser.error("Use --day and --phase together for advance only")
    if args.paired_with and args.also and (args.operation != "board" or len(args.also) % 2):
        parser.error("Additional track/reference pairs apply only to a paired board")
    names = [args.name] + ([args.paired_with] if args.paired_with else []) + (args.also or [])
    if len(names) != len(set(names)):
        parser.error("Expected distinct Shadow accounts")
    inputs = dict(workspace=args.stock_workspace.absolute() if args.stock_workspace else None,
                  etf_workspace=args.etf_workspace.absolute() if args.etf_workspace else None)
    inputs = {k: v for k, v in inputs.items() if v is not None}
    if args.estimate and (args.operation != "board" or args.mode != "shadow" or len(inputs) != 1):
        parser.error("Estimate requires one named Shadow board workspace")
    try:
        if args.operation in maintenance:
            if len(inputs) != 1 or len(names) != 1 or any(v is not None for v in (
                    args.expected_head, args.start, args.end, args.period, args.parameters, args.strategy,
                    args.symbols, args.environment_lock, args.stop_after_open, args.factor_id)):
                parser.error("Expected one workspace and an existing maintenance plan")
            workspace, = inputs.values()
            etf = bool(args.etf_workspace)
            if args.operation == "minutes":
                from .shadow.feed import repair_local

                if args.as_of.utcoffset() is None or args.as_of > datetime.now(UTC):
                    parser.error("Expected a known minute cutoff")
                result = repair_local(workspace, args.name, etf=etf, as_of=args.as_of)
            else:
                from .data.maintenance import maintain

                result = maintain(workspace, args.name, action=args.operation, etf=etf, mode=args.mode)
            print(canonical_json(dict(name=args.name, operation=args.operation, result=result)))
            return
        if args.operation in ("board", "after-close"):
            if args.mode != "shadow" or any(value is not None for value in (
                    args.expected_head, args.start, args.end, args.period, args.parameters, args.strategy,
                    args.symbols, args.environment_lock, args.stop_after_open, args.factor_id)):
                parser.error("Use only with frozen Shadow accounts")
            if args.operation == "after-close":
                result = after_close(args.root.absolute(), names, args.day, paired=bool(args.paired_with), **inputs)
                print(canonical_json(result))
                return
            if args.estimate:
                from .shadow.dashboard import valuation

                print(canonical_json(valuation(args.root.absolute(), names, paired=bool(args.paired_with), **inputs)))
                return
            from .shadow.dashboard import open_board

            return open_board(args.root.absolute(), names, paired=bool(args.paired_with), **inputs)
        if args.operation == "start-shadow" and args.paired_with:
            if any(v is not None for v in (args.start, args.end, args.period, args.parameters, args.strategy,
                                           args.symbols, args.environment_lock, args.stop_after_open,
                                           args.expected_head, args.factor_id)):
                parser.error("Frozen accounts required")
            reports = start_shadow_pair(args.root.absolute(), names, **inputs)
            print(canonical_json(reports))
            return
        if args.paired_with or args.also:
            if (args.mode != "shadow" or args.operation != "advance" or len(inputs) > 1 or any(value is not None for value in (
                    args.expected_head, args.start, args.end, args.period, args.parameters, args.strategy, args.symbols,
                    args.environment_lock, args.stop_after_open, args.factor_id))):
                parser.error("Advance only frozen Shadow accounts from one workspace")
            from .shadow.update import advance

            result = advance(args.root.absolute(), names, args.day, args.phase, paired=bool(args.paired_with), **inputs)
            print(canonical_json(result))
            return
        result = execute(args.root.absolute(), args.name, mode=args.mode, show=args.operation == "show",
                         preview=args.operation == "preview",
                         compare=args.operation == "compare" or args.comparison, definitions=args.definitions,
                         stop_after_open=args.stop_after_open, start=args.start, end=args.end,
                         symbols=args.symbols, period=args.period, strategy=args.strategy, parameters=args.parameters,
                         environment_lock=args.environment_lock,
                         advance=(args.day, args.phase) if args.operation == "advance" else None,
                         expected_head=args.expected_head, audit=args.operation == "audit",
                         start_shadow=args.operation == "start-shadow", horizons=args.horizons,
                         factor_id=args.factor_id, favorite=args.favorite, rating=args.rating, clear=args.clear_favorite, **inputs)
        if args.html:
            from .features.view import render

            print(render(result))
            return
    except (OSError, RuntimeError, sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        from .shadow.daily import PendingDay

        if isinstance(exc, PendingDay):
            print(canonical_json(dict(name=args.name, status="waiting", source=exc.source,
                                      reason=exc.reason, retry_at=exc.retry_at.isoformat())))
            return
        parser.error(str(exc))
    print(canonical_json(result))
