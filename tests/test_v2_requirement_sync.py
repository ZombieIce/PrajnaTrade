import json

import pytest
from cli_helpers import write_json
from test_etf_pool_cli import Fixture, etf_pool
from test_etf_sync_cli import build_tdx_zip
from test_issue128_market_cli import request as stock_request

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.data import DataRequirement, DateRange
from prajna_core.data import provider_build, requirement_sync

SYMBOLS = ("511260", "518880", "515080", "513300", "159612")
DAYS = ("2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26")
COLLECTED = "2026-11-30T18:00:00+08:00"


def requirement(universe=SYMBOLS, *, start=DAYS[0], end=DAYS[2], **changes):
    return DataRequirement(**{
        "universe": universe, "market": "cn_etf", "data_kinds": ("bars", "status"),
        "frequency": "1d", "price_basis": "unadjusted", "history_range": DateRange(start, end),
        **changes,
    })


def archive_input(directory, *, halted_symbol=None, halted_day=None, data_kind="real"):
    securities = [(symbol, "SZSE" if symbol == "159612" else "SSE") for symbol in SYMBOLS]
    fixture = Fixture(directory, DAYS, etf_pool(*securities), data_kind=data_kind)
    for exchange in ("SSE", "SZSE"):
        fixture.calendar(exchange)
    for symbol, exchange in securities:
        fixture.prices[symbol] = 10
        fixture.listing(symbol, exchange)
        fixture.series(symbol, exchange, halted=(halted_day,) if symbol == halted_symbol else ())
        fixture.no_dividends(symbol)
    fixture.evidence[:] = [row for row in fixture.evidence if row["kind"] != "price_archive"]
    return write_json(directory / "sync.json", fixture.manifest)


class ArchivedTransport:
    def __init__(self, *, missing=None):
        self.calls = []
        self.missing = missing

    def __call__(self, url, params, referer, *, timeout=20):
        self.calls.append((url, params))
        if url.endswith(".js"):
            symbol, kind = url.split("/")[-2], url.rsplit("/", 1)[-1].removesuffix(".js")
            return f'var {symbol}{kind}={{"total":1,"data":[{{"d":"1900-01-01","f":"1","s":"1","u":"0"}}]}};'.encode()
        symbol, _, start, end, *_ = params["param"].split(",")
        assert (start, end) == (DAYS[0], DAYS[2])
        high, low = ("10.01", "9.99") if symbol[2:].startswith("60") else ("10.002", "9.998")
        return json.dumps({"code": 0, "data": {symbol: {"day": [
            [day, "10.000", "10.000", high, low, "1000"]
            for day in DAYS[:3] if (symbol[2:], day) != self.missing
        ]}}}).encode()


def test_shared_sync_archives_once_and_rebuilds_byte_identically(tmp_path):
    source, transport = archive_input(tmp_path / "incoming"), ArchivedTransport()
    root = tmp_path / "data"
    first = requirement(SYMBOLS[:3])
    result = requirement_sync.sync_requirements(
        root, [requirement(SYMBOLS[2:], start=DAYS[1]), first, first],
        source, collected_at=COLLECTED, transport=transport,
    )
    price_queries = [params["param"].split(",")[0][2:] for _, params in transport.calls if "param" in params]
    assert price_queries == sorted(SYMBOLS)
    reordered = requirement_sync.sync_requirements(
        tmp_path / "reordered", [first, requirement(SYMBOLS[2:], start=DAYS[1])],
        source, collected_at=COLLECTED, transport=ArchivedTransport(),
    )
    assert reordered["build_id"] == result["build_id"]

    manifest = legacy_v1.verify(root, result["build_id"])
    assert manifest["tables"]["raw_bars"]["rows"] == 15
    original_tables = {kind: (root / desc["path"]).read_bytes() for kind, desc in manifest["tables"].items()}
    for desc in manifest["tables"].values():
        (root / desc["path"]).unlink()
    replay_root = tmp_path / "replay"
    rebuilt = provider_build.rebuild_provider_build(root, replay_root, result["build_id"])
    assert rebuilt["build_id"] == result["build_id"]
    replayed = legacy_v1.verify(replay_root, rebuilt["build_id"])
    for kind, desc in manifest["tables"].items():
        assert desc["sha256"] == replayed["tables"][kind]["sha256"]
        assert original_tables[kind] == (replay_root / desc["path"]).read_bytes()

    snapshot = tmp_path / "snapshot.json"
    legacy_v1.export_snapshot(replay_root, snapshot)
    payload = json.loads(snapshot.read_bytes())
    assert payload["raw_price_basis"] == "unadjusted"
    assert {row["open"] for row in payload["raw_bars"]} == {10.0}
    assert "adjustment_factors" not in {row["kind"] for row in payload["evidence"]["items"]}
    acquisitions = provider_build.provider_acquisitions(root, result["build_id"])
    assert sum(row["kind"] == "adjustment_factors" for row in acquisitions) == 10
    assert (legacy_v1.export_shadow_feed(replay_root, tmp_path / "shadow.json", DAYS[2])
            ["next_session"] == DAYS[3])


