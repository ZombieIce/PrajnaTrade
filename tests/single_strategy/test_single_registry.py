"""Only an invented external strategy and synthetic order context."""
import json
import sys
import tempfile

import pytest

from prajna.contracts import DecisionContext
from prajna.registry.packages import load_package, strategies_root
from prajna.registry.runner import IsolationUnavailable, RestrictedRunner, inject_history


@pytest.fixture
def strategy(tmp_path):
    root = tmp_path / "strategies"
    root.mkdir()
    strategy = strategies_root(root) / "example"
    strategy.mkdir()
    manifest = dict(strategy_id="example", market="cn_etf", warmup_sessions=1, history_requirements={"bars": 1},
                    benchmark="510300", execution_policy="actual-open-lot-v1", schedule_policy={},
                    plugin_entrypoint="decision:decide", parameter_schema=dict(type="object", properties={
                        "weight": dict(type="number", default=0.4, minimum=0, maximum=1)}),
                    data_requirements=[dict(market="cn_etf", universe=["510300"], history_range="auto",
                                            data_kinds=["bars"], frequency="1d", price_basis="unadjusted")])
    (strategy / "manifest.yaml").write_text(json.dumps(manifest))
    (strategy / "decision.py").write_text("""from prajna.contracts import TargetAllocationIntent
def decide(context, state, params):
    weight = params["weight"]
    return TargetAllocationIntent(weights={"510300": weight, "CASH": 1-weight}), context.history_windows["bars"][0]
""")
    return load_package(strategy)


def context():
    return DecisionContext(signal_date="2025-01-03", cash=100, shares={}, equity=100, month_session=1,
                           week_start=True, rebalance_anchor_date=None, previous_order_attempted=None,
                           last_filled_target=None, last_monthly_filled_target=None, prior_close_weights=None)


def test_scope_and_parameters_before_launch(strategy):
    with pytest.raises(ValueError):
        strategy.normalized_parameters({"weight": 3})
    with pytest.raises(ValueError, match="prior approval"):
        with RestrictedRunner().replay(strategy, {"weight": 0.5}, expected_identity=strategy.identity()):
            pytest.fail("different approval")
    with pytest.raises(ValueError, match="strictly before"):
        inject_history(strategy, context(), {"bars": [{"session": "2025-01-03"}]})


def test_no_isolation_no_strategy(strategy, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(IsolationUnavailable):
        with RestrictedRunner().replay(strategy, {}, expected_identity=strategy.identity()):
            pytest.fail("missing sandbox")


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="native sandbox")
@pytest.mark.parametrize("folder", ["ascii", "中文临时目录", '中文"\\路径'],
                         ids=["ascii", "unicode", "unicode-escaped"])
def test_external_package_in_restricted_runtime(strategy, tmp_path, monkeypatch, folder):
    scratch = tmp_path / folder
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    marker = tmp_path / "outside-stage"
    marker.write_text("unchanged")
    decision = tmp_path / "strategies/example/decision.py"
    checks = """
import errno
import socket
import subprocess
def denied(operation):
    try:
        operation()
    except OSError as exc:
        assert exc.errno in (errno.EPERM, errno.EACCES)
    else:
        raise AssertionError("unexpected permission")
def read():
    with open({marker!r}, "rb") as stream:
        stream.read()
def write():
    with open({marker!r}, "wb") as stream:
        stream.write(b"unexpected")
def network():
    with socket.socket() as sock:
        sock.connect(("127.0.0.1", 9))
def spawn():
    subprocess.run(["/usr/bin/true"], check=True)
for check in (read, write, network, spawn):
    denied(check)
"""
    decision.write_text(checks.format(marker=str(marker)) + decision.read_text())
    strategy = load_package(decision.parent)
    runner = RestrictedRunner()
    with runner.replay(strategy, {}, expected_identity=strategy.identity()) as decide:
        intent, state = decide(context(), None, history={"bars": [{"session": "2025-01-02"}]})
        assert state == "2025-01-02" and intent.weights["510300"] == 0.4
        assert runner.preflight_passed
    assert marker.read_text() == "unchanged"


@pytest.fixture
def locked(tmp_path, strategy):
    from prajna.contracts.schema import digest
    from prajna.registry.compute import _hash, _runtime

    package = tmp_path / "strategies/example"
    (package / "requirements.txt").write_text("demo-lib>=1\n")
    decision = package / "decision.py"
    decision.write_text("import demo_lib\n" + decision.read_text().replace('weight = params["weight"]', 'weight = demo_lib.weight'))
    store = tmp_path / ".prajna/environments"
    store.parent.mkdir(mode=0o700)
    store.mkdir(mode=0o700)
    directory = store / "stage"
    library = directory / "lib"
    library.mkdir(parents=True)
    module = library / "demo_lib.py"
    module.write_text("weight = 0.75\n")
    module.chmod(0o400)
    body = dict(scope="strategy_compute", data_kind="configuration", runtime=_runtime(),
                requirements=["demo-lib>=1"], packages={"demo-lib": "1.0"},
                contents=digest({module.name: _hash(module)}))
    key = digest(body)
    record = directory / "lock.json"
    record.write_text(json.dumps(body))
    record.chmod(0o400)
    library.chmod(0o500)
    directory.chmod(0o500)
    directory.rename(store / key)
    yield package, key, store / key / "lib/demo_lib.py"
    (store / key).chmod(0o700)
    (store / key / "lib").chmod(0o700)


