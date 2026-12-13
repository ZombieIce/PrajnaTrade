"""Synthetic close-only Discovery plans, no fills or account."""

import json

import pytest
from cli_helpers import module_cli, offline_env, repo_root
from universe_helpers import B_FILTER, SMALL, bind_selection, selection_build, universe_cli

invoke = pytest.fixture(universe_cli)
pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def planning(ws, invoke, build, policy, *, name="scheduled", stages=None, base=B_FILTER, **options):
    if stages is None:
        stages = [dict(SMALL, field="close", take=1)]
    extra = ["--pipeline", json.dumps({"stages": stages, **options})] if stages else []
    definition = invoke(ws, "create", "--universe", name, "--selection", json.dumps(base), *extra)
    grant = invoke(ws, "bind", "--universe", name, "--version", definition["version"],
                   "--build", build, "--name", name, "--plan-policy", json.dumps(policy))
    return ["plan", "--name", name, "--cycle", grant["cycle_id"]]


def test_plan_freezes_independent_clocks_and_emits_only_sparse_next_open_intents(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "close"))
    policy = {"amount": 10000, "update": "week_first", "calculate": {"every": 2},
              "screen": {"dates": ["2024-04-29"]}, "rebalance": "month_last"}
    query = planning(tmp_path, invoke, build, policy)
    first = invoke(tmp_path, *query, "--date", "2024-04-29", "--held", "600083")
    assert first["scope"] == "development" and first["data_kind"] == "synthetic"
    assert first["due"] == {"update": True, "calculate": True, "screen": True,
                             "rebalance": False, "risk": True}
    assert first["candidates"] == ["000004"] and first["intent"] is None
    assert first["dispositions"]["600083"] == "rank_wait_rebalance"
    assert first["policy"]["risk"] == "daily"
    assert not first["formal_validation_eligible"]
    for secret in (query[-1], build, "2024-05-07", "002001", str(tmp_path)):
        assert secret not in json.dumps(first)
    assert first == invoke(tmp_path, *query, "--date", "2024-04-29", "--held", "600083")
    daily = planning(tmp_path, invoke, build, {"amount": 10000}, name="daily")
    day = invoke(tmp_path, *daily, "--date", "2024-04-29", "--held", "600083")
    assert day["intent"] == {"purpose": "rebalance", "cycle": "2024-04-29",
                             "target_amounts": {"000004": 10000, "600083": 0}}
    assert day["attempt"] == "next_eligible_open"


def test_risk_recognizes_halts_st_and_public_liquidation_without_future_execution(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "close", "delisting_period"))
    query = planning(tmp_path, invoke, build, {"amount": 500, "rebalance": "quarter_last"})
    held = ["--held", "000004", "600083"]
    halted = invoke(tmp_path, *query, "--date", "2024-04-30", *held)
    assert halted["intent"]["target_amounts"] == {"000004": 0}
    assert halted["intent"]["purpose"] == "risk_control"
    assert halted["dispositions"] == {"000004": "st_exit", "600083": "suspended_wait"}
    assert halted["waiting_suspended"] == ["000004", "600083"]
    assert "2024-05-06" not in json.dumps(halted)
    after = invoke(tmp_path, *query, "--date", "2024-05-06", *held)
    assert after["due"]["rebalance"] is None  # truncated quarter isn't quarter end
    assert after["selection_status"] == "blocked"
    assert after["dispositions"] == {"000004": "delisting_period_exit", "600083": "st_exit"}
    assert after["intent"]["target_amounts"] == {"000004": 0, "600083": 0}
    assert after["waiting_suspended"] == ["000004"]
    assert after["unresolved_delisted"] == []
    assert after["funds_released"] is False
    for args in [("--date", "2024-05-07"), ("--date", "2024-04-30", "--held", "002001"),
                 ("--date", "2024-05-06", "--held", "000004", "000004")]:
        assert invoke(tmp_path, *query, *args, code=2) == {
            "status": "blocked", "error": "Unavailable or unauthorized Discovery membership"}


