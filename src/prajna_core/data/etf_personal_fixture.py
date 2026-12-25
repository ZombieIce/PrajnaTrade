"""Fixed, versioned engineering-only personal ETF rehearsal data."""

from datetime import date, timedelta
from functools import cache, lru_cache

from prajna_core.contracts.schema import canonical_json, digest

FIXTURE_NAME = "personal-etf-thirteen-v1"
FIXTURE_SOURCE = "synthetic-baostock-sdk"
FIXTURE_ARCHIVE = "fixture-v1"
FIXTURE_EVIDENCE_PURPOSE = "personal_etf_fixture_evidence"
FIXTURE_SYMBOLS = (
    "510300", "510360", "510500", "511260", "512010", "512100", "512480",
    "512660", "512690", "512880", "513300", "515080", "518880",
)
FIXTURE_START = "2024-02-12"
FIXTURE_END = "2024-03-17"


LONG_FIXTURE_NAME = "personal-etf-thirteen-long-v1"
RISK_FIXTURE_NAME = "personal-etf-thirteen-long-v2"
TWELVE_FIXTURE_NAME = "personal-etf-twelve-long-v1"
FOUR_FIXTURE_NAME = "personal-etf-four-meter-v1"
ORIGINAL_TWELVE_121_FIXTURE_NAME = "personal-etf-original-twelve-121-v1"
_ORIGINAL_TWELVE_121_SYMBOLS = (
    "159980", "159981", "159985", "510360", "510880", "511010",
    "511260", "512100", "513300", "513500", "513520", "518880",
)
_FOUR_SYMBOLS = ("510360", "511010", "513500", "518880")
FIXTURE_NAMES = (FIXTURE_NAME, LONG_FIXTURE_NAME, RISK_FIXTURE_NAME, TWELVE_FIXTURE_NAME, FOUR_FIXTURE_NAME,
                 ORIGINAL_TWELVE_121_FIXTURE_NAME)
# The long recipe spans exactly 635 invented weekdays (120 warmup + 501 scoring + 14 holdout).
# Each native acquisition still has its ordinary <=366-calendar-day limit.
_WINDOWS = {
    FIXTURE_NAME: ((FIXTURE_START, FIXTURE_END),),
    # Engineering-only 120 warmup + 120 scoring + 2 reserved invented weekdays.
    ORIGINAL_TWELVE_121_FIXTURE_NAME: (("2024-01-02", "2024-12-04"),),
    LONG_FIXTURE_NAME: (("2023-01-02", "2023-12-31"), ("2024-01-01", "2024-12-31"),
                        ("2025-01-01", "2025-06-06")),
    # 120 warmup + 1133 scoring + 14 held-out invented weekdays.
    TWELVE_FIXTURE_NAME: (("2020-01-06", "2020-12-31"), ("2021-01-01", "2021-12-31"),
                          ("2022-01-01", "2022-12-31"), ("2023-01-01", "2023-12-31"),
                          ("2024-01-01", "2024-11-12")),
}
_WINDOWS[FOUR_FIXTURE_NAME] = (("2020-11-05","2020-12-31"), ("2021-01-01","2021-12-31"),
                              ("2022-01-01","2022-12-31"), ("2023-01-01","2023-12-31"),
                              ("2024-01-01","2024-11-15"))
_WINDOWS[RISK_FIXTURE_NAME] = _WINDOWS[LONG_FIXTURE_NAME]


def fixture_windows(recipe):
    if recipe not in FIXTURE_NAMES:
        raise ValueError("Unknown personal ETF synthetic fixture recipe")
    return _WINDOWS[recipe]


def fixture_symbols(recipe):
    fixture_windows(recipe)
    if recipe == FOUR_FIXTURE_NAME:
        return _FOUR_SYMBOLS
    if recipe == ORIGINAL_TWELVE_121_FIXTURE_NAME:
        return _ORIGINAL_TWELVE_121_SYMBOLS
    return FIXTURE_SYMBOLS[:-1] if recipe == TWELVE_FIXTURE_NAME else FIXTURE_SYMBOLS


