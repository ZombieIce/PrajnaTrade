"""Forward outcomes on caller-declared synthetic Discovery sessions only."""

import json

import pytest
from cli_helpers import repo_root


@pytest.fixture
def sample():
    return json.loads((repo_root() / "examples/factor-labels-synthetic.json").read_text())


def labels(factor, sample, *, code=0, **settings):
    return factor("labels", "--request", json.dumps({**sample, **settings}), code=code)


def rows(report, path, horizon=1):
    return [r for r in report["rows"] if r["path"] == path and r["horizon"] == horizon]


def test_default_comparison_clips_each_horizon_and_each_endpoint_independently(factor, sample):
    report = labels(factor, sample)
    assert report["scope"] == report["data_kind"] == "synthetic"
    assert report["purpose"] == "label" and report["decision_input"] is False
    assert report["horizons"] == [1, 3, 5, 10, 20, 60]
    first, second = rows(report, "next_open_open")
    assert first["decision_at"] == sample["decisions"][0]
    assert (first["entry_at"], first["exit_at"]) == ("2026-03-31T01:30:00Z", "2026-04-01T01:30:00Z")
    assert first["kind"] == "executable_proxy"
    assert first["returns"]["raw"] == {"value": .5, "reason": None, "mature_at": "2026-04-01T09:30:00+08:00"}
    assert second["returns"]["raw"]["value"] == pytest.approx(-.2)
    stats = rows(report, "close_close")
    assert [r["returns"]["raw"]["value"] for r in stats] == [.5, 0, .5]
    assert stats[0]["kind"] == "statistical"
    assert len(rows(report, "close_close", 3)) == 1
    assert not rows(report, "next_open_open", 3)
    assert not rows(report, "close_close", 5)


def test_custom_clocks_use_calendar_not_quote_offsets_or_an_incomplete_last_period(factor, sample):
    assert labels(factor, sample, horizons="quick")["horizons"] == [1, 5, 20]
    assert labels(factor, sample, horizons="long")["horizons"] == [20, 60, 120, 250]
    report = labels(factor, sample, horizons=[2, "month", "quarter", "rebalance"],
                    rebalance_dates=["2026-04-01"], paths=["next_open_open", "next_open_close", "close_close"])
    [two] = rows(report, "next_open_open", 2)
    assert two["returns"]["raw"]["value"] == pytest.approx(.2)
    for period in ("month", "quarter"):
        [first] = rows(report, "next_open_open", period)
        assert first["returns"]["raw"]["value"] == .5
        [intraday] = rows(report, "next_open_close", period)
        assert intraday["kind"] == "statistical"
        assert intraday["exit_at"] == "2026-03-31T07:00:00Z"
        assert intraday["returns"]["raw"]["value"] == pytest.approx(.2)
        assert len(rows(report, "close_close", period)) == 1
    a, b = rows(report, "next_open_open", "rebalance")
    assert a["exit_at"] == b["exit_at"] == "2026-04-02T01:30:00Z"
    assert a["entry_at"] != b["entry_at"]
    assert report["clipped"][0] == {"path": "next_open_open", "horizon": 2, "count": 3}
    for invalid in ([0], [True], [1, 1], [1.5], [], ["rebalance"], "all", None):
        assert labels(factor, sample, horizons=invalid, code=2)["status"] == "blocked"


