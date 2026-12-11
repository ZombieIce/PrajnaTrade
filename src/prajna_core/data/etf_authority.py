"""Acquire venue evidence for daily ETF history on the trusted operator side."""

import json
import re
from calendar import monthrange
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from prajna_core.adapters import legacy_v1
from prajna_core.adapters.a_stock_data import ArchiveResponse
from prajna_core.contracts.data import DataRequirement, DateRange
from prajna_core.contracts.schema import canonical_json, digest

_SSE = "https://www.sse.com.cn"
_SSE_QUERY = "https://query.sse.com.cn/commonQuery.do"
_SSE_HUB = f"{_SSE}/disclosure/dealinstruc/closed/"
_SZSE = "https://www.szse.cn"
_SZSE_STATIC = "https://disc.static.szse.cn"
_SZSE_QUERY = f"{_SZSE}/api/disc/announcement/annList"
_SZSE_REPORT = f"{_SZSE}/api/report/ShowReport/data"
_SZSE_MONTH = f"{_SZSE}/api/report/exchange/onepersistenthour/monthList"
_VENUE = {"SSE": "上海证券交易所", "SZSE": "深圳证券交易所"}
_DISCLOSURE_START = date(1990, 1, 1)
_ZH_DATE = r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日"
_ANNUAL = re.compile(r"(\d{4})年(?:全年|度)?休市安排")
_CLOSURE = re.compile(
    _ZH_DATE + r"(?:[（(]星期.[）)])?"
    r"(?:[至到—－-]" + _ZH_DATE + r"(?:[（(]星期.[）)])?)?"
    r"(?:期间)?(?:为|继续|临时)?休市",
)
_SHARE_DATE = re.compile(r"(?:份额折算日|折算基准日|折算日|拆分日|合并日|除权日)[:：]?" + _ZH_DATE)


class AuthorityResume:
    """Retry unfinished venue requests, reusing verified immutable originals across windows."""

    def __init__(
        self, path: Path, originals: Path, *, data_kind: str,
        archive: ArchiveResponse, archived: Callable[[dict], bytes],
    ):
        self.path, self.originals = path, originals
        self.data_kind, self.archive, self.archived = data_kind, archive, archived
        self.state = self._read(path, units={}, finished_at=None)
        self.stable = self._read(originals, requests={})
        self.transcript: list[dict] = []
        self._known: dict[str, dict] = {}
        self._failed_kind: str | None = None

    def _read(self, path, **empty):
        if not path.exists():
            return {"scope": "authority", "data_kind": self.data_kind, **empty}
        value = json.loads(path.read_bytes())
        if value.get("scope") != "authority" or value.get("data_kind") != self.data_kind:
            raise ValueError("Venue resume cache provenance differs from the acquisition scope.")
        return value

    @property
    def finished_at(self) -> str | None:
        return self.state["finished_at"]

    @staticmethod
    def _stable_original(receipt):
        kind = receipt["kind"]
        return kind in {"etf_disclosure_pdf", "etf_calendar_notice"} or (
            kind == "etf_calendar_month" and receipt["request"]["month"] < receipt["collected_at"][:7]
        )

    def fetch(self, url, params, body, descriptor, collected_at):
        key = digest(descriptor)
        receipt = self._known.get(key) or self.stable["requests"].get(key)
        try:
            if receipt is not None:
                if _request_descriptor(receipt) != descriptor or legacy_v1.evidence_instant(
                    receipt["collected_at"], "venue receipt collection",
                ) > legacy_v1.evidence_instant(collected_at, "venue acquisition"):
                    raise ValueError("Venue receipt differs from its requested source or acquisition cutoff.")
                raw = self.archived(receipt)
            else:
                referer = _SSE if descriptor["exchange"] == "SSE" else _SZSE
                raw = legacy_v1.fetch_provider_response(url, params, f"{referer}/", body=body)
                receipt = {**descriptor, **self.archive(descriptor, raw, collected_at), "collected_at": collected_at}
        except (ValueError, OSError):
            self._failed_kind = descriptor["kind"]
            raise
        self.transcript.append(receipt)
        return raw

    def stage(self, subject, kind, operation):
        key = f"{kind}:{subject}"
        self._known = dict(self.state["units"].get(key, {}))
        self._failed_kind = None
        offset = len(self.transcript)
        try:
            result = operation()
        except (ValueError, OSError):
            completed = self.transcript[offset:]
            if self._failed_kind in {"etf_disclosure_page", "etf_halt_page"}:
                # An interrupted mutable enumeration has no common revision.
                # Restart it rather than treating old and new pages as complete.
                valid = [receipt for receipt in completed if receipt["kind"] != self._failed_kind]
            elif self._failed_kind is not None:
                valid = completed
            else:
                # A parser/business failure invalidates mutable responses and
                # the last unverified original, not earlier stable originals.
                valid = [receipt for receipt in completed[:-1] if self._stable_original(receipt)]
            self._retain(key, valid)
            raise
        else:
            self._retain(key, self.transcript[offset:])
            return result
        finally:
            self._known = {}

    def _retain(self, unit, receipts):
        retained = {digest(_request_descriptor(receipt)): receipt for receipt in receipts}
        if retained != self.state["units"].get(unit):
            self.state["units"][unit] = retained
            self._save(self.path, self.state)
        stable = {key: receipt for key, receipt in retained.items() if self._stable_original(receipt)}
        if any(self.stable["requests"].get(key) != receipt for key, receipt in stable.items()):
            self.stable["requests"].update(stable)
            self._save(self.originals, self.stable)

    def complete(self, stamp):
        if self.finished_at is None:
            self.state["finished_at"] = stamp
            self._save(self.path, self.state)

    @staticmethod
    def _save(path, state):
        legacy_v1.write_text_atomic(path, canonical_json(state) + "\n", mode=0o600)


