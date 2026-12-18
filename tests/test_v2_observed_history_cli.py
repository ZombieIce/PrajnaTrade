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
    result = module_cli(DATA, "sync", "--strategy", "etf_daily",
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
    assert report["display_labels"]["development"] == "Discovery 数据"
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
    extended = module_cli(DATA, "sync", *selected, "--new-cycle", "--end", added, "--collected-at", later,
                          cwd=workspace, env=provider.env())
    assert extended.returncode == 0, extended.stdout
    assert provider.calls == [(symbol, added, added) for symbol in SYMBOLS]
    updated = json.loads(extended.stdout)
    new_id = updated["build_id"]
    change, = updated["revisions"]
    assert (change["source"], change["symbol"], change["changed_dates"]) == ("sina", "600015", ["2026-10-15"])
    assert (change["previous_collected_at"], change["collected_at"]) == (COLLECTED, later)
    history = module_cli(DATA, "progress", "--task", updated["task_id"], cwd=workspace, env=provider.env())
    assert json.loads(history.stdout)["revisions"] == [change]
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


_FIRST_FACTOR_GATE = """
from pathlib import Path
from time import monotonic, sleep

from prajna_core.data.acquisition_progress import AcquisitionTask

original_begin = AcquisitionTask.begin
gate = Path(__file__).parent

def gated_begin(self, symbol, source, bounds, retry=0):
    original_begin(self, symbol, source, bounds, retry)
    if (symbol, source) == ("513300", "sina"):
        # The current task item is durable but no provider socket is open.
        (gate / "ready").touch(exist_ok=False)
        until = monotonic() + 45
        while not (gate / "release").exists():
            if monotonic() >= until:
                raise AssertionError("Observed cancellation test did not release the factor gate")
            sleep(0.01)

AcquisitionTask.begin = gated_begin
"""


def test_cancel_observed_sync_and_resume_verified_windows_in_another_session(observed_workspace):
    from concurrent.futures import ThreadPoolExecutor
    from os import pathsep
    from time import monotonic, sleep

    workspace, provider = observed_workspace
    gate = workspace / "cancel-window"
    gate.mkdir()
    (gate / "sitecustomize.py").write_text(_FIRST_FACTOR_GATE, encoding="utf-8")
    kwargs = {"cwd": workspace, "env": provider.env()}
    sync_env = {**kwargs["env"], "PYTHONPATH": pathsep.join((kwargs["env"]["PYTHONPATH"], str(gate)))}
    args = ("--strategy", "etf_daily", "--date-axis", "observed_union", "--start", FIRST, "--end", END)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(module_cli, DATA, "sync", *args, "--collected-at", COLLECTED,
                            cwd=workspace, env=sync_env)
        try:
            until = monotonic() + 15
            while not (gate / "ready").exists():
                if first.done():
                    failed = first.result()
                    pytest.fail(f"Acquisition exited before the factor gate: {failed.stdout or failed.stderr}")
                assert monotonic() < until, "Acquisition did not reach the first factor gate"
                sleep(0.01)
            active = module_cli(DATA, "progress", **kwargs)
            assert active.returncode == 0, active.stderr
            task, = json.loads(active.stdout)["tasks"]
            assert (task["state"], task["strategy_id"], task["data_kind"]) == ("running", "etf_daily", "synthetic")
            task_id = task["task_id"]
            detail = json.loads(module_cli(DATA, "progress", "--task", task_id, **kwargs).stdout)
            assert detail["current"] == {
                "symbol": "513300", "source": "sina", "start": FIRST, "end": END, "retry": 0,
            }
            saved, = detail["saved"]
            assert (saved["symbol"], saved["source"], saved["start"], saved["end"], saved["rows"]) == (
                "513300", "tencent", FIRST, END, 6,
            )
            cancel = module_cli(DATA, "cancel", "--task", task_id, **kwargs)
            assert cancel.returncode == 0, cancel.stderr
            assert json.loads(cancel.stdout)["status"] == "cancel_requested"
            assert provider.requests == 1  # Only the first Tencent window; Sina remains gated.
        finally:
            (gate / "release").touch()
        interrupted = first.result()
    assert interrupted.returncode == 3 and provider.requests == 2
    receipt = json.loads(interrupted.stdout)
    assert receipt["status"] == "cancelled" and "build_id" not in receipt
    assert receipt["task_id"] == task_id
    provider.calls.clear()
    provider.requests = 0
    resumed = module_cli(DATA, "sync", "--strategy", "etf_daily", "--resume", task_id,
                         "--collected-at", COLLECTED, **kwargs)
    assert resumed.returncode == 0, resumed.stdout
    assert provider.calls == [(s, FIRST, END) for s in SYMBOLS[1:]] and provider.requests == 4
    report = json.loads(resumed.stdout)
    assert report["status"] == "observed_ready"
    assert report["task_id"] != task_id
    history = json.loads(module_cli(DATA, "progress", **kwargs).stdout)["tasks"]
    assert {t["state"]: t["saved_count"] for t in history} == {"cancelled": 2, "observed_ready": 6}
    assert history[0]["resumed_from"] == task_id


def test_progress_counts_repeated_price_and_factor_failures_without_repeating_successes(observed_workspace):
    workspace, provider = observed_workspace
    args = ("--strategy", "etf_daily", "--date-axis", "observed_union", "--start", FIRST, "--end", END)
    kwargs = {"cwd": workspace, "env": provider.env()}
    original = provider.market.factor_response
    provider.market.factor_response = lambda code, kind: b"broken" if code == "sz000066" else original(code, kind)
    provider.failing.add("600015")
    for retry in (0, 1):
        result = module_cli(DATA, "sync", *args, "--collected-at", COLLECTED, **kwargs)
        assert result.returncode == 3, result.stdout
        task = json.loads(result.stdout)["task_id"]
        detail = json.loads(module_cli(DATA, "progress", "--task", task, **kwargs).stdout)
        assert detail["state"] == "retryable_failure" and detail["saved_count"] == 3
        assert [(r["symbol"], r["source"], r["retry"]) for r in detail["failed"]] == [
            ("600015", "tencent", retry), ("000066", "sina", retry),
        ]
    provider.failing.clear()
    provider.market.factor_response = original
    provider.requests = 0
    later = "2026-12-02T18:00:00+08:00"
    recovery = module_cli(DATA, "sync", *args, "--collected-at", later, **kwargs)
    assert provider.requests == 3
    task = json.loads(recovery.stdout)["task_id"]
    detail = json.loads(module_cli(DATA, "progress", "--task", task, **kwargs).stdout)
    assert [(r["symbol"], r["source"], r["retry"], r["collected_at"]) for r in detail["saved"] if r["retry"]] == [
        ("600015", "tencent", 2, later), ("000066", "sina", 2, later),
    ]


def test_explicit_bounded_revision_preserves_original_and_labels_only_changed_rows_late(observed_workspace):
    workspace, provider = observed_workspace
    kwargs = {"cwd": workspace, "env": provider.env()}
    args = ("--strategy", "etf_daily", "--date-axis", "observed_union")
    full = (*args, "--start", FIRST, "--end", END)
    old = json.loads(module_cli(DATA, "sync", *full, "--collected-at", COLLECTED, **kwargs).stdout)
    builds = workspace / "PrajnaData" / "market_data" / "observed_history" / "builds"
    old_files = {p.name: p.read_bytes() for p in (builds / old["build_id"]).iterdir()}
    provider.calls.clear()
    corrected, later = "2026-10-15", "2026-12-03T18:00:00+08:00"
    provider.market.quotes["600015", corrected] = {"close": 2.002}
    revision = module_cli(DATA, "sync", *args, "--symbols", "600015", "--start", corrected, "--end", "2026-10-16",
                          "--refresh", "--collected-at", later, **kwargs)
    assert revision.returncode == 0, (revision.stdout, revision.stderr)
    report = json.loads(revision.stdout)
    assert report["request_scope"] == "shared_data_only" and "build_id" not in report
    assert provider.calls == [("600015", corrected, "2026-10-16")]
    change, = report["revisions"]
    assert (change["source"], change["symbol"], change["changed_dates"]) == ("tencent", "600015", [corrected])
    assert change["previous_sha256"] != change["sha256"] and change["collected_at"] == later
    provider.requests = 0
    retained = json.loads(module_cli(DATA, "sync", *full, "--collected-at", later, **kwargs).stdout)
    assert retained["build_id"] == old["build_id"] and retained["cycle_id"] == old["cycle_id"]
    assert retained["revisions"] == report["revisions"] and provider.requests == 0
    new = json.loads(module_cli(DATA, "sync", *full, "--new-cycle", "--collected-at", later, **kwargs).stdout)
    assert new["build_id"] != old["build_id"] and provider.requests == 0
    rows = pq.read_table(builds / new["build_id"] / "raw_bars.parquet").to_pylist()
    stock = {r["date"]: r for r in rows if r["symbol"] == "600015"}
    assert sorted(stock) == OBSERVATIONS["600015"]
    assert (stock[corrected]["close"], stock[corrected]["available_at"]) == (2.002, later)
    assert stock["2026-10-16"]["available_at"] == "2026-10-16T15:00:00+08:00"
    assert {p.name: p.read_bytes() for p in (builds / old["build_id"]).iterdir()} == old_files
    assert new["revisions"] == report["revisions"]
    for build in (old, new):
        replay = module_cli(DATA, "rebuild", "--build", build["build_id"], "--replay-data-root", workspace / "copy",
                            **kwargs)
        assert replay.returncode == 0, replay.stdout
    assert provider.requests == 0
