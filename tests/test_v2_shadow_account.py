"""Operator-only accounting on synthetic frozen releases; no live feeds or brokers."""

import json

import pytest
from cli_helpers import module_cli
from test_v2_observed_validation import (
    DATA,
    DAYS,
    MACOS,
    POOL,
    ETFMarket,
    LoopbackProvider,
    discover,
    operator,
    research,
)

SHADOW = "prajna_core.shadow.cli"


def shadow(root, *args, code=0, env=None):
    result = module_cli(SHADOW, *args, cwd=root, timeout=120, env=env)
    assert result.returncode == code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def test_shadow_rejects_unapproved_release_before_reading_a_build_or_starting_an_account(tmp_path):
    (tmp_path / "PrajnaData").mkdir()
    (tmp_path / "PrajnaStrategies").mkdir()
    denied = shadow(tmp_path, "step", "--release", "a" * 64, "--mode", "replay", "--build", "b" * 64, code=2)
    assert "approved release" in denied["error"]
    assert {"scope", "data_kind", "mode", "release_id"}.isdisjoint(denied)
    assert not (tmp_path / "PrajnaData/shadow_ledgers").exists()


def approve(root, run="first", strategy="funds"):
    identity = operator(root, "freeze", "--strategy", strategy, "--run", run)["candidate_digest"]
    tested = operator(root, "run", "--candidate", identity, "--authorization-id", run, "--acknowledge-overlap")
    return operator(root, "admit", "--candidate", identity, "--receipt", tested["validation_receipt_id"],
                    "--approved-by", "synthetic-reviewer", "--admission-id", run, "--confirm")


def observed_feed(root, days, *, gaps=()):
    # A separate source strategy publishes a checked Build without touching funds' research cycle.
    from test_v2_auto_history_cli import DEFINE

    defined = module_cli(DEFINE, "--strategies-root", root / "PrajnaStrategies", "--strategy-id", "feed",
                         "--pool", *POOL, "--frequency", "1d", "--confirm", cwd=root)
    assert defined.returncode == 0, defined.stderr
    market = ETFMarket(days)
    for symbol in POOL:
        for day in days:
            market.closes[symbol, day] = 10
    for day in gaps:
        market.quotes["513300", day] = None
    server = LoopbackProvider(market)
    try:
        sync = module_cli(DATA, "sync", "--strategy", "feed", "--start", days[0], "--end", days[-1],
                          "--collected-at", "2026-12-12T18:00:00+08:00", cwd=root, env=server.env())
        assert sync.returncode == 0, sync.stdout
        return json.loads(sync.stdout)["build_id"]
    finally:
        server.close()


@pytest.mark.isolation
@MACOS
def test_simulated_step_is_funded_from_the_approved_release_and_never_becomes_forward(tmp_path):
    research(tmp_path)
    release = approve(tmp_path)
    build = observed_feed(tmp_path, [*DAYS, "2026-11-26", "2026-11-27"])
    target = ("--release", release["release_id"])
    denied = shadow(tmp_path, "step", *target, "--mode", "forward", "--build", build, code=2)
    assert "real data" in denied["error"]
    # Edits cannot inherit human approval. Running the old ID uses only its old bundle.
    (tmp_path / "PrajnaStrategies/funds/strategy/decision.py").write_text("raise AssertionError()")
    (tmp_path / ".prajna/defaults.json").write_text('{"initial_cash": 7}')
    replay = (*target, "--mode", "replay")
    assert shadow(tmp_path, "report", *replay)["status"] == "not_started"
    step = shadow(tmp_path, "step", *replay, "--build", build)
    assert step["status"] == "committed"
    assert step["mode"] == "replay" and step["data_kind"] == "synthetic"
    assert step["as_of_session"] == "2026-11-26"
    assert step["release_id"] == release["release_id"]
    assert step["candidate_digest"] == release["candidate_digest"]
    report = shadow(tmp_path, "report", *replay)
    assert report["display_labels"]["strategy_code"] == "策略代码"
    day, = report["days"]
    assert day["candidate"]["strategy_state"] == DAYS[-1]
    for side, lots in (("candidate", [1500, 1500, 0]), ("benchmark", [1000, 1000, 1000])):
        assert day[side]["attempt"]["signal_date"] == DAYS[-1]
        assert day[side]["equity"]["shares"] == dict(zip(POOL, lots, strict=True))
        assert day[side]["equity"]["cash"] == 0
        assert day[side]["equity"]["nav"] == 30000
        assert step[side]["nav"] == 30000


@pytest.mark.isolation
@MACOS
def test_two_releases_have_independent_pending_intents_states_and_ledgers(tmp_path):
    research(tmp_path)
    first = approve(tmp_path)
    package = tmp_path / "PrajnaStrategies/funds/strategy/decision.py"
    package.write_text(
        "from prajna_core.contracts import TargetAllocationIntent\n"
        "def decide(context, state, params):\n"
        "    if state is None: return TargetAllocationIntent(weights={'511260': 1}), 1\n"
        "    if state == 1: return TargetAllocationIntent(weights={'518880': 1}), 2\n"
        "    return TargetAllocationIntent(), state + 1\n"
    )
    discover(tmp_path, "changed", "half")
    second = approve(tmp_path, "changed")
    build = observed_feed(tmp_path, [*DAYS, "2026-11-26", "2026-11-27"])
    old = ("--release", first["release_id"], "--mode", "replay")
    new = ("--release", second["release_id"], "--mode", "replay")
    step = ("--build", build, "--through", "2026-11-26")
    saved = shadow(tmp_path, "step", *old, *step)
    assert shadow(tmp_path, "report", *new)["status"] == "not_started"
    today = shadow(tmp_path, "step", *new, *step)
    assert today["pending_intents"]["candidate"]["execution_date"] is None
    assert today["pending_intents"]["candidate"]["target_weights"] == {"518880": 1}
    assert today["candidate"]["positions"]["511260"]["quantity"] == 3000
    duplicate = shadow(tmp_path, "step", *new, *step)
    assert duplicate["advanced"] == [] and duplicate["ledger_digest"] == today["ledger_digest"]
    next_day = shadow(tmp_path, "step", *new, "--build", build)
    assert next_day["candidate"]["positions"]["518880"]["quantity"] == 3000
    assert next_day["pending_intents"]["candidate"] is None
    start, end = shadow(tmp_path, "report", *new)["days"]
    assert start["initial_intents"]["candidate"]["target_weights"] == {"511260": 1}
    assert start["candidate"]["strategy_state"] == 2
    assert end["candidate"]["strategy_state"] == 3
    assert end["candidate"]["attempt"]["signal_date"] == start["date"]
    assert shadow(tmp_path, "report", *old)["ledger_digest"] == saved["ledger_digest"]