def test_rejects_unscoped_inputs_and_label_reuse_at_the_public_seams(factor, sample):
    report = labels(factor, sample)
    assert report["discovery_end"] == "2026-04-02"
    last = sample["opens"][0]["observations"][-1]
    for bad in (
        {"scope": "real"}, {"purpose": "decision"}, {"validation": []}, {"decision_input": True},
        {"discovery_end": "2026-04-01"}, {"discovery_end": "2026-04-03"},
        {"decisions": ["2026-04-02T14:59:59+08:00"]}, {"decisions": []},
        {"opens": [{**sample["opens"][0], "asset": "other"}]},
        {"opens": [{**sample["opens"][0], "field": "open"}]},
        {"opens": [{**sample["opens"][0], "observations": [
            {**last, "economic_at": "2026-04-03T01:30:00Z", "available_at": "2026-04-03T01:30:00Z"},
        ]}]},
        {"opens": [{**sample["opens"][0], "observations": [
            {**last, "economic_at": "2026-04-02T07:00:00Z", "available_at": "2026-04-02T07:00:00Z"},
        ]}]},
        {"open_status": {"E": ["tradable"]}}, {"paths": ["decision"]}, {"metrics": ["raw", "raw"]},
    ):
        assert labels(factor, sample, code=2, **bad)["status"] == "blocked"
    assert factor("align", "--sample", json.dumps(report), "--mode", "union", code=2)["status"] == "blocked"
    assert factor("expression", "--scope", "builtin", "--factor", "returns",
                  "--sample", json.dumps(report), code=2)["status"] == "blocked"


def test_absent_and_ineligible_open_endpoints_never_slide_or_become_zero(factor, sample):
    report = labels(factor, sample, horizons=[1])
    for state in ("suspended", "unknown", "buy_blocked", "sell_blocked"):
        blocked = labels(factor, sample, horizons=[1], open_status={"E": ["unknown", "tradable", state, "tradable"]})
        assert rows(report, "close_close") == rows(blocked, "close_close")
        a, b = rows(blocked, "next_open_open")
        if state != "buy_blocked":
            assert a["returns"]["raw"] == {"value": None, "mature_at": None, "reason": "exit:" + state}
        else:
            assert a == rows(report, "next_open_open")[0]
        if state != "sell_blocked":
            assert b["returns"]["raw"]["reason"] == "entry:" + state
    missing = sample["opens"][0]["observations"].pop(1)
    gap = labels(factor, sample, horizons=[1, 2])
    assert [r["returns"]["raw"]["reason"] for r in rows(gap, "next_open_open")] == [
        "exit:no_visible_observation", "entry:no_visible_observation",
    ]
    assert rows(gap, "next_open_open", 2)[0]["returns"]["raw"]["value"] == pytest.approx(.2)
    missing["available_at"] = "2026-04-03T01:30:00Z"
    sample["opens"][0]["observations"].append(missing)
    assert labels(factor, sample, horizons=[1, 2]) == gap


def test_log_cost_and_risk_have_explicit_bases_and_do_not_fit_on_forward_prices(factor, sample):
    settings = dict(horizons=[1], metrics=["raw", "net", "log", "risk_adjusted"],
                    transaction_cost_bps=100, slippage_bps=0, risk_days=2)
    report = labels(factor, sample, **settings)
    assert report["policy"]["transaction_cost_bps"] == 100 and report["policy"]["slippage_bps"] == 0
    first = rows(report, "next_open_open")[0]["returns"]
    assert first["log"]["value"] == pytest.approx(.4054651081081644)
    assert first["net"]["value"] == pytest.approx(14.85 / 10.10 - 1)
    assert first["risk_adjusted"]["reason"] == "risk_warmup"
    # Population volatility of +50%, 0 is 25%; forward +50% / 25% = 2.
    last = rows(report, "close_close")[-1]["returns"]
    assert last["risk_adjusted"]["value"] == 2
    sample["closes"][0]["observations"][-1]["raw"] = 24
    report = labels(factor, sample, **{**settings, "transaction_cost_bps": 0})
    last = rows(report, "close_close")[-1]["returns"]
    assert last["risk_adjusted"]["value"] == 4
    assert last["net"] == last["raw"]
    for invalid in ({"transaction_cost_bps": -1}, {"slippage_bps": 10_000}, {"risk_days": True}):
        assert labels(factor, sample, code=2, **{**settings, **invalid})["status"] == "blocked"