def test_published_screen_is_latched_but_today_risk_can_veto_on_a_non_update_day(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "close", "delisting_period"))
    policy = {"amount": 10000, "update": {"every": 3}, "calculate": "daily",
              "screen": {"dates": ["2024-04-29", "2024-05-07"]},
              "rebalance": "month_last", "risk": {"event": "st"}}
    query = planning(tmp_path, invoke, build, policy)
    day = invoke(tmp_path, *query, "--date", "2024-04-30", "--held", "000004")
    assert day["due"] == {"update": False, "calculate": True, "screen": False,
                           "rebalance": True, "risk": True}
    assert day["candidates"] == ["000004"]
    assert day["screen_inputs"] == {"update": "2024-04-29", "calculate": "2024-04-29", "screen": "2024-04-29"}
    assert day["intent"]["target_amounts"] == {"000004": 0}
    assert "2024-05-07" not in json.dumps(day)
    next_day = invoke(tmp_path, *query, "--date", "2024-05-06")
    assert next_day["intent"] is None  # no held names, no new rebalance
    assert next_day["due"]["update"] is False
    assert next_day["due"]["rebalance"] is None
    assert next_day["dispositions"]["000004"] == "suspended_wait"


def synthetic_extension(ws, *, next_st=True):
    from hashlib import sha256

    from prajna_core.data.daily_builds import build_daily
    from prajna_core.data.market_versions import import_daily

    sample = json.loads((repo_root() / "examples/directory-synthetic.json").read_text())
    sample["calendar"].update({"2024-05-09": ["SSE", "SZSE"], "2024-05-10": ["SSE", "SZSE"]})
    sample["collected_at"] = "2024-05-10T19:00:00+08:00"
    sample["status"][2].update(st=False, suspended=False)
    sample["status"][3].update(st=next_st, suspended=False)
    sample["status"].append(dict(sample["status"][1], date="2024-05-07", available_at="2024-05-07T15:31:01+08:00"))
    sample["daily"].append(dict(sample["daily"][1], date="2024-04-30", amount="2000",
                                open="10", high="10", low="10", close="10", available_at="2024-04-30T15:31:00+08:00"))
    path = ws / "plan-synthetic.json"
    path.write_text(json.dumps(sample))
    data = ws / "PrajnaData"
    market = import_daily(data, path, sha256(path.read_bytes()).hexdigest())
    return build_daily(data, market["version_id"], symbols=list(sample["securities"]),
                       fields=["st", "suspended", "close", "volume", "delisting_period"], start="2024-04-29",
                       end="2024-05-10", as_of=sample["collected_at"])["build_id"]


def test_reusing_older_base_never_relaxes_st_or_fills_missing_exits(tmp_path, invoke):
    build = synthetic_extension(tmp_path)
    policy = {"amount": 500, "update": {"every": 5}}
    query = planning(tmp_path, invoke, build, policy, stages=[dict(SMALL, field="volume", order="desc", take=1)])
    second = invoke(tmp_path, *query, "--date", "2024-04-30")
    assert second["screen_inputs"]["update"] == "2024-04-29"
    assert second["screen_inputs"]["calculate"] == "2024-04-30"
    assert second["candidates"] == ["600083"]
    assert second["intent"] is None
    assert second["dispositions"]["600083"] == "st_veto"
    held = ["--held", "000004", "600083"]
    fourth = invoke(tmp_path, *query, "--date", "2024-05-07", *held)
    assert fourth["unresolved_delisted"] == ["000004"]
    assert fourth["dispositions"] == {"000004": "delisted_unresolved", "600083": "missing_wait"}
    assert fourth["intent"] is None and not fourth["funds_released"]
    assert fourth["selection_status"] == "blocked"


