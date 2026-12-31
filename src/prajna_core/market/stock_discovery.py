"""Named, price-only Development on approved continuous main-board histories."""

import json
import os
import re
import sys
from datetime import UTC, date, datetime

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.market_objects import direct_identity
from prajna_core.workspace.roots import resolve_workspace
from prajna_core.workspace.storage import open_existing_directory, validate_private_directory
from prajna_core.workspace.upgrade import atomic_write, safe_directory

SOURCE = "quark-stock-1d"
TDX = "tdx-g4day-v1"
SCHEMA = "stock-development-prices-v1"
FIELDS = ("open_e4", "close_e4", "volume")
CASH = 100000.0
COST_BPS = 5.0


def register(commands, single):
    parser = commands.add_parser("stock", allow_abbrev=False, help="Personal stock price research")
    parser.add_argument("--workspace", required=True, action=single)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("preview", "run", "resume", "compare", "prices"):
        cmd = actions.add_parser(action, allow_abbrev=False)
        cmd.add_argument("--dataset", required=True, action=single)
        cmd.add_argument("--dataset-version", action=single)
        if action == "prices":
            cmd.add_argument("--symbols", nargs="+", action=single)
            cmd.add_argument("--session", required=True, action=single)
        elif action == "compare":
            cmd.add_argument("--run", required=True, nargs="+", action=single)
        elif action != "preview":
            cmd.add_argument("--run", required=True, action=single)
        if action == "resume":
            cmd.add_argument("--verify-inputs", action="store_true")
        if action in ("run", "preview"):
            cmd.add_argument(
                "--strategy", required=True, choices=("momentum", "trend_filter"), action=single
            )
            cmd.add_argument("--parameters", action=single)
            cmd.add_argument("--symbols", nargs="+", action=single)
            cmd.add_argument("--score-start", action=single)
            cmd.add_argument("--score-end", action=single)
        if action == "run":
            cmd.add_argument("--preview-id", action=single)


def _name(value):
    if not re.fullmatch("[a-z][a-z0-9_-]{0,63}", value):
        raise ValueError("Invalid name")
    return value


def _control(roots, name):
    if (
        roots.data != roots.root / "PrajnaData"
        or roots.strategies != roots.root / "PrajnaStrategies"
    ):
        raise ValueError("Expected independent direct roots")
    for p in (roots.data, roots.state_path.parent):
        safe_directory(p)
        validate_private_directory(p)
    return roots.state_path.parent / "stock-windows" / (_name(name) + ".json")


def _load(path):
    from prajna_core.data.local_evidence import read_local_packet_at

    validate_private_directory(path.parent)
    fd = open_existing_directory(path.parent)
    try:
        w = json.loads(read_local_packet_at(fd, path.name, "stock window", private=True))
    finally:
        os.close(fd)
    now = datetime.now(UTC)
    if (
        w["active"] is not True
        or w["source"] not in (SOURCE, TDX, "session_sources")
        or w["scope"] != "development"
        or w["name"] != path.stem
        or w["fields"] != list(FIELDS)
        or datetime.fromisoformat(w["approved"]) > now
        or (w["expires"] is not None and datetime.fromisoformat(w["expires"]) <= now)
    ):
        raise PermissionError("Unavailable stock window")
    return w


def bind_stocks(
    roots,
    name,
    symbols,
    warmup,
    development,
    terms,
    evidence,
    *,
    permit,
    check,
    expires=None,
    cash_coverage=None,
    notices=(),
    retain_limits=False,
    tdx=None,
):
    """Bind market observations separately from eligible main-board research."""
    from prajna_core.data.stock_window import prepare_window

    path = _control(roots, name)
    if (
        (not warmup and terms is not None)
        or not development
        or any(
            not re.fullmatch(r"(00[0-9]{4}\.XSHE|60[0-9]{4}\.XSHG)", symbol)
            for symbol in symbols
            if terms is not None
        )
    ):
        raise ValueError("Invalid fixed stock selection")

    def current():
        if check() is not True or (
            expires is not None and datetime.fromisoformat(expires) <= datetime.now(UTC)
        ):
            raise PermissionError("Expired intake")

    current()
    safe_directory(path.parent)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    validate_private_directory(path.parent)
    if path.exists() or path.is_symlink():
        raise FileExistsError("Stock name already bound")
    with prepare_window(
        roots.data,
        symbols,
        tuple(warmup) + tuple(development),
        terms,
        evidence,
        permit=permit,
        current=current,
        cash_coverage=cash_coverage,
        notices=notices,
        retain_limits=retain_limits,
        tdx=tdx,
    ) as (window, records):
        if terms is None:
            window["observations_only"] = True
        for row in records.to_pylist() if terms is not None else ():
            low, high = terms[row["symbol"], row["session"]]
            if not (
                0 < low < row["open_e4"] / 10000 < high
                and low <= row["close_e4"] / 10000 <= high
                and row["volume"] > 0
            ):
                raise ValueError("Only confirmed normal sessions supported")
        window.update(
            name=name,
            scope="development",
            warmup=list(map(str, warmup)),
            development=list(map(str, development)),
            active=True,
            expires=expires,
        )
        current()
        if path.exists() or path.is_symlink():
            raise FileExistsError("Concurrent stock binding")
        atomic_write(path, canonical_json(window).encode())
    return path