def _request_descriptor(receipt):
    return {key: value for key, value in receipt.items() if key not in {"archive_path", "sha256", "collected_at"}}


def acquire_supporting_archive(
    requirement: DataRequirement, destination: Path, *, collected_at: str, archive: ArchiveResponse,
    on_failure: Callable[[str, str, str], None] | None = None,
    resume: AuthorityResume | None = None,
) -> Path:
    """Archive originals and retain independent successful venue evidence.

    The strict archive API (without on_failure) remains all or nothing. The
    update path records per-stage failures and can still use other sources.
    """
    def fetch_original(url, params, body, descriptor):
        if resume is not None:
            return resume.fetch(url, params, body, descriptor, collected_at)
        referer = _SSE if descriptor["exchange"] == "SSE" else _SZSE
        raw = legacy_v1.fetch_provider_response(url, params, f"{referer}/", body=body)
        archive(descriptor, raw, collected_at)
        return raw

    data_kind = "synthetic" if legacy_v1.provider_test_url() else "real"
    return _support_archive(requirement, destination, collected_at, data_kind, fetch_original,
                            on_failure=on_failure, cache=resume.stage if resume else None)


def replay_supporting_archive(
    requirement: DataRequirement, destination: Path, *, data_kind: str, receipts: list[dict],
    archived: Callable[[dict], bytes], collected_at: str | None = None,
    unavailable_halts: frozenset[str] = frozenset(),
) -> Path:
    """Run the same venue parsers over a frozen, exhaustive request transcript, without transport."""
    if not receipts or data_kind not in ("synthetic", "real"):
        raise ValueError("Incomplete automatic ETF authority transcript.")
    pending = deque(receipts)
    combined = collected_at is not None
    collected_at = collected_at or pending[0]["collected_at"]
    cutoff = legacy_v1.evidence_instant(collected_at, "authority availability")

    def fetch_original(url, params, body, descriptor):
        if not pending or _request_descriptor(pending[0]) != descriptor:
            if descriptor["kind"] == "etf_halt_page" and params.get("txtDmorjc") in unavailable_halts:
                raise ValueError("Trading halt request was unavailable in the frozen transcript.")
            raise ValueError(f"Archived authority request differs from replay: {url}.")
        receipt = pending.popleft()
        stamp = legacy_v1.evidence_instant(receipt["collected_at"], "authority receipt availability")
        if stamp > cutoff or (not combined and receipt["collected_at"] != collected_at):
            raise ValueError(f"Archived authority request differs from replay: {url}.")
        return archived(receipt)

    missing = set()

    def verify_failure(subject, kind, problem):
        if kind != "trading_halts" or subject not in unavailable_halts:
            raise ValueError(problem)
        missing.add(subject)

    result = _support_archive(
        requirement, destination, collected_at, data_kind, fetch_original,
        on_failure=verify_failure if unavailable_halts else None,
    )
    if pending or missing != unavailable_halts:
        raise ValueError("Archived authority transcript differs from its recorded coverage.")
    return result