@cache
def fixture_shards(recipe):
    """An exact physical acquisition set; the high-fragmentation basket is per instrument."""
    symbols = fixture_symbols(recipe)
    groups = tuple((symbol,) for symbol in symbols) if recipe == TWELVE_FIXTURE_NAME else (symbols,)
    return tuple((start, end, group) for start, end in fixture_windows(recipe) for group in groups)


def _window_recipe(start, end, explicit, symbols):
    # Legacy no-recipe calls keep their old interpretation on the shared date range.
    if explicit is None:
        explicit = FIXTURE_NAME if (start, end) == (FIXTURE_START, FIXTURE_END) else LONG_FIXTURE_NAME
    symbols = fixture_symbols(explicit) if symbols is None else symbols
    if explicit == ORIGINAL_TWELVE_121_FIXTURE_NAME:
        # The native acquisition plan orders exchange-prefixed codes, not bare codes.
        symbols = tuple(sorted(symbols))
    if (start, end, symbols) not in fixture_shards(explicit):
        raise ValueError("Expected a fixed personal ETF fixture window")
    return explicit, symbols


def _risk_cents(asset, session):
    # Thirteen distinct Walsh columns (of period 16) are orthogonal in cents.
    # Two other columns supply common and signed group exposure. Zero net drift
    # per period is intentional: this is a numerical fixture, not a fitted market.
    def sign(mask, step):
        return 1 - 2 * ((mask & step).bit_count() % 2)

    return 1600 + 37 * asset + sum(
        (asset + 3) * sign(asset + 1, step) + 2 * sign(14, step)
        + (asset % 5 - 2) * sign(15, step)
        for step in range((session + 1) % 16)
    )


def _quote_and_turnover(asset, index, recipe):
    # 100 units trade at the same OHLC quote; all calculations use integers.
    if recipe in (RISK_FIXTURE_NAME, TWELVE_FIXTURE_NAME, FOUR_FIXTURE_NAME):
        cents = _risk_cents(asset, index)
        return f"{cents // 100}.{cents % 100:02d}", str(cents)
    price = 12 + asset + max(0, index) // (4 + asset % 5)
    return str(price), str(100 * price)


def _table(columns, rows):
    return {"error_code": "0", "fields": columns.split(","), "rows": rows}


def _fixture_code(recipe, symbol):
    market = "sz" if recipe == ORIGINAL_TWELVE_121_FIXTURE_NAME and symbol.startswith("159") else "sh"
    return f"{market}.{symbol}"


def _field(symbol, day, field, clock, value, unit):
    observed = f"{day}T{clock}:00+08:00"
    return {
        "symbol": symbol, "session": day, "field": field, "effective_at": observed,
        "release": {"kind": "exact", "lower": observed, "upper": observed,
                    "basis": "invented_original_release_record"},
        "revision": "original-1", "replaces": None, "state": "original",
        "expires_at": None, "revoked_at": None, "value_sha256": digest({"value": value, "unit": unit}),
    }


@lru_cache(maxsize=1)
def fixture_capture(start=FIXTURE_START, end=FIXTURE_END, *, recipe=None, symbols=None) -> bytes:
    """Return exact SDK-shaped invented data. No filesystem or provider input."""
    recipe, symbols = _window_recipe(start, end, recipe, symbols)
    listing = fixture_windows(recipe)[0][0]
    start, end = date.fromisoformat(start), date.fromisoformat(end)
    first = date.fromisoformat(listing)
    offset_sessions = sum((first + timedelta(days=i)).weekday() < 5 for i in range((start - first).days))
    days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    sessions = [day.isoformat() for day in days if day.weekday() < 5]
    calendar = _table("calendar_date,is_trading_day", [[day.isoformat(), str(int(day.weekday() < 5))] for day in days])
    directory, bars, claims = {}, {}, []
    for symbol in symbols:
        assets = (_ORIGINAL_TWELVE_121_SYMBOLS if recipe == ORIGINAL_TWELVE_121_FIXTURE_NAME else
                  _FOUR_SYMBOLS if recipe == FOUR_FIXTURE_NAME else FIXTURE_SYMBOLS)
        offset = assets.index(symbol)
        code = _fixture_code(recipe, symbol)
        directory[code] = _table("code,code_name,ipoDate,outDate,type,status",
                                 [[code, "invented ETF", listing, "", "5", "1"]])
        rows = []
        previous, _ = _quote_and_turnover(offset, offset_sessions - 1, recipe)
        for index, day in enumerate(sessions, start=offset_sessions):
            quote, amount = _quote_and_turnover(offset, index, recipe)
            rows.append([day, code, quote, quote, quote, quote, previous, "100", amount, "3", "1"])
            previous = quote
            claims.extend([
                _field(symbol, day, "etf_open", "09:30", quote, "CNY/unit"),
                _field(symbol, day, "etf_close", "15:00", quote, "CNY/unit"),
                _field(symbol, day, "suspended", "09:00", False, "flag"),
            ])
        bars[code] = _table("date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus", rows)
    return canonical_json({"calendar": calendar, "directory": directory, "bars": bars,
                           "field_evidence": {"schema": "synthetic-etf-field-records-v1", "records": claims}}).encode("ascii")