def _plan(args, w, version):
    from prajna_core.data.etf_scoring_window import development_sessions

    symbols = sorted(args.symbols or w["symbols"])
    if len(set(symbols)) != len(symbols) or not set(symbols) <= set(w["symbols"]):
        raise ValueError("Outside admitted pool")
    params = json.loads(args.parameters) if args.parameters else {}
    if type(params) is not dict or set(params) - {"lookback"}:
        raise ValueError("Expected a lookback")
    n = params.get("lookback", 20)
    if type(n) is not int or not 1 <= n <= len(w["warmup"]):
        raise ValueError("Insufficient warmup")
    dev = w["development"]
    if bool(args.score_start) != bool(args.score_end):
        raise ValueError("Supply both scoring dates")
    prefix, days = development_sessions(
        w["warmup"], dev, args.score_start or dev[0], args.score_end or dev[-1], n
    )
    plan = dict(
        dataset=args.dataset,
        version=version,
        snapshot=w["snapshot"],
        scope="development",
        strategy=args.strategy,
        parameters={"lookback": n},
        symbols=symbols,
        warmup=prefix,
        development=days,
        initial_cash=CASH,
        cost_bps=COST_BPS,
        benchmark="equal_weight_close_buy_hold",
        price_basis="unadjusted",
        personal_history=True,
        actual_receipt_replay_verified=False,
        sources=w["sources"],
        protocol=SCHEMA,
    )
    return dict(plan, preview_id=digest(plan))


def _info(window, day):
    return window["sources"][day if day in window["sources"] else day[:4]]


def _prices(roots, window, plan, pin):
    from prajna_core.data.local_evidence import daily_database_error

    DatabaseError = daily_database_error()

    from prajna_core.data.daily_lake import DailyLake
    from prajna_core.data.stock_month import read_stocks

    symbols = plan["symbols"]
    dates = tuple(map(date.fromisoformat, plan["warmup"] + plan["development"]))
    allowed = set(window["warmup"] + window["development"])

    def scope(src, s, d, fields):
        return (
            str(d) in allowed
            and src == _info(window, str(d)).get("source", SOURCE)
            and s in window["symbols"]
            and set(fields) <= set(FIELDS)
        )

    try:
        table = read_stocks(
            DailyLake(roots.data, scope),
            dict.fromkeys(symbols, dates),
            FIELDS,
            version=window["snapshot"],
            as_of=datetime.now(UTC),
            before_read=pin,
        )
    except DatabaseError as exc:
        raise ValueError("Check the stock catalog and local extensions") from exc
    rows = table.to_pylist()
    for row in rows:
        info = _info(window, str(row["session"]))
        if row["origin"] != info["origin"] or row["source"] != info.get("source", SOURCE):
            raise ValueError("Different source")
    return rows


def _project(roots, window, plan, pin):
    bars = []
    derived = []
    for row in _prices(roots, window, plan, pin):
        d = str(row["session"])
        info = _info(window, d)
        stamp = d + "T15:31:00+08:00"
        base = dict(
            date=d,
            symbol=row["symbol"],
            available_at=info["received"],
            availability_evidence=info["origin"],
            personal_history_assumption="dated_daily_after_close",
            personal_available_at=stamp,
        )
        close = row["close_e4"] / 10000
        bars.append(
            dict(
                base,
                open=row["open_e4"] / 10000,
                volume=row["volume"],
                close=close,
                trading_status="trading",
                close_available_at=None,
                personal_close_available_at=stamp,
            )
        )
        derived.append(dict(base, value=close))
    return dict(
        raw_bars=bars,
        derived=derived,
        corporate_actions=[],
        dividend_facts=[],
        calendar=[dict(date=d) for d in plan["warmup"] + plan["development"]],
    )


