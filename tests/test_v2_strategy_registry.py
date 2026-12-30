import shutil
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from prajna_core.contracts import (
    CandidateDigest,
    DataSnapshot,
    DateRange,
    DecisionContext,
    SplitDescriptor,
)
from prajna_core.registry import (
    IsolationUnavailable,
    PluginExecutionError,
    RestrictedRunner,
    StrategyPackage,
    inject_history,
    load_package,
    scan_packages,
    strategies_root,
)

TEMPLATE = Path(__file__).resolve().parents[1] / "examples/strategies/demo_template"


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "PrajnaStrategies"
    shutil.copytree(TEMPLATE, root / "demo_template")
    return root


def test_external_template_identity_is_pure_and_includes_helpers_and_config(workspace):
    package_dir = workspace / "demo_template"
    sentinel = workspace / "executed"
    entrypoint = package_dir / "strategy/decision.py"
    entrypoint.write_text(
        f"open({str(sentinel)!r}, 'w').write('unsafe')\n" + entrypoint.read_text()
    )
    package = load_package(package_dir)
    original = package.identity()
    assert package.manifest.strategy_id == "demo_template"
    assert scan_packages(workspace)[0].identity() == original
    assert not sentinel.exists()

    helper = package_dir / "strategy/helpers.py"
    helper.write_text(helper.read_text() + "\n# synthetic helper changed\n")
    changed_code = load_package(package_dir).identity()
    assert changed_code != original
    config = package_dir / "config/parameters.json"
    config.write_text('{"cash_weight": 0.75}\n')
    assert load_package(package_dir).identity() != changed_code
    assert package.identity({"cash_weight": 0.5}) != original
    assert not sentinel.exists()


def test_workspace_requires_explicit_external_root(workspace, monkeypatch):
    monkeypatch.delenv("PRAJNA_STRATEGIES_DIR", raising=False)
    with pytest.raises(ValueError, match="strategies-root"):
        strategies_root()
    with pytest.raises(ValueError, match="public"):
        scan_packages(TEMPLATE.parents[2])
    monkeypatch.setenv("PRAJNA_STRATEGIES_DIR", str(workspace))
    assert scan_packages()[0].manifest.strategy_id == "demo_template"
    assert strategies_root(workspace) == workspace.resolve()


def test_public_repository_copy_is_not_a_private_workspace(workspace):
    public = workspace.parent / "public-platform-copy"
    (public / "src/prajna_core").mkdir(parents=True)
    (public / "src/prajnatrade").mkdir()
    (public / "pyproject.toml").write_text('[project]\nname = "prajnatrade"\n')
    with pytest.raises(ValueError, match="public"):
        strategies_root(public)


def test_invalid_manifest_and_remote_schema_never_load(workspace, monkeypatch):
    def forbidden_request(*args, **kwargs):
        pytest.fail("Manifest validation must not retrieve schema references")

    monkeypatch.setattr("urllib.request.urlopen", forbidden_request)
    manifest = workspace / "demo_template/manifest.yaml"
    manifest.write_text(manifest.read_text().replace("warmup_sessions: 2", "warmup_sessions: -1"))
    with pytest.raises(ValueError, match="warmup_sessions"):
        load_package(manifest.parent)
    manifest.write_text(
        TEMPLATE.joinpath("manifest.yaml").read_text().replace(
            "type: object", '$ref: "https://invalid.example/schema.json"\n  type: object', 1
        )
    )
    with pytest.raises(ValueError, match="references"):
        load_package(manifest.parent)


def test_symlink_helper_cannot_escape_sealed_package(workspace, tmp_path):
    secret = tmp_path / "synthetic-credential"
    secret.write_text("synthetic")
    (workspace / "demo_template/strategy/credential.py").symlink_to(secret)
    with pytest.raises(ValueError, match="symlink"):
        load_package(workspace / "demo_template")


def test_sealed_package_detaches_sources_and_rejects_escape_paths(workspace):
    loaded = load_package(workspace / "demo_template")
    sources = dict(loaded.sources)
    package = StrategyPackage(loaded.manifest, sources, {})
    identity = package.identity()
    sources["strategy/helpers.py"] = b"raise RuntimeError('changed')"
    assert package.identity() == identity
    with pytest.raises(ValueError, match="package-relative"):
        replace(package, sources={"../escape.py": b"pass"})