def _support_archive(
    requirement, destination, collected_at, data_kind, fetch_original, *, on_failure=None, cache=None,
):
    if (
        requirement.market != "cn_etf" or requirement.frequency != "1d"
        or requirement.price_basis != "unadjusted" or "fundamentals" in requirement.data_kinds
    ):
        raise ValueError("ETF authority acquisition requires unadjusted daily Chinese ETF data.")
    stamp = legacy_v1.evidence_instant(collected_at, "collected_at").astimezone(legacy_v1.CN_TZ)
    through = date.fromisoformat(legacy_v1.latest_settled_day(stamp))
    if isinstance(requirement.history_range, DateRange):
        requested = requirement.history_range
        if date.fromisoformat(requested.end) > through:
            raise ValueError(f"Requested ETF history end {requested.end} exceeds settled bound {through}.")
        through = date.fromisoformat(requested.end)
    pool = {
        "asset_class": "cn_etf", "version": "cn-etf-authority-v1",
        "execution_policy": legacy_v1.ACTUAL_OPEN_LOT_RULES,
        "securities": [
            {"exchange": _exchange(symbol), "symbol": symbol, "lot_size": 100}
            for symbol in sorted(requirement.universe)
        ],
    }
    incoming = _Incoming(destination, collected_at, data_kind, fetch_original)

    def attempt(subject, kind, operation):
        try:
            return cache(subject, kind, operation) if cache is not None else operation()
        except (ValueError, OSError) as error:
            if on_failure is None:
                raise
            on_failure(subject, kind, str(error))
            return None

    histories = {}
    for security in pool["securities"]:
        exchange, symbol = security["exchange"], security["symbol"]
        history = attempt(symbol, "listings_and_disclosures", partial(_disclosures, incoming, exchange, symbol, through))
        if history is not None:
            histories[symbol] = history
            _profile(incoming, history, through)
    starts = [history.listing for history in histories.values()]
    if isinstance(requirement.history_range, DateRange):
        starts.append(date.fromisoformat(requirement.history_range.start))
    calendars = {}
    if starts:
        first = min(starts)
        for exchange in sorted({security["exchange"] for security in pool["securities"]}):
            value = attempt(exchange, "calendar", partial(_calendar, incoming, exchange, first, through))
            if value is not None:
                calendars[exchange] = value
    for history in histories.values():
        if history.exchange not in calendars:
            continue
        sessions = calendars[history.exchange]
        if history.listing not in sessions:
            problem = f"{history.label} listing {history.listing} is not an exchange session."
            if on_failure is None:
                raise ValueError(problem)
            on_failure(history.symbol, "listings_and_disclosures", problem)
            continue
        days = [day for day in sessions if day >= history.listing]
        venue_halts = ([], ())
        if history.exchange == "SZSE":
            venue_halts = attempt(
                history.symbol, "trading_halts", partial(_szse_halts, incoming, history, through, list(map(str, days))),
            )
        attempt(history.symbol, "status_and_actions",
                partial(_observations, incoming, history, days, through, venue_halts=venue_halts))
    manifest = {"schema_version": 1, "data_kind": data_kind, "stock_pool": pool, "evidence": incoming.evidence}
    path = destination / "supporting-archive.json"
    legacy_v1.write_text_atomic(path, canonical_json(manifest), mode=0o600, reject_symlink=True)
    return path


def _exchange(symbol: str) -> str:
    for exchange in _VENUE:
        try:
            legacy_v1.stock_code(exchange, symbol, etf=True)
        except ValueError:
            continue
        return exchange
    raise ValueError(f"ETF symbol {symbol!r} is outside supported SSE and SZSE code ranges.")


class _Incoming:
    def __init__(self, directory: Path, collected_at: str, data_kind: str, fetch_original) -> None:
        self.directory = directory
        self.collected_at = collected_at
        self.stamp = legacy_v1.evidence_instant(collected_at, "collected_at")
        self.data_kind = data_kind
        self.fetch_original = fetch_original
        self.evidence: list[dict] = []

    def fetch(
        self, url: str, *, kind: str, exchange: str, context: str, params: dict | None = None,
        body: dict | None = None,
    ) -> tuple[bytes, str]:
        descriptor = {
            "kind": kind, "source": url, "exchange": exchange, "data_kind": self.data_kind,
            "request": body if body is not None else (params or {}),
        }
        try:
            raw = self.fetch_original(url, params or {}, body, descriptor)
        except ValueError as error:
            raise ValueError(f"{context}: {error}") from error
        return raw, sha256(raw).hexdigest()

    def put(self, raw: bytes) -> str:
        name = sha256(raw).hexdigest()
        path = self.directory / name
        self.directory.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            with path.open("xb") as file:
                file.write(raw)
        elif path.read_bytes() != raw:
            raise ValueError(f"ETF authority evidence hash mismatch at {path}.")
        return name

    def emit(self, kind: str, source: str, payload: dict, *, available_at: str | None = None, **fields) -> None:
        self.evidence.append({
            "kind": kind, "source": source, "collected_at": self.collected_at,
            "available_at": available_at or self.collected_at,
            "path": self.put(canonical_json(payload).encode()), **fields,
        })

    def market(self, kind: str, source: str, request: dict, payload: dict, **fields) -> None:
        self.emit(kind, source, payload, provider=legacy_v1.EXCHANGE_RECORDS, request=request, **fields)


def _object(raw: bytes, context: str) -> dict:
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeError) as error:
        raise ValueError(f"{context}: expected a JSON response.") from error
    if not isinstance(value, dict):
        raise ValueError(f"{context}: expected a JSON object.")
    return value


def _days(first: date, through: date) -> Iterator[date]:
    return (first + timedelta(days=i) for i in range((through - first).days + 1))


def _date(value: str) -> date:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"Invalid exchange date {value!r}.")
    return date.fromisoformat(value)


def _exchange_url(value: str, base: str, prefix: str, suffix: str) -> str:
    url = urljoin(base + "/", value)
    parts = urlsplit(url)
    if (
        parts.scheme != "https" or parts.netloc != urlsplit(base).netloc
        or not parts.path.startswith(prefix) or not parts.path.lower().endswith(suffix)
        or "%" in parts.path or ".." in parts.path.split("/") or parts.query or parts.fragment
    ):
        raise ValueError(f"Unsupported exchange attachment URL {value!r}.")
    return url