def _run(data, plan):
    from prajna_core.adapters import legacy_v1 as engine

    symbols = tuple(plan["symbols"])
    n = plan["parameters"]["lookback"]
    momentum = plan["strategy"] == "momentum"
    strategy = (
        engine.momentum_strategy(n, 1, True, symbols=symbols)
        if momentum
        else engine.trend_filter_strategy(n, symbols=symbols)
    )
    pool = dict(
        version=plan["version"],
        execution_policy=engine.ACTUAL_OPEN_LOT_RULES,
        securities=[
            dict(symbol=s, lot_size=100, exchange="SZSE" if s.endswith(".XSHE") else "SSE")
            for s in symbols
        ],
    )
    lookback = n + int(momentum)
    result = engine.run_partition_strategy(
        data,
        plan["version"],
        digest(data),
        strategy,
        partition_name="personal-history",
        data_kind="real",
        signal_window_sessions=lookback,
        history_requirements=[
            dict(id="strategy_lookback", observations=lookback, mode="valid_observations")
        ],
        scoring_start=plan["development"][0],
        decision_policy=engine.normalize_decision_policy(
            engine.AFTER_CLOSE_COMMON_POLICY, signal_cutoff="16:00"
        ),
        initial_cash=CASH,
        transaction_cost_bps=COST_BPS,
        slippage_bps=0.0,
        execution_rule_version=engine.ACTUAL_OPEN_LOT_RULES,
        valuation_policy_version=engine.CARRY_FORWARD_SUSPENDED_VALUATION,
        lot_sizes=dict.fromkeys(symbols, 100),
        symbol_order=symbols,
        schema_version=3,
        stock_pool=pool,
        personal_history=True,
        daily_stock_selection=True,
    )
    # Observation clocks are shared by the whole admission. Do not copy every overlapping panel.
    for signal in result["signals"]:
        for key in ("total_return_values", "observation_sources", "windows_by_symbol"):
            signal.pop(key, None)
    prices = {(r["date"], r["symbol"]): r["close"] for r in data["raw_bars"]}
    start = plan["development"][0]
    benchmark = [
        CASH * sum(prices[d, s] / prices[start, s] for s in symbols) / len(symbols)
        for d in plan["development"]
    ]
    return dict(
        account={
            k: result[k]
            for k in (
                "signals",
                "signal_gaps",
                "order_attempts",
                "fills",
                "equity_curve",
                "ending_equity",
                "metrics",
            )
        },
        benchmark_equity=benchmark,
    )


def _dispatch(args):
    from prajna_core.data import etf_threshold_reports as store
    from prajna_core.data.local_evidence import price_version

    roots = resolve_workspace(args.workspace)
    control = _control(roots, args.dataset)
    identity = direct_identity(control)
    w = _load(control)

    version = price_version(w)
    if args.dataset_version not in (None, version):
        raise ValueError("Unknown stock version")
    binding = {"dataset": args.dataset, "version": version}
    reports = control.parent.parent / "stock-reports" / version
    pins = {}

    def check():
        if (
            direct_identity(control) != identity
            or _load(control) != w
            or any(direct_identity(p) != v for p, v in pins.items())
        ):
            raise PermissionError("Stock inputs changed")

    def pin(path):
        check()
        if path.stem not in w["objects"]:
            raise PermissionError("Unexpected price file")
        pins[path] = direct_identity(path)

    def restore(name):
        r = store.reopen_trial(reports / _name(name), binding, check, schema=SCHEMA)
        if r["run_name"] != name or r["version"] != version:
            raise ValueError("Unexpected stock report")
        return r

    if args.action == "prices":
        symbols = sorted(args.symbols or w["symbols"])
        if (
            args.session not in w["development"]
            or len(set(symbols)) != len(symbols)
            or not set(symbols) <= set(w["symbols"])
        ):
            raise ValueError("Outside admitted price window")
        plan = dict(symbols=symbols, warmup=[], development=[args.session])
        rows = _prices(roots, w, plan, pin)
        report = dict(
            binding,
            snapshot=w["snapshot"],
            rows=[dict(r, session=args.session) for r in rows],
            source=_info(w, args.session),
            observations_only=True,
        )
    elif w.get("observations_only"):
        raise ValueError("Research requires approved trading status and limits")
    elif args.action == "resume":
        report = restore(args.run)
        if args.verify_inputs and digest(_project(roots, w, report, pin)) != report["input_digest"]:
            raise ValueError("Stock inputs changed")
    elif args.action == "compare":
        if not 2 <= len(args.run) <= 20 or len(set(args.run)) != len(args.run):
            raise ValueError("Expected distinct runs")
        rows = [restore(name) for name in args.run]
        if any(
            (r["symbols"], r["development"]) != (rows[0]["symbols"], rows[0]["development"])
            for r in rows
        ):
            raise ValueError("Different scoring population")

        def economics(r):
            return (
                r["initial_cash"],
                r["cost_bps"],
                r.get("fees"),
                r.get("slippage_bps", 0),
                r.get("signal_cutoff", "16:00"),
                r["benchmark"],
            )

        if any(economics(r) != economics(rows[0]) for r in rows):
            raise ValueError("Different initial cash, fees or decision basis")
        report = dict(
            binding,
            runs=[
                dict(
                    name=r["run_name"],
                    ending_equity=r["account"]["ending_equity"],
                    benchmark=r["benchmark_equity"][-1],
                )
                for r in rows
            ],
        )
    else:
        report = _plan(args, w, version)
        if args.action == "run":
            if args.preview_id not in (None, report["preview_id"]):
                raise ValueError("Preview changed")
            path = reports / _name(args.run)
            store.require_fresh(path)
            data = _project(roots, w, report, pin)
            check()
            report.update(run_name=args.run, input_digest=digest(data), **_run(data, report))
            store.seal_trial(path, report, binding, check, schema=SCHEMA)
    text = canonical_json(report)
    check()
    print(text)
    return 0


def dispatch(args):
    try:
        return _dispatch(args)
    except (ValueError, OSError, KeyError, TypeError) as error:
        print(f"Stock research rejected: {error}", file=sys.stderr)
        return 2
