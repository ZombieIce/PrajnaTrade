"""Public daily updates in independent, synthetic observed workspaces only."""

import json
from shutil import copytree

import pytest
from cli_helpers import module_cli
from test_etf_pool_cli import weekdays
from test_v2_auto_history_cli import COLLECTED, DATA
from test_v2_observed_validation import ETFMarket
from test_v2_shadow_account import DAYS, MACOS, approve, observed_feed, research, shadow
from test_v2_threshold import POOL, A
from test_v2_threshold import threshold as threshold

pytestmark = [pytest.mark.isolation, MACOS]


def test_offline_update_catches_up_only_to_the_simulated_clock(tmp_path):
    research(tmp_path)
    release = approve(tmp_path)
    build = observed_feed(tmp_path, [*DAYS, "2026-11-26", "2026-11-27", "2026-11-30"], gaps=["2026-11-26"])
    args = ("update", "--release", release["release_id"], "--mode", "replay", "--build", build)
    # Later bars in the same archive cannot qualify today's partial tail.
    waiting = shadow(tmp_path, *args, "--through", "2026-11-26", code=3)
    assert waiting["coverage"]["awaiting_common_interval"] == ["2026-11-26"]
    assert waiting["advanced"] == []
    first = shadow(tmp_path, *args, "--through", "2026-11-27")
    assert first["advanced"] == ["2026-11-26", "2026-11-27"]
    assert first["as_of_session"] == "2026-11-27" and first["data_kind"] == "synthetic"
    weekend = shadow(tmp_path, *args, "--through", "2026-11-28")
    assert weekend["update_status"] == "no_new_observation"
    assert weekend["ledger_digest"] == first["ledger_digest"]
    assert shadow(tmp_path, *args, "--through", "2026-11-30")["advanced"] == ["2026-11-30"]


NOVEMBER = weekdays(21, "2026-11-02")
DECEMBER = weekdays(9, "2026-12-01")


def november_release(workspace, provider, *, sparse=False):
    market = provider.market = ETFMarket(NOVEMBER.copy())
    market.closes = dict.fromkeys(market.closes, 10)
    if sparse:
        # Last common day (Friday): A absent. B has no Monday observation.
        market.quotes[A, "2026-11-27"] = market.quotes["513300", "2026-11-30"] = None
    full = module_cli(DATA, "sync", "--strategy", "etf_daily", "--start", NOVEMBER[0], "--end", NOVEMBER[-1],
                      "--collected-at", COLLECTED, cwd=workspace, env=provider.env())
    assert full.returncode == 0, full.stdout
    cycle = json.loads(full.stdout)
    assert cycle["common_interval"]["end"] == ("2026-11-27" if sparse else "2026-11-30")
    assert provider.calls and all(end <= "2026-11-30" for _, _, end in provider.calls)
    run = module_cli(DATA, "discover", "--strategy", "etf_daily", "--run", "first", "--variant", "pct5",
                     "--initial-cash", "30000", "--transaction-cost-bps", "0", "--slippage-bps", "0", cwd=workspace)
    assert run.returncode == 0, run.stdout
    release = approve(workspace, strategy="etf_daily")
    provider.calls.clear()
    return cycle, ("--release", release["release_id"], "--mode", "replay")


def isolated_copy(workspace):
    other = workspace / "comparison"
    for name in (".prajna", "PrajnaData", "PrajnaStrategies"):
        copytree(workspace / name, other / name)
    return other


def reveal(market, day):
    market.days.append(day)
    for symbol in POOL:
        market.closes[symbol, day] = 10