@pytest.mark.parametrize(("status", "message"), [(404, "has no published package"), (None, "timed out")])
def test_unavailable_tdx_package_does_not_publish_or_switch_vendors(tmp_path, status, message):
    source = archive_input(tmp_path / "incoming")
    root = tmp_path / "data"
    calls = []

    def transport(url, params, referer, *, timeout=20):
        calls.append((url, timeout))
        if status is None:
            raise TimeoutError("timed out")
        raise legacy_v1.ProviderHTTPError("HTTP 404", status_code=status)

    with pytest.raises(ValueError, match=message):
        requirement_sync.sync_requirements(
            root, [requirement()], source, collected_at=COLLECTED, price_provider="tdx", transport=transport,
        )
    assert calls == [("https://www.tdx.com.cn/products/data/data/g4day/20261123.zip", 60)]
    assert not (root / "current").exists()


def test_tdx_sync_keeps_zip_provenance_and_exact_units(tmp_path):
    source = archive_input(tmp_path / "incoming")
    root, packages = tmp_path / "data", {}

    class TdxTransport(ArchivedTransport):
        def __call__(self, url, params, referer, *, timeout=20):
            if not url.endswith(".zip"):
                return super().__call__(url, params, referer, timeout=timeout)
            self.calls.append((url, params))
            ymd = url.rsplit("/", 1)[-1][:8]
            day = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"
            packages[day] = build_tdx_zip(day, {
                market: [{"code": symbol, "prev_close": 10, "open": 10, "high": 10.002,
                          "low": 9.998, "close": 10, "volume": 100_037, "amount": 1_000_370.25}
                         for symbol in SYMBOLS if (symbol == "159612") == (market == "sz")]
                for market in ("sh", "sz")
            })
            return packages[day]

    transport = TdxTransport()
    result = requirement_sync.sync_requirements(
        root, [requirement()], source, collected_at=COLLECTED, price_provider="tdx", transport=transport,
    )
    assert len(packages) == 3
    assert not any("gtimg" in url for url, _ in transport.calls)
    manifest = legacy_v1.verify(root, result["build_id"])
    price_evidence = [item for item in manifest["evidence"] if item["kind"] == "price_archive"]
    assert len(price_evidence) == 15
    for item in price_evidence:
        assert (root / item["original"]["archive_path"]).read_bytes() == packages[item["request"]["start"]]
        row = json.loads((root / item["archive_path"]).read_bytes())["records"][0]
        assert (row["volume"], row["amount"]) == (100_037, 1_000_370.25)
    replay_root = tmp_path / "replay"
    rebuilt = provider_build.rebuild_provider_build(root, replay_root, result["build_id"])
    assert rebuilt["build_id"] == result["build_id"]
    snapshot = tmp_path / "snapshot.json"
    legacy_v1.export_snapshot(replay_root, snapshot)
    assert {row["volume"] for row in json.loads(snapshot.read_bytes())["raw_bars"]} == {100_037}


