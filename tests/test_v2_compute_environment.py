"""Offline synthetic acceptance through the external workspace operator CLI."""

import json

import pytest

from cli_helpers import module_cli
from test_v2_auto_history_cli import DATA, DEFINE
from test_v2_formal_validation import scenario
from test_v2_observed_discovery import MACOS, observed_discovery, sync_observed


def prepare(workspace, *args):
    return module_cli(DATA, "prepare", "--strategy", "etf_daily", *args, cwd=workspace, timeout=120)


def test_prepare_locks_default_stack_and_reuses_it_without_executing_strategy(tmp_path):
    (tmp_path / "PrajnaStrategies").mkdir()
    result = module_cli(DEFINE, "--pool", "511260", "--frequency", "1d", "--confirm", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    package = tmp_path / "PrajnaStrategies/etf_daily"
    decision = package / "strategy/decision.py"
    marker = tmp_path / "synthetic-execution"
    decision.write_text(f"open({str(marker)!r}, 'w').close()\n" + decision.read_text())
    result = prepare(tmp_path)
    assert result.returncode == 0, (result.stdout, result.stderr)
    first = json.loads(result.stdout)
    assert first["status"] == "ready" and not first["reused"]
    assert {"numpy", "pandas", "polars", "scipy", "scikit-learn", "joblib"} <= first["packages"].keys()
    again = json.loads(prepare(tmp_path).stdout)
    assert again["reused"] and again["environment_lock"] == first["environment_lock"]
    assert not marker.exists()
    # Simulate a damaged operator archive. No script or plugin should ever
    # see spliced files under an old lock, even with the same version metadata.
    directory = tmp_path / ".prajna/environments" / first["environment_lock"] / "lib"
    assert directory.stat().st_mode & 0o222 == 0
    module = directory / "numpy/__init__.py"
    assert module.stat().st_mode & 0o222 == 0
    module.chmod(0o600)
    module.write_text("# synthetic tamper")
    module.chmod(0o400)
    rejected = prepare(tmp_path, "--environment-lock", first["environment_lock"])
    assert rejected.returncode == 2 and "unavailable" in json.loads(rejected.stdout)["error"]


def test_declaration_installs_approved_wheel_and_old_lock_is_not_replaced(tmp_path):
    from zipfile import ZipFile

    (tmp_path / "PrajnaStrategies").mkdir()
    result = module_cli(DEFINE, "--pool", "511260", "--frequency", "1d", "--confirm", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    package = tmp_path / "PrajnaStrategies/etf_daily"
    defaults = json.loads(prepare(tmp_path).stdout)
    (package / "requirements.txt").write_text("synthetic-factor>=1\n")
    wheels = tmp_path / "approved"
    wheels.mkdir()
    def build_wheel(name, source, dependencies):
        module = name.replace("-", "_")
        info = f"{module}-1.0.dist-info/"
        files = {
            module + ".py": source,
            info + "METADATA": f"Metadata-Version: 2.2\nName: {name}\nVersion: 1.0\n{dependencies}\n",
            info + "WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        }
        files[info + "RECORD"] = "".join(f"{path},,\n" for path in [*files, info + "RECORD"])
        with ZipFile(wheels / f"{module}-1.0-py3-none-any.whl", "w") as wheel:
            for path, data in files.items():
                wheel.writestr(path, data)

    build_wheel("synthetic-factor", "FACTOR = 7\n",
                "Requires-Dist: numpy>=2\nRequires-Dist: synthetic-helper[math]")
    build_wheel("synthetic-helper", "import yaml\n", "Provides-Extra: math\nRequires-Dist: PyYAML; extra == 'math'")
    extra = prepare(tmp_path, "--wheelhouse", wheels)
    assert extra.returncode == 0, (extra.stdout, extra.stderr)
    extra = json.loads(extra.stdout)
    assert extra["packages"]["synthetic-factor"] == "1.0"
    assert {"synthetic-helper", "pyyaml"} <= extra["packages"].keys()
    assert extra["environment_lock"] != defaults["environment_lock"]
    assert extra["strategy_code_identity"] != defaults["strategy_code_identity"]
    assert prepare(tmp_path, "--environment-lock", defaults["environment_lock"]).returncode == 2
    restored = prepare(tmp_path, "--environment-lock", extra["environment_lock"])
    assert json.loads(restored.stdout)["reused"]
    (package / "requirements.txt").unlink()
    restored = prepare(tmp_path, "--environment-lock", defaults["environment_lock"])
    assert json.loads(restored.stdout)["strategy_code_identity"] == defaults["strategy_code_identity"]
    missing = prepare(tmp_path, "--environment-lock", "0" * 64)
    assert missing.returncode == 2 and "unavailable" in json.loads(missing.stdout)["error"]


@pytest.mark.isolation
@MACOS
def test_discovery_runs_five_compute_libraries_and_extra_offline_and_read_only(observed_discovery):
    root, provider = observed_discovery
    package = root / "PrajnaStrategies/single"
    (package / "requirements.txt").write_text("PyYAML>=6\n")
    (package / "strategy/decision.py").write_text("""
from prajna_core.contracts import TargetAllocationIntent

def decide(context, state, params):
    if state:
        return TargetAllocationIntent(), state
    import os, socket, subprocess, sys
    import numpy, pandas, polars, scipy, yaml
    from sklearn.linear_model import LinearRegression
    from scipy.linalg import norm
    x = polars.Series([1, 2, 3]).to_list()
    y = pandas.Series(x).to_numpy()
    fitted = LinearRegression().fit(numpy.array(x).reshape(-1, 1), y)
    blocked = []
    for operation in (lambda: open(numpy.__file__, 'ab'),
                      lambda: socket.socket().connect(("127.0.0.1", 9)),
                      lambda: subprocess.run([sys.executable, '-m', 'pip', '--version'])):
        try:
            operation()
        except PermissionError:
            blocked.append(True)
    return TargetAllocationIntent(), dict(
        fit=round(fitted.coef_[0].item()), norm=round(float(norm(y))), sample=yaml.safe_load("a: 4"),
        denied=len(blocked),
    )
""")
    snapshot = sync_observed(root, provider, "single")["dev_snapshot_id"]
    policy = root / "policy.json"
    policy.write_text(json.dumps({"runtime_revision": "synthetic-locked-worker-v1", "initial_cash": 10_000,
                                  "transaction_cost_bps": 0}))
    result = module_cli(DATA, "discover", "--strategy", "single", "--dev-snapshot", snapshot,
                        "--run", "offline", "--policy", policy, cwd=root, timeout=150)
    receipt = json.loads(result.stdout)
    assert result.returncode == 0, receipt.get("error")
    report = json.loads((root / "PrajnaData/research_runs/offline/comparison.json").read_bytes())
    assert report["candidate_state"] == {"fit": 1, "norm": 4, "sample": {"a": 4}, "denied": 3}
    assert receipt["environment_lock"] == report["environment_lock"]


def test_missing_frozen_lock_fails_before_starting_a_run(observed_discovery):
    root, provider = observed_discovery
    snapshot = sync_observed(root, provider, "single")["dev_snapshot_id"]
    policy = root / "policy.json"
    policy.write_text(json.dumps({"runtime_revision": "synthetic-locked-worker-v1", "initial_cash": 10_000,
                                  "transaction_cost_bps": 0}))
    missing = module_cli(DATA, "discover", "--strategy", "single", "--dev-snapshot", snapshot,
                         "--run", "missing", "--policy", policy, "--environment-lock", "0" * 64, cwd=root)
    blocked = json.loads(missing.stdout)
    assert missing.returncode == 2 and blocked["stage"] == "environment_preparation"
    assert not blocked["environment_ready"] and not blocked["backtest_completed"]
    assert not (root / "PrajnaData/research_runs/missing").exists()


def test_unprepared_declaration_cannot_freeze_a_formal_candidate(scenario):
    from dataclasses import replace

    package, development, policy, runner, _, _ = scenario
    package = replace(package, sources={**package.sources, "requirements.txt": b"numpy>=2"})
    with pytest.raises(ValueError, match="Prepare"):
        runner.freeze_candidate(package, development, policy)


@pytest.mark.parametrize("unsafe", ["--index-url https://invalid.example", "pkg @ file:///tmp/invalid.whl"])
def test_strategies_cannot_select_installation_sources(tmp_path, unsafe):
    (tmp_path / "PrajnaStrategies").mkdir()
    result = module_cli(DEFINE, "--pool", "511260", "--frequency", "1d", "--confirm", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    (tmp_path / "PrajnaStrategies/etf_daily/requirements.txt").write_text(unsafe)
    result = prepare(tmp_path)
    assert result.returncode == 2 and "version ranges" in json.loads(result.stdout)["error"]
    assert not (tmp_path / ".prajna/environments").exists()


@pytest.mark.parametrize(("parent_mode", "cache_mode"), [(0o777, None), (0o700, 0o755)])
def test_preparation_refuses_untrusted_storage_without_changing_permissions(tmp_path, parent_mode, cache_mode):
    (tmp_path / "PrajnaStrategies").mkdir()
    result = module_cli(DEFINE, "--pool", "511260", "--frequency", "1d", "--confirm", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    parent = tmp_path / ".prajna"
    parent.mkdir()
    parent.chmod(parent_mode)
    cache = parent / "environments"
    if cache_mode:
        cache.mkdir()
        cache.chmod(cache_mode)
    rejected = prepare(tmp_path)
    assert rejected.returncode == 2 and "permissions" in json.loads(rejected.stdout)["error"]
    assert parent.stat().st_mode & 0o777 == parent_mode
    if cache_mode:
        assert cache.stat().st_mode & 0o777 == cache_mode
        assert not list(cache.iterdir())
    else:
        assert not cache.exists()