def test_disposition_rules_are_configurable_and_st_inference_respects_sets(tmp_path, invoke):
    build = synthetic_extension(tmp_path)
    day = ["--date", "2024-04-30", "--held", "600083"]
    later = {"amount": 500, "st": "rebalance", "rebalance": {"every": 3}}
    query = planning(tmp_path, invoke, build, later)
    result = invoke(tmp_path, *query, *day)
    assert result["intent"] is None and result["dispositions"]["600083"] == "st_wait_rebalance"
    now = planning(tmp_path, invoke, build, {**later, "rebalance": "daily"}, name="now")
    assert invoke(tmp_path, *now, *day)["intent"]["target_amounts"]["600083"] == 0
    # Union with an unrestricted branch admits ST names.
    union = {"union": [B_FILTER, {"market": "cn_main_board"}]}
    permissive = planning(tmp_path, invoke, build, {"amount": 500, "rebalance": {"every": 3}},
                          name="union", base=union)
    assert invoke(tmp_path, *permissive, *day)["intent"] is None
    stage = {"id": "nonst", "from": "base", "field": "st", "op": "eq", "value": False}
    explicit = planning(tmp_path, invoke, build, {"amount": 500, "rebalance": {"every": 3}},
                        name="condition", base={"market": "cn_main_board"}, stages=[stage])
    assert invoke(tmp_path, *explicit, *day)["intent"]["purpose"] == "risk_control"


def test_unknown_does_not_turn_into_rank_exit_and_event_must_be_earned(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "delisting_period", "close"))
    stage = {"id": "nonretiring", "from": "base", "field": "delisting_period", "op": "eq", "value": False}
    query = planning(tmp_path, invoke, build, {"amount": 1000, "risk": {"event": "delisting_period"}},
                     stages=[stage])
    day = invoke(tmp_path, *query, "--date", "2024-04-29", "--held", "600083")
    assert day["dispositions"]["600083"] == "missing_wait"
    assert day["intent"]["target_amounts"] == {"000004": 1000}
    assert day["due"]["risk"] is None  # one unknown, no positive
    assert day["selection_unknown"] == ["600083"]
    strict = planning(tmp_path, invoke, build, {"amount": 1000}, name="strict", stages=[stage], missing="strict")
    assert invoke(tmp_path, *strict, "--date", "2024-04-29", "--held", "600083")["intent"] is None


def test_plan_never_queries_ungranted_calendar_or_status_and_does_not_depend_on_tomorrow(tmp_path, invoke):
    results = []
    for i, st in enumerate((True, False)):
        build = synthetic_extension(tmp_path, next_st=st)
        query = planning(tmp_path, invoke, build, {"amount": 1000}, name=f"comparison{i}")
        child = module_cli("prajna_core.universe", *query, "--workspace", tmp_path,
                           "--date", "2024-04-29", "--held", "600083", env=offline_env(tmp_path))
        assert child.returncode == 0, child.stderr or child.stdout
        results.append(child.stdout)
    assert results[0] == results[1]
    old = bind_selection(tmp_path, invoke, build, "ordinary", "--selection", json.dumps(B_FILTER))
    assert "intent" not in invoke(tmp_path, "plan", *old[1:], "--date", "2024-04-29", code=2)


def test_quarter_week_and_month_crossings_use_calendar_even_without_reports(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "close"), warmup=27)
    clocks = {"amount": 20, "update": "quarter_last", "calculate": "month_last", "screen": "week_last",
              "rebalance": "quarter_first", "risk": "month_first"}
    query = planning(tmp_path, invoke, build, clocks)
    last = invoke(tmp_path, *query, "--date", "2024-03-29")
    assert last["due"] == {"update": True, "calculate": True, "screen": True, "rebalance": False, "risk": False}
    first = invoke(tmp_path, *query, "--date", "2024-04-01")
    assert first["due"] == {"update": False, "calculate": False, "screen": False, "rebalance": True, "risk": True}
    assert first["screen_inputs"]["screen"] == "2024-03-29"
    assert first["intent"] is None
    assert invoke(tmp_path, *query, "--date", "2024-04-30")["due"]["screen"]  # holiday-shortened week
    assert "intent" not in invoke(tmp_path, *query, "--date", "2024-05-01", code=2)


