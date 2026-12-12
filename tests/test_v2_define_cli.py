import json
import re
import shlex
import shutil

import pytest
import yaml
from cli_helpers import module_cli, repo_root

from prajna_core.contracts import DateRange
from prajna_core.contracts.schema import digest
from prajna_core.data.requirement_sync import merge_requirements, sync_requirements
from prajna_core.registry import load_package

DEFINE = "prajna_core.registry.define"


def test_pool_and_frequency_preview_then_confirm_a_registry_accepted_package(tmp_path):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    data = tmp_path / "PrajnaData"
    data.mkdir()
    args = (
        "--strategies-root",
        str(strategies),
        "--pool",
        "SYNTHETIC_ETF_A",
        "SYNTHETIC_ETF_B",
        "--frequency",
        "1d",
    )

    preview = module_cli(DEFINE, *args, cwd=tmp_path)
    assert preview.returncode == 0, preview.stderr
    plan = json.loads(preview.stdout)
    assert plan["status"] == "preview"
    for term in ("Discovery 数据", "Validation 数据", "策略代码"):
        assert term in preview.stdout
    assert "display_labels" not in plan["manifest"]
    assert plan["manifest"]["data_requirements"][0]["date_axis"] == "observed_union"
    assert plan["effective_config"]["initial_cash"] == 1_000_000
    assert plan["effective_config"]["transaction_cost_bps"] == 5
    assert plan["effective_config"]["slippage_bps"] == 5
    assert plan["manifest"]["benchmark"]["kind"] == "monthly-equal-weight-v1"
    assert plan["manifest"]["benchmark"]["constituents"] == ["SYNTHETIC_ETF_A", "SYNTHETIC_ETF_B"]
    assert plan["manifest"]["schedule_policy"] == {}
    assert plan["rebalance"] == {
        "strategy": "strategy_code (cash-only starter)", "benchmark": "first-session-close-v1",
    }
    assert plan["feasibility"]["coverage"] == "unknown"
    assert plan["feasibility"]["available_history"] == "unknown"
    assert "evidence" in plan["feasibility"]["reason"]
    assert list(strategies.iterdir()) == []
    assert list(data.iterdir()) == []

    confirmed = module_cli(DEFINE, *args, "--confirm", cwd=tmp_path)
    assert confirmed.returncode == 0, confirmed.stderr
    receipt = json.loads(confirmed.stdout)
    assert receipt["status"] == "created"
    assert receipt["manifest"] == plan["manifest"]
    package_dir = strategies / receipt["manifest"]["strategy_id"]
    assert not (package_dir / "brief.md").exists()
    package = load_package(package_dir)
    assert package.manifest.to_json() == receipt["manifest"]
    requirement = package.manifest.data_requirements[0]
    assert requirement.to_json() == {
        "universe": ["SYNTHETIC_ETF_A", "SYNTHETIC_ETF_B"],
        "market": "cn_etf",
        "data_kinds": ["bars", "status", "corporate_actions"],
        "frequency": "1d",
        "price_basis": "unadjusted",
        "history_range": "auto",
        "date_axis": "observed_union",
    }
    assert package.manifest.warmup_sessions == 0
    assert package.manifest.history_requirements == {}
    registered = module_cli(
        "prajna_core.registry",
        "--strategies-root",
        str(strategies),
        cwd=tmp_path,
    )
    assert registered.returncode == 0, registered.stderr
    assert json.loads(registered.stdout) == [
        {
            "strategy_id": package.manifest.strategy_id,
            "code_identity": package.identity().to_json(),
        }
    ]
    assert list(data.iterdir()) == []


