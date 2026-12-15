"""Public prajna-factor entry; all declarations are synthetic, never executed."""

import json

from cli_helpers import assert_hex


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


def test_draft_and_archive_are_inspectable_but_not_selectable_for_new_studies(factor):
    base = factor("resolve", "--factor", "momentum")["definition"]
    name = ("--factor", "custom")
    args = (*name, "--definition", json.dumps(base))
    draft = factor("draft", *args)
    pin = ("--version", draft["version"])
    assert draft["lifecycle"] == "Draft"
    assert factor("resolve", *name, *pin)["definition"] == base
    for selector in ((), pin):
        factor("start", *name, *selector, code=2)
        factor("expression", *name, *selector, code=2)
    active = factor("register", *args)
    assert active["version"] == draft["version"] and active["lifecycle"] == "Registered"
    study = factor("start", *name)
    newer = json.dumps(dict(base, source="synthetic upgrade"))
    pending = factor("draft", *name, "--definition", newer)
    assert factor("start", *name) == study
    factor("upgrade", *name, "--previous", pending["version"], "--definition", newer, code=2)
    factor("upgrade", *name, "--previous", active["version"], "--definition", newer)
    factor("archive", *name, *pin, code=2)
    factor("deprecate", *name, *pin)
    assert factor("archive", *name, *pin)["lifecycle"] == "Archived"
    assert factor("resolve", *name, *pin)["lifecycle"] == "Archived"
    factor("start", *name, *pin, code=2)
    factor("expression", *name, *pin, code=2)
    factor("draft", *args, code=2)
    assert factor("resume", "--study", study["study_id"]) == study
    assert factor("versions", *name)["versions"] == [
        {"version": active["version"], "lifecycle": "Archived"},
        {"version": pending["version"], "lifecycle": "Registered"},
    ]


def test_start_pins_reachable_upstreams_and_resume_never_follows_later_lifecycle(factor):
    original = factor("resolve", "--factor", "momentum")
    definition = dict(original["definition"], source="synthetic")
    local = factor("register", "--factor", "local", "--definition", json.dumps(definition))
    factor("alias", "--factor", "local", "--alias", "alpha")
    child = dict(definition, formula="alpha", inputs={}, dependencies={
        "compute": {"expression": "1"}, "upstream": {"alpha": local["version"]},
    })
    middle = factor("register", "--factor", "middle", "--definition", json.dumps(child))
    root = dict(child, formula="middle + alpha", dependencies={
        "compute": {"expression": "1"}, "upstream": {"middle": middle["version"], "alpha": local["version"]},
    })
    factor("register", "--factor", "combined", "--definition", json.dumps(root))
    study = factor("start", "--factor", "combined")
    assert study["computed"] is False and study["evaluation"] == "Untested"
    assert [(node["factor"], node["version"]) for node in study["upstream"]] == [
        ("local", local["version"]), ("middle", middle["version"]),
    ]
    assert study["upstream"][0]["requested"] == "alpha"
    assert study["upstream"][0]["definition"] == definition
    assert study["upstream"][1] == middle
    factor("deprecate", "--factor", "local", "--version", local["version"])
    factor("archive", "--factor", "local", "--version", local["version"])
    factor("start", "--factor", "combined", code=2)
    assert factor("resume", "--study", study["study_id"]) == study


def test_replay_rejects_incomplete_or_substituted_graph_and_keeps_legacy_pins(factor, tmp_path):
    from prajna_core.contracts.schema import canonical_json, digest

    original = factor("resolve", "--factor", "momentum")
    definition = dict(original["definition"], source="synthetic", formula="momentum", inputs={},
                      dependencies={"compute": {"expression": "1"}, "upstream": {"momentum": original["version"]}})
    factor("register", "--factor", "derived", "--definition", json.dumps(definition))
    study = factor("start", "--factor", "derived")
    study.pop("study_id")

    def restore(record, code):
        key = digest(record)
        (tmp_path / "PrajnaData" / "factor_studies" / key).write_text(canonical_json(record))
        return factor("resume", "--study", key, code=code)

    for broken in ([], [dict(original, version="1" * 64)], [dict(original, strategy_id="private")],
                   [dict(original, parameters={"days": 7})], [original, original]):
        restore(dict(study, upstream=broken), 2)
    legacy = dict(study, schema="factor-study-v1")
    del legacy["upstream"]
    assert restore(legacy, 0) == {"study_id": digest(legacy), **legacy}