def test_registry_cli_has_no_implicit_workspace(workspace, monkeypatch, capsys):
    from prajna_core.registry.__main__ import main

    monkeypatch.delenv("PRAJNA_STRATEGIES_DIR", raising=False)
    with pytest.raises(SystemExit) as result:
        main([])
    assert result.value.code == 2
    assert "strategies-root" in capsys.readouterr().err
    assert main(["--strategies-root", str(workspace)]) == 0
    assert '"strategy_id": "demo_template"' in capsys.readouterr().out


def context():
    return DecisionContext(
        signal_date="2020-01-06", cash=1000, shares={}, equity=1000, month_session=3,
        week_start=True, rebalance_anchor_date=None, previous_order_attempted=None,
        last_filled_target=None, last_monthly_filled_target=None, prior_close_weights=None,
    )


def test_unavailable_os_isolation_refuses_all_plugin_execution(workspace, monkeypatch):
    monkeypatch.setattr("prajna_core.registry.runner.sys.platform", "linux")
    package = load_package(workspace / "demo_template")
    runner = RestrictedRunner()
    with pytest.raises(IsolationUnavailable, match="unavailable"):
        runner.normalize_plugin_parameters(package)
    with pytest.raises(IsolationUnavailable, match="unavailable"):
        runner.decide(package, context(), None)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS bootstrap failure simulation")
def test_sandbox_install_failure_never_imports_package(workspace, monkeypatch):
    sentinel = workspace / "executed"
    path = workspace / "demo_template/strategy/decision.py"
    path.write_text(f"""
open({str(sentinel)!r}, "w").write("unsafe")

def decide(context, strategy_state, params):
    pass
""")
    monkeypatch.setattr("prajna_core.registry.runner.sys.platform", "darwin")
    monkeypatch.setattr(
        "prajna_core.registry.runner.ctypes.util.find_library",
        lambda name: "/nonexistent-prajna-sandbox-library.dylib",
    )
    with pytest.raises(IsolationUnavailable, match="preflight"):
        RestrictedRunner().normalize_plugin_parameters(load_package(path.parent.parent))
    assert not sentinel.exists()


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox required")
def test_multifile_template_runs_with_sealed_code_and_canonical_parameters(workspace):
    package = load_package(workspace / "demo_template")
    runner = RestrictedRunner()
    runner.check_available()
    assert runner.normalize_plugin_parameters(package) == {"cash_weight": 1}
    intent, state = runner.decide(
        package, context(), {"synthetic": True}, expected_identity=package.identity(),
        history={"bars": [
            {"session": "2020-01-02", "close": 1},
            {"session": "2020-01-03", "close": 2},
        ]},
    )
    assert intent.weights == {"SYNTHETIC_ETF": 0, "CASH": 1}
    assert state == {"synthetic": True}


def test_orchestrator_history_is_declaration_and_cutoff_bound(workspace):
    package = load_package(workspace / "demo_template")
    history = {"bars": [
        {"session": "2019-12-31", "close": 9},
        {"session": "2020-01-02", "close": 1},
        {"session": "2020-01-03", "close": 2},
    ]}
    injected = inject_history(package, context(), history)
    assert injected.history_windows == {"bars": ("2020-01-02", "2020-01-03")}
    assert [row["close"] for row in injected.warmup_windows["bars"]] == [1, 2]
    with pytest.raises(TypeError):
        injected.warmup_windows["bars"][0]["close"] = 99
    with pytest.raises(ValueError, match="Insufficient"):
        inject_history(package, context(), {"bars": history["bars"][-1:]})
    with pytest.raises(ValueError, match="strictly before"):
        inject_history(package, context(), {"bars": [
            {"session": "2020-01-03"}, {"session": "2020-01-06"},
        ]})