@dataclass(frozen=True)
class _Notice:
    title: str
    url: str
    published: date
    posted_at: datetime | None

    def availability(self, incoming: _Incoming) -> str:
        if self.posted_at is not None:
            if self.posted_at > incoming.stamp:
                raise ValueError("Disclosure publication postdates acquisition.")
            return self.posted_at.isoformat()
        # Date-only disclosures do not prove intraday availability.
        return min(datetime.fromisoformat(f"{self.published}T23:59:59+08:00"), incoming.stamp).isoformat()


@dataclass(frozen=True)
class _History:
    exchange: str
    symbol: str
    listing: date
    listing_notice: _Notice
    listing_sha256: str
    notices: tuple[_Notice, ...]
    page_hashes: tuple[str, ...]

    @property
    def label(self) -> str:
        return f"{self.exchange} {self.symbol}"


def _pages(
    fetch: Callable[[int], tuple[int, int, list[dict], str]], context: str,
) -> tuple[list[dict], tuple[str, ...]]:
    rows: list[dict] = []
    hashes: list[str] = []
    expected = None
    page = 1
    seen: set[str] = set()
    while True:
        total, pages, batch, digest = fetch(page)
        if (
            type(total) is not int or type(pages) is not int or not isinstance(batch, list)
            or total < 0 or not 0 <= pages <= total + 1
            or (expected is not None and expected != (total, pages))
            or len(rows) + len(batch) > total
            or (total > 0 and (not batch or page > pages))
        ):
            raise ValueError(f"{context}: incomplete or inconsistent pagination on page {page}.")
        expected = (total, pages)
        for row in batch:
            if not isinstance(row, dict) or (key := canonical_json(row)) in seen:
                raise ValueError(f"{context}: malformed or duplicate row on page {page}.")
            seen.add(key)
            rows.append(row)
        hashes.append(digest)
        if page >= pages:
            if len(rows) != total:
                raise ValueError(f"{context}: received {len(rows)} of {total} rows.")
            return rows, tuple(hashes)
        page += 1


def _disclosures(incoming: _Incoming, exchange: str, symbol: str, through: date) -> _History:
    source = _SSE_QUERY if exchange == "SSE" else _SZSE_QUERY
    context = f"{exchange} {symbol} disclosures {_DISCLOSURE_START}..{through} ({source})"
    page_size = 100 if exchange == "SSE" else 50

    def fetch(page: int) -> tuple[int, int, list[dict], str]:
        if exchange == "SSE":
            params = {
                "sqlId": "COMMON_PL_JJXX_JJGG_L", "SECURITY_CODE": symbol, "isPagination": "true",
                "pageHelp.pageSize": page_size, "pageHelp.pageNo": page, "pageHelp.beginPage": page,
                "pageHelp.cacheSize": 1, "pageHelp.endPage": page,
            }
            raw, digest = incoming.fetch(
                source, kind="etf_disclosure_page", exchange=exchange, context=context, params=params,
            )
            doc = _object(raw, context)
            meta = doc.get("pageHelp")
            if (
                doc.get("error") not in (None, "") or not isinstance(meta, dict)
                or type(meta.get("pageNo")) is not int or meta["pageNo"] != page
            ):
                raise ValueError(f"{context}: invalid SSE disclosure page {page}.")
            return meta.get("total"), meta.get("pageCount"), meta.get("data", doc.get("result")), digest
        body = {
            "channelCode": ["fundinfoNotice_disc"], "pageSize": page_size, "pageNum": page,
            "stock": [symbol], "seDate": [str(_DISCLOSURE_START), str(through)],
        }
        raw, digest = incoming.fetch(
            source, kind="etf_disclosure_page", exchange=exchange, context=context, body=body,
        )
        doc = _object(raw, context)
        total = doc.get("announceCount")
        if doc.get("error") not in (None, "") or type(total) is not int:
            raise ValueError(f"{context}: invalid SZSE disclosure page {page}.")
        return total, (total + page_size - 1) // page_size, doc.get("data"), digest

    try:
        rows, hashes = _pages(fetch, context)
        notices = tuple(_notice(exchange, symbol, row) for row in rows)
        if exchange == "SZSE" and any(not _DISCLOSURE_START <= row.published <= through for row in notices):
            raise ValueError("SZSE disclosures fell outside the requested window.")
        eligible = tuple(notice for notice in notices if notice.published <= through)
        listing = _listing(incoming, exchange, symbol, eligible, through)
    except ValueError as error:
        raise ValueError(f"{context}: {error}") from error
    return _History(exchange, symbol, *listing, eligible, hashes)