def test_offline_lock_requires_explicit_workspace_and_unchanged_library(tmp_path, locked):
    package, key, module = locked
    unbound = load_package(package)
    with pytest.raises(ValueError):
        unbound.verified_library()
    with pytest.raises(ValueError):
        load_package(package, environment_lock=key)
    bound = load_package(package, environment_lock=key, workspace=tmp_path)
    assert bound.verified_library() == module.parent and bound.identity() != unbound.identity()
    (package / "requirements.txt").write_text("demo-lib>=2\n")
    with pytest.raises(ValueError):
        load_package(package, environment_lock=key, workspace=tmp_path).verified_library()
    module.chmod(0o600)
    module.write_text("weight = 1.0\n")
    module.chmod(0o400)
    with pytest.raises(ValueError):
        bound.verified_library()


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="native sandbox")
def test_verified_dependencies_in_sandbox(tmp_path, locked):
    package, key, _ = locked
    bound = load_package(package, environment_lock=key, workspace=tmp_path)
    with RestrictedRunner().replay(bound, {}, expected_identity=bound.identity()) as decide:
        intent, _ = decide(context(), None, history={"bars": [{"session": "2025-01-02"}]})
        assert intent.weights["510300"] == 0.75


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="native sandbox")
@pytest.mark.parametrize("statement", [
    "open({marker!r}).read()",
    "open({marker!r}, 'w').write('unexpected')",
    "def normalize_plugin_parameters(params): return dict(weight=1)",
])
def test_plugin_refuses_off_scope_io_or_rewritten_parameters(tmp_path, strategy, statement):
    from prajna.registry.worker_protocol import PluginExecutionError

    marker = tmp_path / "synthetic"
    marker.write_text("unchanged")
    package = tmp_path / "strategies/example"
    decision = package / "decision.py"
    decision.write_text(statement.format(marker=str(marker)) + "\n" + decision.read_text())
    sealed = load_package(package)
    with pytest.raises(PluginExecutionError):
        with RestrictedRunner().replay(sealed, {}, expected_identity=sealed.identity()):
            pytest.fail("unexpected access")
    assert marker.read_text() == "unchanged"


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="native sandbox")
def test_external_strategy_uses_only_staged_features(tmp_path, strategy):
    package = tmp_path / "strategies/example"
    (package / "decision.py").write_text("""from importlib.util import find_spec
from prajna.contracts import TargetAllocationIntent
from prajna.features import evaluate_context

def decide(context, state, params):
    assert find_spec("prajna.registry") is None
    assert find_spec("prajna.app") is None
    values = evaluate_context(context, "510300", "etf_close / lag(etf_close, 1) - 1")
    if values[-1]["value"] is not None:
        factor = context.calendar_cursors["observed_inputs"]["factor"]
        assert set(factor) == {"id", "history", "fields", "values"}
        assert factor["values"]["510300"] == values[-1]["value"]
        assert factor["history"] == 2 and tuple(factor["fields"]) == ("etf_close",)
    return TargetAllocationIntent(), values[-1]
""")
    from prajna.decision import decide
    from prajna.engine import initial, step
    from prajna.market.pit import observed_signal_clock, observed_signal_cutoff
    from prajna.portfolio import Portfolio

    bound = load_package(package)
    days = ["2025-01-02", "2025-01-03", "2025-01-06"]
    grant = dict(calendar=days, period=1, symbols=["510300"])
    facts = []
    for day, price in zip(days, ["10", "10.30", "99"], strict=True):
        cutoff = observed_signal_cutoff(day, observed_signal_clock())
        for field, value in (("etf_open", "10"), ("etf_close", price), ("suspended", False)):
            facts.append(dict(session=day, field=field, symbol="510300", value=value, available_at=cutoff.isoformat()))
    panel = Portfolio(grant, dict(observations=facts, share_events=[]))
    day = days[1]
    book = step(initial(lot=100), day, "close", {})
    with RestrictedRunner().replay(bound, {}, expected_identity=bound.identity()) as callback:
        cutoff = observed_signal_cutoff(day, observed_signal_clock())
        from prajna.features import definition

        spec = definition("momentum", 1, etf=True)
        with pytest.raises(ValueError):
            decide(panel, 0, cutoff, 1, book, callback, factor=dict(spec, horizons=[]))
        _, memory = decide(panel, 0, cutoff, 1, book, callback, factor=spec)
        assert memory["strategy_state"] == dict(session=day, value=pytest.approx(0.03), reason=None)

        halted = [*facts[:3], dict(facts[5], value=True), *facts[6:]]
        suspended = Portfolio(grant, dict(observations=halted, share_events=[]))
        _, memory = decide(suspended, 0, cutoff, 1, book, callback)
        assert memory["strategy_state"]["value"] is None

        # Unverified historical observations cannot be used as timely inputs.
        facts[1]["available_at"] = "2025-01-02T15:32:00+08:00"
        late = Portfolio(grant, dict(observations=facts, share_events=[], exploration_only=True))
        _, memory = decide(late, 0, cutoff, 1, book, callback)
        assert memory["strategy_state"]["value"] is None
        assert memory["strategy_state"]["reason"] == "no_visible_observation"


def test_subset_manifest_opt_in(strategy):
    from dataclasses import replace

    req, = strategy.manifest.data_requirements
    assert not req.allow_subset and "allow_subset" not in req.to_json()
    flexible = replace(req, allow_subset=True)
    assert flexible.to_json()["allow_subset"] is True
    with pytest.raises(ValueError, match="allow_subset"):
        replace(req, allow_subset=1)
