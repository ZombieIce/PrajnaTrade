"""In-memory valuations, separate from settled observations and decisions."""
import math
import re
from contextlib import contextmanager
from datetime import datetime, timedelta
from http import client
from itertools import batched
from zoneinfo import ZoneInfo

from prajna_core.data.standard_selection import selected_etf_symbols

_SH = ZoneInfo("Asia/Shanghai")
_FRESH = timedelta(seconds=90)
_MAX_BYTES = 512 * 1024


def _token(symbol):
    selected_etf_symbols([symbol])
    return ("sh" if symbol.startswith("5") else "sz") + symbol


def _tencent(tokens, timeout):
    connection = client.HTTPSConnection("qt.gtimg.cn", timeout=timeout)
    try:
        connection.request("GET", "/q=" + ",".join(tokens),
                           headers={"Referer": "https://gu.qq.com/", "User-Agent": "Mozilla/5.0"})
        response = connection.getresponse()
        if response.status != 200:
            return b""
        body = response.read(_MAX_BYTES + 1)
        return body if len(body) <= _MAX_BYTES else b""
    finally:
        connection.close()


def _records(raw, tokens):
    records = {}
    for name, body in re.findall(rb'v_((?:sh|sz)[0-9]{6})="([^"\r\n]*)"', raw):
        token = name.decode()
        if token in tokens:
            records[token] = None if token in records else body.split(b"~")
    return records


def _value(fields, code, now):
    if (not fields or len(fields) < 31 or fields[2] != code.encode()
            or not re.fullmatch(rb"[0-9]{14}", fields[30])
            or not re.fullmatch(rb"[0-9]+(?:\.[0-9]+)?", fields[3])):
        return None
    try:
        stamp = datetime.strptime(fields[30].decode(), "%Y%m%d%H%M%S").replace(tzinfo=_SH)
    except ValueError:
        return None
    price = float(fields[3])
    if stamp > now or not math.isfinite(price) or price <= 0:
        return None
    return {"price": price, "at": stamp.isoformat(), "received_at": now.isoformat(),
            "status": "ok" if now - stamp <= _FRESH else "stale"}


class QuoteBook:
    """Refresh the union once, irrespective of strategy or position size."""

    def __init__(self, *, fetch=None, clock=None):
        self._fetch = fetch or _tencent
        self._clock = clock or (lambda: datetime.now(_SH))
        self._last = {}
        self.cached = set()

    def refresh(self, symbols):
        tokens = dict.fromkeys(map(_token, symbols))
        self.cached.clear()
        result = {}
        for batch in batched(tokens, 64):
            try:
                records = _records(self._fetch(batch, 7), batch)
            except (OSError, client.HTTPException):
                records = {}
            now = self._clock().astimezone(_SH)
            for token in batch:
                code = token[2:]
                value = _value(records.get(token), code, now)
                last = self._last.get(code)
                if value and (not last or value["at"] >= last["at"]):
                    self._last[code] = value
                    result[code] = value.copy()
                elif last:
                    self.cached.add(code)
                    result[code] = {**last, "status": "stale"}
                else:
                    result[code] = {"price": None, "at": None, "received_at": now.isoformat(), "status": "missing"}
        return result


