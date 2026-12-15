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


@pytest.fixture
def timed(sample):
    sample.update(fit_at="2026-04-01T15:31:00+08:00", horizons=[1, 3])
    sample["open_status"]["E"] = [
        {"value": status, "economic_at": day[:10] + "T09:30:00+08:00",
         "available_at": day[:10] + "T09:30:00+08:00"}
        for day, status in zip(sample["decisions"], sample["open_status"]["E"], strict=True)
    ]
    return sample


def test_timed_labels_require_both_open_states_but_not_for_statistical_controls(factor, timed):
    report = labels(factor, timed)
    feature_sample = {"scope": "synthetic", "decisions": timed["decisions"], "series": timed["closes"]}
    aligned = factor("align", "--sample", json.dumps(feature_sample), "--mode", "union", "--purpose", "decision")
    assert aligned["rows"][0]["cells"][0]["value"] == 8
    first = rows(report, "next_open_open")[0]
    assert (first["entry_raw"], first["exit_raw"]) == (10, 15)
    assert first["returns"]["raw"] == {
        "value": .5, "reason": None, "mature_at": "2026-04-01T09:30:00+08:00",
    }
    assert not rows(report, "next_open_open", 3)
    for index, side in ((1, "entry"), (2, "exit")):
        status = timed["open_status"]["E"][index]
        original = status["available_at"]
        status["available_at"] = "2026-04-01T07:31:01Z"
        early = labels(factor, timed)
        assert rows(early, "next_open_open")[0]["returns"]["raw"] == {
            "value": None, "reason": side + ":status_not_visible", "mature_at": None,
        }
        assert rows(early, "close_close") == rows(report, "close_close")
        later = labels(factor, timed, fit_at="2026-04-01T15:31:01+08:00")
        assert rows(later, "next_open_open")[0]["returns"]["raw"] == {
            "value": .5, "reason": None, "mature_at": "2026-04-01T15:31:01+08:00",
        }
        status["available_at"] = original


def test_fit_can_observe_delayed_exact_print_without_rewriting_decision_inputs(factor, timed):
    tick = timed["opens"][0]["observations"][1]
    tick["available_at"] = "2026-04-01T15:31:01+08:00"
    early = rows(labels(factor, timed), "next_open_open")
    assert early[0]["exit_at"] is early[0]["exit_raw"] is early[1]["exit_raw"] is None
    assert early[0]["returns"]["raw"]["reason"] == "exit:no_visible_observation"
    assert early[1]["returns"]["raw"]["value"] is None
    later = labels(factor, timed, fit_at=tick["available_at"])
    assert rows(later, "next_open_open")[0]["returns"]["raw"] == {
        "value": .5, "reason": None, "mature_at": tick["available_at"],
    }
    # The next session's price must not replace that print, even at a later fit.
    final = labels(factor, timed, fit_at="2026-04-08T09:00:00Z")
    assert rows(final, "next_open_open")[0]["exit_raw"] == 15
    sample = {"scope": "synthetic", "decisions": timed["decisions"], "series": timed["opens"]}
    aligned = factor("align", "--sample", json.dumps(sample), "--mode", "union", "--purpose", "decision")
    assert [row["session"] for row in aligned["rows"]] == ["2026-03-31", "2026-04-02"]
    tick["available_at"] = "2026-04-02T15:31:00.000001+08:00"
    clipped = labels(factor, timed, fit_at="2026-04-08T09:00:00Z")
    timed["opens"][0]["observations"].pop(1)
    missing = labels(factor, timed, fit_at="2026-04-08T09:00:00Z")
    assert rows(clipped, "next_open_open") == rows(missing, "next_open_open")
    assert rows(missing, "next_open_open")[0]["returns"]["raw"]["reason"] == "exit:no_visible_observation"


def test_late_dependency_delays_only_its_own_label_even_when_received_after_publication(factor, timed):
    from copy import deepcopy

    for side in ("opens", "closes"):
        peer = deepcopy(timed[side][0])
        peer["asset"] = "B"
        timed[side].append(peer)
    timed["open_status"]["B"] = deepcopy(timed["open_status"]["E"])
    timed.update(benchmark="B", metrics=["raw", "total_return", "excess"],
                 total_return_base="2026-03-01")
    entry, end, _ = timed["opens"][0]["observations"]
    for tick, value in ((entry, .25), (end, 1)):
        tick["total_return"] = {"value": value, "effective_at": tick["economic_at"],
                                "available_at": tick["available_at"]}
    peer_exit = timed["opens"][1]["observations"][1]
    peer_exit["raw"] = 11

    def returns(**options):
        return rows(labels(factor, timed, **options), "next_open_open")[0]["returns"]

    expected = returns()
    assert expected["raw"]["value"] == .5
    assert expected["total_return"]["value"] == pytest.approx(.6)
    assert expected["excess"]["value"] == pytest.approx(.4)
    late = "2026-04-01T15:31:01+08:00"
    for evidence, affected in (
        (peer_exit, {"excess"}),
        (timed["open_status"]["B"][2], {"excess"}),
        (end["total_return"], {"total_return"}),
        (entry, set(expected)),
        (timed["open_status"]["E"][2], set(expected)),
    ):
        for clock in ("available_at", "received_at"):
            original = evidence.copy()
            evidence[clock] = late
            early = returns()
            later = returns(fit_at=late)
            for key in affected:
                assert early[key]["value"] is early[key]["mature_at"] is None
                assert later[key] == {**expected[key], "mature_at": late}
            for key in expected.keys() - affected:
                assert early[key] == later[key] == expected[key]
            evidence.clear()
            evidence.update(original)
    end["total_return"]["effective_at"] = "2026-04-01T09:30:01+08:00"
    assert returns()["total_return"]["reason"] == "exit:missing_basis_evidence"


