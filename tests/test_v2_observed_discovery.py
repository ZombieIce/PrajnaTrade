"""Public mixed-basket observed sync and native restricted Discovery acceptance."""

import json
import sys
from datetime import date, timedelta

import pytest
from cli_helpers import module_cli
from test_v2_auto_history_cli import COLLECTED, DATA, DEFINE, LoopbackProvider, Market
from test_v2_observed_history_cli import SYMBOLS

MACOS = pytest.mark.skipif(sys.platform != "darwin", reason="macOS restricted Discovery required")
# A real second seatbelt profile cannot be installed in this client.
NESTED_CLIENT = ("/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network-outbound)")
ETF, SSE, SZSE = SYMBOLS
DAYS = [
    str(date(2026, 10, 29) + timedelta(days=n)) for n in range(28)
    if (date(2026, 10, 29) + timedelta(days=n)).weekday() < 5
]


class ObservedMarket(Market):
    def sessions(self, _symbol):
        return DAYS

    def factor_response(self, code, kind):
        if code == "sh513300":
            return super().factor_response(code, kind)
        return f'var {code}{kind}={{"total":1,"data":[{{"d":"1900-01-01","f":"1"}}]}};'.encode()


@pytest.fixture
def observed_discovery(tmp_path):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    for name, benchmark in (("single", (SSE,)), ("monthly", (ETF, SSE))):
        defined = module_cli(
            DEFINE, "--strategies-root", strategies, "--strategy-id", name,
            "--pool", *SYMBOLS, "--frequency", "1d", "--benchmark", *benchmark, "--confirm", cwd=tmp_path,
        )
        assert defined.returncode == 0, defined.stderr
        (strategies / name / "strategy/decision.py").write_text(
            "from prajna_core.contracts import TargetAllocationIntent\n"
            "def decide(context, state, params):\n"
            "    if state is None:\n"
            f"        return TargetAllocationIntent(weights={{{ETF!r}: 0.5, {SSE!r}: 0.5}}), True\n"
            "    return TargetAllocationIntent(), state\n"
        )
    market = ObservedMarket(SYMBOLS)
    for symbol in SYMBOLS:
        for day in DAYS:
            market.closes[symbol, day] = 10
    # On the planned opening the ETF costs twice its prior close; the stock
    # leg must expire, even though it has observed bars again the next week.
    market.quotes[ETF, DAYS[1]] = {"open": 20, "high": 20}
    market.quotes[SSE, DAYS[1]] = None
    # Keep the ETF holding at stale ages 1–6. Other symbols keep the union
    # advancing; these dates are not assertions about market suspensions.
    for day in DAYS[3:9]:
        market.quotes[ETF, day] = None
    server = LoopbackProvider(market)
    try:
        yield tmp_path, server
    finally:
        server.close()


def sync_observed(workspace, provider, name, *options):
    result = module_cli(
        DATA, "sync", "--strategy", name, *options, "--date-axis", "observed_union", "--start", DAYS[0],
        "--end", DAYS[-1], "--collected-at", COLLECTED, cwd=workspace, env=provider.env(),
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def observed_fee_schedule(minimum_commission):
    return {"version": "dated-trading-cost-v1", "schedule": [{
        "effective_from": "2000-01-01", "policy_id": "synthetic-observed",
        "minimum_commission": minimum_commission, "commission_rate": 0, "transfer_fee_rate": 0,
        "buy_tax_rate": 0, "sell_tax_rate": 0,
    }]}


def discover_observed(workspace, manifest_id, dev_id, name, *, initial_cash=10_000, trading_cost_policy=None):
    policy = workspace / "policy.json"
    policy.write_text(json.dumps({"runtime_revision": "observed-fixture-v1",
                                 "initial_cash": initial_cash, "transaction_cost_bps": 0, "slippage_bps": 0,
                                 "trading_cost_policy": trading_cost_policy}))
    result = module_cli(
        DATA, "discover", "--strategy", manifest_id, "--dev-snapshot", dev_id,
        "--run", name, "--policy", policy, cwd=workspace,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout), json.loads(
        (workspace / "PrajnaData/research_runs" / name / "comparison.json").read_bytes()
    )


def declare_observed_groups(package, independent_target=SZSE):
    manifest = package / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace(
        "schedule_policy: {}",
        f"""schedule_policy:
  observed_decision_groups:
    pair:
      inputs: ['{ETF}', '{SSE}']
      targets: ['{ETF}', '{SSE}']
    independent:
      inputs: ['{SZSE}']
      targets: ['{independent_target}']
""",
    ))