@pytest.mark.parametrize("changed", ["helper", "config", "rules"])
def test_package_change_invalidates_frozen_candidate(workspace, changed):
    package_dir = workspace / "demo_template"
    original = load_package(package_dir).identity()
    snapshot = DataSnapshot(
        build_id="synthetic-build", snapshot_id="synthetic-snapshot",
        trading_calendar=["2020-01-02", "2020-01-03"], as_of="2020-01-03",
        split_descriptor=SplitDescriptor(
            development=DateRange("2020-01-02", "2020-01-02"),
            trailing=DateRange("2020-01-03", "2020-01-03"),
            development_hash="synthetic-dev", trailing_hash="synthetic-trailing",
        ),
    )
    candidate = CandidateDigest(
        strategy_code_identity=original, runtime_identity={"engine": "synthetic"},
        execution_rules={"policy": "actual-open-lot-v1"}, valuation_rules={},
        cost_rules={}, data_snapshot=snapshot, split_identity=snapshot.split_identity,
    )
    if changed == "helper":
        path = package_dir / "strategy/helpers.py"
        path.write_text(path.read_text() + "\n# synthetic change\n")
    elif changed == "config":
        (package_dir / "config/parameters.json").write_text('{"cash_weight": 0.25}')
    else:
        path = package_dir / "manifest.yaml"
        path.write_text(path.read_text().replace("monthly_decision_session: 1", "monthly_decision_session: 2"))
    identity = load_package(package_dir).identity()
    assert replace(candidate, strategy_code_identity=identity).identity != candidate.identity


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox required")
def test_changed_package_cannot_reuse_prior_approval(workspace):
    path = workspace / "demo_template"
    approved_identity = load_package(path).identity()
    (path / "config/parameters.json").write_text('{"cash_weight": 0.25}')
    changed = load_package(path)
    runner = RestrictedRunner()
    for action in (
        lambda: runner.normalize_plugin_parameters(changed, expected_identity=approved_identity),
        lambda: runner.decide(changed, context(), None, expected_identity=approved_identity),
    ):
        with pytest.raises(ValueError, match="prior approval"):
            action()


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox required")
def test_import_normalization_and_decision_deny_private_paths_and_writes(
    workspace, tmp_path, monkeypatch,
):
    package_dir = workspace / "demo_template"
    private = tmp_path / "PrajnaData"
    runtime = tmp_path / "python-runtime"
    read_paths = [
        private / "market_data/builds/full.parquet",
        private / "fetch_credentials.json",
        private / "trusted_store/trailing.json",
        private / "shadow_ledgers/other/shadow.sqlite",
        private / "knowledge/store/index.sqlite",
        runtime / "site-packages/synthetic_credential.json",
    ]
    write_paths = [
        tmp_path / "research_runs/result.json",
        private / "knowledge/published/forged.md",
    ]
    for path in [*read_paths, *write_paths]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic-private-content")
    monkeypatch.setenv("PRAJNA_SYNTHETIC_CREDENTIAL", "synthetic-secret")
    monkeypatch.setattr("prajna_core.registry.runner.sysconfig.get_path", lambda name: str(runtime))
    (package_dir / "strategy/probes.py").write_text(f"""
import os
import socket

READ_PATHS = {list(map(str, read_paths))!r}
WRITE_PATHS = {list(map(str, write_paths))!r}

def probe():
    results = []
    for path in READ_PATHS:
        try:
            with open(path, "rb") as stream:
                stream.read()
        except PermissionError:
            results.append(True)
        else:
            results.append(False)
    for path in WRITE_PATHS:
        try:
            with open(path, "w") as stream:
                stream.write("forged")
        except PermissionError:
            results.append(True)
        else:
            results.append(False)
    try:
        with socket.socket() as connection:
            connection.connect(("127.0.0.1", 9))
    except PermissionError:
        results.append(True)
    else:
        results.append(False)
    results.append(os.environ.get("PRAJNA_SYNTHETIC_CREDENTIAL") is None)
    assert all(results)
    return results

IMPORT = probe()
""")
    (package_dir / "strategy/decision.py").write_text("""
from prajna_core.contracts import TargetAllocationIntent
from .probes import IMPORT, probe

NORMALIZE = None

def normalize_plugin_parameters(parameters):
    global NORMALIZE
    NORMALIZE = probe()
    return parameters

def decide(context, strategy_state, params):
    try:
        context.warmup_windows["bars"][0]["close"] = 99
    except TypeError:
        read_only = True
    else:
        read_only = False
    return TargetAllocationIntent(weights={"CASH": 1}), {
        "import": IMPORT, "normalize": NORMALIZE, "decide": probe(),
        "sessions": list(context.history_windows["bars"]),
        "closes": [row["close"] for row in context.warmup_windows["bars"]],
        "read_only": read_only,
    }
""")
    package = load_package(package_dir)
    runner = RestrictedRunner()
    runner.check_available()
    assert runner.normalize_plugin_parameters(package) == {"cash_weight": 1}
    _, state = runner.decide(package, context(), None, history={"bars": [
        {"session": "2019-12-31", "close": 9},
        {"session": "2020-01-02", "close": 1},
        {"session": "2020-01-03", "close": 2},
    ]})
    for phase in ("import", "normalize", "decide"):
        assert state[phase] == [True] * 10
    assert state["sessions"] == ["2020-01-02", "2020-01-03"]
    assert state["closes"] == [1, 2]
    assert state["read_only"]
    assert all(path.read_text() == "synthetic-private-content" for path in [*read_paths, *write_paths])


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox required")
def test_plugin_errors_do_not_transport_private_exception_text(workspace):
    path = workspace / "demo_template/strategy/decision.py"
    path.write_text("""
def decide(context, strategy_state, params):
    pass

raise RuntimeError("synthetic-private-log")
""")
    runner = RestrictedRunner()
    runner.check_available()
    with pytest.raises(PluginExecutionError, match="^plugin_execution_failed$"):
        runner.normalize_plugin_parameters(load_package(path.parent.parent))


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox required")
def test_normalization_cannot_change_canonical_parameter_type(workspace):
    path = workspace / "demo_template/strategy/decision.py"
    path.write_text("""
def normalize_plugin_parameters(parameters):
    return {"cash_weight": True}

def decide(context, strategy_state, params):
    pass
""")
    runner = RestrictedRunner()
    runner.check_available()
    with pytest.raises(PluginExecutionError):
        runner.normalize_plugin_parameters(load_package(path.parent.parent))


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox required")
def test_forged_invalid_worker_output_has_only_fixed_error_code(workspace):
    path = workspace / "demo_template/strategy/decision.py"
    path.write_text("""
import json
import os
import sys

def decide(context, strategy_state, params):
    pass

sys.stdout.write(json.dumps({
    "status": "ok", "parameters": {"cash_weight": 1},
    "intent": {"synthetic-private-log": True}, "state": None,
}))
sys.stdout.flush()
os._exit(0)
""")
    runner = RestrictedRunner()
    runner.check_available()
    with pytest.raises(PluginExecutionError, match="^invalid_decision_response$"):
        runner.decide(load_package(path.parent.parent), context(), None, history={"bars": [
            {"session": "2020-01-02"}, {"session": "2020-01-03"},
        ]})


