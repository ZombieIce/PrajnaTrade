"""Trusted, named offline intake. No provider fallback or mutable research snapshot."""

import json
import os
import re
from datetime import UTC, date, datetime

from prajna import etf_window, stock_window
from prajna.contracts.schema import digest
from prajna.data import stock_terms
from prajna.data.daily_lake import TDX, DailyLake, PriceLake, packets_at
from prajna.data.daily_parquet import DUAL, qualified
from prajna.data.market_daily import ingest_etf, ingest_status
from prajna.data.price_columns import STATUS
from prajna.data.stock_month import publish_month, refresh_year, select_market
from prajna.data.stock_year import SOURCE, select_stock
from prajna.data.tdx_daily import publish_day, select_packet


def _local(control, item, directory=False):
    path = control.path.parent / item["path"]
    if not path.is_relative_to(control.path.parent) or path == control.path.parent:
        raise PermissionError("Expected an intake child")
    stock_window._direct(path, directory=directory)
    return path


def _clocks(item, ceiling):
    received, approved = (datetime.fromisoformat(item[k]) for k in ("received", "approved"))
    if not received <= approved <= ceiling:
        raise ValueError("Outside admission clock")
    return dict(received=received, approved=approved, replaces=item.get("replaces"))


def _stock(lake, control, dates, symbols, ceiling, permit):
    with lake.connect() as c:
        packets = packets_at(c, lake.latest_snapshot(c), dates)
        years = {}
        if "stock_intake" in {r[0] for r in c.execute("show tables").fetchall()}:
            years = {year: (sha, r, a, json.loads(stats)) for year, sha, r, a, stats in c.execute(
                "select yr,manifest,received,approved,assessment from stock_intake where yr in (select unnest(?))",
                [sorted({d.year for d in dates})]).fetchall()}
    seen = set()
    for item in control["deliveries"]:
        clock = _clocks(item, ceiling)
        sha = item["sha256"]
        r, a = clock["received"], clock["approved"]
        if item["kind"] == "quark":
            year = item["year"]
            if year in seen or not any(d.year == year for d in dates):
                raise ValueError("Unexpected annual delivery")
            seen.add(year)
            through = item.get("through")
            evidence = {kind: sorted(item.get(kind, [])) for kind in
                        ("full_day_halts", "resumptions", "block_trades", "withdrawn")}
            if year in years and years[year][:3] == (sha, r, a):
                prior = years[year][3]
                if prior["through"] != through or any(prior.get(k, []) != v for k, v in evidence.items()):
                    raise ValueError("Changed annual receipt")
                continue

            def dated(key, evidence=evidence):
                return [(s, date.fromisoformat(d), *rest) for s, d, *rest in evidence[key]]

            refresh_year(lake, _local(control, item, True), year, sha, permit=permit,
                         through=date.fromisoformat(through) if through else None,
                         suspended=dated("full_day_halts"), resumed=dated("resumptions"),
                         block_trades=dated("block_trades"),
                         withdrawn=tuple(map(date.fromisoformat, evidence["withdrawn"])), **clock)
        elif item["kind"] == "tdx":
            day = date.fromisoformat(item["day"])
            prev = date.fromisoformat(item["previous_session"])
            if day in seen or day not in dates or dates.index(day) and dates[dates.index(day)-1] != prev:
                raise ValueError("Unexpected packet or missing previous session")
            seen.add(day)
            if day in packets and packets[day][0] == sha:
                if packets[day][2:] != (r, a, item["evidence"], prev):
                    raise ValueError("Changed packet receipt")
                continue
            publish_day(lake, _local(control, item), day, sha, stocks=item["stocks"], exact=symbols,
                        previous_session=prev, evidence=item["evidence"], permit=permit, **clock)
        else:
            raise ValueError("Expected independent Quark or TDX intake")