# Pin the generator output: checking a saved plan is metadata-only, even after a freeze.
_CAPTURE_DIGESTS = {
    (FIXTURE_START, FIXTURE_END): "2e9cdf5d146b6477dc3d2a9b2dc993b4554f399113f03977174644f8507bd495",
    ("2023-01-02", "2023-12-31"): "1c9e256cfde557968de889c16d0be9e1212301005489e25f656f2bf186413f2f",
    ("2024-01-01", "2024-12-31"): "546c6062e97baab7e53b5c18910e38e76913e2552044ef644b8fa6465b6b7cb4",
    ("2025-01-01", "2025-06-06"): "8b890d380674cbb846fc3fe19d30cad17d9e75b6c4a71f50d69cd5e8fe85f8c6",
}


# Pinned independent capture (never regenerate protected fixture data to check metadata).
_ORIGINAL_TWELVE_121_DIGEST = "08254f96d3ffb2fb60bd79700a51c421001ceee3b74a3a7a8394efd1ac20201d"


_RISK_DIGESTS = {
    ("2023-01-02", "2023-12-31"): "df203e1b7addec1c4c643309f34fa2bb481fca29bc66d5269262a82458d9957a",
    ("2024-01-01", "2024-12-31"): "5f7a5ab218b6cc3fedf8d8fefa1e7f8c15b3a92f8b07a84a42ff9e5ad4ecd972",
    ("2025-01-01", "2025-06-06"): "262053ec373705a884f3e938fb22d02fed66b9110e6eec0f522c897a44d13dad",
}