def test_define_discovers_recorded_strategy_root_from_nested_directory(tmp_path, monkeypatch):
    workspace = tmp_path / "research"
    platform = workspace / "PrajnaTrade"
    nested = platform / "nested"
    nested.mkdir(parents=True)
    strategies = tmp_path / "my-strategies"
    strategies.mkdir()
    other = tmp_path / "other-strategies"
    other.mkdir()
    state = workspace / ".prajna" / "workspace.json"
    state.parent.mkdir()
    state.write_text(json.dumps({
        "schema_version": 1,
        "repository": "synthetic-platform",
        "revision": "a" * 40,
        "roots": {
            "platform": str(platform),
            "strategies": str(strategies),
            "data": str(workspace / "PrajnaData"),
            "environment": str(workspace / ".venv"),
        },
    }))
    monkeypatch.delenv("PRAJNA_WORKSPACE_DIR", raising=False)
    monkeypatch.setenv("PRAJNA_STRATEGIES_DIR", str(other))
    args = ("--pool", "SYNTHETIC_ETF_A", "--frequency", "1d")

    preview = module_cli(DEFINE, *args, cwd=nested)
    assert preview.returncode == 0, preview.stderr
    assert not list(strategies.iterdir())

    conflict = module_cli(DEFINE, *args, "--strategies-root", str(other), cwd=nested)
    assert conflict.returncode == 2
    assert "Cannot change recorded strategies root" in conflict.stderr

    confirmed = module_cli(DEFINE, *args, "--confirm", cwd=nested)
    assert confirmed.returncode == 0, confirmed.stderr
    assert (strategies / "etf_daily" / "manifest.yaml").is_file()
    assert not list(other.iterdir())


def test_automatic_history_handoff_never_replaces_explicit_dates_or_warmup(tmp_path):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    result = module_cli(
        DEFINE,
        "--strategies-root",
        str(strategies),
        "--pool",
        "SYNTHETIC_ETF_A",
        "--frequency",
        "1d",
        "--date-axis",
        "authority",
        "--confirm",
    )
    assert result.returncode == 0, result.stderr
    automatic = load_package(strategies / "etf_daily").manifest.data_requirements[0]
    template = repo_root() / "examples/strategies/demo_template"
    explicit_dir = strategies / "demo_template"
    shutil.copytree(template, explicit_dir)
    explicit = load_package(explicit_dir).manifest
    assert explicit.to_json() == yaml.safe_load((template / "manifest.yaml").read_text())
    assert explicit.warmup_sessions == 2
    assert explicit.history_requirements == {"bars": 2}
    assert merge_requirements(explicit.data_requirements).history_range == DateRange(
        "2020-01-01",
        "2020-01-31",
    )
    registered = module_cli("prajna_core.registry", "--strategies-root", str(strategies))
    assert registered.returncode == 0, registered.stderr
    assert {item["strategy_id"] for item in json.loads(registered.stdout)} == {
        "demo_template",
        "etf_daily",
    }

    data = tmp_path / "PrajnaData"
    for requirements in ([automatic], [automatic, *explicit.data_requirements]):
        with pytest.raises(ValueError, match="Automatic history.*resolved.*evidence"):
            sync_requirements(data, requirements, tmp_path / "no-supporting-archive.json")
    assert not data.exists()


def test_optional_brief_is_confirmed_editable_and_never_overwritten(tmp_path):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    args = (
        "--strategies-root",
        str(strategies),
        "--strategy-id",
        "synthetic_notes",
        "--pool",
        "SYNTHETIC_ETF_A",
        "--frequency",
        "1d",
        "--brief",
        "Synthetic hypothesis, not market evidence.",
    )
    preview = module_cli(DEFINE, *args)
    assert preview.returncode == 0, preview.stderr
    assert "brief.md" in json.loads(preview.stdout)["files"]
    assert list(strategies.iterdir()) == []
    created = module_cli(DEFINE, *args, "--confirm")
    assert created.returncode == 0, created.stderr
    package_dir = strategies / "synthetic_notes"
    brief = package_dir / "brief.md"
    assert brief.read_text() == "Synthetic hypothesis, not market evidence.\n"
    original = load_package(package_dir).identity()
    brief.write_text("Revised synthetic hypothesis.\n")
    revised = load_package(package_dir)
    assert revised.identity() != original
    assert revised.manifest.history_requirements == {}
    registered = module_cli("prajna_core.registry", "--strategies-root", str(strategies))
    assert registered.returncode == 0, registered.stderr
    before = {
        path.relative_to(package_dir): path.read_bytes()
        for path in package_dir.rglob("*")
        if path.is_file()
    }
    repeated = module_cli(DEFINE, *args, "--confirm")
    assert repeated.returncode == 2
    assert "already exists" in repeated.stderr
    assert {
        path.relative_to(package_dir): path.read_bytes()
        for path in package_dir.rglob("*")
        if path.is_file()
    } == before