def _project(lake, dates, symbols, ceiling, permit):
    plan = dict.fromkeys(symbols, dates)
    fields = stock_window._FIELDS
    version, _, _, _, narrow, _ = select_market(lake, plan, fields, as_of=ceiling, version=None)
    if not narrow:
        return
    missing = lake.inspect(plan, fields, as_of=ceiling, version=version).missing
    annual = {}
    for day, (source, sha) in narrow.items():
        needed = [s for s, absent in missing.items() if day in absent]
        if not needed:
            continue
        if source == TDX:
            select_packet(lake, day, sha, needed, permit=permit)
        else:
            for symbol in needed:
                annual.setdefault(day.year, {}).setdefault(symbol, []).append(day)
    for year, expected in annual.items():
        for interval in {tuple(v) for v in expected.values()}:
            group = {s: interval for s, ds in expected.items() if tuple(ds) == interval}
            select_stock(lake, year, group, permit=permit, bounded=True)


def _etf(lake, control, dates, symbols, ceiling, permit):
    status = PriceLake(lake.root, lake.scope)
    spec = control["admission"]
    dual = stock_window._mode(spec) == "shadow" or control.get("dual") is True
    comparison = {}
    for item in control["deliveries"]:
        if item["kind"] != "ths":
            continue
        key = item["symbol"], tuple(item["days"])
        if (key in comparison or len(key[1]) != 1 or item.get("time_period") != "day_1"
                or item.get("adjust_type") != "actual"):
            raise ValueError("Expected one unadjusted THS daily receipt")
        comparison[key] = item
    for item in control["deliveries"]:
        if item["kind"] == "ths":
            continue
        match = None
        clock = _clocks(item, ceiling)
        symbol = item["symbol"]
        code = qualified(symbol)
        days = tuple(map(date.fromisoformat, item["days"]))
        if symbol not in symbols or not set(days) <= set(dates):
            raise PermissionError("Outside ETF receipt scope")
        if item["kind"] == "status":
            target, source, fields, sha = status, STATUS, ("suspended",), item["evidence"]
        elif item["kind"] == "tencent":
            target, source, fields, sha = lake, etf_window._TENCENT, etf_window._PRICES, item["sha256"]
            match = comparison.pop((symbol, tuple(item["days"])), None)
            if match:
                source = DUAL
                sha = digest([[x[k] for k in ("kind", "sha256", "received", "approved")] for x in (item, match)])
                other = _clocks(match, ceiling)
                if min(clock["received"], other["received"]) < lake.closed(days[0]):
                    raise ValueError("Expected two after-close receipts")
                for k in ("received", "approved"):
                    clock[k] = max(clock[k], other[k])
            elif dual and set(item["days"]).intersection(spec["development"]):
                raise ValueError("Missing dual daily receipt declaration")
        else:
            raise ValueError("Unexpected daily provider")
        state = target.inspect({code: days}, fields, as_of=ceiling)
        if not state.missing and all((s, h, r, a) == (source, sha, clock["received"], clock["approved"])
                                     for s, h, _, r, a in state.origins.values()):
            continue
        if source == STATUS:
            ingest_status(status, symbol, days, item["suspended"], evidence=sha, permit=permit, **clock)
        else:
            path = _local(control, item)
            confirmation = (_local(control, match), match["sha256"], sha) if match else None
            ingest_etf(lake, path, item["sha256"], code, days, part=f"{symbol}/{days[0]}/{days[-1]}",
                       permit=permit, confirmation=confirmation, **clock)
    if comparison:
        raise ValueError("Unpaired THS daily receipt")


def prepare(root, name, *, etf=False, mode="discovery"):
    """Return an immutable window or repair only its explicitly authorized offline inputs."""
    stock_window._name(name)
    reader = etf_window if etf else stock_window
    folder = "price-windows" if etf else "stock-windows"
    if os.path.lexists(root / ".prajna" / folder / (name + ".json")):
        return reader.load_window(root, name, mode=mode)
    return maintain(root, name, action="prepare", etf=etf, mode=mode)