# Immutable captures, in the fixed window-then-symbol order. Read-time plan checks
# need metadata only; they never regenerate observations beyond a frozen cut.
_TWELVE_DIGESTS = (
    "9f179bff79df87f93c0a39355f80565c93ef6deab923a9ff1b8d20a99fb32762",
    "dcecd5877a2fa07d0dc6502a1b67575e98fce96fe3603fc2d83b0c96ba8e9b43",
    "62a8c6090705f35165fe5c42f61691e4b636500053834e83044b3993b6a20795",
    "aa9ddfd01f2380fa435de42e1be5e917701a23369f9bd231a6071f285c76e293",
    "d867c062ba6e0b14d420ceb0c8ff108331d2f777127c9dd2a4599ca94a9b1729",
    "371e656dde58ebe512ee69111c1b72c294fda4f87c3ab664b86ba5392e841cdf",
    "9bd877c245c9e75989a8f4c7cd847959c91554573f5387670580fefdcd3edccd",
    "e9bb9ae24590702f7bac30d22a878e6a26ff00fa59171bb52cdd377c75fbc978",
    "fbb402b207d7168ad4a02fbb2b3ee5958c0979172b7a8d2c6b0a6d86a16072ae",
    "0c15b20d25f9addf67e178008ba02b878ac9bdae0ff7a514c748bf655c2b51d2",
    "7df212335a93e96013915fc72e1aa42f18b78fc862802a403f4e1a46ff95ef95",
    "2130672a136c57c88842b4a00f9b71c24c5f8008b9ee67447eb60f84d56a92ba",
    "cacf9f04a9e2a3dde07595a3838f97c0a22f8c733aabd4a70be1912bb1362c9e",
    "134481ad29b969fa51fbf3536dfd3be2e46193afb0e7e42e4149f2d1885ca525",
    "d0001979b3dec73f927c3c0210e08a267555c523f05967d3bde90cd518a69f6a",
    "03691c5b3bddb18cb217d2302ca65f23fa187c8e7904bb54b6ed3fc6d46e9a78",
    "32aa003107f56b55a5f0d651c826c3ae95b0be25eaf22b4ab465bcf98e0166bb",
    "deb3d3bb19628bdf6b1f1410e568b27f211c3b1691f81e91614f4482f3494f6a",
    "3db97c0d14b87221b846e8d1f6067dbde1f26d434c11d7697c1f82d546f5700a",
    "7bb7490097704a927130b310fa5eff62c26d7a2252a79e934f4d2d28d0c621e4",
    "4101c670e62bb164d07a794c2ec8abb98ba690998acaf0a0b4323491e26cb267",
    "6e5da9be83720553a3e1d4c96877487b7d7a784e312e6f52efbc8c5028ce0be9",
    "44a2804fe564ee7d811d0fbc4c48c431152d4a4af361f77371618f425a935c13",
    "c8b5f17c49eda373af953289b7b9b519a9722501d2dfb7a6e60e3e57df6a7846",
    "17fe4b555242ef5d007b915f9b908cea955e05b37c60a18322a435e4335a862e",
    "7fc2201e136d08e4d6468802008c23e51e14a2beb4d245ea488f117b409d4a88",
    "0f67e3816e4aaa017ef810f7b8fd17fe82baa14943b10d7a9df726e0a45a807d",
    "830f875db22c15427f95bfbee04922ba9c2b66d395040280c2746d5388e6331a",
    "b11cfcb32d71715d0bc3a02def7541b042ac5ba0db63003444663674ebdb6803",
    "267ea6fdcee88005f2c00abfffc9b1f0946f5c8fa2cc2ad1089e67c62acdaf8b",
    "931ce2f8f12fd49c04ac48364d6ee9eb145dcbb59023ccbdd6664cc0c866cecd",
    "d8cb6971b97e102f96534037720e9f531d5db2c64b803aa733552788e22e5eb0",
    "0557c0e90e55df90c46c6714fccf1ce05f4ee7438cc908228c44c4346553fda2",
    "0fca5cfd23422894a01c65e956ffad66b4e3db8b621cf128cbfe807922939a2b",
    "f869fba79c6248231077074449a92d6cd0001f5592b2606bd89a372e9995e313",
    "7055314a8d816fd988bbe2a76a0140e2171c72190af765879351f8715dc07a71",
    "73ff6678696933fd8dc698b558e3e2c5ebdc81938460486ba774044c67f05f2e",
    "ba65f32c0fe5f2f223517c2492b8183bc4a9b50d5cdd1d7c6d0ba013fccb8f3c",
    "4d6005054f2bce070cc015b9264a9c6764f4f252538a73b977ff9754aaee25bc",
    "03cfbe8c6ae0177b779808948995c40816ed2b7a65c0d1166c78a39629b97bad",
    "ff29e9654731b25e41be440d683c0ebb68490d7b83b4af9032bd0f253e133886",
    "012f996cd9851680fe4e7a525ea985c243d7ac6f4af28162cc4614bbbc4960cf",
    "ea21043213adff84903cc2d4e7148342dbd3fa17418c1c31a6ef4241f0b8f52d",
    "721cb9369c4623c36e34029c76072053ce1eb9aa58d5d506467e56870e3979be",
    "ebaf5c9103789044abe13a6668a2a9c120c2eca4f4b4ce7b9a83fe1443aecaaf",
    "aecaac135e659033402345dd608fa11872b9191c7e7ae9d73e06520309295d1d",
    "8af7490d5ce492e298a71867e230fa02049c5d3bc88f643e7995a9081ac0b359",
    "e6d453195e633b0bd40821b24b4c70512026aff3810b4cb29a1b96a2bf9b3ba5",
    "e70f62b8133625277c4282f381680d50725cd351e6cb5f12ddc21fbe129a0ab2",
    "8595dbab6d48c87436991086e9061bea7d070ea00a04ef46db7646705e2b3420",
    "68e20622a1ae4ffacf5a179808f0ae803e95e8725db7d9ca7abee79184b60eed",
    "0eb5b1f2c3c2f1559924790bb9951d58717693e27d99e5cfcc9e23e2324a99de",
    "60ca197d329fed3ff071167f065d37923c1b199ad7c55518445e6677a145211b",
    "e90cd42d97d4d8958d23daa5ea60d81b8be1be16ef71587def4ab1decb3ce5a1",
    "9b656ec1b35f33c2ead54501c1adb4d5fcc703670335be5328acc7332b3494ac",
    "16c7fb4b37ad4b173d1ca63fadbf153f1527146721291a9b7a2bf90a2b2512f3",
    "4b3f7638d853633977966d6bd17e2ee2b0e03bde15daedbc2f852f4e524feea0",
    "6ff0785fc7c4b1d9a9f97fe0fcfd001c03c10dbe9eaabcdc90bdec2b2769774a",
    "20e68fb02608a2b09b9aa118b7de9147f592c9148e046f10d2aca070b78852d0",
    "14b4da6da25077470f8a5da6ace0a508ddca41e046e5576e800c761abff55759",
)


