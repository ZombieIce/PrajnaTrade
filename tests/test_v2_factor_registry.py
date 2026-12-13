"""Public prajna-factor entry; all declarations are synthetic, never executed."""

import json

import pytest
from cli_helpers import assert_hex


@pytest.fixture
def factor(tmp_path, capsys, monkeypatch):
    from prajna_core.factor.cli import main

    for key in ("PRAJNA_DATA_DIR", "PRAJNA_STRATEGIES_DIR"):
        monkeypatch.delenv(key, raising=False)

    def invoke(action, *args, code=0):
        status = main([action, "--workspace", str(tmp_path), *args])
        result = capsys.readouterr()
        assert status == code, result.out or result.err
        return json.loads(result.out)

    return invoke


def test_without_strategy_resolve_builtin_and_bind_parameters(factor):
    default = factor("resolve", "--factor", "momentum")
    assert default["scope"] == "factor_resolution"
    assert default["namespace"] == "builtin"
    assert default["parameters"] == {"days": 20}
    assert default["definition"]["output"] == {"shape": "Asset", "type": "number", "unit": "ratio"}
    assert_hex(default["version"])
    assert_hex(default["calculation_id"])
    other = factor("resolve", "--factor", "momentum", "--parameters", '{"days":5}')
    assert other["version"] == default["version"]
    assert other["calculation_id"] != default["calculation_id"]
    for invalid in ('{"days":0}', '{"days":true}', '{"horizon":5}', '{"days":4,"days":5}'):
        factor("resolve", "--factor", "momentum", "--parameters", invalid, code=2)


def test_alias_conflict_and_descriptive_edits_do_not_change_calculation(factor):
    builtin = factor("resolve", "--factor", "momentum")
    definition = dict(builtin["definition"], display_name="动量", source="synthetic", description="local")
    local = factor("register", "--factor", "momentum", "--definition", json.dumps(definition))
    assert local["namespace"] == "workspace" and local["version"] != builtin["version"]
    factor("alias", "--factor", "momentum", "--alias", "mom")
    alias = factor("resolve", "--factor", "mom")
    assert alias["factor"] == "momentum" and alias["version"] == local["version"]
    assert alias["calculation_id"] == builtin["calculation_id"]
    assert factor("resolve", "--factor", "momentum")["resolution_path"] == [
        {"namespace": "workspace", "factor": "momentum", "status": "selected"},
        {"namespace": "builtin", "factor": "momentum", "status": "shadowed"},
    ]
    assert factor("resolve", "--factor", "momentum", "--scope", "builtin") == builtin
    factor("register", "--factor", "mom", "--definition", json.dumps(definition), code=2)
    factor("register", "--factor", "momentum", "--scope", "builtin", "--definition", json.dumps(definition), code=2)
    factor("alias", "--factor", "mom", "--alias", "momentum", code=2)


def test_version_history_explicit_upgrade_and_deprecation(factor):
    base = factor("resolve", "--factor", "momentum")
    declaration = dict(base["definition"], source="synthetic")
    name = ("--factor", "momentum")
    old = factor("register", *name, "--definition", json.dumps(declaration))
    factor("alias", *name, "--alias", "mom")
    upgrade = ("upgrade", *name, "--previous", old["version"], "--definition",
               json.dumps(dict(declaration, formula="lag(close, days) / close - 1")))
    new = factor(*upgrade)
    factor(*upgrade, code=2)  # stale editor
    assert old["calculation_id"] != new["calculation_id"]
    assert factor("resolve", "--factor", "mom")["version"] == new["version"]
    factor("deprecate", *name, "--version", old["version"])
    assert factor("versions", "--factor", "mom")["versions"] == [
        {"version": old["version"], "lifecycle": "Deprecated"},
        {"version": new["version"], "lifecycle": "Registered"},
    ]
    assert factor("resolve", *name, "--version", old["version"])["definition"] == declaration
    factor("resolve", *name, "--version", base["version"], code=2)
    factor("deprecate", *name, "--version", new["version"])
    factor("resolve", *name, code=2)  # no silent swap to builtin
    assert factor("resolve", *name, "--scope", "builtin") == base


def test_private_definition_wins_only_inside_named_strategy(tmp_path, factor):
    import shutil

    from cli_helpers import repo_root

    strategy = ("--for-strategy", "demo_template")
    private = ("--scope", "strategy", *strategy)
    name = ("--factor", "momentum")
    definition = dict(factor("resolve", *name)["definition"], source="synthetic")
    registration = ("register", *name, "--definition", json.dumps(definition))
    factor(*registration, *private, code=2)  # not a package
    factor(*registration, "--scope", "strategy", code=2)
    shutil.copytree(repo_root() / "examples/strategies/demo_template",
                    tmp_path / "PrajnaStrategies/demo_template")
    shared = factor(*registration)
    local = factor("register", *name, *private, "--definition", json.dumps(dict(definition, history=41)))
    assert local["calculation_id"] != shared["calculation_id"]
    selected = factor("resolve", *name, *strategy)
    assert selected["version"] == local["version"]
    assert selected["strategy_id"] == "demo_template"
    assert [step["namespace"] for step in selected["resolution_path"]] == ["strategy", "workspace", "builtin"]
    assert factor("resolve", *name)["version"] == shared["version"]
    factor("resolve", *name, "--version", local["version"], code=2)
    factor("resolve", *name, "--for-strategy", "../demo_template", code=2)