@pytest.mark.isolation
@MACOS
def test_observed_dependencies_skip_only_the_group_with_missing_session_input(observed_discovery):
    workspace, provider = observed_discovery
    package = workspace / "PrajnaStrategies/single"
    declare_observed_groups(package)
    (package / "strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        "    view = context.calendar_cursors['observed_inputs']\n"
        "    current = view['same_session_bars']\n"
        "    days = [] if state is None else state\n"
        "    if view['decision_group'] == 'pair':\n"
        f"        assert current[{ETF!r}]['close'] == current[{SSE!r}]['close']\n"
        f"        weights = {{{ETF!r}: .5, 'CASH': .5}} if not days else None\n"
        "    else:\n"
        f"        assert set(current) == {{{SZSE!r}}}\n"
        f"        weights = ({{{SZSE!r}: .2, 'CASH': .8}} if not days else\n"
        f"                   {{{SZSE!r}: .5, 'CASH': .5}} if len(days) == 1 else None)\n"
        "    return TargetAllocationIntent(weights=weights), days + [context.signal_date]\n"
    )

    sync = sync_observed(workspace, provider, "single")
    _, report = discover_observed(workspace, "single", sync["dev_snapshot_id"], "grouped")
    candidate = report["candidate"]
    assert {"date": DAYS[1], "reason": "declared_group_input_unavailable", "group": "pair",
            "missing_same_session": [SSE], "missing_history_bars": {}} in candidate["skipped_decisions"]
    assert report["candidate_state"]["pair"][:2] == [DAYS[0], DAYS[2]]
    assert report["candidate_state"]["independent"][:2] == [DAYS[0], DAYS[1]]
    assert candidate["signals"][1]["decision_targets"] == [SZSE]
    second_open = [fill for fill in candidate["fills"] if fill["date"] == DAYS[2]]
    assert [(f["symbol"], f["quantity"]) for f in second_open] == [(SZSE, 200)]
    point = next(row for row in candidate["equity_curve"] if row["date"] == DAYS[2])
    assert point["shares"] == {ETF: 200, SSE: 0, SZSE: 400}


@pytest.mark.isolation
@MACOS
def test_observed_dependency_history_counts_only_actual_rows_for_the_group(observed_discovery):
    workspace, provider = observed_discovery
    package = workspace / "PrajnaStrategies/single"
    declare_observed_groups(package)
    manifest = package / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace("history_requirements: {}", "history_requirements: {bars: 1}"))
    (package / "strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        "    entries = {} if state is None else state\n"
        "    entries[context.signal_date] = {bar['symbol']: group['session']\n"
        "        for group in context.warmup_windows['bars'] for bar in group['rows']}\n"
        "    return TargetAllocationIntent(), entries\n"
    )
    sync = sync_observed(workspace, provider, "single")
    _, report = discover_observed(workspace, "single", sync["dev_snapshot_id"], "group-history")
    assert report["candidate_state"]["independent"][DAYS[1]] == {SZSE: DAYS[0]}
    assert report["candidate_state"]["pair"][DAYS[2]] == {ETF: DAYS[1], SSE: DAYS[0]}
    assert {"date": DAYS[0], "reason": "declared_group_input_unavailable", "group": "pair",
            "missing_same_session": [], "missing_history_bars": {ETF: 1, SSE: 1}} in (
                report["candidate"]["skipped_decisions"]
            )


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize(
    ("independent_target", "returned_target", "error"),
    [
        (ETF, SZSE, "Observed decision groups cannot share order targets"),
        (SZSE, ETF, "Observed decision returned a target outside its group"),
        (SZSE, SZSE, "Observed decision groups exceed full-account weights"),
    ],
)
def test_observed_group_weights_and_target_ownership_are_not_repaired(
    observed_discovery, independent_target, returned_target, error,
):
    workspace, provider = observed_discovery
    package = workspace / "PrajnaStrategies/single"
    declare_observed_groups(package, independent_target)
    (package / "strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        "    group = context.calendar_cursors['observed_inputs']['decision_group']\n"
        f"    symbol = {ETF!r} if group == 'pair' else {returned_target!r}\n"
        "    return TargetAllocationIntent(weights={symbol: .6, 'CASH': .4}), state\n"
    )
    data = sync_observed(workspace, provider, "single")
    policy = workspace / "policy.json"
    policy.write_text(json.dumps({"runtime_revision": "group-targets-fixture",
                                 "initial_cash": 10_000, "transaction_cost_bps": 0, "slippage_bps": 0}))
    result = module_cli(
        DATA, "discover", "--strategy", "single", "--dev-snapshot", data["dev_snapshot_id"],
        "--run", "invalid-groups", "--policy", policy, cwd=workspace,
    )
    assert result.returncode == 2
    assert json.loads(result.stdout)["error"] == error


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("manifest_id", ["single", "monthly"])
def test_observed_discovery_expires_missing_leg_and_marks_only_five_days(observed_discovery, manifest_id):
    workspace, provider = observed_discovery
    sync = sync_observed(workspace, provider, manifest_id)
    receipt, comparison = discover_observed(workspace, manifest_id, sync["dev_snapshot_id"], manifest_id)
    assert receipt["formal_validation_eligible"] is False
    assert comparison["date_axis"] == "observed_union"
    assert comparison["scoring_sessions"] == DAYS[:14]
    result = comparison["candidate"]
    assert [(f["date"], f["symbol"], f["quantity"], f["price"]) for f in result["fills"]] == [
        (DAYS[1], ETF, 200, 20),
    ]
    assert result["fills"][0]["opening_eligibility"] == "unverified"
    assert result["order_attempts"][0]["expired"] == {SSE: "missing_observed_bar"}
    points = {row["date"]: row for row in result["equity_curve"]}
    assert (points[DAYS[1]]["cash"], points[DAYS[1]]["shares"][SSE]) == (6000, 0)
    assert points[DAYS[7]]["marks"][ETF]["age_observed_days"] == 5
    assert points[DAYS[7]]["nav"] == 8000
    assert points[DAYS[8]]["marks"][ETF]["age_observed_days"] == 6
    assert points[DAYS[8]]["nav"] is None
    assert result["metrics"]["total_return"] is None
    assert comparison["comparison"]["relative_return"] is None
    assert comparison["benchmark"]["signals"][0]["execution_date"] == DAYS[1]
    if manifest_id == "monthly":
        # Oct 29 signal, Oct 30 execution, then Nov's first observed
        # signal on Nov 2 (regardless of authoritative calendars).
        assert [s["date"] for s in comparison["benchmark"]["signals"]] == [DAYS[0], DAYS[2]]
    else:
        assert len(comparison["benchmark"]["signals"]) == 1


