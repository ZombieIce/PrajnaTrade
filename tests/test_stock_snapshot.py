import pytest
from test_snapshot_cli import _fixture  # noqa: PLC2701

from prajnatrade.snapshot import _hash, _prepare  # noqa: PLC2701


def test_synthetic_stock_pool_is_sealed_and_content_addressed() -> None:
    payload = _fixture()
    symbols = ("600001", "000001")
    mapping = dict(zip(("511260", "518880"), symbols, strict=True))
    payload["stock_pool"] = {
        "version": "synthetic-stocks-v1",
        "securities": [
            {"symbol": symbols[0], "exchange": "SSE", "lot_size": 100},
            {"symbol": symbols[1], "exchange": "SZSE", "lot_size": 100},
        ],
        "execution_policy": "actual-open-lot-v1",
    }
    payload["raw_price_basis"] = "unadjusted"
    payload["symbol_coverage"] = {
        mapping[symbol]: interval for symbol, interval in payload["symbol_coverage"].items()
        if symbol in mapping
    }
    for kind in ("raw_bars", "derived"):
        payload[kind] = [
            {**row, "symbol": mapping[row["symbol"]]}
            for row in payload[kind] if row["symbol"] in mapping
        ]
    manifest, _ = _prepare(payload)
    first = _hash(manifest)
    assert _hash(_prepare(payload)[0]) == first
    assert manifest["symbols"] == sorted(symbols)
    assert manifest["stock_pool"] == payload["stock_pool"]
    assert manifest["raw_price_basis"] == "unadjusted"
    assert set(manifest["coverage"]) == set(symbols)
    payload["raw_bars"][0]["symbol"] = "600999"
    with pytest.raises(ValueError, match="600999.*outside the pool"):
        _prepare(payload)
    payload["raw_bars"][0]["symbol"] = symbols[0]
    payload["stock_pool"]["version"] = "synthetic-stocks-v2"
    assert _hash(_prepare(payload)[0]) != first
    payload["raw_price_basis"] = "adjusted"
    with pytest.raises(ValueError, match="unadjusted"):
        _prepare(payload)


def test_legacy_etf_snapshot_fingerprint_is_unchanged() -> None:
    manifest, _ = _prepare(_fixture())
    assert _hash(manifest) == "f8946afab7ab9f17d396830619941433d39b03105833d64e7d917aef2299d3b6"