def read_dashboard_day(roots, version, receipt_id, *, day, symbols, expected_data_kind,
                       archive_reference, before_read):
    """Trusted Data call under the selected version's existing use and date scope.

    A daily bar cannot certify the opening auction, the prior session's actual
    close or event coverage. Never relabel this view as a decision input.
    """
    from prajna_core.data.daily_package import daily_decimal, package_instant
    from prajna_core.data.etf_handoff import read_acquired_etf_day

    pair = read_acquired_etf_day(
        roots, version, receipt_id, day=day, symbols=symbols, expected_data_kind=expected_data_kind,
        archive_reference=archive_reference, before_read=before_read,
    )
    statuses = {row["symbol"]: row["suspended"] for row in pair["status"]}
    rows = {}
    for bar in pair["daily"]:
        code = bar["symbol"]
        suspended = statuses[code]
        if (type(suspended) is not bool or type(bar["volume"]) is not int
                or bar["volume"] < 0 or (suspended and bar["volume"] > 0)):
            raise ValueError("Inconsistent settled ETF status or volume")
        stamp = package_instant(bar["available_at"], "receipt time")
        if stamp > datetime.now(_SH) or stamp.date().isoformat() <= day:
            raise ValueError("Expected a settled ETF receipt available by now")
        for field in ("open", "close", "previous_close"):
            if bar[field] is not None or (not suspended and field != "previous_close"):
                daily_decimal(bar[field], field)
        rows[code] = {"daily_open": bar["open"], "close": bar["close"],
                      "vendor_reference": bar["previous_close"], "suspended": suspended,
                      "available_at": bar["available_at"], "opening_status": None,
                      "share_events": None, "previous_close": None}
    return {"day": day, "data_kind": expected_data_kind, "rows": rows, "requests": 0, "decision_ready": False}


def update_dashboard_day(roots, *, day, symbols, sources, expected_data_kind, archive_reference,
                         before_read, acquisition=None):
    """Review exact existing receipts for one session; keep references, not a second daily store."""
    from prajna_core.contracts.schema import session

    day = session(day, "dashboard day")
    rows, checked = {}, []
    missing = set(symbols)
    for symbol in missing:
        selected_etf_symbols([symbol])
    report = {"day": day, "data_kind": expected_data_kind, "requests": 0, "decision_ready": False,
              "rows": rows, "sources": checked, "status": "pending"}
    if day >= datetime.now(_SH).date().isoformat():
        return {**report, "reason": "through_yesterday_only", "missing": sorted(missing)}

    def consume(source):
        members = selected_etf_symbols(source["symbols"])
        ref = {"version_id": source["version_id"], "receipt_id": source["receipt_id"], "symbols": members}
        if ref in checked:
            return
        if not missing.issuperset(members):
            raise ValueError("Overlapping or unselected ETF day source")
        result = read_dashboard_day(
            roots, ref["version_id"], ref["receipt_id"], day=day, symbols=members,
            expected_data_kind=expected_data_kind, archive_reference=archive_reference, before_read=before_read,
        )
        rows.update(result["rows"])
        checked.append(ref)
        missing.difference_update(members)

    for source in sources:
        consume(source)
    if missing and acquisition is not None:
        from prajna_core.data.acquisition import acquire_daily, plan_daily_acquisition
        from prajna_core.data.market_storage import validate_market_roots

        args = acquisition
        if (args.mode != "execute" or args.asset != "etf" or args.profile != "minimal"
                or args.market is not None or args.start != day or args.end != day
                or not archive_reference or args.archive_reference != archive_reference
                or selected_etf_symbols(args.symbols) != sorted(missing)):
            raise ValueError("Only the exact missing ETF day and authorized archive can be updated")
        preview = plan_daily_acquisition(args)
        if preview["data_kind"] != expected_data_kind or preview["plan_id"] != args.confirm_private_archive:
            raise ValueError("Missing exact Minimal ETF confirmation")
        before_read()
        validate_market_roots(roots)
        result = acquire_daily(roots, args)
        before_read()
        report["requests"] = result["requests"]
        if result["status"] != "recorded":
            return {**report, "reason": result.get("reason", "unpublished"), "missing": sorted(missing)}
        consume({"version_id": result["version_id"], "receipt_id": result["receipt_id"], "symbols": sorted(missing)})
    if missing:
        return {**report, "reason": "missing_day_source", "missing": sorted(missing)}
    return {**report, "status": "checked", "missing": []}