def test_fresh_session_can_replay_the_project_skill_and_saved_synthetic_example(tmp_path):
    skill = repo_root() / ".github/skills/prajna-define/SKILL.md"
    text = skill.read_text()
    metadata = yaml.safe_load(text.split("---", 2)[1])
    assert metadata["name"] == "prajna-define"
    command = re.search(r"```sh\n(.*?)\n```", text, re.DOTALL)
    assert command is not None
    tokens = shlex.split(command[1].replace("\\\n", ""))
    assert tokens[:2] == ["python", "-m"]
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    args = [str(strategies) if token == "$STRATEGIES_ROOT" else token for token in tokens[3:]]
    preview = module_cli(tokens[2], *args, cwd=tmp_path)
    assert preview.returncode == 0, preview.stderr
    assert list(strategies.iterdir()) == []
    confirmed = module_cli(tokens[2], *args, "--confirm", cwd=tmp_path)
    assert confirmed.returncode == 0, confirmed.stderr
    generated = strategies / "etf_daily"
    example = repo_root() / "examples/define/etf_daily"
    for name in json.loads(confirmed.stdout)["files"]:
        assert (generated / name).read_bytes() == (example / name).read_bytes()
    registered = module_cli("prajna_core.registry", "--strategies-root", str(strategies))
    assert registered.returncode == 0, registered.stderr
    assert load_package(generated).identity() == load_package(example).identity()


@pytest.mark.parametrize(
    ("extra", "diagnostic"),
    [
        (("--frequency", "1h"), "daily ETF"),
        (("--pool", "SYNTHETIC_ETF_A", "SYNTHETIC_ETF_A"), "unique"),
        (("--strategy-id", "../escape"), "strategy_id"),
        (("--initial-cash", "0"), "initial_cash"),
        (("--transaction-cost-bps", "-1"), "transaction_cost_bps"),
        (("--slippage-bps", "nan"), "finite"),
    ],
)
def test_invalid_definition_does_not_write_artifacts(tmp_path, extra, diagnostic):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    result = module_cli(
        DEFINE,
        "--strategies-root",
        str(strategies),
        "--pool",
        "SYNTHETIC_ETF_A",
        "--frequency",
        "1d",
        *extra,
        "--confirm",
    )
    assert result.returncode == 2
    assert diagnostic in result.stderr
    assert list(strategies.iterdir()) == []
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("history", [None, "automatic", {}, {"start": "2020-01-01"}])
def test_registry_does_not_treat_malformed_history_as_automatic(tmp_path, history):
    strategies = tmp_path / "PrajnaStrategies"
    package_dir = strategies / "synthetic_etf"
    shutil.copytree(repo_root() / "examples/define/etf_daily", package_dir)
    manifest_path = package_dir / "manifest.yaml"
    payload = yaml.safe_load(manifest_path.read_text())
    payload["data_requirements"][0]["history_range"] = history
    manifest_path.write_text(yaml.safe_dump(payload))
    result = module_cli("prajna_core.registry", "--strategies-root", str(strategies))
    assert result.returncode == 2
    assert "error:" in result.stderr
    assert not result.stdout


def test_define_refuses_the_public_repository_as_a_strategy_workspace():
    result = module_cli(
        DEFINE,
        "--strategies-root",
        str(repo_root()),
        "--pool",
        "SYNTHETIC_ETF_A",
        "--frequency",
        "1d",
        "--confirm",
    )
    assert result.returncode == 2
    assert "outside the public" in result.stderr
    assert not (repo_root() / "etf_daily").exists()