def test_late_risk_history_never_backdates_adjusted_label(factor, timed):
    timed.update(paths=["close_close"], metrics=["risk_adjusted", "raw"], risk_days=2,
                 fit_at="2026-04-02T15:30:59+08:00")
    tick = timed["closes"][0]["observations"][0]
    tick["received_at"] = timed["decisions"][-1]
    early = rows(labels(factor, timed), "close_close")[-1]["returns"]
    assert early["risk_adjusted"]["reason"] == "missing_risk_history"
    assert early["raw"]["value"] == .5
    final = rows(labels(factor, timed, fit_at=tick["received_at"]), "close_close")[-1]["returns"]
    assert final["raw"] == early["raw"]
    assert final["risk_adjusted"] == {"value": 2, "reason": None, "mature_at": tick["received_at"]}


def test_frozen_synthetic_clock_cannot_be_overridden_or_used_as_authority(factor, timed):
    from prajna_core.factor.labels import bounded_labels

    timed["fit_at"] = "2026-04-08T00:00:00Z"
    last = timed["open_status"]["E"][-1]
    last["available_at"] = "2026-04-02T15:31:01+08:00"
    report = labels(factor, timed)
    assert report["scope"] == report["data_kind"] == "synthetic"
    assert report["decision_input"] is False and report["purpose"] == "label"
    assert report["timing"] == {
        "fit_at": timed["fit_at"], "discovery_cutoff": timed["decisions"][-1],
        "authority": "synthetic_only",
    }
    assert rows(report, "next_open_open")[1]["returns"]["raw"]["reason"] == "exit:status_not_visible"
    assert factor("align", "--sample", json.dumps(report), "--mode", "union", code=2)["status"] == "blocked"
    assert factor("expression", "--scope", "builtin", "--factor", "returns",
                  "--sample", json.dumps(report), code=2)["status"] == "blocked"
    for spoof in ({"discovery_end": "2026-04-03"}, {"authority": "authorized"},
                  {"discovery_cutoff": "2026-04-03T15:31:00+08:00"}, {"purpose": "decision"}):
        assert labels(factor, timed, code=2, **spoof)["status"] == "blocked"

    fit = timed.pop("fit_at")
    frozen = tuple(timed["decisions"])
    assert bounded_labels(timed, discovery_decisions=frozen, fit_at=fit) == report
    # Swapping both calendar and end to a self-consistent forgery is still rejected.
    for spoof in ({"fit_at": fit}, {"decisions": [*frozen[:-1], last["available_at"]]},
                  {"decisions": [*frozen, "2026-04-03T15:31:00+08:00"], "discovery_end": "2026-04-03"}):
        with pytest.raises(ValueError, match="frozen"):
            bounded_labels({**timed, **spoof}, discovery_decisions=frozen, fit_at=fit)


def test_timed_mode_never_accepts_untimed_or_misattributed_status(factor, timed):
    for bad in ("tradable", {"value": "tradable"},
                {**timed["open_status"]["E"][2], "received_at": "2026-04-01T01:29:59Z"},
                timed["open_status"]["E"][1]):
        states = timed["open_status"]["E"].copy()
        states[2] = bad
        assert labels(factor, timed, open_status={"E": states}, code=2)["status"] == "blocked"


def test_later_fit_unlocks_only_exact_exits_inside_the_frozen_sessions(factor, timed):
    timed.update(horizons=[1, 2])
    initial = labels(factor, timed)
    [two] = rows(initial, "next_open_open", 2)
    assert rows(initial, "next_open_open")[0]["returns"]["raw"]["value"] == .5
    assert two["returns"]["raw"]["value"] is None and two["exit_raw"] is None
    final = labels(factor, timed, fit_at=timed["decisions"][-1])
    [two] = rows(final, "next_open_open", 2)
    assert two["returns"]["raw"]["value"] == pytest.approx(.2)
    assert final["clipped"] == initial["clipped"]
    # A later fit cannot spend a session on the far side of the Discovery cut.
    timed["fit_at"] = "2026-04-03T18:00:00+08:00"
    timed["discovery_end"] = "2026-04-01"
    timed["decisions"].pop()
    timed["open_status"]["E"].pop()
    assert labels(factor, timed, code=2)["status"] == "blocked"
    for side in ("opens", "closes"):
        timed[side][0]["observations"].pop()
    limited = labels(factor, timed)
    assert not rows(limited, "next_open_open", 2)
    assert rows(limited, "next_open_open")[0]["returns"]["raw"]["value"] == .5
    # The old feature / close and the next quote do not fill a missing opening.
    timed["opens"][0]["observations"].pop()
    assert rows(labels(factor, timed), "next_open_open")[0]["returns"]["raw"]["value"] is None
