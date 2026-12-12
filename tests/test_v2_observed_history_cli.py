"""Observed mixed-history acquisition through the public operator CLI, offline."""

import json

import pyarrow.parquet as pq
import pytest
import yaml
from cli_helpers import module_cli
from test_v2_auto_history_cli import COLLECTED, DATA, DEFINE, LoopbackProvider, Market

SYMBOLS = ("513300", "600015", "000066")
FIRST, END = "2026-10-12", "2026-10-20"
OBSERVATIONS = {
    "513300": ["2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15", "2026-10-19", "2026-10-20"],
    "600015": ["2026-10-13", "2026-10-15", "2026-10-16", "2026-10-19"],
    "000066": ["2026-10-14", "2026-10-15", "2026-10-16", "2026-10-19", "2026-10-20"],
}


class MixedMarket(Market):
    def sessions(self, symbol):
        return OBSERVATIONS[symbol]

    def factor_response(self, code, kind):
        if code == "sh513300":
            return super().factor_response(code, kind)
        row = {"d": "2026-10-15", "f": "2"} if code == "sh600015" else {"d": "1900-01-01", "f": "1"}
        return f"var {code}{kind}={json.dumps({'total': 1, 'data': [row]})};".encode()


@pytest.fixture
def observed_workspace(tmp_path):
    (tmp_path / "PrajnaStrategies").mkdir()
    (tmp_path / "PrajnaData").mkdir()
    defined = module_cli(DEFINE, "--strategies-root", tmp_path / "PrajnaStrategies", "--pool", *SYMBOLS,
                         "--frequency", "1d", "--confirm", cwd=tmp_path)
    assert defined.returncode == 0, defined.stderr
    provider = LoopbackProvider(MixedMarket(SYMBOLS))
    try:
        yield tmp_path, provider
    finally:
        provider.close()


def test_mixed_basket_build_uses_observations_not_an_exchange_calendar(observed_workspace):
    workspace, provider = observed_workspace
    result = module_cli(DATA, "sync", "--strategy", "etf_daily", "--date-axis", "observed_union",
                        "--start", FIRST, "--end", END, "--collected-at", COLLECTED,
                        cwd=workspace, env=provider.env())
    assert result.returncode == 0, (result.stdout, result.stderr)
    report = json.loads(result.stdout)
    assert (report["status"], report["scope"], report["data_kind"]) == ("observed_ready", "observed", "synthetic")
    assert report["query_interval"] == {"start": FIRST, "end": END}
    assert report["common_interval"] == {"start": "2026-10-14", "end": "2026-10-19", "sessions": 4}
    assert report["nav_start"] == "2026-10-15"
    assert report["date_axis"] == "observed_union"
    assert report["limits"] == ["all_symbols_missing_same_day_is_undetectable"]
    assert report["symbols"]["000066"]["security_type"] == "stock"
    assert report["symbols"]["000066"]["exchange"] == "SZSE"
    assert report["symbols"]["600015"]["history"] == {"start": "2026-10-13", "end": "2026-10-19", "sessions": 4}
    assert provider.calls == [(s, FIRST, END) for s in SYMBOLS]
    build = workspace / "PrajnaData" / "market_data" / "observed_history" / "builds" / report["build_id"]
    receipt = json.loads((build / "manifest.json").read_bytes())
    assert receipt["scope"] == "observed"
    assert receipt["snapshot"]["date_axis"] == "observed_union"
    assert receipt["snapshot"]["calendar"] == ["2026-10-14", "2026-10-15", "2026-10-16", "2026-10-19"]
    assert len(receipt["build"]["authority_raw"]) == 0
    rows = [json.loads(s) for s in pq.read_table(build / "raw_bars.parquet")["row_json"].to_pylist()]
    assert len(rows) == sum(map(len, OBSERVATIONS.values()))
    stock = next(r for r in rows if r["symbol"] == "600015" and r["date"] == "2026-10-15")
    assert (stock["close"], stock["trading_status"], stock["price_basis"]) == (2.001, "unknown", "unadjusted")
    adjusted = [json.loads(s) for s in pq.read_table(build / "derived.parquet")["row_json"].to_pylist()]
    stock_mark = next(r for r in adjusted if r["symbol"] == "600015" and r["date"] == "2026-10-15")
    assert stock_mark["adjusted_close"] == 4.002
    assert stock_mark["available_at"] == COLLECTED
    assert stock_mark["role"] == "retrospective_valuation_only"
    assert report["development"] == {"start": "2026-10-15", "end": "2026-10-16", "sessions": 2}
    projection = workspace / "PrajnaData" / "dev_snapshots" / report["dev_snapshot_id"]
    safe = json.loads((projection / "projection.json").read_bytes())
    assert safe["dev_calendar"] == ["2026-10-15", "2026-10-16"]
    assert safe["quality_metadata"]["date_axis"] == "observed_union"
    assert safe["quality_metadata"]["formal_validation_eligible"] is False
    visible = pq.read_table(projection / "bars.parquet").to_pylist()
    assert len(visible) == 5
    assert "2026-10-19" not in json.dumps(safe)
    assert report["build_id"] not in json.dumps(safe)
    assert all("price_sha256" not in row for row in visible)


def test_saved_observed_choice_previews_bounded_search_without_contacting_sources(observed_workspace):
    workspace, provider = observed_workspace
    manifest = workspace / "PrajnaStrategies" / "etf_daily" / "manifest.yaml"
    config = yaml.safe_load(manifest.read_text())
    config["data_requirements"][0]["date_axis"] = "observed_union"
    manifest.write_text(yaml.safe_dump(config))
    preview = module_cli(DATA, "plan", "--strategy", "etf_daily", "--collected-at", COLLECTED,
                         cwd=workspace, env=provider.env())
    assert preview.returncode == 0, (preview.stdout, preview.stderr)
    report = json.loads(preview.stdout)
    assert report["query_interval"] == {"start": "1990-01-01", "end": "2026-11-30"}
    assert report["query_basis"] == "provider_probe"
    assert report["query_is_coverage_evidence"] is False
    assert report["common_interval"] is None
    assert report["nav_start"] is None
    assert provider.requests == 0
    assert list((workspace / "PrajnaData").iterdir()) == []


def test_missing_adjustment_retains_raw_archive_without_publishing_a_build(observed_workspace):
    workspace, provider = observed_workspace
    factor_response = provider.market.factor_response
    provider.market.factor_response = lambda code, kind: (
        b'var sz000066hfq={"total":0,"data":[]};' if code == "sz000066" else factor_response(code, kind)
    )
    result = module_cli(DATA, "sync", "--strategy", "etf_daily", "--date-axis", "observed_union",
                        "--start", FIRST, "--end", END, "--collected-at", COLLECTED,
                        cwd=workspace, env=provider.env())
    assert result.returncode == 3, (result.stdout, result.stderr)
    report = json.loads(result.stdout)
    assert report["symbols"]["000066"]["history"] == {"start": "2026-10-14", "end": "2026-10-20", "sessions": 5}
    assert report["symbols"]["000066"]["adjustment"] == "missing"
    assert report["nav_start"] is None and "build_id" not in report
    market_data = workspace / "PrajnaData" / "market_data"
    archived = [json.loads(path.read_bytes()) for path in (market_data / "acquisitions").glob("*.json")]
    assert any(r["kind"] == "observed_prices" and r["request"]["symbol"] == "000066" for r in archived)