def fixture_sha256(start=FIXTURE_START, end=FIXTURE_END, *, recipe=None, symbols=None) -> str:
    name, symbols = _window_recipe(start, end, recipe, symbols)
    if name == ORIGINAL_TWELVE_121_FIXTURE_NAME:
        return _ORIGINAL_TWELVE_121_DIGEST
    if name == FOUR_FIXTURE_NAME:
        return _FOUR_DIGESTS[(start,end)]
    if name == TWELVE_FIXTURE_NAME:
        return _TWELVE_DIGESTS[fixture_shards(name).index((start, end, symbols))]
    digests = _RISK_DIGESTS if name == RISK_FIXTURE_NAME else _CAPTURE_DIGESTS
    return digests[start, end]


def fixture_plan_recipe(plan):
    """Identity requires the bundled bytes, declared interval, symbols, and acquisition envelope."""
    interval = plan.get("interval")
    if not isinstance(interval, dict) or interval.keys() != {"start", "end"}:
        return None
    start, end = interval["start"], interval["end"]
    codes = plan.get("codes")
    if not isinstance(codes, list) or not all(isinstance(code, str) and code.startswith(("sh.", "sz.")) for code in codes):
        return None
    if (plan.get("data_kind") == "synthetic" and plan.get("source") == FIXTURE_SOURCE
            and plan.get("profile") == "minimal" and plan.get("asset") == "etf"
            and plan.get("price_basis") == "unadjusted"):
        for recipe in FIXTURE_NAMES:
            symbols = tuple(code[3:] for code in codes)
            if recipe == ORIGINAL_TWELVE_121_FIXTURE_NAME:
                if codes != sorted(_fixture_code(recipe, symbol) for symbol in symbols):
                    continue
                symbols = tuple(sorted(symbols))
            elif not all(code.startswith("sh.") for code in codes):
                continue
            if ((start, end, symbols) in fixture_shards(recipe)
                    and plan.get("fixture_sha256") == fixture_sha256(start, end, recipe=recipe, symbols=symbols)):
                return recipe
    return None


def is_fixture_plan(plan) -> bool:
    return fixture_plan_recipe(plan) is not None


def verify_fixture_windows(recipe, plans):
    """All (and only) this recipe's exact source shards, each once."""
    windows = []
    for plan in plans:
        if fixture_plan_recipe(plan) != recipe:
            return False
        symbols = tuple(code[3:] for code in plan["codes"])
        if recipe == ORIGINAL_TWELVE_121_FIXTURE_NAME:
            symbols = tuple(sorted(symbols))
        windows.append((plan["interval"]["start"], plan["interval"]["end"], symbols))
    return sorted(windows) == list(fixture_shards(recipe))


_FOUR_DIGESTS = {('2020-11-05', '2020-12-31'): '57a87a78c0797462e746e6f8575153273b868e0af02c044415f366838ac792d1', ('2021-01-01', '2021-12-31'): '435f962fc521cca0c4bbb7caa2991fb29e696d6648053360bb102b729aef28db', ('2022-01-01', '2022-12-31'): '21baae332cdf832aa581a9b31921c6870800128138cf543b1e7873c5c7274322', ('2023-01-01', '2023-12-31'): '1125e47cfa127142c81cbc9669eacacb8202000c89c102929e9f8f1c7eed5af6', ('2024-01-01', '2024-11-15'): 'eab67e807c0532e92626ae2060e756ef203ad821efcffa88f30467e5be223e7a'}