def previous_mark_day(start, end, day, coverage):
    """Require two observed endpoints with no unaccounted intervening session."""
    if day < end:
        return None
    prior = start if day == end else end
    previous = datetime.fromisoformat(prior)
    current = datetime.fromisoformat(day)
    if previous.weekday() >= 5 or current.weekday() >= 5 or previous >= current:
        return None
    # Both endpoints have observations. Weekends cannot contain an exchange session.
    if current == previous + timedelta(days=3 if previous.weekday() == 4 else 1):
        return prior
    # Only the verified in-version summary can certify longer holiday gaps.
    missing = coverage.get("missing_sessions")
    if day == end and coverage.get("latest_settled") == end and type(missing) is int and missing == 0:
        return start
    return None


def weekend_closes(now, day, settled, quotes, cached):
    """A Friday close is historical even when re-obtained on the weekend."""
    today = now.astimezone(_SH).date()
    if today.weekday() < 5 or day != (today - timedelta(days=today.weekday() - 4)).isoformat():
        return []
    return sorted(s for s, q in quotes.items()
                  if s not in cached and s in settled and q["at"] and q["at"][:10] == day
                  and q["at"][11:16] >= "15:00" and abs(q["price"] - settled[s]) <= 1e-8)


def _indexed_day(manifest, date, *, predecessor):
    """Only bridge holidays inside a complete, verified Minimal receipt.

    A date present in either table must go through the strict pair read, even
    when one entity is missing. The interval alone never implies a partition.
    """
    dates = {p["date"] for p in manifest["partitions"] if p["table"] in ("daily", "status")}
    if date in dates:
        return date
    if not predecessor:
        return None
    if not _complete_sessions(manifest, dates):
        return None
    return max((d for d in dates if d < date), default=None)


def _complete_sessions(manifest, dates):
    coverage = manifest["acquisition"]["coverage"]
    missing = coverage.get("missing_sessions")
    return type(missing) is int and missing == 0 and coverage.get("latest_settled") == max(dates, default=None)


class ReceiptInventoryChanged(ValueError):
    """An uncommitted view straddled a directory update. Revalidate on the next request."""