def maintain(root, name, *, action, etf=False, mode="discovery"):
    """Use only a named owner plan. Backups include all data revisions, never account or authority."""
    if action not in ("prepare", "update", "month", "backup", "restore"):
        raise ValueError("Unknown Data maintenance action")
    reader = etf_window if etf else stock_window
    control = stock_window._control(root, name, "intake", 32 << 20)
    spec = control["admission"].copy()
    if control["etf"] is not etf or stock_window._mode(spec) != mode:
        raise PermissionError("Wrong named intake")
    approved = spec["approved"] = datetime.fromisoformat(spec["approved"])
    expires = spec["expires"] = datetime.fromisoformat(spec["expires"]) if spec.get("expires") else None
    symbols = spec["symbols"]
    dates = stock_window.declaration_dates(name, symbols, spec["warmup"], spec["development"],
                                           1, approved, expires, spec["data_kind"], spec.get("study"))
    universe = {qualified(s) if etf else s for s in control.get("universe", symbols)}
    sources = {STATUS, DUAL, etf_window._SOURCE, etf_window._TENCENT} if etf else {SOURCE, TDX}

    rights = {tuple(key) for key in control.get("rights", [])}
    for item in control["deliveries"]:
        if item["kind"] == "quark":
            rights.add((SOURCE, str(item["year"]), item["sha256"]))
        elif item["kind"] == "tdx":
            rights.add((TDX, item["day"], item["sha256"]))
            rights.add((TDX, item["day"] + "/universe", item["evidence"]))
        if item.get("replaces") and item["kind"] in ("quark", "tdx"):
            rights.add((SOURCE, str(item["year"]), item["replaces"]) if item["kind"] == "quark"
                       else (TDX, item["day"], item["replaces"]))

    def permit(*key):
        control.check()
        if key and (action in ("backup", "restore") or key[0] in (TDX, SOURCE)) and key not in rights:
            return False
        return expires is None or datetime.now(UTC) < expires

    def scope(source, code, day, fields):
        return source in sources and code in universe and day in dates and permit()

    path = root / "PrajnaData"
    if action in ("backup", "restore"):
        if not re.fullmatch("[a-z][a-z0-9_-]{0,63}", control["archive"]):
            raise ValueError("Expected a named private archive")
        archive = control.path.parent / control["archive"]
        if action == "restore":
            if os.path.lexists(path):
                raise FileExistsError(path)
            if stock_window._direct(archive, directory=True).st_mode & 0o077:
                raise PermissionError("Private archive required")
            DailyLake.restore(archive, path, scope, annual_permit=permit)
    if os.path.lexists(path):
        if stock_window._direct(path, directory=True).st_mode & 0o077:
            raise PermissionError("Private data root required")
        lake = DailyLake(path, scope)
    elif action in ("update", "prepare"):
        lake = DailyLake.create(path, scope)
    else:
        raise FileNotFoundError(path)
    if action == "backup":
        if os.path.lexists(archive):
            raise FileExistsError(archive)
        lake.backup(archive, annual_permit=permit)
    elif action == "month":
        if etf or not control["months"]:
            raise ValueError("Expected Quark month groups")
        for group in control["months"]:
            days = tuple(map(date.fromisoformat, group))
            if not set(days) <= set(dates):
                raise PermissionError("Outside monthly scope")
            publish_month(lake, days, permit=permit)
    elif action in ("update", "prepare"):
        (_etf if etf else _stock)(lake, control, dates, symbols, approved, permit)
        if not etf and action == "prepare":
            _project(lake, dates, symbols, approved, permit)
    terms = control.get("terms") if action in ("update", "prepare") else None
    if terms and "reviews" in terms:
        if (not etf or mode != "discovery" or
                spec.get("study", {}).get("time_basis", "historical_replay") != "historical_replay"):
            raise PermissionError("Offline ETF disclosure reviews require historical Discovery")
        with lake.writer():
            spec.update(stock_terms=stock_terms.publish_etf_reviews(lake, control, terms, symbols, dates, approved, permit))
    elif terms:
        bands = terms.get("limits")
        limits = {(s, d): pair for s, pairs in bands.items()
                  for d, pair in zip(dates, pairs, strict=True)} if bands else None
        with lake.writer():
            receipt = stock_terms.publish(lake, symbols, dates, terms.get("coverage"), terms.get("facts", []),
                                          permit, limits=limits, evidence=terms.get("evidence"),
                                          authority=terms.get("authority"))
        spec.update(stock_terms=receipt["id"], evidence=terms.get("evidence"))
    with lake.connect() as c:
        snapshot = lake.latest_snapshot(c)
    control.check()
    if action != "prepare":
        return snapshot
    return reader.publish(root, name, **spec, snapshot=snapshot, permit=scope, reuse=True, intake=control)