def test_daily_clock_releases_only_new_windows_and_never_recuts_the_cycle(threshold):
    workspace, provider = threshold
    cycle, account = november_release(workspace, provider)
    missed = isolated_copy(workspace)
    args = ("update", *account, "--sync", "--through")
    for day in DECEMBER:
        reveal(provider.market, day)
        if day == "2026-12-03":
            provider.market.closes[A, day] = 12
        result = shadow(workspace, *args, day, env=provider.env())
        assert result["mode"] == "replay" and result["data_kind"] == "synthetic"
        assert result["admission_basis"] == "simulated_at_frozen_final_signal"
        assert result["cycle_id"] == cycle["cycle_id"]
        assert result["advanced"] == [day] and result["as_of_session"] == day
        assert result["market"]["query_interval"] == {"start": "2026-11-30", "end": day}
        assert all(end <= day for _, _, end in provider.calls)
        assert provider.calls[-1][2] == day
    saturday = shadow(workspace, *args, "2026-12-12", env=provider.env())
    requests = provider.requests
    duplicate = shadow(workspace, *args, "2026-12-12", env=provider.env())
    assert provider.requests == requests
    assert saturday["advanced"] == duplicate["advanced"] == []
    assert saturday["ledger_digest"] == result["ledger_digest"] == duplicate["ledger_digest"]
    assert duplicate["as_of_session"] == "2026-12-11"
    assert duplicate["update_status"] == "no_new_observation"
    assert all(start > "2026-11-30" for _, start, _ in provider.calls)
    sessions = shadow(workspace, "report", *account)["days"]
    assert [s["date"] for s in sessions] == DECEMBER
    assert sessions[0]["candidate"]["equity"]["shares"] == dict.fromkeys(POOL, 1000)
    assert sessions[2]["candidate"]["equity"]["nav"] == 32000
    assert sessions[3]["candidate"]["attempt"]["signal_date"] == "2026-12-03"
    # A single missed-run catch-up has different archive window hashes,
    # but must produce identical dated decisions, cash, fills and state.
    batch = shadow(missed, *args, "2026-12-12", env=provider.env())
    assert batch["advanced"] == DECEMBER
    together = shadow(missed, "report", *account)["days"]
    for daily, replay in zip(sessions, together, strict=True):
        assert daily["candidate"] == replay["candidate"]
        assert daily["benchmark"] == replay["benchmark"]
    cycles = module_cli(DATA, "cycles", "--strategy", "etf_daily", cwd=workspace)
    original, = json.loads(cycles.stdout)["cycles"]
    assert original["cycle_id"] == cycle["cycle_id"] and original["build_id"] == cycle["build_id"]


def test_missing_market_and_partial_tail_are_not_reported_as_an_empty_day(threshold):
    workspace, provider = threshold
    _, account = november_release(workspace, provider)
    args = ("update", *account, "--sync", "--through")
    reveal(provider.market, DECEMBER[0])
    denied = shadow(workspace, *args, DECEMBER[0], code=2)
    assert "synthetic loopback" in denied["error"]
    provider.failing.add("513300")
    failed = shadow(workspace, *args, DECEMBER[0], env=provider.env(), code=3)
    assert failed["update_status"] == "market_incomplete" and failed["advanced"] == []
    assert failed["market"]["failures"][0]["symbol"] == "513300"
    provider.failing.clear()
    provider.calls.clear()
    provider.market.quotes["513300", DECEMBER[0]] = None
    waiting = shadow(workspace, *args, DECEMBER[0], env=provider.env(), code=3)
    assert {s for s, *_ in provider.calls} == {"513300"}
    assert waiting["update_status"] == "market_incomplete"
    assert waiting["coverage"]["awaiting_common_interval"] == [DECEMBER[0]]
    assert waiting["advanced"] == [] and waiting["as_of_session"] is None
    reveal(provider.market, DECEMBER[1])
    recovered = shadow(workspace, *args, DECEMBER[1], env=provider.env())
    assert recovered["advanced"] == DECEMBER[:2]
    first, second = shadow(workspace, "report", *account)["days"]
    assert first["candidate"]["attempt"]["expired"] == {"513300": "missing_observed_bar"}
    assert second["candidate"]["strategy_state"]["reference_date"] == DECEMBER[1]
    stale = shadow(workspace, "update", *account, "--build", recovered["market"]["build_id"],
                   "--through", DECEMBER[2], code=3)
    assert stale["update_status"] == "market_incomplete"
    assert stale["coverage"]["queried_through"] == DECEMBER[1]
    assert stale["ledger_digest"] == recovered["ledger_digest"]