@pytest.mark.parametrize("bad", [
    {"risk": {"every": True}}, {"calculate": {"every": 0}}, {"rebalance": "first"},
    {"risk": {"event": "delisting_period"}}, {"update": {"dates": ["2024-02-30"]}},
    {"screen": {"dates": ["2024-04-29"] * 2}}, {"st": "now"}, {"amount": 0}, {"intraday": True},
])
def test_invalid_or_unauthorized_clock_never_gets_bound(tmp_path, invoke, bad):
    build = selection_build(tmp_path, fields=("st", "suspended", "close"))
    definition = invoke(tmp_path, "create", "--universe", "filtered", "--selection", json.dumps(B_FILTER))
    args = ["bind", "--universe", "filtered", "--name", "invalid", "--version", definition["version"],
            "--build", build, "--plan-policy"]
    assert "cycle_id" not in invoke(tmp_path, *args, json.dumps({"amount": 100, **bad}), code=2)
    invoke(tmp_path, *args, '{"amount":100}')
    assert "frozen" in invoke(tmp_path, *args, '{"amount":99}', code=2)["error"]


def test_removal_cause_is_not_always_rank_and_rank_timing_is_explicit(tmp_path, invoke):
    build = synthetic_extension(tmp_path)
    timing = {"amount": 100, "rebalance": "quarter_last", "removal": "next_open"}
    day = ["--date", "2024-04-29", "--held", "600083"]
    result = invoke(tmp_path, *planning(tmp_path, invoke, build, timing), *day)
    assert result["dispositions"]["600083"] == "rank_exit"
    assert result["intent"]["target_amounts"] == {"600083": 0}
    stage = {"id": "cheap", "from": "base", "field": "close", "op": "le", "value": "10"}
    conditional = planning(tmp_path, invoke, build, {"amount": 100}, name="cheap", stages=[stage])
    result = invoke(tmp_path, *conditional, *day)
    assert result["dispositions"]["600083"] == "condition_exit"


def test_plan_requires_exact_strategy_binding(tmp_path, invoke):
    build = selection_build(tmp_path, fields=("st", "suspended", "close"))
    definition = invoke(tmp_path, "create", "--universe", "private", "--selection", json.dumps(B_FILTER))
    grant = invoke(tmp_path, "bind", "--universe", "private", "--name", "private",
                   "--version", definition["version"], "--build", build, "--plan-policy", '{"amount":100}',
                   "--for-strategy", "alpha")
    args = ["plan", "--name", "private", "--cycle", grant["cycle_id"], "--date", "2024-04-29"]
    assert "intent" not in invoke(tmp_path, *args, code=2)
    assert "intent" not in invoke(tmp_path, *args, "--for-strategy", "beta", code=2)
    result = invoke(tmp_path, *args, "--for-strategy", "alpha")
    assert result["candidates"] == ["000004", "600083"] and "alpha" not in json.dumps(result)


def test_etf_candidates_do_not_need_a_stock_only_st_flag(tmp_path, invoke):
    from hashlib import sha256

    from prajna_core.data.daily_builds import build_daily
    from prajna_core.data.market_versions import import_daily

    sample = repo_root() / "examples/daily-synthetic.json"
    data = tmp_path / "PrajnaData"
    market = import_daily(data, sample, sha256(sample.read_bytes()).hexdigest())
    build = build_daily(data, market["version_id"], symbols=["513300", "000066"],
                        fields=["suspended", "st", "etf_close"], start="2026-11-25",
                        end="2026-11-27", as_of="2026-11-27T17:00:00+08:00")
    query = planning(tmp_path, invoke, build["build_id"], {"amount": 10_000}, base={"market": "cn_etf"},
                     stages=[dict(SMALL, field="etf_close")])
    result = invoke(tmp_path, *query, "--date", "2026-11-25")
    assert result["intent"]["target_amounts"] == {"513300": 10000}
    halted = invoke(tmp_path, *query, "--date", "2026-11-26", "--held", "513300")
    assert halted["dispositions"]["513300"] == "suspended_wait" and not halted["intent"]