@pytest.mark.isolation
@MACOS
def test_observed_script_reads_local_projection_but_not_trusted_observations(observed_discovery):
    workspace, provider = observed_discovery
    sync = sync_observed(workspace, provider, "single")
    root = workspace / "PrajnaData"
    known = root / "market_data/observed_history/builds" / sync["build_id"] / "manifest.json"
    assert known.is_file()
    script = workspace / "observed-scope.py"
    script.write_text(
        "import errno, json\n"
        "from pathlib import Path\n"
        "from prajna_core.adapters.ml4t_research import ML4TResearchAdapter\n"
        "view = ML4TResearchAdapter(Path(DEV_SNAPSHOT))\n"
        "try:\n"
        f"    Path({str(known)!r}).read_bytes()\n"
        "    denied = False\n"
        "except OSError as exc:\n"
        "    denied = exc.errno in (errno.EACCES, errno.EPERM)\n"
        "print(json.dumps([view.projection.dev_calendar[-1], denied]))\n"
    )
    result = module_cli(
        DATA, "discover", "--script", script, "--run", "scope",
        "--dev-snapshot", sync["dev_snapshot_id"], cwd=workspace,
    )
    assert result.returncode == 0, result.stdout
    assert json.loads(json.loads(result.stdout)["stdout"]) == [DAYS[13], True]
    receipt = module_cli(DATA, "receipt", "--receipt", sync["snapshot_receipt_id"], cwd=workspace)
    assert receipt.returncode == 0, receipt.stdout
    trusted = json.loads(receipt.stdout)
    assert trusted["scope"] == "observed"
    assert trusted["split_descriptor"]["trailing"] == {"start": DAYS[14], "end": DAYS[-1]}
    assert trusted["build_id"] == sync["build_id"]


def _recovered_session(workspace, provider, manifest, *, only_late, same_day=False):
    late_day = DAYS[2]  # first observed session in November absent the outage
    provider.market.quotes[SSE, DAYS[1]] = {"close": 10}
    if only_late:
        provider.market.quotes[ETF, late_day] = provider.market.quotes[SZSE, late_day] = None
    provider.failing_windows.add((SSE, late_day, late_day))
    args = (DATA, "sync", "--strategy", manifest, "--date-axis", "observed_union",
            "--start", late_day, "--end", late_day)
    failed = module_cli(*args, "--collected-at", f"{late_day}T17:00:00+08:00",
                        cwd=workspace, env=provider.env())
    assert failed.returncode == 3 and json.loads(failed.stdout)["status"] == "retryable_failure"
    provider.failing_windows.clear()
    # An after-signal same-day recovery is as late for that session as a later analysis-day recollection.
    recovered_at = late_day if same_day else DAYS[4]
    revised = module_cli(*args, "--collected-at", f"{recovered_at}T18:00:00+08:00",
                         cwd=workspace, env=provider.env())
    assert revised.returncode == (2 if only_late else 0), (revised.stdout, revised.stderr)
    return sync_observed(workspace, provider, manifest)


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("same_day", [False, True])
def test_observed_monthly_axis_does_not_acquire_a_new_session_from_a_late_only_bar(observed_discovery, same_day):
    workspace, provider = observed_discovery
    (workspace / "PrajnaStrategies/monthly/strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        f"    signal = context.signal_date == {DAYS[1]!r}\n"
        f"    return TargetAllocationIntent(weights={{{SZSE!r}: .5, 'CASH': .5}} if signal else None), state\n"
    )
    updated = _recovered_session(workspace, provider, "monthly", only_late=True, same_day=same_day)
    assert updated["common_interval"]["sessions"] == 20  # trusted retrospective union remains inspectable
    _, exploration = discover_observed(workspace, "monthly", updated["dev_snapshot_id"], "axis")
    assert DAYS[2] not in exploration["scoring_sessions"]
    assert [(signal["date"], signal["execution_date"]) for signal in exploration["benchmark"]["signals"]] == [
        (DAYS[0], DAYS[1]), (DAYS[3], DAYS[4]),
    ]
    attempt, = exploration["candidate"]["order_attempts"]
    assert (attempt["signal_date"], attempt["date"], attempt["expired"]) == (DAYS[1], DAYS[3], {})
    fill, = exploration["candidate"]["fills"]
    assert (fill["date"], fill["symbol"], fill["quantity"]) == (DAYS[3], SZSE, 500)