@pytest.mark.parametrize("field,value", [("market", "cn_a_share_main_board"), ("price_basis", "forward_adjusted")])
def test_incompatible_requirements_fail_before_acquisition(tmp_path, field, value):
    transport = ArchivedTransport()
    with pytest.raises(ValueError, match=f"Incompatible DataRequirement {field}"):
        requirement_sync.sync_requirements(
            tmp_path / "data", [requirement(), requirement(**{field: value})],
            tmp_path / "absent.json", transport=transport,
        )
    assert transport.calls == []


def test_adjusted_only_requirement_cannot_create_execution_build(tmp_path):
    transport = ArchivedTransport()
    with pytest.raises(ValueError, match="unadjusted execution"):
        requirement_sync.sync_requirements(
            tmp_path / "data", [requirement(price_basis="forward_adjusted")],
            tmp_path / "absent.json", transport=transport,
        )
    assert transport.calls == []


def test_incomplete_five_etf_history_preserves_current_without_vendor_swap(tmp_path):
    source, root = archive_input(tmp_path / "incoming"), tmp_path / "data"
    requirement_sync.sync_requirements(root, [requirement()], source, collected_at=COLLECTED,
                                      transport=ArchivedTransport())
    current = (root / "current").read_bytes()
    transport = ArchivedTransport(missing=(SYMBOLS[-1], DAYS[1]))
    with pytest.raises(ValueError, match=f"Incomplete history for {SYMBOLS[-1]} on {DAYS[1]}"):
        requirement_sync.sync_requirements(root, [requirement()], source, collected_at=COLLECTED,
                                          transport=transport)
    assert (root / "current").read_bytes() == current
    assert len([url for url, params in transport.calls if "param" in params]) == 5
    assert not any(url.endswith(".zip") for url, _ in transport.calls)


def test_independent_suspension_covers_missing_bar(tmp_path):
    source = archive_input(tmp_path / "incoming", halted_symbol=SYMBOLS[-1], halted_day=DAYS[1])
    root = tmp_path / "data"
    requirement_sync.sync_requirements(
        root, [requirement()], source, collected_at=COLLECTED,
        transport=ArchivedTransport(missing=(SYMBOLS[-1], DAYS[1])),
    )
    snapshot = tmp_path / "snapshot.json"
    legacy_v1.export_snapshot(root, snapshot)
    row = next(row for row in json.loads(snapshot.read_bytes())["raw_bars"]
               if (row["symbol"], row["date"]) == (SYMBOLS[-1], DAYS[1]))
    assert row["trading_status"] == "suspended"
    assert row["open"] is None


def test_vendor_dividend_cannot_be_promoted_to_issuer_without_original(tmp_path):
    source = archive_input(tmp_path / "incoming")
    manifest = json.loads(source.read_bytes())
    manifest["evidence"].append({
        "kind": "dividend_announcement", "source_role": "issuer_announcement",
        "source": "vendor:dividend", "path": "vendor.json",
        "available_at": COLLECTED, "collected_at": COLLECTED,
    })
    write_json(source, manifest)
    transport = ArchivedTransport()
    with pytest.raises(ValueError, match="original announcement"):
        requirement_sync.sync_requirements(tmp_path / "data", [requirement()], source,
                                          collected_at=COLLECTED, transport=transport)
    assert not transport.calls


@pytest.mark.parametrize("kind", ["dividend_announcement", "share_adjustment_announcement"])
def test_unqualified_action_archive_is_not_trusted_issuer_evidence(tmp_path, kind):
    source = archive_input(tmp_path / "incoming", data_kind="synthetic")
    manifest = json.loads(source.read_bytes())
    manifest["evidence"].append({
        "kind": kind, "source": "vendor:action", "path": "vendor.json",
        "available_at": COLLECTED, "collected_at": COLLECTED,
    })
    write_json(source, manifest)
    transport = ArchivedTransport()
    with pytest.raises(ValueError, match="Issuer"):
        requirement_sync.sync_requirements(tmp_path / "data", [requirement()], source,
                                          collected_at=COLLECTED, transport=transport)
    assert not transport.calls