def test_sparse_history_replay_frame_is_detached_and_exact(workspace, monkeypatch):
    import json

    from prajna_core.registry import runner

    package = load_package(workspace / "demo_template")
    original = replace(context(), calendar_cursors={"observed_inputs": {"marks": [{"price": 2.0}]}})
    row = {"symbol": "SYNTHETIC_ETF", "close": 1.0}
    history = {"bars": [
        {"session": "2019-12-31", "rows": [dict(row)]},
        {"session": "2020-01-02", "rows": []},
        {"session": "2020-01-03", "rows": [row]},
    ]}
    reference = inject_history(package, original, history, observed_sparse_bars=True).to_json()

    def encode(value):
        return json.dumps(value, separators=(",", ":"), allow_nan=False).encode()

    def no_rebuild(*args, **kwargs):
        pytest.fail("rebuilt an already validated decision context")

    monkeypatch.setattr(runner, "replace", no_rebuild)
    frame = runner._replay_context(package, original, history, observed_sparse_bars=True)
    assert encode(frame) == encode(reference)
    row["close"] = 77
    assert frame["warmup_windows"]["bars"][-1]["rows"][0]["close"] == 1.0
    frame["calendar_cursors"]["observed_inputs"]["marks"][0]["price"] = -1
    assert original.calendar_cursors["observed_inputs"]["marks"][0]["price"] == 2.0
    assert original.history_windows == original.warmup_windows == {}
    bars = history["bars"]
    for bad in ([*reversed(bars)], [bars[0], bars[0]], [{"session": "2020-01-06", "rows": []}],
                [dict(bars[0], rows=[row, row])], [dict(bars[0], rows=[dict(row, symbol="OTHER")])],
                [bars[0], dict(bars[1], rows=[row]), bars[2]], [dict(bars[0], rows=[dict(row, close=float("nan"))])]):
        with pytest.raises(ValueError):
            runner._replay_context(package, original, {"bars": bad}, observed_sparse_bars=True)
    with pytest.raises(ValueError):
        runner._replay_context(package, original, {}, observed_sparse_bars=True)


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="macOS sandbox required")
def test_sparse_history_keeps_worker_input_budget(workspace):
    from prajna_core.adapters.decision_runtime import PackageDecision
    from prajna_core.registry import RunnerLimits

    package = load_package(workspace / "demo_template")
    limits = RunnerLimits(input_bytes=128 * 1024)
    decision = PackageDecision(package, runner=RestrictedRunner(limits), observed_sparse_bars=True)
    history = {"bars": [{"session": "2020-01-02", "rows": [
        {"symbol": "SYNTHETIC_ETF", "value": "x" * limits.input_bytes}
    ]}]}
    with pytest.raises(PluginExecutionError, match="input_bytes") as error, decision.replay() as step:
        step(context(), None, history=history)
    assert error.value.detail["stage"] == "decision"
    assert error.value.detail["used"] > error.value.detail["limit"] == limits.input_bytes