def test_monthly_equal_weight_define_previews_confirms_and_loads_same_frozen_basket(tmp_path):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    args = (
        "--strategies-root", str(strategies),
        "--pool", "SYNTHETIC_ETF_A", "SYNTHETIC_ETF_B", "SYNTHETIC_ETF_C",
        "--frequency", "1d", "--benchmark", "SYNTHETIC_ETF_C", "SYNTHETIC_ETF_A",
    )
    preview = module_cli(DEFINE, *args)
    assert preview.returncode == 0, preview.stderr
    benchmark = {
        "kind": "monthly-equal-weight-v1",
        "constituents": ["SYNTHETIC_ETF_A", "SYNTHETIC_ETF_C"],
        "schedule_version": "first-session-close-v1",
        "execution_version": "actual-open-lot-v1",
        "pending_version": "frozen-target-next-open-v1",
        "dividend_cash_version": "confirmed-credit-next-cycle-v1",
        "cost_basis": "shared-with-candidate-v1",
    }
    assert json.loads(preview.stdout)["manifest"]["benchmark"] == benchmark
    assert list(strategies.iterdir()) == []

    confirmed = module_cli(DEFINE, *args, "--confirm")
    assert confirmed.returncode == 0, confirmed.stderr
    assert json.loads(confirmed.stdout)["manifest"] == json.loads(preview.stdout)["manifest"]
    package = load_package(strategies / "etf_daily")
    assert package.manifest.to_json()["benchmark"] == benchmark