MAIN = {"market": "cn_main_board"}
NO_HALT = {"field": "suspended", "op": "eq", "value": False}
HALT_FILTER = dict(B_FILTER, exclude=["suspended"])


@pytest.mark.parametrize("base,stages", [
    (HALT_FILTER, []),
    ({"intersection": [MAIN, NO_HALT]}, []),
    (MAIN, [{**NO_HALT, "id": "trading", "from": "base"}]),
])
@pytest.mark.parametrize("suspended", [True, None])
def test_halt_removal_is_not_an_exit_after_resumption_until_rescreened(tmp_path, invoke, base, stages, suspended):
    sample = json.loads((repo_root() / "examples/directory-synthetic.json").read_text())
    sample["status"][3]["suspended"] = suspended
    build = selection_build(tmp_path, sample=sample)
    policy = {"amount": 500, "screen": {"dates": ["2024-04-30"]}}
    query = planning(tmp_path, invoke, build, policy, base=base, stages=stages)
    held = ["--held", "600083"]
    halted = invoke(tmp_path, *query, "--date", "2024-04-30", *held)
    assert halted["dispositions"]["600083"] == ("suspended_wait" if suspended else "missing_wait")
    resumed = invoke(tmp_path, *query, "--date", "2024-05-06", *held)
    assert resumed["screen_inputs"]["screen"] == "2024-04-30"
    assert resumed["selection_unknown"] == ([] if suspended else ["600083"])
    assert resumed["dispositions"]["600083"] == ("wait_fresh_screen" if suspended else "missing_wait")
    assert resumed["intent"] is None and not resumed["funds_released"]
    fresh = planning(tmp_path, invoke, build, {"amount": 500}, name="fresh", base=base, stages=stages)
    current = invoke(tmp_path, *fresh, "--date", "2024-05-06", *held)
    assert current["intent"]["target_amounts"]["600083"] == 500


@pytest.mark.parametrize("base,expected", [
    ({"difference": [MAIN, MAIN]}, "membership_exit"),
    ({"difference": [{"union": [HALT_FILTER, MAIN]}, MAIN]}, "membership_exit"),
    ({"difference": [MAIN, dict(NO_HALT, value=True)]}, "wait_fresh_screen"),
    ({"complement": dict(NO_HALT, value=True), "within": MAIN}, "wait_fresh_screen"),
    ({"intersection": [HALT_FILTER, {"market": "cn_etf"}]}, "membership_exit"),
])
def test_disposition_follows_effective_set_not_discarded_halt_trace(tmp_path, invoke, base, expected):
    build = selection_build(tmp_path)
    policy = {"amount": 500, "st": "selection", "screen": {"dates": ["2024-04-30"]}}
    query = planning(tmp_path, invoke, build, policy, base=base, stages=[])
    result = invoke(tmp_path, *query, "--date", "2024-05-06", "--held", "600083")
    assert result["dispositions"]["600083"] == expected
    assert not result["funds_released"]
    if "union" in base.get("difference", [{}])[0]:
        audit, = invoke(tmp_path, "export", *query[1:], "--date", "2024-04-30")["days"]
        assert audit["selection"]["steps"][0]["excluded_by"]["suspended"] == ["000004", "600083"]
    if expected == "membership_exit":
        assert result["intent"]["target_amounts"] == {"600083": 0}
    else:
        assert result["intent"] is None