def test_generic_ml4t_observed_lookback_counts_real_bars_and_keeps_calendar_labels(observed_discovery):
    from prajna_core.adapters.ml4t_research import ML4TResearchAdapter

    workspace, provider = observed_discovery
    for index, close in ((2, 12), (3, 13), (4, 14), (6, 16), (7, 17)):
        provider.market.closes[SSE, DAYS[index]] = close
    provider.market.quotes[SSE, DAYS[5]] = None
    sync = sync_observed(workspace, provider, "single")
    adapter = ML4TResearchAdapter(workspace / "PrajnaData/dev_snapshots" / sync["dev_snapshot_id"])
    features = adapter.features(lookback=2).set_index(["date", "symbol"])
    stock = features.xs(SSE, level="symbol")
    assert DAYS[1] not in stock.index
    assert stock["past_return"].isna().loc[DAYS[3]]  # only two preceding real bars
    assert stock.loc[DAYS[4], "past_return"] == pytest.approx(0.30)
    assert features.loc[(DAYS[4], SZSE), "past_return"] == pytest.approx(0)

    training = adapter.training_set(lookback=2, horizon=1).set_index(["date", "symbol"])
    assert (DAYS[4], SSE) not in training.index  # next session lacks a label, not shifted to day 6
    assert training.loc[(DAYS[4], SZSE), "label_end"] == DAYS[5]
    assert training.loc[(DAYS[6], SSE), "label_end"] == DAYS[7]
    assert training.loc[(DAYS[6], SSE), "past_return"] == pytest.approx(1 / 6)
    assert training.loc[(DAYS[6], SSE), "forward_return"] == pytest.approx(0.0625)


@pytest.mark.parametrize("same_day", [False, True])
def test_recovered_bar_is_not_backdated_in_generic_ml4t_features(observed_discovery, same_day):
    from prajna_core.adapters.ml4t_research import ML4TResearchAdapter

    workspace, provider = observed_discovery
    provider.market.closes[SSE, DAYS[0]] = 8
    provider.market.closes[SSE, DAYS[2]] = 99
    updated = _recovered_session(workspace, provider, "single", only_late=False, same_day=same_day)
    path = workspace / "PrajnaData/dev_snapshots" / updated["dev_snapshot_id"]
    projection = ML4TResearchAdapter(path, expected_id=updated["dev_snapshot_id"])
    assert DAYS[2] in projection.projection.dev_calendar  # other symbols were timely
    features = projection.features()
    stock = features.loc[features["symbol"] == SSE].set_index("date")
    assert DAYS[2] not in stock.index
    assert stock.loc[DAYS[3], "past_return"] == pytest.approx(0.25)  # timely 8 → 10, not recovered 99


def test_recovered_entire_leg_has_retrospective_build_but_no_executable_anchor(observed_discovery):
    workspace, provider = observed_discovery
    provider.failing.add(SSE)
    args = (DATA, "sync", "--strategy", "monthly", "--date-axis", "observed_union",
            "--start", DAYS[0], "--end", DAYS[-1])
    failed = module_cli(*args, "--collected-at", COLLECTED, cwd=workspace, env=provider.env())
    assert failed.returncode == 3
    provider.failing.clear()
    updated = module_cli(*args, "--collected-at", "2026-12-01T18:00:00+08:00",
                          cwd=workspace, env=provider.env())
    assert updated.returncode == 0, (updated.stdout, updated.stderr)
    report = json.loads(updated.stdout)
    assert report["build_id"] and report["nav_start"] == DAYS[0]
    assert report["discovery_status"] == "blocked"
    assert report["discovery_reason"] == "no_point_in_time_nav_anchor"
    assert "dev_snapshot_id" not in report


@pytest.mark.isolation
@MACOS
def test_late_bar_and_retrospective_adjustment_do_not_change_prior_decision(observed_discovery):
    from prajna_core.adapters import legacy_v1
    from prajna_core.data.history_build import publish_history_build, read_history_build
    from prajna_core.data.observed_development import project_observed_build

    workspace, provider = observed_discovery
    manifest_dir = workspace / "PrajnaStrategies/single"
    manifest = manifest_dir / "manifest.yaml"
    # A one-bar per-symbol requirement must use real observations, not a
    # stale valuation carry for the absent instrument.
    manifest.write_text(manifest.read_text().replace("history_requirements: {}", "history_requirements: {bars: 1}"))
    (manifest_dir / "strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        "    view = context.calendar_cursors['observed_inputs']\n"
        "    past = {item['symbol']: item['close'] for group in context.warmup_windows['bars']\n"
        "            for item in group['rows']}\n"
        "    entries = {} if state is None else state\n"
        "    entries[context.signal_date] = {'past': past, 'current': view['same_session_bars'],\n"
        "                                    'missing': view['missing_same_session']}\n"
        f"    weight = {{{ETF!r}: .5, {SSE!r}: .5}} if len(entries) == 1 else None\n"
        "    return TargetAllocationIntent(weights=weight), entries\n"
    )
    source = sync_observed(workspace, provider, "single")
    data_root = workspace / "PrajnaData"
    lake = legacy_v1.store_root(data_root / "market_data")
    build, snapshot = read_history_build(lake, source["build_id"], observed=True)
    # A separately sealed synthetic archive version where a past stock
    # quote is first available at the third day's opening. The source
    # Build remains untouched, as does its original split receipt.
    row = next(bar for bar in build["rows"]["raw_bars"] if (bar["date"], bar["symbol"]) == (DAYS[2], SSE))
    row.update(available_at=f"{DAYS[3]}T10:00:00+08:00", availability_basis="observed_at_collection")
    for row in build["rows"]["derived"]:
        if row["symbol"] == ETF:
            row["adjusted_close"] *= 2  # raw remains 10, easily distinguishes a derived value
    with legacy_v1.writer_lock(lake):
        revision = publish_history_build(lake, build, snapshot, observed=True)
    new = project_observed_build(data_root, revision)
    _, report = discover_observed(workspace, "single", new["dev_snapshot_id"], "late")
    state = report["candidate_state"]
    assert state[DAYS[1]]["past"] == dict.fromkeys(SYMBOLS, 10)
    assert state[DAYS[2]]["current"][ETF]["close"] == 10
    assert state[DAYS[2]]["missing"] == [SSE]
    assert state[DAYS[3]]["past"][SSE] == 10
    expiry = report["candidate"]["order_attempts"][0]["expired"]
    assert expiry == {SSE: "opening_observation_not_yet_available"}
    assert {fill["symbol"] for fill in report["candidate"]["fills"]} == {ETF}
    before = module_cli(DATA, "receipt", "--receipt", source["snapshot_receipt_id"], cwd=workspace)
    after = module_cli(DATA, "receipt", "--receipt", new["snapshot_receipt_id"], cwd=workspace)
    assert before.returncode == after.returncode == 0
    old_receipt, new_receipt = (json.loads(result.stdout) for result in (before, after))
    assert old_receipt["build_id"] == source["build_id"] != new_receipt["build_id"]
    assert old_receipt["split_descriptor"]["trailing"] == new_receipt["split_descriptor"]["trailing"]
    assert old_receipt["dev_snapshot_id"] != new_receipt["dev_snapshot_id"]