class SessionPrices:
    """One original cost anchor and a shared observation book.

    Only a dedicated ordinary research archive may opt in to following later
    exact-member receipts. Keep its initial prices fixed across new settlements.

    A vendor reference is never a settlement mark. Without an adjacent prior session,
    mark the missing basis instead of attributing a multi-session return to one day.
    """

    def __init__(self, roots, version, receipt, *, archive_reference, symbols, expected_data_kind,
                 before_read, book=None, follow_updates=False, defer_closes=False, first_month_only=False):
        from prajna_core.data.market_objects import read_daily_version_header

        self._book = book or QuoteBook()
        before_read()
        manifest = read_daily_version_header(roots.data, version)
        days = sorted(p["date"] for p in manifest["partitions"] if p["table"] == "status")
        if len(days) < 2:
            raise ValueError("Need two published sessions for an independent observation")
        self.month = days[0][:7] if first_month_only else None
        self.coverage_block = None
        if self.month and not defer_closes:
            raise ValueError("First-month summaries require bounded deferred reads")
        self.start, self.end = days[-2:]
        self._coverage = manifest["acquisition"]["coverage"]
        self._roots = roots
        self._members = set(symbols)
        self._scope = dict(symbols=tuple(symbols), expected_data_kind=expected_data_kind,
                           archive_reference=archive_reference, before_read=before_read)
        self._follow = follow_updates is True
        self._stamp = None
        self._origin = version, receipt
        self._history = None
        self._marks = {}
        selected = (days[0],) if self.month else (self.start, self.end)
        check, _ = self._bind(version, receipt, manifest, selected)
        self._checks = dict.fromkeys(selected, check)
        if not defer_closes:
            self._initial_prices()

    def _initial_prices(self):
        version, receipt = self._origin
        for day in (self.start, self.end):
            if day not in self._marks:
                self._marks[day] = self._read(version, receipt, day)
        self._check()

    def _bind(self, version, receipt, manifest, days):
        roots = self._roots
        before_read = self._scope["before_read"]
        from prajna_core.contracts.schema import digest
        from prajna_core.data.market_objects import (
            file_identity,
            market_key,
            market_lake,
            market_object,
        )
        from prajna_core.data.market_versions import ACQUISITION_BINDINGS, acquisition_link

        request_id = manifest["acquisition"]["request_id"]
        keys = [market_key("daily_versions", version), market_key("pack_receipts", receipt)]
        parts = {day: [] for day in days}
        for p in manifest["partitions"]:
            if p["date"] in parts and p["table"] in ("daily", "status"):
                parts[p["date"]].append(market_key("daily_parquet", p["sha256"]))
        files = keys + [key for pair in parts.values() for key in pair]

        def observe():
            before_read()
            lake = market_lake(roots.data)
            links = {group: acquisition_link(roots.data, group, request_id) for group in ACQUISITION_BINDINGS}
            if set(links.values()) - {None} != {version}:
                raise ValueError("Original daily binding changed")
            bindings = {group: file_identity(market_object(lake, market_key(group, request_id)).lstat())
                        for group, value in links.items() if self._follow and value}
            return bindings, {key: file_identity(market_object(lake, key).lstat()) for key in files}

        original = observe()

        def current():
            if observe() != original:
                raise ValueError("Original daily source changed")

        links, stats = original
        return current, {day: digest({"day": day, "links": links, "objects": {k: stats[k] for k in keys + pair}})
                         for day, pair in parts.items()}

    def _read(self, version, receipt, day):
        result = read_dashboard_day(self._roots, version, receipt, day=day, **self._scope)
        return {s: float(r["close"]) for s, r in result["rows"].items()
                if r["close"] is not None and not r["suspended"]}

    def _load(self, version, receipt, manifest, days):
        current, _ = self._bind(version, receipt, manifest, days)
        values = {day: self._read(version, receipt, day) for day in days}
        current()
        return values, current

    def _check(self):
        for current in dict.fromkeys(self._checks.values()):
            current()

    def _inventory_stamp(self):
        from prajna_core.data.market_versions import minimal_etf_receipts, receipt_directory_stamp

        data = self._roots.data
        stamp = receipt_directory_stamp(data)
        if stamp != self._stamp:
            inventory = list(minimal_etf_receipts(
                data, reference=self._scope["archive_reference"], symbols=self._members,
                data_kind=self._scope["expected_data_kind"], after=self.end,
            ))
            if stamp != receipt_directory_stamp(data):
                raise ReceiptInventoryChanged("ETF receipt inventory changed during review")
            self._inventory = inventory
            self._stamp = stamp

        return stamp

    def check(self):
        """Recheck all bound publications and current inventory before releasing a ledger."""
        from prajna_core.data.market_versions import receipt_directory_stamp

        self._check()
        if self._history is not None and self._follow:
            if receipt_directory_stamp(self._roots.data) != self._history_stamp:
                raise ReceiptInventoryChanged("Settlement receipt inventory changed")

    def quote_snapshot(self, symbols):
        """Intraday observations only, without repricing or advancing the settled series."""
        codes = set(symbols)
        if not codes or not codes <= self._members:
            raise ValueError("Unknown quote universe")
        self.check()
        quotes = self._book.refresh(sorted(codes))
        self.check()
        return {"quotes": quotes, "cached": sorted(self._book.cached)}

    def _settlements(self, stamp):
        from prajna_core.data.daily_package import package_instant
        from prajna_core.data.market_objects import read_daily_version_header, read_pack_receipt
        from prajna_core.data.market_versions import is_acquisition_receipt

        now = datetime.now(_SH)
        data = self._roots.data
        references = [self._origin]
        if self._follow:
            seen = set()
            for span, version, receipt, _ in sorted(self._inventory, key=lambda r: (r[0].start, r[1], r[2])):
                if self.month and span.start[:7] > self.month:
                    break
                if version not in seen:
                    references.append((version, receipt))
                    seen.add(version)
        history, checks = {}, {}
        coverage_block = None
        prior = None
        for version, receipt in references:
            self._scope["before_read"]()
            meta = read_daily_version_header(data, version)
            days = sorted({p["date"] for p in meta["partitions"] if p["table"] in ("daily", "status")})
            complete = _complete_sessions(meta, days)
            if self.month:
                # A request can begin on a closed weekend and contain only next-month sessions.
                if days and days[0][:7] > self.month:
                    continue
                days = [day for day in days if day[:7] == self.month]
            if not days or (prior and days[0] <= prior):
                raise ValueError("Conflicting ETF settlement versions")
            if prior and not previous_mark_day(prior, prior, days[0], {}):
                break
            current, fingerprints = self._bind(version, receipt, meta, days)
            # Sealed dates skipped on restart still require their original exact header and receipt.
            proof = read_pack_receipt(data, receipt)
            acquired = meta["acquisition"]
            if (not is_acquisition_receipt(proof) or proof.get("version_id") != version
                    or proof.get("package_sha256") != meta["package_sha256"]
                    or proof.get("retention") != meta["license"]
                    or meta["license"]["reference"] != self._scope["archive_reference"]
                    or proof.get("data_kind") != self._scope["expected_data_kind"]
                    or sorted(c[3:] for c in acquired["plan"]["codes"]) != sorted(self._members)
                    or proof["collected_at"] != meta["collected_at"]
                    or any(proof.get(k) != v for k, v in acquired.items())):
                raise ValueError("ETF settlement receipt differs from the selected source")
            at = package_instant(meta["collected_at"], "ETF collection")
            if at > now or at.date().isoformat() <= days[-1]:
                raise ValueError("ETF settlement is not available yet")
            counts = {(p["date"], p["table"]): p["count"] for p in meta["partitions"]}
            for day in days:
                if self.month and any(counts.get((day, field)) != len(self._members) for field in ("daily", "status")):
                    coverage_block = "日线或状态覆盖不足，等待停牌和收盘核对"
                    checks[day] = current
                    break
                if prior and not complete and not previous_mark_day(prior, prior, day, {}):
                    break
                history[day] = {"day": day, "prior": prior, "version": version, "receipt": receipt,
                                "available_at": meta["collected_at"], "physical_digest": fingerprints[day]}
                checks[day] = current
                prior = day
            current()
            if prior != days[-1]:
                break
        self._check()
        if self._history and any(history.get(d) != row for d, row in self._history.items()):
            raise ValueError("Prior ETF settlements changed")
        self._checks.update(checks)
        self.coverage_block = coverage_block
        self._history, self._history_stamp = history, stamp
        self.check()

    def closed_days(self, since=None, *, pins=None):
        """Read the continuous series, including the last sealed day on restart.

        Supply every saved physical_digest through since to detect previous
        file replacements without reopening the old price partitions.
        """
        self._check()
        stamp = self._inventory_stamp() if self._follow else None
        if self._history is None or stamp != self._history_stamp:
            self._settlements(stamp)
        if since is not None and since not in self._history:
            raise ValueError("Missing sealed ETF settlement day")
        if pins is not None:
            expected = {d: frame["physical_digest"] for d, frame in self._history.items() if since and d <= since}
            if pins != expected:
                raise ValueError("Sealed ETF physical evidence changed")
        frames, additions = [], {}
        for d, frame in self._history.items():
            if since and d < since:
                continue
            marks = self._marks.get(d)
            if marks is None:
                marks = additions[d] = self._read(frame["version"], frame["receipt"], d)
            frames.append({**frame, "closes": marks.copy()})
        self.check()
        self._marks.update(additions)
        return frames

    def _extend(self, day):
        from prajna_core.data.daily_package import package_instant
        from prajna_core.data.market_objects import read_daily_version_header
        from prajna_core.data.market_versions import receipt_directory_stamp

        now = datetime.now(_SH)
        target = datetime.fromisoformat(day)
        if day > now.date().isoformat() or target.weekday() >= 5:
            return None
        prior = (target - timedelta(days=3 if target.weekday() == 0 else 1)).date().isoformat()
        data = self._roots.data
        stamp = self._inventory_stamp()

        def source(d):
            matches = [(v, key, at) for span, v, key, at in self._inventory if span.start <= d <= span.end]
            if len({v for v, _, _ in matches}) > 1:
                raise ValueError("Conflicting ETF versions for one dashboard session")
            return min(matches, default=None)

        additions = {}
        checks = {}
        for d in (prior, day):
            if not self.end < d < now.date().isoformat():
                continue
            match = source(d)
            if not match or d in self._marks:
                continue
            version, receipt, at = match
            if package_instant(at, "ETF collection") > now:
                raise ValueError("ETF receipt is not available yet")
            self._scope["before_read"]()
            manifest = read_daily_version_header(data, version)
            selected = _indexed_day(manifest, d, predecessor=d == prior)
            if d == prior:
                prior = selected
            if selected is None:
                continue
            if selected != d and source(selected) != match:
                raise ValueError("Inconsistent ETF holiday coverage")
            if selected in self._marks:
                continue
            values, checks[selected] = self._load(version, receipt, manifest, (selected,))
            additions.update(values)
        if additions:
            self._check()
            for current in checks.values():
                current()
            if stamp != receipt_directory_stamp(data):
                raise ValueError("ETF receipt inventory changed during day read")
            self._marks.update(additions)
            self._checks.update(checks)
        for d in list(self._marks):
            if d > self.end and d not in (prior, day) and d not in (self._history or {}):
                del self._marks[d], self._checks[d]
        return prior if prior in self._marks else None

    def refresh(self, symbols):
        if self.month:
            raise ValueError("Use the paired quote and settlement interfaces")
        codes = set(symbols)
        if not codes or not codes <= self._members:
            raise ValueError("Unknown quote universe")
        if self.start not in self._marks or self.end not in self._marks:
            self._initial_prices()
        self._check()
        quotes = self._book.refresh(sorted(codes))
        self._check()
        day = max((q["at"][:10] for q in quotes.values() if q["at"]), default=self.end)
        prior = previous_mark_day(self.start, self.end, day, self._coverage)
        if self._follow and day > self.end:
            prior = self._extend(day)
        baseline = self._marks.get(prior, {})
        settled = self._marks.get(day, {})
        differences = sorted(code for code, q in quotes.items() if code in settled and q["at"]
                             and q["at"][:10] == day and q["at"][11:16] >= "15:00"
                             and abs(q["price"] - settled[code]) > 1e-8)
        return {"day": day, "prior": prior, "anchor": self.start, "quotes": quotes,
                "initial_prices": {k: v for k, v in self._marks[self.start].items() if k in codes},
                "baseline": {k: v for k, v in baseline.items() if k in codes},
                "settled": {k: v for k, v in settled.items() if k in codes},
                "cached": sorted(self._book.cached),
                "weekend_closes": weekend_closes(datetime.now(_SH), day, settled, quotes, self._book.cached),
                "differences": differences}