def test_define_can_choose_a_nondefault_single_benchmark(tmp_path):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    result = module_cli(
        DEFINE, "--strategies-root", str(strategies), "--pool", "SYNTHETIC_ETF_A", "SYNTHETIC_ETF_B",
        "--frequency", "1d", "--benchmark", "SYNTHETIC_ETF_B", "--confirm",
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["manifest"]["benchmark"] == "SYNTHETIC_ETF_B"
    assert load_package(strategies / "etf_daily").manifest.benchmark == "SYNTHETIC_ETF_B"


@pytest.mark.parametrize(("selection", "diagnostic"), [
    ((), "expected at least one argument"),
    (("SYNTHETIC_ETF_A", "SYNTHETIC_ETF_A"), "at least two unique"),
    (("SYNTHETIC_ETF_A", "OUTSIDE"), "must be declared"),
    (("OUTSIDE",), "must be declared"),
])
def test_define_never_falls_back_on_an_invalid_benchmark(tmp_path, selection, diagnostic):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    rejected = module_cli(
        DEFINE, "--strategies-root", str(strategies), "--pool", "SYNTHETIC_ETF_A", "SYNTHETIC_ETF_B",
        "--frequency", "1d", "--confirm", "--benchmark", *selection,
    )
    assert rejected.returncode == 2
    assert diagnostic in rejected.stderr
    assert not rejected.stdout and not list(strategies.iterdir())


@pytest.mark.parametrize(("benchmark", "diagnostic"), [
    ({"kind": "unknown", "constituents": ["SYNTHETIC_ETF_A", "SYNTHETIC_ETF_B"]}, "rule version"),
    ({"constituents": ["SYNTHETIC_ETF_A", "SYNTHETIC_ETF_B"]}, "requires a kind"),
    ({"kind": "monthly-equal-weight-v1", "constituents": []}, "at least two unique"),
    ({"kind": "monthly-equal-weight-v1", "constituents": ["SYNTHETIC_ETF_A"]}, "at least two unique"),
    ({
        "kind": "monthly-equal-weight-v1", "constituents": ["SYNTHETIC_ETF_A", "SYNTHETIC_ETF_B"],
        "schedule_version": "daily-v1",
    }, "rule version"),
])
def test_registry_rejects_malformed_benchmark_manifest(tmp_path, benchmark, diagnostic):
    strategies = tmp_path / "PrajnaStrategies"
    package_dir = strategies / "synthetic_etf"
    shutil.copytree(repo_root() / "examples/define/etf_daily", package_dir)
    path = package_dir / "manifest.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest["benchmark"] = benchmark
    path.write_text(yaml.safe_dump(manifest))
    rejected = module_cli("prajna_core.registry", "--strategies-root", str(strategies))
    assert rejected.returncode == 2
    assert diagnostic in rejected.stderr
    assert not rejected.stdout


def test_define_resolves_each_field_once_preserving_zero_and_explicit_authority(tmp_path):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    (tmp_path / ".prajna").mkdir()
    (tmp_path / ".prajna/defaults.json").write_text(json.dumps({
        "initial_cash": 800_000, "transaction_cost_bps": 8, "slippage_bps": 6,
        "date_axis": "observed_union",
    }))
    strategy = tmp_path / "overrides.json"
    strategy.write_text(json.dumps({"transaction_cost_bps": 3, "slippage_bps": 0}))
    args = ("--pool", "511260", "--strategy-config", strategy,
            "--transaction-cost-bps", "0", "--date-axis", "authority")
    preview = module_cli(DEFINE, *args, cwd=tmp_path)
    assert preview.returncode == 0, preview.stderr
    plan = json.loads(preview.stdout)
    assert not list(strategies.iterdir())
    assert plan["effective_config"] == {
        "initial_cash": 800_000, "transaction_cost_bps": 0, "slippage_bps": 0,
        "frequency": "1d", "date_axis": "authority", "history_range": "auto",
        "provider": "a-stock-data", "execution": "next_session_open", "lot_size": 100,
        "benchmark": "511260",
    }
    assert plan["config_sources"] == {
        "initial_cash": "workspace", "transaction_cost_bps": "request", "slippage_bps": "strategy",
        "frequency": "platform", "date_axis": "request", "history_range": "platform",
        "provider": "platform", "execution": "platform", "lot_size": "platform",
        "benchmark": "platform",
    }
    assert plan["manifest"]["benchmark"] == "511260"
    assert plan["manifest"]["data_requirements"][0]["date_axis"] == "authority"
    result = module_cli(DEFINE, *args, "--confirm", cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    package = strategies / "etf_daily"
    assert yaml.safe_load((package / "manifest.yaml").read_text()) == plan["manifest"]
    assert json.loads((package / "config/defaults.json").read_text()) == {
        "transaction_cost_bps": 0, "slippage_bps": 0,
    }


def test_pre_defaults_archive_replays_authority_with_unchanged_6d95dbf_identities():
    package = load_package(repo_root() / "tests/fixtures/issue199/etf_daily")
    requirement = package.manifest.data_requirements[0]
    assert requirement.date_axis == "authority"
    assert "date_axis" not in requirement.to_json()
    assert package.manifest.benchmark == "SYNTHETIC_ETF_A"
    assert digest(requirement) == "50259c5846d0937d0db66bcac601691f7d86173629e0783c8ecd54cadadbd92a"
    assert digest(package.manifest) == "8e4ccaee344a8c20e0074085ad696e6e07704be47eab4f8b34632837f83b1632"
    assert package.identity().dependencies_hash == "d1dc34b5087a8ca8c5a2fbf6e8cedefc463c33b4d5c38339ddff2cd9833866bb"


def test_new_request_uses_observed_default_without_migrating_legacy_package(tmp_path):
    strategies = tmp_path / "PrajnaStrategies"
    strategies.mkdir()
    defined = module_cli(DEFINE, "--pool", "511260", "518880", "--date-axis", "authority",
                         "--benchmark", "518880", "--confirm", cwd=tmp_path)
    assert defined.returncode == 0, defined.stderr
    path = strategies / "etf_daily/manifest.yaml"
    original = path.read_bytes()
    plan = ("prajna_core.data", "plan", "--strategy", "etf_daily")
    for args, axis, origin in (((), "authority", "strategy"),
                               (("--date-axis", "observed_union"), "observed_union", "request")):
        result = module_cli(*plan, *args, cwd=tmp_path)
        assert result.returncode == 0, result.stdout
        report = json.loads(result.stdout)
        assert report["effective_config"]["date_axis"] == axis
        assert report["config_sources"]["date_axis"] == origin
        assert report["effective_config"]["benchmark"] == "518880"
        assert path.read_bytes() == original

    legacy = yaml.safe_load(original)
    del legacy["data_requirements"][0]["date_axis"]
    path.write_text(yaml.safe_dump(legacy))
    archived = load_package(path.parent)
    assert archived.manifest.data_requirements[0].date_axis == "authority"
    result = module_cli(*plan, cwd=tmp_path)
    assert result.returncode == 0, result.stdout
    assert json.loads(result.stdout)["date_axis"] == "observed_union"
    assert load_package(path.parent).identity() == archived.identity()
    assert not (tmp_path / "PrajnaData").exists()


def test_daily_manifest_entrypoint_still_accepts_pool_only_and_explicit_single():
    from prajna_core.registry.define import define_manifest

    pool = ["518880", "511260"]
    first = define_manifest(pool, "1d")
    assert first.data_requirements[0].date_axis == "observed_union"
    assert first.benchmark.constituents == ("511260", "518880")
    assert define_manifest(pool, "1d", benchmark="518880").benchmark == "518880"