@pytest.mark.isolation
@MACOS
def test_observed_proxy_open_does_not_depend_on_later_daily_volume(observed_discovery):
    workspace, provider = observed_discovery
    provider.market.quotes[ETF, DAYS[1]]["lots"] = 0
    sync = sync_observed(workspace, provider, "monthly")
    _, report = discover_observed(workspace, "monthly", sync["dev_snapshot_id"], "opening-only")
    for side in ("candidate", "benchmark"):
        assert [(f["symbol"], f["quantity"], f["price"]) for f in report[side]["fills"] if f["date"] == DAYS[1]] == [
            (ETF, 200, 20),
        ]
        assert report[side]["order_attempts"][0]["expired"] == {SSE: "missing_observed_bar"}


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("requirements", ["{status: 1}", "{bars: 30}", "{}"])
def test_observed_comparison_distinguishes_never_evaluated_from_valid_hold(observed_discovery, requirements):
    workspace, provider = observed_discovery
    package = workspace / "PrajnaStrategies/single"
    manifest = package / "manifest.yaml"
    original = manifest.read_text()
    assert "history_requirements: {}" in original
    manifest.write_text(original.replace("history_requirements: {}", f"history_requirements: {requirements}"))
    (package / "strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        "    return TargetAllocationIntent(), 'evaluated'\n"
    )
    sync = sync_observed(workspace, provider, "single")
    _, report = discover_observed(workspace, "single", sync["dev_snapshot_id"], "hold")
    ready = requirements == "{}"
    candidate = report["candidate"]
    assert not candidate["signals"]
    assert not candidate["fills"]
    assert bool(candidate["skipped_decisions"]) is not ready
    assert (candidate["evaluated_decisions"] > 0) is ready
    assert candidate["strategy_state"] == ("evaluated" if ready else None)
    assert candidate["metrics"]["complete_interval"] is ready
    assert candidate["metrics"]["raw_price_return"] == (0.0 if ready else None)
    assert candidate["metrics"]["total_return"] == (0.0 if ready else None)
    assert report["comparison"]["relative_return"] == (0.0 if ready else None)
    assert report["comparison"]["rank_eligible"] is ready


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize(("cash", "minimum_commission", "etf_weight", "expected"), [
    (2500, 5, 0.5, [(ETF, 100, 5), (SSE, 100, 5)]),
    (3000, 5, 2 / 3, [(ETF, 100, 5)]),
    (2500, 0, 0.5, [(ETF, 100, 0), (SSE, 100, 0)]),
])
def test_observed_weight_orders_use_exact_costs_and_settle_only_complete_targets(
    observed_discovery, cash, minimum_commission, etf_weight, expected,
):
    workspace, provider = observed_discovery
    for symbol in SYMBOLS:
        for day in DAYS:
            provider.market.quotes[symbol, day] = {}
    package = workspace / "PrajnaStrategies/monthly/strategy/decision.py"
    package.write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        "    state = {} if state is None else state\n"
        "    state[context.signal_date] = context.rebalance_anchor_date\n"
        f"    return TargetAllocationIntent(weights={{{ETF!r}: {etf_weight!r}, {SSE!r}: {1 - etf_weight!r}}}), state\n"
    )
    fees = observed_fee_schedule(minimum_commission)
    sync = sync_observed(workspace, provider, "monthly")
    _, report = discover_observed(
        workspace, "monthly", sync["dev_snapshot_id"], "fees", initial_cash=cash, trading_cost_policy=fees,
    )
    candidate = report["candidate"]
    assert [(f["symbol"], f["quantity"], f["fee"]) for f in candidate["fills"] if f["date"] == DAYS[1]] == expected
    assert candidate["equity_curve"][1]["cash"] == cash - sum(quantity * 10 + fee for _, quantity, fee in expected)
    attempts = candidate["order_attempts"]
    if len(expected) == 2:
        assert attempts[0]["batch_complete"] is True
        assert attempts[1]["batch_complete"] is True
        assert attempts[1]["zero_trade_satisfied"] is True
        assert report["candidate_state"][DAYS[1]] == DAYS[0]
        assert report["candidate_state"][DAYS[2]] == DAYS[1]
    else:
        assert attempts[0]["batch_complete"] is False
        assert report["candidate_state"][DAYS[1]] is None