class MemberSamplePrices:
    """Price-only paired sample over explicit personal, in-sample Data publications."""

    def __init__(self, roots, name, version, dataset, symbols, before_read):
        self.name = name
        self._members = {}
        self.roots, self.version, self.dataset = roots, version, dataset
        self.symbols, self.before_read = sorted(symbols), before_read
        self.book = QuoteBook()
        self._marks = {}
        self._active = None
        self._pins = {}

    @contextmanager
    def admit(self):
        from prajna_core.data.etf_personal_dataset import open_sample_history

        self.before_read()
        with open_sample_history(self.roots, self.name, self.symbols, expected=(self.version, self.dataset)) as active:
            self._active = active[2:]
            try:
                self.check()
                yield
                self.check()
            finally:
                self._active = None

    def check(self):
        from prajna_core.data.market_objects import file_identity

        if self._active is None:
            raise ValueError("Closed personal price sample")
        self.before_read()
        self._active[1]()
        if any(file_identity(path.lstat()) != expected for path, expected in self._pins.items()):
            raise ValueError("Original member publication replaced")

    def quote_snapshot(self, symbols):
        from prajna_core.data.etf_personal_dataset import personal_development_choices

        if sorted(symbols) != self.symbols or self._active is not None:
            raise ValueError("Expected an independent sample quote request")
        self.before_read()
        choices = personal_development_choices(self.roots, name=self.name, symbols=self.symbols,
                                               start=None, end=None, data_kind="real")
        if self.dataset not in choices:
            raise ValueError("Missing current ETF sample scope")
        # The public quote call holds neither Data nor workspace locks. The
        # account opens a fresh pinned view before any read or ledger change.
        quotes = self.book.refresh(self.symbols)
        return {"quotes": quotes, "cached": sorted(self.book.cached)}

    def _physical(self, source):
        import json

        from prajna_core.contracts.schema import digest
        from prajna_core.data.market_objects import (
            file_identity,
            market_key,
            market_lake,
            market_object,
            read_pinned_market_object,
        )

        lake = market_lake(self.roots.data)
        keys = [market_key("pack_receipts", source.body["source_version_id"])]
        for ref in source.stored["plan"]["field_references"]:
            keys.extend([market_key("daily_versions", ref["version_id"]), market_key("pack_receipts", ref["receipt_id"])])
        for symbol in self.symbols:
            pin = source.stored["member_indexes"][symbol]
            key = market_key("etf_indexes", pin)
            path = market_object(lake, key)
            binding = self._pins.setdefault(path, file_identity(path.lstat()))
            if pin not in self._members:
                index = json.loads(read_pinned_market_object(lake, "etf_indexes", pin, binding))
                self._members[pin] = index["symbol"], index["file"]
            owner, member = self._members[pin]
            if owner != symbol:
                raise ValueError("Wrong member in sample archive")
            keys.extend([key, market_key("etf_members", member) + ".parquet"])
        stats = {}
        for key in keys:
            path = market_object(lake, key)
            stats[key] = self._pins.setdefault(path, file_identity(path.lstat()))
        self.check()
        return digest(stats)

    def closed_days(self, since=None, *, pins=None):
        from prajna_core.contracts.schema import digest

        self.check()
        sources, _, read = self._active
        history, batches = {}, []
        month = sources[0][1][0][:7]
        prior = None
        for source, dates in sources:
            physical = self._physical(source)
            selected = []
            for day in dates:
                if day[:7] != month:
                    break
                if day >= datetime.now(_SH).date().isoformat():
                    raise ValueError("Unsettled sample session")
                history[day] = {"day": day, "prior": prior, "version": source.body["source_version_id"],
                                "receipt": source.key, "physical_digest": digest([day, physical]),
                                "available_at": max(h["collected_at"] for h in source.headers.values())}
                prior = day
                if (since is None or day >= since) and day not in self._marks:
                    selected.append(day)
            if selected:
                batches.append((source, selected))
        if since and (since not in history or pins != {d: row["physical_digest"]
                                                     for d, row in history.items() if d <= since}):
            raise ValueError("Prior sample binding changed")
        staged = {}
        for source, dates in batches:
            values = read(source, dates, self.check)
            marks = {day: {} for day in dates}
            active = {day: set() for day in dates}
            for row in values:
                if row["field"] == "etf_close":
                    marks[row["session"]][row["symbol"]] = float(row["value"])
                elif row["field"] == "suspended" and not row["value"]:
                    active[row["session"]].add(row["symbol"])
            if any(set(marks[d]) != set(self.symbols) or active[d] != set(self.symbols) for d in dates):
                raise ValueError("Missing or suspended sample mark")
            staged.update(marks)
        self.check()
        self._marks.update(staged)
        return [{**row, "closes": self._marks[d].copy()} for d, row in history.items() if not since or d >= since]