def _notice(exchange: str, symbol: str, row: dict) -> _Notice:
    if exchange == "SSE":
        title, stamp, path = (row.get(field) for field in ("TITLE", "SSEDATE", "URL"))
        code = row.get("SECURITY_CODE")
        if not isinstance(path, str) or (
            code != symbol and (code not in (None, "") or not re.match(fr"{symbol}(?:_|\.|$)", Path(path).name))
        ):
            raise ValueError("SSE disclosure cannot be bound to the requested code.")
        url = _exchange_url(path, _SSE, "/disclosure/fund/announcement/", ".pdf")
    else:
        title, stamp, path = (row.get(field) for field in ("title", "publishTime", "attachPath"))
        codes = row.get("secCode")
        if not isinstance(path, str) or not (codes == symbol or isinstance(codes, list) and symbol in codes):
            raise ValueError("SZSE disclosure cannot be bound to the requested code.")
        if not path.startswith("/"):
            raise ValueError("Expected an exchange-relative SZSE attachment path.")
        url = _exchange_url("/download" + path, _SZSE_STATIC, "/download/", ".pdf")
    if not isinstance(title, str) or not title.strip() or not isinstance(stamp, str):
        raise ValueError("Disclosure has no title or publication date.")
    day = _date(stamp[:10])
    posted_at = None
    if exchange == "SZSE" and len(stamp) > 10:
        posted_at = datetime.fromisoformat(stamp)
        if posted_at.tzinfo is None:
            posted_at = posted_at.replace(tzinfo=legacy_v1.CN_TZ)
        if posted_at.astimezone(legacy_v1.CN_TZ).date() != day:
            raise ValueError("SZSE disclosure timestamp disagrees with its publication date.")
    return _Notice(title, url, day, posted_at)


def _pdf(incoming: _Incoming, exchange: str, symbol: str, notice: _Notice) -> tuple[bytes, str, str]:
    context = f"{exchange} {symbol} {notice.published} {notice.title!r} ({notice.url})"
    raw, digest = incoming.fetch(notice.url, kind="etf_disclosure_pdf", exchange=exchange, context=context)
    try:
        text = legacy_v1.extract_pdf_text(raw)
    except ValueError as error:
        raise ValueError(f"{context}: {error}") from error
    codes = set(re.findall(r"(?:基金|证券|交易)代码[:：]?(\d{6})(?!\d)", re.sub(r"\s+", "", text)))
    if not re.search(fr"(?<!\d){symbol}(?!\d)", text) or (codes and symbol not in codes):
        raise ValueError(f"{context}: attachment does not identify {symbol}.")
    return raw, digest, text


def _listing(
    incoming: _Incoming, exchange: str, symbol: str, notices: tuple[_Notice, ...], through: date,
) -> tuple[date, _Notice, str]:
    dates: dict[date, tuple[_Notice, str]] = {}
    for notice in sorted(notices, key=lambda row: (row.published, row.url)):
        if "上市交易公告书" not in notice.title:
            continue
        _, digest, text = _pdf(incoming, exchange, symbol, notice)
        text = re.sub(r"\s+", "", text)
        venue = _VENUE[exchange]
        patterns = (
            rf"上市(?:交易)?(?:日期|时间)[:：]?{_ZH_DATE}" if venue in text else r"(?!)",
            rf"(?:将于|于){_ZH_DATE}(?:起)?(?:在|于){venue}上市",
        )
        matches = {date(int(year), int(month), int(day)) for pattern in patterns
                   for year, month, day in re.findall(pattern, text) if year}
        if not matches:
            raise ValueError(f"Unsupported listing terms in {notice.url}.")
        for listing in matches:
            if not notice.published <= listing <= through:
                raise ValueError(f"Listing {listing} in {notice.url} falls outside the settled window.")
            dates.setdefault(listing, (notice, digest))
    if len(dates) != 1:
        raise ValueError("Missing or conflicting exchange-hosted listing dates; disclosure coverage is unconfirmed.")
    listing, (notice, digest) = next(iter(dates.items()))
    return listing, notice, digest


class _HTML(HTMLParser):
    def __init__(self, raw: bytes) -> None:
        super().__init__()
        self.text: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.href: str | None = None
        self.anchor: list[str] = []
        self.hidden = False
        self.feed(raw.decode("utf-8-sig"))
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.anchor = []
        if tag == "br":
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False
        if tag == "a" and self.href:
            self.links.append((self.href, "".join(self.anchor)))
            self.href = None
        if tag in ("p", "div", "li", "h1", "h2", "tr"):
            self.text.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)
            if self.href:
                self.anchor.append(data)


def _calendar_request(exchange: str, first: date, through: date) -> dict:
    return {"exchange": exchange, "start": str(first), "end": str(through)}


def _calendar(incoming: _Incoming, exchange: str, first: date, through: date) -> list[date]:
    source = _SSE_HUB if exchange == "SSE" else _SZSE_MONTH
    context = f"{exchange} calendar {first}..{through} ({source})"
    try:
        if exchange == "SSE":
            return _sse_calendar(incoming, first, through, context)
        sessions: list[date] = []
        cursor = first.replace(day=1)
        while cursor <= through:
            end = cursor.replace(day=monthrange(cursor.year, cursor.month)[1])
            raw, digest = incoming.fetch(
                source, kind="etf_calendar_month", exchange=exchange, context=f"{context}, month {cursor:%Y-%m}",
                params={"month": f"{cursor:%Y-%m}"},
            )
            month = legacy_v1.decode_market_response(
                "exchange_calendar", legacy_v1.SZSE_MONTH, _calendar_request(exchange, cursor, end),
                _object(raw, context), etf=True,
            )
            lower, upper = max(cursor, first), min(end, through)
            days = sorted(_date(day) for day in month["sessions"] if str(lower) <= day <= str(upper))
            incoming.market(
                "exchange_calendar", source, _calendar_request(exchange, lower, upper),
                {"sessions": list(map(str, days)), "original_sha256": [digest]},
            )
            sessions.extend(days)
            cursor = end + timedelta(days=1)
        return sessions
    except ValueError as error:
        raise ValueError(f"{context}: {error}") from error


