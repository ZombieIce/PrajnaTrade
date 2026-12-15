"""Synthetic Python Factor via the public operator CLI; never market evidence."""

import json
from importlib.metadata import version

import pytest
from cli_helpers import assert_hex, digest
from test_v2_observed_discovery import MACOS


def declaration(factor, source, **changes):
    base = factor("resolve", "--factor", "momentum")["definition"]
    base.update(kind="python", source="synthetic", formula=source, history=2,
                dependencies={"upstream": {}, "compute": {"numpy": version("numpy")}})
    return json.dumps({**base, **changes})


def test_prepare_seals_only_pinned_numerics_without_importing_code(tmp_path, factor):
    marker = tmp_path / "not-executed"
    source = f"open({str(marker)!r}, 'w').close()\ndef compute(window, params): return 1"
    record = factor("register", "--factor", "demo", "--definition", declaration(factor, source))
    prepared = factor("prepare-python", "--factor", "demo")
    assert prepared["version"] == record["version"]
    assert prepared["scope"] == "factor_compute" and prepared["data_kind"] == "configuration"
    assert prepared["packages"] == {"numpy": version("numpy")}
    assert_hex(prepared["environment_lock"])
    assert_hex(prepared["execution_id"])
    assert prepared["execution_id"] != factor("prepare-python", "--factor", "demo",
                                              "--parameters", '{"days":3}')["execution_id"]
    assert not marker.exists()


def test_missing_python_history_is_specific_and_bad_numerical_pins_cannot_prepare(factor):
    base = json.loads(declaration(factor, "def compute(window, params): return 0"))
    del base["history"]
    refusal = factor("register", "--factor", "bad", "--definition", json.dumps(base), code=2)
    assert "history" in refusal["error"]
    for i, pins in enumerate(({"numpy": "0.1"}, {"pip": "1"}, {"NumPy": "1", "numpy": "1"})):
        definition = dict(base, history=2, dependencies={"upstream": {}, "compute": pins})
        factor("register", "--factor", f"bad{i}", "--definition", json.dumps(definition))
        factor("prepare-python", "--factor", f"bad{i}", code=2)


def sample(*values):
    return json.dumps({"scope": "synthetic", "sessions": [f"2025-09-0{i+1}" for i in range(len(values))],
                       "fields": {"close": list(values)}})


def test_history_gaps_never_execute_or_substitute_a_stale_observation(factor):
    factor("register", "--factor", "demo", "--definition", declaration(factor, "raise AssertionError('no')"))
    prepared = factor("prepare-python", "--factor", "demo")
    args = ("python", "--factor", "demo", "--version", prepared["version"],
            "--environment-lock", prepared["environment_lock"], "--sample")
    insufficient = factor(*args, sample(11), code=2)
    assert "history" in insufficient["error"] and "2" in insufficient["error"]
    assert "close" in factor(*args, sample(10, None, 12), code=2)["error"]
    for bad in (sample(10, False), sample(10, 11).replace("synthetic", "real"),
                sample(10, 11).replace('"close"', '"extra": [1,2], "close"')):
        factor(*args, bad, code=2)


@pytest.mark.isolation
@MACOS
def test_numerical_factor_receives_only_declared_tail_under_exact_lock(factor):
    source = """
import numpy as np

def compute(window, params):
    assert window["sessions"] == ["2025-09-02", "2025-09-03"]
    return float(np.mean(window["fields"]["close"])) * params["days"]
"""
    record = factor("register", "--factor", "demo", "--definition", declaration(factor, source))
    lock = factor("prepare-python", "--factor", "demo")["environment_lock"]
    args = ("python", "--factor", "demo", "--version", record["version"], "--parameters", '{"days":3}',
            "--environment-lock", lock, "--sample")
    result = factor(*args, sample(100, 2, 6))
    assert result["value"] == 12
    assert result["session"] == "2025-09-03"
    assert result["environment_lock"] == lock
    assert result["execution_id"] == factor("prepare-python", "--factor", "demo",
                                           "--parameters", '{"days":3}')["execution_id"]
    assert result["scope"] == result["data_kind"] == "synthetic"
    assert result["calculation_id"] != record["calculation_id"]
    assert result == factor(*args, sample(None, 2, 6))


def test_refuse_unknown_execution_semantics_before_preparing_a_lock(factor):
    for i, invalid in enumerate((
        {"output": {"shape": "Market", "type": "number", "unit": "ratio"}},
        {"inputs": {"adjusted_close": {"type": "number", "unit": "CNY/share"}}},
        {"timing": "next_open"}, {"quality": "fill"}, {"price_basis": "retrospective"},
        {"dependencies": {"compute": {}, "upstream": {"other": "0" * 64}}},
    )):
        name = ("--factor", f"bad{i}")
        definition = declaration(factor, "def compute(window, params): return 1", **invalid)
        factor("register", *name, "--definition", definition)
        factor("prepare-python", *name, code=2)


@pytest.mark.isolation
@MACOS
def test_untrusted_result_cannot_claim_wrong_scalar_type_or_echo_exceptions(factor):
    for index, expression in enumerate(("True", "'not a number'", "None", "float('nan')", "1 / 0")):
        name = ("--factor", f"typed{index}")
        body = declaration(factor, f"def compute(window, params): return {expression}",
                           dependencies={"upstream": {}, "compute": {}})
        factor("register", *name, "--definition", body)
        prepared = factor("prepare-python", *name)
        result = factor("python", *name, "--version", prepared["version"],
                        "--environment-lock", prepared["environment_lock"], "--sample", sample(2, 6), code=2)
        assert result["status"] == "blocked"
        assert "not a number" not in result["error"]