def _weekdays(first, last):
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    dates = (start + timedelta(days=i) for i in range((end - start).days + 1))
    return {d.isoformat() for d in dates if d.weekday() < 5}


def fixture_member_sessions(recipe):
    """Derive coverage from the registered recipe, independent of the received shards."""
    windows = fixture_windows(recipe)
    return _weekdays(windows[0][0], windows[-1][1])


def fixture_member_coverage(report, headers, receipts):
    """The caller authenticated headers and field receipts before this metadata-only proof."""
    from prajna_core.data.etf_research_cycle_plan import checked_calendar

    plan = report["plan"]
    if (plan["evidence_purpose"] != FIXTURE_EVIDENCE_PURPOSE or plan["archive_reference"] != FIXTURE_ARCHIVE
            or report["data_kind"] != "synthetic" or plan["data_kind"] != "synthetic"
            or report["status"] != "recorded" or report["gaps"] or report.get("quarantined")
            or not headers or headers.keys() != receipts.keys()):
        raise ValueError("Incomplete bundled ETF coverage")
    plans = [header["acquisition"]["plan"] for header in headers.values()]
    recipe = fixture_plan_recipe(plans[0])
    if recipe is None or not verify_fixture_windows(recipe, plans):
        raise ValueError("Wrong bundled ETF source windows")
    windows = fixture_windows(recipe)
    symbols = fixture_symbols(recipe)
    if (plan["etf_symbols"] != list(symbols)
            or plan["interval"] != {"start": windows[0][0], "end": windows[-1][1]}):
        raise ValueError("Wrong bundled ETF universe or interval")
    days = fixture_member_sessions(recipe)
    if {r["date"] for r in checked_calendar(report, headers) if r["open_exchanges"]} != days:
        raise ValueError("Wrong bundled ETF calendar")
    remaining = {(s, d) for s in symbols for d in days}
    for version, header in headers.items():
        capture = header["acquisition"]
        source = capture["plan"]
        receipt = receipts[version]
        evidence = receipt["field_evidence"]
        if (digest(header) != version or receipt["version_id"] != version or evidence["version_id"] != version
                or evidence["rule"] != recipe or capture["coverage"].get("quarantined")
                or capture["capture_sha256"] != source["fixture_sha256"]
                or evidence["capture_sha256"] != source["fixture_sha256"]
                or receipt["capture_sha256"] != source["fixture_sha256"]
                or header["interval"] != source["interval"]):
            raise ValueError("Wrong bundled ETF coverage source")
        group = tuple(code[3:] for code in source["codes"])
        shard_days = _weekdays(source["interval"]["start"], source["interval"]["end"])
        covered = {(s, d) for s in group for d in shard_days}
        if not covered <= remaining:
            raise ValueError("Overlapping bundled ETF coverage")
        remaining.difference_update(covered)
        _check_fixture_shard(header, receipt, group, shard_days)
    if remaining:
        raise ValueError("Missing bundled ETF sessions")
    return "complete"


def _check_fixture_shard(header, receipt, symbols, days):
    for table in ("daily", "status"):
        parts = [p for p in header["partitions"] if p["table"] == table]
        if (len(parts) != len(days) or {p["date"] for p in parts} != days
                or any(p["count"] != len(symbols) for p in parts)):
            raise ValueError("Incomplete bundled ETF partitions")
    required = {(s, d, f) for s in symbols for d in days for f in ("etf_open", "etf_close", "suspended")}
    for cell in receipt["field_evidence"]["cells"]:
        if cell["field"] in ("etf_open", "etf_close", "suspended"):
            key = cell["symbol"], cell["session"], cell["field"]
            if (key not in required or cell["presence"] != "present" or cell["historical"]["grade"] != "L1"
                    or not cell.get("value_sha256")):
                raise ValueError("Invalid bundled ETF field coverage")
            required.remove(key)
    if required:
        raise ValueError("Incomplete bundled ETF field coverage")