def _sse_calendar(incoming: _Incoming, first: date, through: date, context: str) -> list[date]:
    raw, index_hash = incoming.fetch(_SSE_HUB, kind="etf_calendar_index", exchange="SSE", context=context)
    links = _HTML(raw).links
    sessions = []
    for year in range(first.year, through.year + 1):
        annual = set()
        supplemental = set()
        for href, title in links:
            title = re.sub(r"\s+", "", title)
            match = _ANNUAL.search(title)
            if match and int(match[1]) == year:
                annual.add(href)
            elif "休市" in title and re.search(r"延长|调整|补充|临时", title):
                if f"{year}年" in title or (not re.search(r"\d{4}年", title) and f"_{year}" in href):
                    supplemental.add(href)
        if len(annual) != 1:
            raise ValueError(f"Expected one indexed SSE annual closure notice for {year}, found {len(annual)}.")
        closed: set[date] = set()
        holiday_ends: dict[str, date] = {}
        hashes = [index_hash]
        for href in [*annual, *sorted(supplemental)]:
            url = _exchange_url(href, _SSE, "/disclosure/announcement/", ".shtml")
            payload, digest = incoming.fetch(
                url, kind="etf_calendar_notice", exchange="SSE", context=f"{context}, year {year}",
            )
            text = _HTML(payload).text
            if href in annual and not re.search(fr"{year}年(?:全年|度)?休市安排", re.sub(r"\s+", "", "".join(text))):
                raise ValueError(f"SSE annual closure notice identity does not match {year}: {url}.")
            closed.update(_closures(text, year, url, holiday_ends))
            hashes.append(digest)
        lower, upper = max(first, date(year, 1, 1)), min(through, date(year, 12, 31))
        days = [day for day in _days(lower, upper) if day.weekday() < 5 and day not in closed]
        incoming.market(
            "exchange_calendar", _SSE_HUB, _calendar_request("SSE", lower, upper),
            {"sessions": list(map(str, days)), "original_sha256": hashes},
        )
        sessions.extend(days)
    return sessions


def _closures(lines: list[str], year: int, url: str, holiday_ends: dict[str, date]) -> set[date]:
    text = "".join(lines)
    closed: set[date] = set()
    for line in text.splitlines():
        line = re.sub(r"\s+", "", line)
        for clause in re.split(r"[，,。；;]", line):
            if re.search(r"提前(?:开市|恢复交易)|取消休市", clause):
                raise ValueError(f"Unsupported reversal of an SSE closure in {url}.")
            if "休市" not in clause or "周末休市" in clause:
                continue
            tag = re.search(r"([\u4e00-\u9fff]+)[:：]", clause)
            extension = next(
                ((name, match) for name in holiday_ends if (
                    match := re.search(re.escape(name) + r"休市(?:时间|安排)?延长[至到]" + _ZH_DATE, clause)
                )),
                None,
            )
            if extension is not None:
                name, match = extension
                end_year, month, day = match.groups()
                end = date(int(end_year or year), int(month), int(day))
                prior = holiday_ends[name]
                if not timedelta(0) <= end - prior <= timedelta(days=31):
                    raise ValueError(f"Invalid SSE holiday extension {prior}..{end} in {url}.")
                closed.update(_days(prior, end))
                holiday_ends[name] = end
                continue
            matches = list(_CLOSURE.finditer(clause))
            if re.search(r"\d{1,2}月|\d{1,2}日", _CLOSURE.sub("", clause)):
                raise ValueError(f"Unrecognized SSE closure clause {clause!r} in {url}.")
            for start_year, month, day, end_year, end_month, end_day in (m.groups() for m in matches):
                start = date(int(start_year or year), int(month), int(day))
                end = date(int(end_year or start.year), int(end_month), int(end_day)) if end_month else start
                if end < start or start.year not in (year - 1, year) or end - start > timedelta(days=31):
                    raise ValueError(f"Invalid SSE closure range {start}..{end} in {url}.")
                closed.update(_days(start, end))
                if tag is not None:
                    holiday_ends[tag[1]] = end
    if not closed:
        raise ValueError(f"No parseable SSE closure dates for {year} in {url}.")
    return closed