@pytest.mark.isolation
@MACOS
def test_factor_preflight_protects_import_time_and_runtime_while_installation_is_impossible(tmp_path, factor):
    private = tmp_path / "synthetic-denied"
    private.write_text("not authorized")
    source = f"""
import socket
import subprocess
import sys

try:
    open({str(private)!r}, "rb")
except PermissionError:
    pass
else:
    raise AssertionError()

def compute(window, params):
    for probe in (lambda: open({str(private)!r}, "rb"),
                  lambda: open(__file__, "ab"),
                  lambda: socket.socket().connect(("127.0.0.1", 9)),
                  lambda: subprocess.run([sys.executable, "-m", "pip", "install", "--no-index", "synthetic"])):
        try:
            probe()
        except PermissionError:
            pass
        else:
            raise AssertionError()
    for package in ("pip", "numpy"):
        try:
            __import__(package)
        except ModuleNotFoundError:
            pass
        else:
            raise AssertionError()
    return 7
"""
    body = declaration(factor, source, dependencies={"upstream": {}, "compute": {}})
    factor("register", "--factor", "isolated", "--definition", body)
    prepared = factor("prepare-python", "--factor", "isolated")
    assert factor("python", "--factor", "isolated", "--version", prepared["version"],
                  "--environment-lock", prepared["environment_lock"],
                  "--sample", sample(2, 6))["value"] == 7


def test_latest_version_is_not_permission_to_run_new_source(factor):
    spec = declaration(factor, "def compute(window, params): return 1", dependencies={"upstream": {}, "compute": {}})
    factor("register", "--factor", "demo", "--definition", spec)
    prepared = factor("prepare-python", "--factor", "demo")
    factor("upgrade", "--factor", "demo", "--previous", prepared["version"],
           "--definition", spec.replace("return 1", "return 2"))
    refusal = factor("python", "--factor", "demo", "--environment-lock", prepared["environment_lock"],
                     "--sample", sample(2, 6), code=2)
    assert "--version" in refusal["error"]


@MACOS
def test_wrong_dependency_closure_and_changed_payload_cannot_start_worker(tmp_path, factor):
    source = "def compute(window, params): return 0"
    factor("register", "--factor", "demo", "--definition", declaration(factor, source))
    prepared = factor("prepare-python", "--factor", "demo")
    lock = prepared["environment_lock"]
    stdlib = declaration(factor, source, dependencies={"upstream": {}, "compute": {}})
    record = factor("register", "--factor", "other", "--definition", stdlib)
    args = ("--environment-lock", lock, "--sample", sample(10, 11))
    wrong = factor("python", "--factor", "other", "--version", record["version"], *args, code=2)
    assert "unavailable or incompatible" in wrong["error"]
    module = tmp_path / ".prajna/environments" / lock / "lib/numpy/__init__.py"
    module.chmod(0o600)
    module.write_text("# synthetic change")
    module.chmod(0o400)
    damaged = factor("python", "--factor", "demo", "--version", prepared["version"], *args, code=2)
    assert "unavailable or incompatible" in damaged["error"]


@pytest.mark.isolation
@MACOS
def test_same_window_digest_replays_in_canonical_field_order(factor):
    source = """
def compute(window, params):
    first, second = window["fields"].values()
    return first[-1] / second[-1]
"""
    fields = {"open": [3, 4], "close": [4, 6]}
    definition = declaration(factor, source, dependencies={"upstream": {}, "compute": {}},
                             inputs={name: {"type": "number", "unit": "CNY/share"} for name in fields})
    factor("register", "--factor", "ordered", "--definition", definition)
    prepared = factor("prepare-python", "--factor", "ordered")

    def run(columns):
        body = {"scope": "synthetic", "sessions": ["2025-09-01", "2025-09-02"], "fields": columns}
        return factor("python", "--factor", "ordered", "--version", prepared["version"],
                      "--environment-lock", prepared["environment_lock"], "--sample", json.dumps(body))

    first = run(fields)
    replay = run(dict(reversed(fields.items())))
    assert first["window_digest"] == replay["window_digest"]
    assert first["execution_id"] == replay["execution_id"] == prepared["execution_id"]
    assert first["value"] == replay["value"] == 1.5  # canonical close, open
    assert first == replay
    changed = run({**fields, "close": [4, 8]})
    assert changed["window_digest"] != first["window_digest"]
    assert changed["value"] == 2


def test_multi_input_protocol_separates_legacy_runs_without_replacing_the_lock(factor):
    source = 'def compute(window, params): return window["fields"]["close"][-1]'
    field = {"type": "number", "unit": "CNY/share"}

    def prepare(name, inputs):
        body = declaration(factor, source, inputs=inputs, dependencies={"upstream": {}, "compute": {}})
        factor("register", "--factor", name, "--definition", body)
        return factor("prepare-python", "--factor", name)

    def legacy_id(report):
        return digest({"protocol": "python-factor-v1", "calculation_id": report["calculation_id"],
                       "environment_lock": report["environment_lock"]})

    single = prepare("single", {"close": field})
    multiple = prepare("multiple", {"open": field, "close": field})
    assert single["environment_lock"] == multiple["environment_lock"] and multiple["reused"]
    assert single["protocol"] == "python-factor-v1" and single["execution_id"] == legacy_id(single)
    assert multiple["protocol"] == "python-factor-v2" and multiple["execution_id"] != legacy_id(multiple)