def test_mid_batch_fault_and_duplicate_retry_preserve_exact_a5_and_both_ledgers(threshold):
    workspace, provider = threshold
    _, account = november_release(workspace, provider)
    for day in DECEMBER:
        reveal(provider.market, day)
    for day in DECEMBER[:2]:
        provider.market.quotes["513300", day] = None
    provider.market.closes[A, "2026-12-07"] = 12

    # Independent November workspace, same release and same synthetic feed.
    interrupted = isolated_copy(workspace)
    args = ("update", *account, "--sync", "--through", DECEMBER[-1])
    complete = shadow(workspace, *args, env=provider.env())
    assert complete["advanced"] == DECEMBER
    # The third opening completes the basket. Saving all three reference
    # prices crosses this budget, after two committed incomplete openings.
    limited = (*args, "--worker-limits", '{"state_bytes":200}')
    for _ in range(2):
        fault = shadow(interrupted, *limited, env=provider.env(), code=2)
        assert fault["worker_limit"]["resource"] == "state_bytes"
        assert (fault["scope"], fault["data_kind"], fault["mode"]) == ("synthetic", "synthetic", "replay")
        assert fault["release_id"] == complete["release_id"]
        stopped = shadow(interrupted, "report", *account)
        assert stopped["as_of_session"] == "2026-12-02" and stopped["sessions"] == 2
        first, second = stopped["days"]
        assert first["candidate"]["strategy_state"]["retry_count"] == 0
        assert second["candidate"]["strategy_state"]["retry_count"] == 1
        assert stopped["pending_intents"]["candidate"]["purpose"] == "initial"
        assert fault["last_committed_session"] == stopped["as_of_session"]
    requests = provider.requests
    resumed = shadow(interrupted, *args, env=provider.env())
    assert resumed["advanced"] == DECEMBER[2:]
    assert provider.requests == requests
    assert resumed["ledger_digest"] == complete["ledger_digest"]
    assert shadow(interrupted, "report", *account) == shadow(workspace, "report", *account)


def test_sparse_frozen_last_day_preserves_the_intervening_opening(threshold):
    workspace, provider = threshold
    _, account = november_release(workspace, provider, sparse=True)
    reveal(provider.market, DECEMBER[0])
    report = shadow(workspace, "update", *account, "--sync", "--through", DECEMBER[0], env=provider.env())
    assert report["advanced"] == ["2026-11-30", "2026-12-01"]
    assert all(start > "2026-11-30" for _, start, _ in provider.calls)
    before, after = shadow(workspace, "report", *account)["days"]
    assert before["candidate"]["attempt"]["expired"] == {"513300": "missing_observed_bar"}
    assert after["candidate"]["strategy_state"]["reference_date"] == "2026-12-01"


def test_catch_up_keeps_one_exhausted_retry_alert_after_the_market_recovers(threshold):
    workspace, provider = threshold
    _, account = november_release(workspace, provider)
    for day in DECEMBER:
        reveal(provider.market, day)
    for day in DECEMBER[:4]:
        provider.market.quotes["513300", day] = None
    args = ("update", *account, "--sync", "--through", "2026-12-12")
    caught_up = shadow(workspace, *args, env=provider.env())
    assert caught_up["as_of_session"] == "2026-12-11"
    candidate = caught_up["candidate"]
    alert, = candidate["alerts"]
    assert (alert["code"], alert["session"]) == ("retry_limit_exhausted", "2026-12-04")
    assert "513300" in alert["message"] and "missing_observed_bar" in alert["message"]
    assert candidate["run_status"] == "committed_with_anomalies"
    assert candidate["nav"] == 30000 and candidate["cash"] == 10000
    assert caught_up["benchmark"]["alerts"] == []
    duplicate = shadow(workspace, *args, env=provider.env())
    report = shadow(workspace, "report", *account)
    assert duplicate["advanced"] == []
    assert duplicate["ledger_digest"] == report["ledger_digest"] == caught_up["ledger_digest"]
    assert duplicate["candidate"]["alerts"] == report["candidate"]["alerts"] == [alert]
    assert [d["date"] for d in report["days"] if d["candidate"]["attempt"]] == DECEMBER[:4]