@pytest.mark.isolation
@MACOS
def test_observed_rebalance_buys_only_with_net_realized_sale_cash(observed_discovery):
    workspace, provider = observed_discovery
    for symbol in SYMBOLS:
        for day in DAYS:
            provider.market.quotes[symbol, day] = {}
    package = workspace / "PrajnaStrategies/monthly/strategy/decision.py"
    package.write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        f"    if context.signal_date == {DAYS[0]!r}:\n"
        f"        return TargetAllocationIntent(weights={{{ETF!r}: .5, 'CASH': .5}}), state\n"
        f"    if context.signal_date == {DAYS[1]!r}:\n"
        f"        return TargetAllocationIntent(weights={{{SSE!r}: 1}}), state\n"
        "    return TargetAllocationIntent(), state\n"
    )
    fees = observed_fee_schedule(5)
    sync = sync_observed(workspace, provider, "monthly")
    _, report = discover_observed(
        workspace, "monthly", sync["dev_snapshot_id"], "net-sale", trading_cost_policy=fees,
    )
    candidate = report["candidate"]
    fills = [(f["symbol"], f["side"], f["quantity"], f["fee"])
             for f in candidate["fills"] if f["date"] == DAYS[2]]
    assert fills == [(ETF, "sell", 500, 5), (SSE, "buy", 900, 5)]
    assert candidate["equity_curve"][2]["cash"] == 985
    assert candidate["order_attempts"][1]["batch_complete"] is True



@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("signal_cutoff", ["15:30", "15:31"])
def test_observed_ledger_close_does_not_depend_on_the_signal_clock(observed_discovery, signal_cutoff):
    workspace, provider = observed_discovery
    for symbol in SYMBOLS:
        for day in DAYS:
            provider.market.quotes[symbol, day] = {}
    provider.market.quotes[ETF, DAYS[12]] = {"close": 15, "high": 15}
    provider.market.quotes[ETF, DAYS[13]] = {"close": 20, "high": 20, "open": 20}
    package = workspace / "PrajnaStrategies/single"
    manifest = package / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace(
        "schedule_policy: {}", f"schedule_policy: {{signal_cutoff: '{signal_cutoff}'}}",
    ))
    (package / "strategy/decision.py").write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        "    inputs = context.calendar_cursors['observed_inputs']['same_session_bars']\n"
        f"    timely = {ETF!r} in inputs\n"
        f"    intent = TargetAllocationIntent(weights={{{ETF!r}: 1}}) if state is None else TargetAllocationIntent()\n"
        "    return intent, {'timely': timely, 'equity': context.equity}\n"
    )
    sync = sync_observed(workspace, provider, "single")
    _, report = discover_observed(workspace, "single", sync["dev_snapshot_id"], "ledger")
    assert report["candidate_state"] == {
        "timely": signal_cutoff == "15:31", "equity": 15_000 if signal_cutoff == "15:31" else 10_000,
    }
    assert report["candidate"]["fills"][0]["quantity"] == 1000
    assert report["candidate"]["equity_curve"][-1]["nav"] == 20_000
    assert report["candidate"]["metrics"]["total_return"] == 1.0


@pytest.mark.parametrize("schedule", [
    "{signal_cutoff: '23:00', signal_timezone: America/Los_Angeles}",
    "{signal_cutoff: '09:29', signal_timezone: Asia/Shanghai}",
])
def test_observed_rejects_incompatible_trade_clock_before_market_access(observed_discovery, schedule):
    workspace, provider = observed_discovery
    manifest = workspace / "PrajnaStrategies/single/manifest.yaml"
    manifest.write_text(manifest.read_text().replace("schedule_policy: {}", f"schedule_policy: {schedule}"))
    result = module_cli(
        DATA, "sync", "--strategy", "single", "--date-axis", "observed_union", "--start", DAYS[0],
        "--end", DAYS[-1], "--collected-at", COLLECTED, cwd=workspace, env=provider.env(),
    )
    assert result.returncode == 2
    assert "Observed signals require a Shanghai after-close cutoff" in json.loads(result.stdout)["error"]
    assert provider.requests == 0



def test_observed_projection_binds_strategy_clock_without_rewriting_raw_build(observed_discovery):
    workspace, provider = observed_discovery
    first = sync_observed(workspace, provider, "single")
    manifest = workspace / "PrajnaStrategies/single/manifest.yaml"
    manifest.write_text(manifest.read_text().replace("schedule_policy: {}", "schedule_policy: {signal_cutoff: '15:30'}"))
    policy = workspace / "policy.json"
    policy.write_text(json.dumps({"runtime_revision": "clock-fixture-v1", "initial_cash": 10_000,
                                  "transaction_cost_bps": 0, "slippage_bps": 0}))
    mismatch = module_cli(
        DATA, "discover", "--strategy", "single", "--dev-snapshot", first["dev_snapshot_id"],
        "--run", "incompatible-clock", "--policy", policy, cwd=workspace,
    )
    assert mismatch.returncode == 2 and "clock differs" in json.loads(mismatch.stdout)["error"]
    retained = sync_observed(workspace, provider, "single")
    assert retained["clock_changed"] and retained["cycle_id"] == first["cycle_id"]
    assert retained["dev_snapshot_id"] == first["dev_snapshot_id"]
    assert retained["discovery_status"] == "blocked" and "new-cycle" in retained["discovery_reason"]
    second = sync_observed(workspace, provider, "single", "--new-cycle")
    assert first["build_id"] == second["build_id"]
    assert first["dev_snapshot_id"] != second["dev_snapshot_id"]
    original = module_cli(DATA, "receipt", "--receipt", first["snapshot_receipt_id"], cwd=workspace)
    assert original.returncode == 0
    assert json.loads(original.stdout)["observed_signal_clock"] == {
        "signal_cutoff": "15:31", "signal_timezone": "Asia/Shanghai",
    }
    assert second["observed_signal_clock"]["signal_cutoff"] == "15:30"


