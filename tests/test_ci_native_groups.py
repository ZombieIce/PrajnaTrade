"""The scheduling key is a declared public test, never a search for failed identities."""

import copy

import pytest
from scripts import ci_isolation as engine
from scripts import ci_mac as mac
from scripts import ci_native_groups as groups
from test_ci_isolation import invoke
from test_ci_isolation import suite as suite
from test_ci_mac import runtime as runtime


def plan_for(context):
    ids = {
        groups.HEAVY: "redacted",
        engine.NATIVE_SENTINEL: "redacted",
        "8" * 64: "redacted",
        "9" * 64: "redacted",
    }
    weights = engine.history_weights(mac.HISTORY, mac.HISTORY_SHA)
    return dict(
        schema=engine.SCHEMA,
        identity=context,
        inventory=ids,
        collection_skips={},
        shards=engine.split(ids, weights),
        known_weights=len(ids.keys() & weights.keys()),
        history_sha256=mac.HISTORY_SHA,
    )


def sample(plan, role, identity, binding):
    runs = []
    for name, ids, cmd in groups.schedule(plan)[role]:
        report = dict(
            exit=0,
            errors=0,
            inventory=[],
            collection_skips={},
            worker_collections=[ids],
            phases={i: [[p, "passed", 10, None] for p in engine.PHASES] for i in ids},
        )
        runs.append(
            dict(
                group=name,
                context=groups.context(plan, binding, identity, role, name, cmd),
                command=list(cmd),
                report=report,
                junit_ids=sorted(ids),
                junit_skips=[],
            )
        )
    return runs


def test_pair_freezes_all_three_or_refuses(runtime):
    p = plan_for(runtime)
    lanes = groups.schedule(p)
    assert [n for n, ids, cmd in lanes["mac_a"]] == ["H", "A"]
    assert [n for n, ids, cmd in lanes["mac_b"]] == ["B"]
    rows = [row for lane in lanes.values() for row in lane]
    assert rows[0][1] == [groups.HEAVY] and rows[0][2][3] == "1"
    assert rows[1][2] == rows[2][2] == engine.RUN
    assert sorted(i for _, ids, _ in rows for i in ids) == sorted(p["inventory"])
    bad = copy.deepcopy(p)
    del bad["inventory"][groups.HEAVY]
    for shard in bad["shards"]:
        if groups.HEAVY in shard:
            shard.remove(groups.HEAVY)
    with pytest.raises(ValueError):
        groups.schedule(bad)


@pytest.mark.parametrize(
    "change", ["missing", "repeat", "order", "identity", "argv", "skip", "phase", "workers", "exit"]
)
def test_incomplete_or_mismatched_group_blocks_entire_arm(runtime, change):
    plan = plan_for(runtime)
    rows = sample(plan, "mac_a", runtime, "this-attempt")
    assert groups.verify(plan, "mac_a", runtime, "this-attempt", rows)
    if change == "missing":
        rows.pop()
    if change == "repeat":
        rows[1] = rows[0]
    if change == "order":
        rows.reverse()
    if change == "identity":
        rows[0]["context"] = "prior"
    if change == "argv":
        rows[0]["command"] = list(engine.RUN)
    if change == "skip":
        rows[0]["junit_skips"] = ["unapproved"]
    if change == "phase":
        rows[0]["report"]["phases"][groups.HEAVY].pop()
    if change == "workers":
        rows[0]["report"]["worker_collections"] *= 2
    if change == "exit":
        rows[0]["report"]["exit"] = 1
    with pytest.raises(ValueError):
        groups.verify(plan, "mac_a", runtime, "this-attempt", rows)


def test_arm_budget_never_restarts_or_launches_after_deadline(monkeypatch):
    import time

    def must_not_launch(*args, **kwargs):
        pytest.fail("an exhausted arm started a new subprocess")

    monkeypatch.setattr(engine.ci, "supervised_pytest", must_not_launch)
    with pytest.raises(ValueError, match="budget exhausted"):
        engine.probe(engine.RUN, assignment=[groups.HEAVY], deadline=time.monotonic()-1)


def test_real_xdist_h_a_b_verify_against_actual_collected_subset(suite, monkeypatch):
    """Four deliberately invented cases; verify wiring, not hosted or product acceptance."""
    import hashlib
    import os

    monkeypatch.chdir(suite)
    for key in tuple(os.environ):
        if key.startswith(("PYTEST_", "GITHUB_", "PYTHONPATH", "CI_", "RUNNER_")):
            monkeypatch.delenv(key)
    # The production declaration is untouched; the local four-case checkout contains only invented cases.
    monkeypatch.setattr(groups, "HEAVY", hashlib.sha256(b"tests/test_native.py::test_b").hexdigest())
    invoke(suite, "collect", suite.parent / "local.json")
    plan = engine.read(suite.parent / "local.json")
    observed = {}
    for job in ("mac_a", "mac_b"):
        rows = groups.execute(plan, job, plan["identity"], "invented-attempt", mac.junit_node_ids)
        phases = groups.verify(plan, job, plan["identity"], "invented-attempt", rows)
        assert observed.keys().isdisjoint(phases)
        observed.update(phases)
    assert sorted(observed) == sorted(plan["inventory"]) and len(observed) == 4