def test_unpublished_draft_does_not_replace_builtin_or_break_an_existing_pin(factor):
    base = factor("resolve", "--factor", "momentum")
    definition = dict(base["definition"], source="synthetic", formula="momentum", inputs={},
                      dependencies={"compute": {"expression": "1"}, "upstream": {"momentum": base["version"]}})
    factor("register", "--factor", "derived", "--definition", json.dumps(definition))
    before = factor("start", "--factor", "derived")
    replacement = json.dumps(dict(base["definition"], source="synthetic"))
    draft = factor("draft", "--factor", "momentum", "--definition", replacement)
    assert factor("resolve", "--factor", "momentum") == base
    assert factor("resolve", "--factor", "momentum", "--scope", "workspace", "--version", draft["version"]) == draft
    assert factor("start", "--factor", "derived") == before
    factor("register", "--factor", "momentum", "--definition", replacement)
    blocked = factor("start", "--factor", "derived", code=2)
    assert "momentum" in blocked["error"] and base["version"] in blocked["error"]
    assert factor("resume", "--study", before["study_id"]) == before


def test_shared_definitions_cannot_capture_private_dependencies_even_with_a_strategy(factor, tmp_path):
    import shutil

    from cli_helpers import repo_root

    shutil.copytree(repo_root() / "examples/strategies/demo_template", tmp_path / "PrajnaStrategies/demo_template")
    owner = ("--for-strategy", "demo_template")
    private = ("--scope", "strategy", *owner)
    base = factor("resolve", "--factor", "momentum")
    local = factor("register", "--factor", "momentum", *private,
                   "--definition", json.dumps(dict(base["definition"], source="synthetic")))
    definition = dict(base["definition"], source="synthetic", formula="momentum", inputs={},
                      dependencies={"compute": {"expression": "1"}, "upstream": {"momentum": local["version"]}})
    args = ("--factor", "derived", "--definition", json.dumps(definition))
    factor("register", *args)
    factor("start", "--factor", "derived", *owner, code=2)
    factor("register", *args, *private)
    pinned = factor("start", "--factor", "derived", *owner)
    assert pinned["upstream"][0]["strategy_id"] == "demo_template"
    factor("resume", "--study", pinned["study_id"], code=2)
    assert factor("resume", "--study", pinned["study_id"], *owner) == pinned


def test_longest_upstream_path_counts_shared_suffix_on_start_and_replay(factor, tmp_path):
    from prajna_core.contracts.schema import canonical_json, digest

    leaf = factor("resolve", "--factor", "momentum")

    def declare(name, *parents):
        pins = {node["factor"]: node["version"] for node in parents}
        definition = dict(leaf["definition"], source="synthetic", formula=" + ".join(pins), inputs={},
                          dependencies={"compute": {"expression": "1"}, "upstream": pins})
        return factor("register", "--factor", name, "--definition", json.dumps(definition))

    chain = [leaf]
    for level in range(1, 65):
        chain.append(declare(f"z{level:02}", chain[-1]))
    for shared in (False, True):
        # z01 is visited first, then reached again at the end of the longer path.
        shortcut = [chain[1]] if shared else []
        legal = declare(f"ok{int(shared)}", *shortcut, chain[63])
        study = factor("start", "--factor", legal["factor"])
        assert len(study["upstream"]) == 64
        assert factor("resume", "--study", study["study_id"]) == study
        invalid = declare(f"bad{int(shared)}", *shortcut, chain[64])
        record = dict(study, resolution=invalid, upstream=chain)
        del record["study_id"]
        key = digest(record)
        (tmp_path / "PrajnaData" / "factor_studies" / key).write_text(canonical_json(record))
        assert "depth" in factor("resume", "--study", key, code=2)["error"]
        assert "depth" in factor("start", "--factor", invalid["factor"], code=2)["error"]


def test_shared_and_private_parent_keep_distinct_bindings_to_the_same_builtin(factor, tmp_path):
    import shutil

    from cli_helpers import repo_root

    shutil.copytree(repo_root() / "examples/strategies/demo_template", tmp_path / "PrajnaStrategies/demo_template")
    owner = ("--for-strategy", "demo_template")
    base = factor("resolve", "--factor", "momentum")
    shared = dict(base["definition"], inputs={}, formula="momentum",
                  dependencies={"compute": {"expression": "1"}, "upstream": {"momentum": base["version"]}})
    link = factor("register", "--factor", "shared", "--definition", json.dumps(shared))
    pins = {"shared": link["version"], "momentum": base["version"]}
    private = dict(shared, formula="shared + momentum", dependencies={"compute": {"expression": "1"}, "upstream": pins})
    factor("register", "--factor", "local", "--definition", json.dumps(private), "--scope", "strategy", *owner)
    study = factor("start", "--factor", "local", *owner)
    assert [v["version"] for v in study["upstream"]] == [base["version"], base["version"], link["version"]]
    assert factor("resume", "--study", study["study_id"], *owner) == study
