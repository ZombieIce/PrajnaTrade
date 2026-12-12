"""Public mixed-basket observed sync and native restricted Discovery acceptance."""

import json
import sys
from datetime import date, timedelta

import pytest
from cli_helpers import module_cli
from test_v2_auto_history_cli import COLLECTED, DATA, DEFINE, LoopbackProvider, Market
from test_v2_observed_history_cli import SYMBOLS

MACOS = pytest.mark.skipif(sys.platform != "darwin", reason="macOS restricted Discovery required")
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


def sync_observed(workspace, provider, name):
    result = module_cli(
        DATA, "sync", "--strategy", name, "--date-axis", "observed_union", "--start", DAYS[0],
        "--end", DAYS[-1], "--collected-at", COLLECTED, cwd=workspace, env=provider.env(),
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def discover_observed(workspace, manifest_id, dev_id, name):
    policy = workspace / "policy.json"
    policy.write_text(json.dumps({"runtime_revision": "observed-fixture-v1",
                                 "initial_cash": 10_000, "transaction_cost_bps": 0}))
    result = module_cli(
        DATA, "discover", "--strategy", manifest_id, "--dev-snapshot", dev_id,
        "--run", name, "--policy", policy, cwd=workspace,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    return json.loads(result.stdout), json.loads(
        (workspace / "PrajnaData/research_runs" / name / "comparison.json").read_bytes()
    )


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


def _recovered_session(workspace, provider, manifest, *, only_late):
    late_day = DAYS[2]  # first observed session in November absent the outage
    provider.market.quotes[SSE, DAYS[1]] = {"close": 10}
    if only_late:
        provider.market.quotes[ETF, late_day] = provider.market.quotes[SZSE, late_day] = None
    provider.failing_windows.add((SSE, late_day, late_day))
    args = (DATA, "sync", "--strategy", manifest, "--date-axis", "observed_union",
            "--start", late_day, "--end", late_day)
    failed = module_cli(*args, "--collected-at", f"{late_day}T18:00:00+08:00",
                        cwd=workspace, env=provider.env())
    assert failed.returncode == 3 and json.loads(failed.stdout)["status"] == "retryable_failure"
    provider.failing_windows.clear()
    # Recover on November 4 during the Development period, not after its cut.
    revised = module_cli(*args, "--collected-at", f"{DAYS[4]}T18:00:00+08:00",
                         cwd=workspace, env=provider.env())
    assert revised.returncode == (2 if only_late else 0), (revised.stdout, revised.stderr)
    return sync_observed(workspace, provider, manifest)


@pytest.mark.isolation
@MACOS
def test_observed_monthly_axis_does_not_acquire_a_new_session_from_a_late_only_bar(observed_discovery):
    workspace, provider = observed_discovery
    updated = _recovered_session(workspace, provider, "monthly", only_late=True)
    assert updated["common_interval"]["sessions"] == 20  # trusted retrospective union remains inspectable
    _, exploration = discover_observed(workspace, "monthly", updated["dev_snapshot_id"], "axis")
    assert DAYS[2] not in exploration["scoring_sessions"]
    assert [(signal["date"], signal["execution_date"]) for signal in exploration["benchmark"]["signals"]] == [
        (DAYS[0], DAYS[1]), (DAYS[3], DAYS[4]),
    ]


def test_recovered_bar_is_not_backdated_in_generic_ml4t_features(observed_discovery):
    from prajna_core.adapters.ml4t_research import ML4TResearchAdapter

    workspace, provider = observed_discovery
    updated = _recovered_session(workspace, provider, "single", only_late=False)
    path = workspace / "PrajnaData/dev_snapshots" / updated["dev_snapshot_id"]
    projection = ML4TResearchAdapter(path, expected_id=updated["dev_snapshot_id"])
    assert DAYS[2] in projection.projection.dev_calendar  # other symbols were timely
    features = projection.features()
    stock = features.loc[features["symbol"] == SSE].set_index("date")
    assert DAYS[2] not in stock.index
    assert stock["past_return"].isna().loc[DAYS[3]]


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
