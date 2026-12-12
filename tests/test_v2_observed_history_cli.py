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


@pytest.mark.parametrize("outcome", ["suspected_truncation", "failed"])
def test_observed_segments_resume_without_discarding_later_or_other_symbols(observed_workspace, outcome):
    workspace, provider = observed_workspace
    original_bars = provider.market.bars
    original_factor = provider.market.factor_response
    early, early_end = "2024-11-11", "2026-10-11"
    recovered = "2026-10-09"
    later = "2026-12-01T18:00:00+08:00"
    broken = True

    def bars(symbol, start, end):
        if (symbol, start, end) == ("600015", early, early_end):
            day = FIRST if broken and outcome == "suspected_truncation" else recovered
            return [[day, "2.000", "2.000", "2.002", "1.998", "1000"]]
        return original_bars(symbol, start, end)

    provider.market.bars = bars
    provider.market.factor_response = lambda code, kind: (
        b'var sh600015hfq={"total":1,"data":[{"d":"1900-01-01","f":"2"}]};'
        if code == "sh600015" else original_factor(code, kind)
    )
    if outcome == "failed":
        provider.failing_windows.add(("600015", early, early_end))
    args = ("--strategy", "etf_daily", "--date-axis", "observed_union", "--start", early, "--end", END)
    first = module_cli(DATA, "sync", *args, "--collected-at", COLLECTED, cwd=workspace, env=provider.env())
    assert first.returncode == 3, first.stdout
    report = json.loads(first.stdout)
    assert "build_id" not in report and set(report["symbols"]) == set(SYMBOLS)
    assert [(r["start"], r["end"], r["outcome"]) for r in report["symbols"]["600015"]["windows"]] == [
        (early, early_end, outcome), (FIRST, END, "success"),
    ]
    assert report["failures"][0]["outcome"] == outcome
    assert report["symbols"]["000066"]["windows"][0]["outcome"] == "empty"
    broken = False
    provider.failing_windows.clear()
    provider.calls.clear()
    provider.requests = 0
    second = module_cli(DATA, "sync", *args, "--collected-at", later, cwd=workspace, env=provider.env())
    assert second.returncode == 0, second.stdout
    assert provider.calls == [("600015", early, early_end)]
    assert provider.requests == 1
    build_id = json.loads(second.stdout)["build_id"]
    build = workspace / "PrajnaData" / "market_data" / "observed_history" / "builds" / build_id
    rows = [json.loads(s) for s in pq.read_table(build / "raw_bars.parquet")["row_json"].to_pylist()]
    old = next(r for r in rows if r["symbol"] == "600015" and r["date"] == "2026-10-15")
    late = next(r for r in rows if r["symbol"] == "600015" and r["date"] == recovered)
    assert (old["availability_basis"], old["available_at"]) == ("assumed_initial_settlement", "2026-10-15T15:00:00+08:00")
    assert (late["availability_basis"], late["available_at"]) == ("observed_at_collection", later)
    adjusted = [json.loads(s) for s in pq.read_table(build / "derived.parquet")["row_json"].to_pylist()]
    late_mark = next(r for r in adjusted if r["symbol"] == "600015" and r["date"] == recovered)
    assert (late_mark["adjusted_close"], late_mark["available_at"]) == (4.0, later)


def test_observed_archive_reuses_across_strategies_extends_and_rebuilds_old_bytes(observed_workspace):
    workspace, provider = observed_workspace
    later = "2026-12-02T18:00:00+08:00"
    added = "2026-10-21"
    observed = ("--date-axis", "observed_union", "--start", FIRST)
    selected = ("--strategy", "etf_daily", *observed)
    first = module_cli(DATA, "sync", *selected, "--end", END, "--collected-at", COLLECTED,
                       cwd=workspace, env=provider.env())
    assert first.returncode == 0, first.stdout
    old_id = json.loads(first.stdout)["build_id"]
    paths = workspace / "PrajnaData" / "market_data" / "observed_history" / "builds"
    old = {p.name: p.read_bytes() for p in (paths / old_id).iterdir()}

    second = module_cli(DEFINE, "--strategies-root", workspace / "PrajnaStrategies", "--pool", *SYMBOLS,
                        "--frequency", "1d", "--strategy-id", "other_basket", "--confirm", cwd=workspace)
    assert second.returncode == 0, second.stdout
    provider.requests = 0
    cached = module_cli(DATA, "sync", "--strategy", "other_basket", *observed, "--end", END,
                        "--collected-at", later, cwd=workspace, env=provider.env())
    assert cached.returncode == 0, cached.stdout
    assert json.loads(cached.stdout)["build_id"] == old_id
    assert provider.requests == 0

    original_bars, original_factor = provider.market.bars, provider.market.factor_response

    def extended_bars(symbol, start, end):
        if start <= added <= end:
            return [[added, "2.000", "2.000", "2.002", "1.998", "1000"]]
        return original_bars(symbol, start, end)

    def revised_factor(code, kind):
        if code == "sh600015":
            return b'var sh600015hfq={"total":1,"data":[{"d":"2026-10-15","f":"3"}]};'
        return original_factor(code, kind)

    provider.market.bars = extended_bars
    provider.market.factor_response = revised_factor
    provider.calls.clear()
    extended = module_cli(DATA, "sync", *selected, "--end", added, "--collected-at", later,
                          cwd=workspace, env=provider.env())
    assert extended.returncode == 0, extended.stdout
    assert provider.calls == [(symbol, added, added) for symbol in SYMBOLS]
    new_id = json.loads(extended.stdout)["build_id"]
    assert new_id != old_id
    price_rows = [json.loads(s) for s in pq.read_table(paths / new_id / "derived.parquet")["row_json"].to_pylist()]
    revised = next(row for row in price_rows if row["symbol"] == "600015" and row["date"] == "2026-10-15")
    assert revised["adjusted_close"] == pytest.approx(6.003)
    assert revised["available_at"] == later
    assert revised["role"] == "retrospective_valuation_only"
    assert {p.name: p.read_bytes() for p in (paths / old_id).iterdir()} == old

    provider.requests = 0
    replay_root = workspace / "replay"
    rebuilt = module_cli(DATA, "rebuild", "--build", old_id, "--replay-data-root", replay_root,
                         cwd=workspace, env=provider.env())
    assert rebuilt.returncode == 0, rebuilt.stdout
    report = json.loads(rebuilt.stdout)
    assert (report["status"], report["scope"], report["source_scope"], report["build_id"]) == (
        "reproduced", "replay", "observed", old_id,
    )
    copied = replay_root / "market_data" / "observed_history" / "builds" / old_id
    assert {p.name: p.read_bytes() for p in copied.iterdir()} == old
    assert provider.requests == 0