def test_strict_input_and_output_types_units_parameters_dependencies_and_history(factor):
    declaration = factor("resolve", "--factor", "momentum")["definition"]
    for invalid in (
        {"inputs": {"close": {"type": "number", "unit": "CNY/unit"}}},
        {"inputs": {"st": {"type": "number", "unit": "flag"}}},
        {"inputs": {"missing": {"type": "number", "unit": "ratio"}}},
        {"output": {"shape": "Asset", "type": "boolean", "unit": "ratio"}},
        {"output": {"shape": "Unknown", "type": "number", "unit": "ratio"}},
        {"parameters": {"days": {"type": "integer", "default": False}}},
        {"parameters": {"days": {"type": "integer", "default": 20, "$ref": "unknown"}}},
        {"dependencies": {"upstream": {"alpha": "latest"}, "compute": {}}},
        {"dependencies": {"upstream": {}, "compute": {"numpy": ">=2.0"}}},
        {"kind": "python"}, {"history": True}, {"unknown": None}, {"price_basis": "adjusted"},
        {"formula": ""}, {"inputs": []},
    ):
        result = factor("register", "--factor", "bad", "--definition", json.dumps({**declaration, **invalid}), code=2)
        assert result["status"] == "blocked"
    factor("versions", "--factor", "bad", code=2)


def test_python_source_is_data_and_compute_and_upstream_pins_are_identity(factor):
    base = factor("resolve", "--factor", "momentum")
    definition = dict(base["definition"], source="synthetic", kind="python", history=21,
                      formula="raise AssertionError('must not execute')")
    ids = set()
    for name, dependency, version, basis in (
        ("a", "2.0.0", base["version"], "raw"), ("b", "2.0.1", base["version"], "raw"),
        ("c", "2.0.0", "1" * 64, "raw"), ("d", "2.0.0", base["version"], "pit_adjusted"),
    ):
        pins = {"compute": {"numpy": dependency}, "upstream": {"momentum": version}}
        declared = dict(definition, dependencies=pins, price_basis=basis)
        result = factor("register", "--factor", name, "--definition", json.dumps(declared))
        assert result["definition"] == declared
        ids.add(result["calculation_id"])
    assert len(ids) == 4


def test_resume_pinned_study_without_reresolving_alias_or_reading_market_data(factor):
    definition = dict(factor("resolve", "--factor", "momentum")["definition"], source="synthetic")
    first = factor("register", "--factor", "local", "--definition", json.dumps(definition))
    factor("alias", "--factor", "local", "--alias", "m")
    args = ("--factor", "m", "--parameters", '{"days":7}', "--hypothesis", "synthetic study")
    study = factor("start", *args)
    assert_hex(study["study_id"])
    assert study["status"] == "definition_pinned" and study["scope"] == "factor_study"
    assert study["evaluation"] == "Untested" and not study["computed"]
    assert study["resolution"]["parameters"] == {"days": 7}
    assert study["resolution"]["definition"] == definition
    assert factor("start", *args) == study
    factor("upgrade", "--factor", "local", "--previous", first["version"],
           "--definition", json.dumps(dict(definition, quality="reject_missing")))
    factor("deprecate", "--factor", "local", "--version", first["version"])
    assert factor("start", *args)["study_id"] != study["study_id"]
    assert factor("resume", "--study", study["study_id"]) == study
    assert factor("start", *args, "--version", first["version"])["resolution"]["lifecycle"] == "Deprecated"
    factor("resume", "--study", "0" * 64, code=2)
    factor("resume", "--study", "../bad", code=2)


def test_invalid_private_publication_does_not_change_package_and_private_resume_is_scoped(tmp_path, factor):
    import shutil

    from cli_helpers import module_cli, repo_root

    strategies = tmp_path / "PrajnaStrategies"
    shutil.copytree(repo_root() / "examples/strategies/demo_template", strategies / "demo_template")

    def identity():
        report = module_cli("prajna_core.registry", "--strategies-root", strategies, cwd=tmp_path)
        assert report.returncode == 0, report.stderr
        return json.loads(report.stdout)[0]["code_identity"]

    original = identity()
    owner = ("--for-strategy", "demo_template")
    private = ("--factor", "demo", "--scope", "strategy", *owner)
    factor("register", *private, "--definition", "{}", code=2)
    factor("alias", *private, "--alias", "empty", code=2)
    assert identity() == original
    definition = factor("resolve", "--factor", "momentum")["definition"]
    factor("register", *private, "--definition", json.dumps(definition))
    study = factor("start", *private)
    assert identity() != original
    factor("resume", "--study", study["study_id"], code=2)
    factor("resume", "--study", study["study_id"], "--for-strategy", "other", code=2)
    assert factor("resume", "--study", study["study_id"], *owner) == study


def test_factor_publication_refuses_to_invalidate_a_nearly_full_package(tmp_path, factor):
    import shutil

    from cli_helpers import repo_root

    from prajna_core.registry.packages import MAX_PACKAGE_BYTES

    target = tmp_path / "PrajnaStrategies/demo_template"
    shutil.copytree(repo_root() / "examples/strategies/demo_template", target)
    used = sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
    (target / "synthetic").write_bytes(b"x" * (MAX_PACKAGE_BYTES - used - 64))
    definition = factor("resolve", "--factor", "momentum")["definition"]
    owner = ("--for-strategy", "demo_template")
    factor("register", "--factor", "momentum", "--definition", json.dumps(definition),
           "--scope", "strategy", *owner, code=2)
    assert factor("resolve", "--factor", "momentum", *owner)["namespace"] == "builtin"