def test_non_neutral_factors_need_matching_issuer_actions(tmp_path):
    source = archive_input(tmp_path / "incoming")

    class FactorTransport(ArchivedTransport):
        def __call__(self, url, params, referer, *, timeout=20):
            if not url.endswith(".js"):
                return super().__call__(url, params, referer, timeout=timeout)
            symbol, kind = url.split("/")[-2], url.rsplit("/", 1)[-1].removesuffix(".js")
            records = [
                {"d": "1900-01-01", "f": "1", "s": "1", "u": "0.1" if kind == "qfq" else "0"},
                {"d": DAYS[1], "f": "1", "s": "1", "u": "0" if kind == "qfq" else "0.1"},
            ]
            return f'var {symbol}{kind}={json.dumps({"total": 2, "data": records})};'.encode()

    root = tmp_path / "data"
    with pytest.raises(ValueError, match="lacks matching trusted cash_dividend"):
        requirement_sync.sync_requirements(root, [requirement()], source,
                                          collected_at=COLLECTED, transport=FactorTransport())
    assert not (root / "current").exists()


def test_same_vendor_endpoint_selection_retains_both_raw_responses(tmp_path):
    source = archive_input(tmp_path / "incoming")
    rejected = b'{"code":0,"data":{}}'

    class FailoverTransport(ArchivedTransport):
        def __call__(self, url, params, referer, *, timeout=20):
            if url.startswith("https://web.ifzq.gtimg.cn/"):
                self.calls.append((url, params))
                return rejected
            return super().__call__(url, params, referer, timeout=timeout)

    transport, root = FailoverTransport(), tmp_path / "data"
    result = requirement_sync.sync_requirements(root, [requirement()], source,
                                              collected_at=COLLECTED, transport=transport)
    receipts = [row for row in provider_build.provider_acquisitions(root, result["build_id"])
                if row["kind"] == "provider_selection"]
    assert len(receipts) == 10
    assert {row["provider"] for row in receipts} == {"tencent-day-v1"}
    for receipt in receipts:
        raw = (root / receipt["archive_path"]).read_bytes()
        if receipt["outcome"] == "rejected":
            assert raw == rejected
        else:
            symbol = receipt["params"]["param"].split(",")[0]
            assert json.loads(raw)["data"][symbol]["day"][0][0] == DAYS[0]


def test_main_board_snapshot_preserved_but_shadow_remains_etf_only(tmp_path):
    incoming = tmp_path / "incoming"
    add, query, manifest = stock_request(incoming, list(DAYS))
    manifest["data_kind"] = "real"
    add("listing", "security_profile", "exchange-records-v1", {
        "board": "main_board", "listing_date": "2003-01-02", "listing_type": "ipo",
    }, query)
    add("status", "trading_status", "exchange-records-v1", {"records": [
        {"date": day, "status": "trading", "risk_warning": False,
         "price_reference": 10, "previous_close": 10} for day in DAYS
    ]}, query)
    source = write_json(incoming / "sync.json", manifest)
    root = tmp_path / "data"
    requirement_sync.sync_requirements(
        root, [requirement(("600001",), market="cn_a_share_main_board")], source,
        collected_at=COLLECTED, transport=ArchivedTransport(),
    )
    snapshot = tmp_path / "snapshot.json"
    legacy_v1.export_snapshot(root, snapshot)
    assert {row["symbol"] for row in json.loads(snapshot.read_bytes())["raw_bars"]} == {"600001"}
    with pytest.raises(ValueError, match="cn_etf"):
        legacy_v1.export_shadow_feed(root, tmp_path / "shadow.json", DAYS[2])


def test_rebuild_requires_the_v2_acquisition_record(tmp_path):
    source, root = archive_input(tmp_path / "incoming"), tmp_path / "data"
    result = requirement_sync.sync_requirements(root, [requirement()], source, collected_at=COLLECTED,
                                                transport=ArchivedTransport())
    (root / "provider_builds" / f"{result['build_id']}.json").unlink()
    with pytest.raises(ValueError, match="provider acquisition archive"):
        provider_build.rebuild_provider_build(root, tmp_path / "replay", result["build_id"])
    assert not (tmp_path / "replay" / "current").exists()