@pytest.mark.isolation
@MACOS
def test_authorized_host_repeats_strategy_preflight_and_publishes_once(observed_discovery):
    workspace, provider = observed_discovery
    provider.market.quotes.clear()
    snapshot = sync_observed(workspace, provider, "monthly")["dev_snapshot_id"]
    data = workspace / "PrajnaData"
    policy = workspace / "policy.json"
    policy.write_text(json.dumps({"runtime_revision": "synthetic-host-v1", "initial_cash": 10_000,
                                  "transaction_cost_bps": 0, "slippage_bps": 0}))
    command = (DATA, "discover", "--strategy", "monthly", "--dev-snapshot", snapshot,
               "--run", "first", "--policy", policy)
    for _ in range(2):
        refused = module_cli(*command, cwd=workspace, launcher=NESTED_CLIENT)
        assert refused.returncode == 2, (refused.stdout, refused.stderr)
        blocked = json.loads(refused.stdout)
        assert not (data / "research_runs/first").exists(), blocked
        assert not (data / "research_receipts/first.json").exists()
        assert blocked["stage"] == "strategy_preflight"
        assert blocked["data_ready"] and not blocked["environment_ready"]
        assert not blocked["backtest_completed"]
        assert "isolation" in blocked["error"].lower()
        assert "client-authorized host" in blocked["next_action"]
    # Only the caller chooses to start the same command on the authorized host.
    result = module_cli(*command, cwd=workspace)
    assert result.returncode == 0, (result.stdout, result.stderr)
    receipt = json.loads(result.stdout)
    assert receipt["data_ready"] and receipt["environment_ready"] and receipt["backtest_completed"]
    assert receipt["preflight"] == {"strategy": "passed"}
    report = json.loads((data / "research_runs/first/comparison.json").read_text())
    assert report["dev_snapshot_id"] == snapshot
    assert report["comparison"]["relative_return"] == 0
    assert report["candidate"]["equity_curve"][-1]["nav"] == 10_000
    assert json.loads((data / "research_receipts/first.json").read_text()) == receipt
    repeated = module_cli(*(arg if arg != "first" else "repeat" for arg in command), cwd=workspace)
    assert repeated.returncode == 0, repeated.stdout
    assert (data / "research_runs/repeat/comparison.json").read_bytes() == (
        data / "research_runs/first/comparison.json"
    ).read_bytes()


@pytest.mark.isolation
@MACOS
def test_script_preflight_is_distinct_from_strategy_and_never_a_comparison(observed_discovery):
    workspace, provider = observed_discovery
    snapshot = sync_observed(workspace, provider, "single")["dev_snapshot_id"]
    script = workspace / "research.py"
    script.write_text("print('synthetic result')\n")
    command = (DATA, "discover", "--script", script, "--dev-snapshot", snapshot, "--run", "script")
    refused = module_cli(*command, cwd=workspace, launcher=NESTED_CLIENT)
    assert refused.returncode == 2
    failed = json.loads(refused.stdout)
    assert failed["stage"] == "script_preflight"
    assert failed["preflight"] == {"script": "unavailable"}
    assert "client-authorized host" in failed["next_action"]
    assert not (workspace / "PrajnaData/research_runs/script").exists()
    host = module_cli(*command, cwd=workspace)
    assert host.returncode == 0, host.stdout
    receipt = json.loads(host.stdout)
    assert receipt["stdout"] == "synthetic result\n"
    assert receipt["preflight"] == {"script": "passed"}
    assert receipt["environment_ready"] and not receipt["backtest_completed"]


@pytest.mark.isolation
@MACOS
def test_script_error_never_requests_host_retry_or_clobbers_partial_work(observed_discovery):
    workspace, provider = observed_discovery
    snapshot = sync_observed(workspace, provider, "single")["dev_snapshot_id"]
    script = workspace / "research.py"
    script.write_text(
        "from pathlib import Path\n"
        "Path('note').write_text('synthetic partial')\n"
        "raise RuntimeError('Discovery sandbox installation failed')\n"
    )
    command = (DATA, "discover", "--script", script, "--dev-snapshot", snapshot, "--run", "partial")
    refused = module_cli(*command, cwd=workspace)
    assert refused.returncode == 2
    failed = json.loads(refused.stdout)
    assert failed["stage"] == "script_execution"
    assert failed["environment_ready"] and not failed["backtest_completed"]
    assert "host" not in failed["next_action"]
    assert not (workspace / "PrajnaData/research_receipts/partial.json").exists()
    assert module_cli(*command, cwd=workspace).returncode == 2
    assert (workspace / "PrajnaData/research_runs/partial/note").read_text() == "synthetic partial"