def test_total_return_needs_both_visible_cumulative_packets_and_excess_needs_same_path(factor, sample):
    for name, field in (("opens", "open"), ("closes", "close")):
        observations = [{**tick, "raw": 10} for tick in sample[name][0]["observations"]]
        sample[name].append({"asset": "B", "field": field, "observations": observations})
    sample["open_status"]["B"] = ["tradable"] * 4
    sample["opens"][1]["observations"][1].update(raw=11, available_at="2026-04-01T02:00:00Z")
    ticks = sample["opens"][0]["observations"]
    for tick, growth in zip(ticks, [.25, 1, .50], strict=True):
        tick["total_return"] = {
            "effective_at": tick["economic_at"], "available_at": tick["available_at"], "value": growth,
        }
    ticks[1]["total_return"]["available_at"] = "2026-04-01T02:30:00Z"
    settings = dict(horizons=[1], benchmark="B", metrics=["raw", "total_return", "excess"],
                    total_return_base="2026-03-01")
    report = labels(factor, sample, **settings)
    first = rows(report, "next_open_open")[0]["returns"]
    assert first["raw"]["value"] == .5
    assert first["total_return"]["value"] == pytest.approx(.6)  # 2 / 1.25 - 1
    assert first["total_return"]["mature_at"] == "2026-04-01T10:30:00+08:00"
    assert first["excess"]["value"] == pytest.approx(.4)
    assert first["excess"]["mature_at"] == "2026-04-01T10:00:00+08:00"
    assert rows(report, "close_close")[0]["returns"]["total_return"]["reason"] == "entry:missing_basis_evidence"
    ticks[1]["total_return"]["effective_at"] = "2026-04-02T02:00:00Z"
    sample["open_status"]["B"][2] = "sell_blocked"
    updated = rows(labels(factor, sample, **settings), "next_open_open")[0]["returns"]
    assert updated["total_return"]["reason"] == "exit:missing_basis_evidence"
    assert updated["excess"]["reason"] == "benchmark:exit:sell_blocked"
    assert updated["raw"] == first["raw"]
    for bad in ({"benchmark": "C"}, {"total_return_base": "2026-04-01"}, {"total_return_base": None}):
        assert labels(factor, sample, code=2, **{**settings, **bad})["status"] == "blocked"


def test_intraday_outcome_matures_only_after_both_inputs_even_if_the_open_was_delayed(factor, sample):
    tick = sample["opens"][0]["observations"][0]
    tick["available_at"] = "2026-03-31T07:30:00Z"
    paths = ["next_open_close"]
    report = labels(factor, sample, horizons=[1], paths=paths)
    outcome = rows(report, "next_open_close")[0]["returns"]["raw"]
    assert outcome["mature_at"] == "2026-03-31T15:30:00+08:00"
    tick["available_at"] = "2026-03-31T07:31:01Z"
    late = rows(labels(factor, sample, horizons=[1], paths=paths), "next_open_close")[0]
    assert late["returns"]["raw"]["reason"] == "entry:no_visible_observation"
    assert late["entry_at"] is None


def test_label_preview_replays_offline_and_reports_visible_basis_without_an_execution_claim(tmp_path, sample):
    from cli_helpers import module_cli, offline_env

    sample["opens"][0]["observations"][-1]["raw"] = 0
    sample["horizons"] = [1]
    run = module_cli("prajna_core.factor", "labels", "--request", json.dumps(sample),
                     cwd=tmp_path, env=offline_env(tmp_path))
    assert run.returncode == 0, run.stderr
    report = json.loads(run.stdout)
    a, b = rows(report, "next_open_open")
    assert report["price_fields"]["E"] == {"opens": "etf_open", "closes": "etf_close"}
    assert (a["entry_raw"], a["exit_raw"]) == (10, 15)
    assert b["returns"]["raw"]["reason"] == "exit:nonpositive_price"
    assert report["decision_input"] is False
    assert "orders" not in report and "fills" not in report