def _szse_halts(incoming: _Incoming, history: _History, through: date, sessions: list[str]) -> tuple[list[dict], tuple[str, ...]]:
    context = f"{history.label} SZSE 1798 halts {history.listing}..{through} ({_SZSE_REPORT})"

    def fetch(page: int) -> tuple[int, int, list[dict], str]:
        params = {
            "SHOWTYPE": "JSON", "CATALOGID": "1798", "TABKEY": "tab1", "txtDmorjc": history.symbol,
            "txtKsrq": str(history.listing), "txtZzrq": str(through), "PAGENO": str(page),
        }
        raw, digest = incoming.fetch(
            _SZSE_REPORT, kind="etf_halt_page", exchange="SZSE", context=context, params=params,
        )
        payload = json.loads(raw)
        reports = [
            row for row in payload if isinstance(row, dict) and isinstance(row.get("metadata"), dict)
            and row["metadata"].get("catalogid") == "1798" and row["metadata"].get("tabkey") == "tab1"
        ] if isinstance(payload, list) else []
        if len(reports) != 1 or reports[0].get("error") is not None:
            raise ValueError("Unknown or failed SZSE 1798 response.")
        meta = reports[0]["metadata"]
        return meta.get("recordcount"), meta.get("pagecount"), reports[0].get("data"), digest

    try:
        rows, hashes = _pages(fetch, context)
        records: dict[str, dict] = {}
        for row in rows:
            if (
                row.get("zqdm") != history.symbol or not isinstance(row.get("tpkssj"), str)
                or not str(history.listing) <= row["tpkssj"][:10] <= str(through)
            ):
                raise ValueError("SZSE 1798 row is outside the requested security/window.")
            for record in legacy_v1.build_szse_trading_status(history.symbol, sessions, [row], set()):
                if record["status"] == "trading":
                    continue
                day = record["date"]
                if records.setdefault(day, record) != record:
                    raise ValueError(f"Conflicting SZSE 1798 halt records on {day}.")
        return list(records.values()), hashes
    except ValueError as error:
        raise ValueError(f"{context}: {error}") from error


def _profile(incoming: _Incoming, history: _History, through: date) -> None:
    incoming.market(
        "security_profile", history.listing_notice.url,
        {**_calendar_request(history.exchange, history.listing, through), "symbol": history.symbol},
        {"board": "etf", "listing_date": str(history.listing), "original_sha256": [history.listing_sha256]},
        available_at=history.listing_notice.availability(incoming),
    )


def _observations(
    incoming: _Incoming, history: _History, sessions: list[date], through: date, *,
    venue_halts: tuple[list[dict], tuple[str, ...]] | None,
) -> None:
    exchange, symbol = history.exchange, history.symbol
    source = _SSE_QUERY if exchange == "SSE" else _SZSE_QUERY
    request = {**_calendar_request(exchange, history.listing, through), "symbol": symbol}
    halts, halt_hashes = venue_halts if venue_halts is not None else ([], ())
    originals = list(halt_hashes)
    actions: dict[tuple[str, str], dict] = {}
    sse_halts: dict[str, dict] = {}
    session_set = set(sessions)
    notices = sorted(history.notices, key=lambda row: (row.published, row.posted_at or incoming.stamp, row.url))
    for notice in notices:
        cash = legacy_v1.is_etf_dividend_title(notice.title) or "除息公告" in notice.title
        shares = legacy_v1.is_etf_share_adjustment_title(notice.title) or "除权公告" in notice.title
        halt = legacy_v1.is_etf_halt_title(notice.title)
        if not (cash or shares or halt and venue_halts is not None) or "上市交易公告书" in notice.title:
            continue
        context = f"{history.label} {history.listing}..{through}, {notice.title!r} ({notice.url})"
        try:
            raw, digest, text = _pdf(incoming, exchange, symbol, notice)
            originals.append(digest)
            available = notice.availability(incoming)
            if (cash or shares) and re.search(r"更正|补充|取消", notice.title):
                raise ValueError("Action amendment requires explicit reconciliation.")
            if halt and exchange == "SZSE" and venue_halts is not None:
                _check_szse_halt_notice(
                    text, notice, history, through, session_set, halts, available=available, original_sha=digest,
                )
            elif halt and exchange == "SSE":
                for record in legacy_v1.parse_sse_halt_pdf(text, symbol, str(notice.published)):
                    day = _date(record["date"])
                    if history.listing <= day <= through:
                        if day not in session_set:
                            raise ValueError(f"Halt on {day} is outside the exchange sessions.")
                        if day.isoformat() in sse_halts:
                            prior = sse_halts[day.isoformat()]
                            if any(prior[field] != record[field] for field in ("status", "halt")):
                                raise ValueError(f"Conflicting SSE halt notices on {day}.")
                        else:
                            sse_halts[day.isoformat()] = {**record, "available_at": available}
            if cash:
                action = legacy_v1.parse_etf_dividend_pdf(text, symbol, notice.url, available_at=available)
                _action(incoming, history, through, session_set, "dividend_announcement", action, notice, raw, actions)
            if shares:
                action = legacy_v1.parse_etf_share_adjustment_pdf(text, symbol, notice.url)
                if action is None and _prelisting_conversion(text, history.listing):
                    continue
                _action(incoming, history, through, session_set, "share_adjustment_announcement", action, notice, raw, actions)
        except ValueError as error:
            raise ValueError(f"{context}: {error}") from error
    if exchange == "SSE":
        halts = list(sse_halts.values())
    coverage = {
        "start": str(history.listing), "through": str(through),
        "kinds": ["trading_halts", "cash_dividends", "share_adjustments"],
        "disclosure_sha256": list(history.page_hashes), "original_sha256": sorted(set(originals)),
    }
    if venue_halts is not None:
        incoming.market(
            "trading_status", _SZSE_REPORT if exchange == "SZSE" else source, request,
            {"records": sorted(halts, key=lambda row: row["date"]), "authority_coverage": coverage},
        )
    if not any(kind == "dividend_announcement" for kind, _ in actions):
        incoming.emit("dividend_query", source, {
            "symbol": symbol, "start": str(history.listing), "end": str(through),
            "status": "no_events", "events": [], "disclosure_sha256": list(history.page_hashes),
        })