@pytest.mark.isolation
@MACOS
def test_default_basket_discovery_applies_cash_settings_without_rewriting_strategy(observed_discovery):
    workspace, provider = observed_discovery
    provider.market.quotes.clear()
    created = module_cli(DEFINE, "--pool", *SYMBOLS, "--slippage-bps", "0", "--confirm", cwd=workspace)
    assert created.returncode == 0, created.stderr
    package = workspace / "PrajnaStrategies/etf_daily"
    before = {p.name: p.read_bytes() for p in package.rglob("*") if p.is_file()}
    (workspace / ".prajna").mkdir()
    (workspace / ".prajna/defaults.json").write_text(json.dumps({
        "initial_cash": 30_000, "slippage_bps": 8, "date_axis": "authority",
    }))
    synced = module_cli(DATA, "sync", "--strategy", "etf_daily", "--start", DAYS[0], "--end", DAYS[-1],
                        "--collected-at", COLLECTED, cwd=workspace, env=provider.env())
    assert synced.returncode == 0, synced.stdout
    status = json.loads(synced.stdout)
    assert status["date_axis"] == "observed_union"
    assert status["config_sources"]["date_axis"] == "strategy"
    command = (DATA, "discover", "--strategy", "etf_daily", "--dev-snapshot", status["dev_snapshot_id"])
    for name, fee in (("normal", 5), ("zero", 0)):
        requested = () if fee else ("--transaction-cost-bps", "0")
        run = module_cli(*command, "--run", name, *requested, cwd=workspace)
        assert run.returncode == 0, run.stdout or run.stderr
        report = json.loads((workspace / f"PrajnaData/research_runs/{name}/comparison.json").read_bytes())
        assert report["effective_config"]["transaction_cost_bps"] == fee
        assert report["config_sources"]["transaction_cost_bps"] == ("platform" if fee else "request")
        assert report["config_sources"]["initial_cash"] == "workspace"
        assert report["config_sources"]["slippage_bps"] == "strategy"
        assert report["candidate"]["equity_curve"][-1]["nav"] == 30_000
        assert len(report["benchmark"]["fills"]) >= 3
        assert report["benchmark"]["equity_curve"][1]["nav"] == (29_986.5 if fee else 30_000)
    assert before == {p.name: p.read_bytes() for p in package.rglob("*") if p.is_file()}


@pytest.mark.isolation
@MACOS
def test_discovery_replays_legacy_policy_without_inheriting_new_slippage(observed_discovery):
    workspace, provider = observed_discovery
    provider.market.quotes.clear()
    # A pre-defaults package did not write an explicit date axis. The
    # observed projection was selected independently by the operator.
    manifest = workspace / "PrajnaStrategies/monthly/manifest.yaml"
    manifest.write_text("".join(line for line in manifest.read_text().splitlines(True) if "date_axis:" not in line))
    snapshot = sync_observed(workspace, provider, "monthly")["dev_snapshot_id"]
    _, reference = discover_observed(workspace, "monthly", snapshot, "explicit-zero")
    policy = workspace / "policy.json"
    old = json.loads(policy.read_bytes())
    del old["slippage_bps"]
    policy.write_text(json.dumps(old))
    command = (DATA, "discover", "--strategy", "monthly", "--dev-snapshot", snapshot)
    default = module_cli(*command, "--run", "new", cwd=workspace)
    assert default.returncode == 0, default.stdout
    runs = workspace / "PrajnaData/research_runs"
    current = json.loads((runs / "new/comparison.json").read_bytes())
    assert current["effective_config"]["slippage_bps"] == 5
    assert current["environment_lock"]
    (workspace / ".prajna").mkdir(mode=0o700, exist_ok=True)
    (workspace / ".prajna/defaults.json").write_text('{"slippage_bps": 9}')
    replay = module_cli(*command, "--policy", policy, "--run", "replay", cwd=workspace)
    assert replay.returncode == 0, replay.stdout
    report = json.loads((runs / "replay/comparison.json").read_bytes())
    assert report["effective_config"]["slippage_bps"] == 0
    assert report["config_sources"]["slippage_bps"] == "legacy_policy"
    assert report["environment_lock"] is None
    assert report["research_identity"] == reference["research_identity"]
    for side in ("candidate", "benchmark"):
        assert report[side] == reference[side]
        assert report[side]["equity_curve"][1]["nav"] == 10_000


@pytest.mark.isolation
@MACOS
def test_discovery_explicit_flat_fee_replaces_entire_dated_schedule(observed_discovery):
    workspace, provider = observed_discovery
    provider.market.quotes.clear()
    snapshot = sync_observed(workspace, provider, "monthly")["dev_snapshot_id"]
    fees = observed_fee_schedule(20)
    _, dated = discover_observed(workspace, "monthly", snapshot, "dated", trading_cost_policy=fees)
    policy = workspace / "policy.json"
    before = policy.read_bytes()
    run = module_cli(
        DATA, "discover", "--strategy", "monthly", "--dev-snapshot", snapshot, "--policy", policy,
        "--run", "flat", "--transaction-cost-bps", "0", "--slippage-bps", "0", cwd=workspace,
    )
    assert run.returncode == 0, run.stdout
    flat = json.loads((workspace / "PrajnaData/research_runs/flat/comparison.json").read_bytes())
    for side in ("candidate", "benchmark"):
        assert {fill["fee"] for fill in dated[side]["fills"]} == {20}
        assert {fill["fee"] for fill in flat[side]["fills"]} == {0}
        assert flat[side]["equity_curve"][1]["nav"] == 10_000
    assert dated["effective_config"]["trading_cost_policy"] == fees
    assert dated["config_sources"]["trading_cost_policy"] == "request"
    assert "transaction_cost_bps" not in dated["effective_config"]
    assert "trading_cost_policy" not in flat["effective_config"]
    assert flat["effective_config"]["transaction_cost_bps"] == 0
    assert dated["research_identity"] != flat["research_identity"]
    assert policy.read_bytes() == before