def _prelisting_conversion(text: str, listing: date) -> bool:
    dates = {date(int(year), int(month), int(day))
             for year, month, day in _SHARE_DATE.findall(re.sub(r"\s+", "", text)) if year}
    return len(dates) == 1 and next(iter(dates)) < listing


def _check_szse_halt_notice(
    text: str, notice: _Notice, history: _History, through: date, sessions: set[date], halts: list[dict],
    *, available: str, original_sha: str,
) -> None:
    """Check dated issuer halt/resumption terms against the SZSE 1798 enumeration."""
    text = re.sub(r"\s+", "", text)
    explicit = re.compile(
        _ZH_DATE + r"(?:全天停牌|开市起?(?:停牌(?:至收市)?|至(?:当日|当天)?\d{1,2}:\d{2}停牌|复牌))",
    )
    matches = list(explicit.finditer(text))
    if not matches:
        raise ValueError("Unsupported SZSE halt notice; cannot reconcile it with the 1798 report.")
    by_day = {row["date"]: row for row in halts}
    for match in matches:
        year, month, number = match.groups()
        day = date(int(year or notice.published.year), int(month), int(number))
        if not history.listing <= day <= through:
            continue
        record = by_day.get(str(day))
        if match[0].endswith("复牌"):
            if day not in sessions or record is not None:
                raise ValueError(f"SZSE resumption on {day} conflicts with calendar or 1798 halt records.")
        elif record is None:
            raise ValueError(f"SZSE 1798 report lacks the issuer-disclosed halt on {day}.")
        else:
            exact = False
            if match[0].endswith(("全天停牌", "停牌至收市")):
                if record["status"] != "suspended":
                    raise ValueError(f"SZSE 1798 report conflicts with the issuer-disclosed full-day halt on {day}.")
                exact = True
            elif end := re.search(r"(\d{1,2}):(\d{2})停牌$", match[0]):
                resume_at = f"{day}T{int(end[1]):02d}:{end[2]}:00+08:00"
                if record["status"] != "partial_halt" or record["halt"] != {
                    "start": f"{day}T09:30:00+08:00", "end": resume_at,
                }:
                    raise ValueError(f"SZSE 1798 report conflicts with the issuer-disclosed halt end on {day}.")
                exact = True
            # A matched disclosure proves only the exact exchange-enumerated
            # session/window. Do not backdate a report that has no matching notice.
            if exact and (record.get("available_at") is None or
                          datetime.fromisoformat(available) < datetime.fromisoformat(record["available_at"])):
                record.update(available_at=available, issuer_disclosure_sha256=original_sha)


def _action(
    incoming: _Incoming, history: _History, through: date, sessions: set[date], kind: str,
    action: dict | None, notice: _Notice, raw: bytes, actions: dict[tuple[str, str], dict],
) -> None:
    if action is None:
        raise ValueError(f"Unsupported {kind} terms; cannot verify action coverage.")
    day = _date(action["ex_date"])
    if not history.listing <= day <= through:
        return
    if day not in sessions:
        raise ValueError(f"{kind} effective date {day} is not an exchange session.")
    available = notice.availability(incoming)
    cutoff = "15:00" if kind == "dividend_announcement" else "09:30"
    fields = {}
    if kind == "dividend_announcement":
        if not _date(action["record_date"]) < day <= _date(action["pay_date"]):
            raise ValueError(f"Dividend terms have inconsistent record/ex/pay dates for {day}.")
        fields["source_role"] = "issuer_announcement"
    key = kind, str(day)
    terms = {field: value for field, value in action.items() if field not in ("implementation_reference", "available_at")}
    if key in actions:
        if actions[key] != terms:
            raise ValueError(f"Conflicting {kind} terms for {day}.")
        return
    if datetime.fromisoformat(available) > datetime.fromisoformat(f"{day}T{cutoff}:00+08:00"):
        raise ValueError(f"{kind} terms are not evidenced by the effective cutoff on {day}.")
    actions[key] = terms
    incoming.emit(
        kind, notice.url, action, available_at=available, original_path=incoming.put(raw), **fields,
    )
