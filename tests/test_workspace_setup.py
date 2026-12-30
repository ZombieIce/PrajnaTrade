"""Offline synthetic setup acceptance at the public operator process boundary."""

import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from cli_helpers import module_cli, repo_root
from test_v2_etf_authority import authority as authority


def command(*args, cwd=None, env=None):
    return module_cli("prajna_core.workspace", *args, cwd=cwd, env=env, timeout=120)


_RUNTIME_DEPS = ("jsonschema", "numpy", "pandas", "pyarrow", "PyYAML", "packaging")
_RUNTIME_TRANSITIVE = (
    "attrs", "jsonschema-specifications", "referencing", "rpds-py",
    "python-dateutil", "pytz", "tzdata", "six", "typing-extensions",
)


def offline_runtime_wheels(directory):
    """Repackage already installed test dependencies into a local, no-network wheelhouse."""
    observed = {}
    directory.mkdir()
    for name in (*_RUNTIME_DEPS, *_RUNTIME_TRANSITIVE):
        try:
            installed = distribution(name)
        except PackageNotFoundError:
            if name in _RUNTIME_DEPS:
                raise
            continue
        files = installed.files or ()
        info = next(path.parent for path in files if path.name == "WHEEL")
        wheel_tags = [line.removeprefix("Tag: ") for line in installed.read_text("WHEEL").splitlines()
                      if line.startswith("Tag: ")]
        tag = next((tag for tag in wheel_tags if tag.startswith(("py3-", "cp312-"))), wheel_tags[0])
        with ZipFile(directory / f"{info.name.removesuffix('.dist-info')}-{tag}.whl",
                     "w", compression=ZIP_DEFLATED, compresslevel=1) as wheel:
            names = []
            for file in files:
                if ".." in file.parts or "__pycache__" in file.parts or file.name in {
                    "RECORD", "INSTALLER", "REQUESTED", "direct_url.json",
                }:
                    continue
                source = installed.locate_file(file)
                if source.is_file():
                    wheel.write(source, file.as_posix())
                    names.append(file.as_posix())
            buffer = io.StringIO()
            csv.writer(buffer).writerows((entry, "", "") for entry in [*names, f"{info}/RECORD"])
            wheel.writestr(f"{info}/RECORD", buffer.getvalue())
        observed[name] = installed.version
    return observed


@pytest.fixture
def platform(tmp_path, request):
    """A local pinned repository with a network-free PEP 517 wheel build."""
    production_modules = getattr(request, "param", False)
    root = tmp_path / "synthetic-platform"
    root.mkdir()
    shutil.copy2(repo_root() / ".gitignore", root / ".gitignore")
    wheelhouse = tmp_path / "wheelhouse"
    installed = offline_runtime_wheels(wheelhouse) if production_modules else {}
    requirements = [f"{dep}=={installed[dep]}" for dep in _RUNTIME_DEPS] if production_modules else []
    (root / "pyproject.toml").write_text(
        '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
        '[project]\nname = "prajnatrade"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n'
        f"dependencies = {json.dumps(requirements)}\n"
        "[project.optional-dependencies]\nml4t = []\n"
    )
    if production_modules:
        scripts = tomllib.loads((repo_root() / "pyproject.toml").read_text())["project"]["scripts"]
        (root / "scripts.json").write_text(json.dumps(scripts))
        shutil.copytree(repo_root() / "src", root / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    (root / "backend.py").write_text("""
import json
import pathlib
import zipfile

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    build = pathlib.Path(__file__).parent / "build"
    build.mkdir(exist_ok=True)
    (build / "synthetic-output").write_text("synthetic packaging output")
    name = "prajnatrade-0.1.0-py3-none-any.whl"
    info = "prajnatrade-0.1.0.dist-info/"
    requirements = pathlib.Path(__file__).with_name("dependencies.json").read_text()
    files = {
        "prajna_core/__init__.py": "",
        "prajna_core/synthetic.py": 'def main():\\n    print("synthetic installed command")\\n',
        info + "METADATA": "Metadata-Version: 2.3\\nName: prajnatrade\\nVersion: 0.1.0\\nProvides-Extra: ml4t\\n",
        info + "WHEEL": "Wheel-Version: 1.0\\nGenerator: synthetic\\nRoot-Is-Purelib: true\\nTag: py3-none-any\\n",
        info + "entry_points.txt": "[console_scripts]\\nsynthetic-operator = prajna_core.synthetic:main\\n",
    }
    files[info + "METADATA"] += "".join("Requires-Dist: " + dep + chr(10) for dep in json.loads(requirements))
    files[info + "RECORD"] = "".join(f"{path},,\\n" for path in [*files, info + "RECORD"])
    src = pathlib.Path(__file__).with_name("src")
    if src.is_dir():
        for source in src.rglob("*.py"):
            files[source.relative_to(src).as_posix()] = source.read_text()
        # Mirror the platform's declared non-Python package resources.
        # The installed runtime inventory must match the pinned checkout exactly.
        for resource in (
            "layout430-macos26-arm64.bin", "etf_multi_board.html",
            "shadow/board/index.html", "shadow/board/board.css",
            "shadow/board/model.js", "shadow/board/board.js",
        ):
            for component in src.rglob(resource):
                files[component.relative_to(src).as_posix()] = component.read_bytes()
        scripts = json.loads(src.with_name("scripts.json").read_text())
        for command, target in scripts.items():
            files[info + "entry_points.txt"] += command + " = " + target + chr(10)
    with zipfile.ZipFile(pathlib.Path(wheel_directory) / name, "w") as wheel:
        for path, content in files.items():
            wheel.writestr(path, content)
    return name
""")
    (root / "dependencies.json").write_text(json.dumps(requirements))
    for name in ("prajna-data", "prajna-define", "prajna-research", "prajna-retro"):
        skill = root / ".github" / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Synthetic setup fixture.\n---\nSynthetic only.\n"
        )
    env = {
        **os.environ,
        "UV_OFFLINE": "1",
        "UV_CACHE_DIR": str(tmp_path / "uv-cache"),
        "UV_PYTHON_INSTALL_DIR": str(tmp_path / "uv-python"),
    }
    if production_modules:
        env.update(UV_NO_INDEX="1", UV_FIND_LINKS=str(wheelhouse))
    subprocess.run(
        ["uv", "--no-config", "lock", "--project", str(root), "--python", sys.executable],
        cwd=root,
        env=env,
        check=True,
    )
    for args in (
        ["init", "-q"],
        ["add", "."],
        [
            "-c",
            "user.name=Synthetic",
            "-c",
            "user.email=synthetic@example.invalid",
            "commit",
            "-qm",
            "Synthetic setup platform",
        ],
    ):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    revision = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
    ).strip()
    return root, revision, env


def initialize(workspace, platform, *extra):
    repository, revision, env = platform
    return command(
        "init",
        "--workspace",
        workspace,
        "--repository",
        repository,
        "--revision",
        revision,
        *extra,
        env=env,
    )


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_package_includes_declared_resources(tmp_path, platform):
    workspace = tmp_path / "research"
    result = initialize(workspace, platform)
    assert result.returncode == 0, result.stdout or result.stderr
    root = repo_root()
    declared = tomllib.loads((root / "pyproject.toml").read_text())["tool"]["setuptools"]["package-data"]
    installed = subprocess.run(
        [str(workspace / ".venv/bin/python"), "-I", "-c",
         "from pathlib import Path; import prajna_core; print(Path(prajna_core.__file__).parent.parent)"],
        cwd=workspace, check=True, capture_output=True, text=True, timeout=30,
    )
    packages = Path(installed.stdout.strip())
    assert packages.is_relative_to(workspace / ".venv")
    for package, patterns in declared.items():
        for pattern in patterns:
            files = list((root / "src" / package.replace(".", "/")).glob(pattern))
            assert files, (package, pattern)
            for file in files:
                assert (packages / file.relative_to(root / "src")).read_bytes() == file.read_bytes()


def test_bootstrap_installs_locked_environment_and_reuses_private_assets(tmp_path, platform):
    workspace = tmp_path / "research"
    result = initialize(workspace, platform)
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert receipt["status"] == "ready"
    assert receipt["platform"]["actual_revision"] == platform[1]
    assert receipt["python"]["prefix"] == str(workspace / ".venv")
    installed = subprocess.run(
        [str(workspace / ".venv/bin/synthetic-operator")],
        cwd=workspace,
        env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
        capture_output=True,
        text=True,
    )
    assert installed.returncode == 0, installed.stderr
    assert installed.stdout.strip() == "synthetic installed command"
    for client in (".agents", ".github"):
        for name in ("prajna-data", "prajna-define"):
            skill = workspace / client / "skills" / name / "SKILL.md"
            assert "Synthetic only" in skill.read_text()
    private = workspace / "PrajnaStrategies/synthetic"
    shutil.copytree(repo_root() / "examples/strategies/demo_template", private)
    sentinels = [
        workspace / "PrajnaData/market_data/private-synthetic",
        private / "private-note",
        workspace / "user-file",
    ]
    for path in sentinels:
        path.write_bytes(b"synthetic sentinel: do not overwrite")
    rerun = command("init", "--workspace", workspace, env=platform[2])
    assert rerun.returncode == 0, rerun.stderr
    assert all(path.read_bytes() == b"synthetic sentinel: do not overwrite" for path in sentinels)
    assert json.loads(rerun.stdout)["strategies"]["strategy_ids"] == ["demo_template"]


def test_verify_is_read_only_and_reports_target_environment_skills_and_isolation(
    tmp_path, platform
):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    before = {
        str(path.relative_to(workspace)): path.read_bytes()
        for path in workspace.rglob("*")
        if path.is_file() and not path.is_symlink()
    }
    result = command("verify", "--workspace", workspace, env=platform[2])
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert receipt["checks"]["platform"]["actual_revision"] == platform[1]
    assert receipt["checks"]["python"]["prefix"] == str(workspace / ".venv")
    assert receipt["checks"]["dependencies"]["status"] == "passed"
    assert receipt["checks"]["skills"]["clients"] == ["codex", "copilot"]
    assert receipt["checks"]["strategies"]["strategy_ids"] == []
    isolation = receipt["checks"]["isolation"]
    assert isolation["scope"] == isolation["data_kind"] == "synthetic"
    assert isolation["status"] in {"passed", "unavailable"}
    assert receipt["discovery_ready"] == (isolation["status"] == "passed")
    after = {
        str(path.relative_to(workspace)): path.read_bytes()
        for path in workspace.rglob("*")
        if path.is_file() and not path.is_symlink()
    }
    assert after == before


def test_existing_custom_roots_and_cwd_defaults_repair_missing_infrastructure(tmp_path, platform):
    workspace = tmp_path / "existing"
    strategies = workspace / "assets/strategies"
    lake = workspace / "assets/lake"
    shutil.copytree(repo_root() / "examples/strategies/demo_template", strategies / "example")
    lake.mkdir(parents=True)
    sentinel = lake / "synthetic-private-data"
    sentinel.write_bytes(b"synthetic existing asset")
    result = command(
        "init",
        "--repository",
        platform[0],
        "--revision",
        platform[1],
        "--strategies-root",
        "assets/strategies",
        "--data-root",
        "assets/lake",
        cwd=workspace,
        env=platform[2],
    )
    assert result.returncode == 0, result.stderr
    missing = workspace / ".github/skills/prajna-data"
    missing.unlink()
    result = command(
        "init",
        cwd=workspace / "PrajnaTrade",
        env={**platform[2], "PRAJNA_STRATEGIES_DIR": str(tmp_path / "not-the-recorded-root")},
    )
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert receipt["roots"]["strategies"] == str(strategies)
    assert receipt["roots"]["data"] == str(lake)
    assert receipt["strategies"]["strategy_ids"] == ["demo_template"]
    assert missing.is_dir()
    assert sentinel.read_bytes() == b"synthetic existing asset"


@pytest.mark.parametrize(
    "conflict", ["overlap", "skill", "file", "symlink", "unmanaged-environment"]
)
def test_bootstrap_refuses_conflicts_without_overwriting_user_files(tmp_path, platform, conflict):
    workspace = tmp_path / "research"
    workspace.mkdir()
    extra = []
    if conflict == "overlap":
        extra = ["--data-root", "PrajnaStrategies/private"]
        sentinel = workspace / "user-file"
    elif conflict == "skill":
        sentinel = workspace / ".github/skills/prajna-data/SKILL.md"
    elif conflict == "file":
        sentinel = workspace / "PrajnaData"
    elif conflict == "symlink":
        sentinel = tmp_path / "external"
        sentinel.mkdir()
        (workspace / "PrajnaData").symlink_to(sentinel, target_is_directory=True)
        sentinel /= "user-file"
    else:
        sentinel = workspace / ".venv/user-file"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_bytes(b"synthetic user content")
    result = initialize(workspace, platform, *extra)
    assert result.returncode != 0, result.stdout
    assert json.loads(result.stdout)["status"] == "failed"
    assert str(workspace) in result.stderr
    assert sentinel.read_bytes() == b"synthetic user content"


def test_platform_mismatch_reports_both_pins_without_switching_or_installing(tmp_path, platform):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    checkout = workspace / "PrajnaTrade"
    subprocess.run(
        [
            "git",
            "-C",
            str(checkout),
            "-c",
            "user.name=Synthetic",
            "-c",
            "user.email=synthetic@example.invalid",
            "commit",
            "--allow-empty",
            "-qm",
            "Other pin",
        ],
        check=True,
        capture_output=True,
    )
    actual = subprocess.check_output(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
    ).strip()
    metadata = workspace / ".prajna/workspace.json"
    before = metadata.read_bytes()
    result = command("init", "--workspace", workspace, env=platform[2])
    assert result.returncode != 0
    assert platform[1] in result.stderr and actual in result.stderr
    assert metadata.read_bytes() == before
    assert (
        subprocess.check_output(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"], text=True
        ).strip()
        == actual
    )


@pytest.mark.parametrize("broken", ["python", "dependencies", "skills", "strategies"])
def test_verify_locates_broken_prerequisites(tmp_path, platform, broken):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    if broken == "python":
        target = workspace / ".venv/pyvenv.cfg"
        target.unlink()
    elif broken == "dependencies":
        site = next((workspace / ".venv/lib").glob("python*/site-packages"))
        target = site / "unexpected-1.0.dist-info"
        target.mkdir()
        (target / "METADATA").write_text("Metadata-Version: 2.3\nName: unexpected\nVersion: 1.0\n")
    elif broken == "skills":
        target = workspace / ".agents/skills/prajna-data"
        target.unlink()
    else:
        target = workspace / "PrajnaStrategies/broken/manifest.yaml"
        target.parent.mkdir()
        target.write_text("invalid: synthetic manifest")
    result = command("verify", "--workspace", workspace, env=platform[2])
    assert result.returncode != 0, result.stdout
    receipt = json.loads(result.stdout)
    assert receipt["status"] == "failed"
    assert receipt["discovery_ready"] is False
    assert receipt["checks"][broken]["status"] == "failed"
    assert str(workspace) in receipt["checks"][broken]["error"]


def test_first_init_requires_an_immutable_pin(tmp_path, platform):
    workspace = tmp_path / "research"
    result = command("init", "--workspace", workspace, "--repository", platform[0], env=platform[2])
    assert result.returncode != 0
    assert "--revision" in result.stderr and "40-character" in result.stderr
    assert not workspace.exists()


def test_private_root_inside_another_platform_is_rejected_before_creation(tmp_path, platform):
    public = tmp_path / "another-platform"
    (public / "src/prajna_core").mkdir(parents=True)
    (public / "src/prajnatrade").mkdir()
    (public / "pyproject.toml").write_text("# synthetic platform marker\n")
    private = public / "private-strategies"
    result = initialize(tmp_path / "workspace", platform, "--strategies-root", str(private))
    assert result.returncode != 0
    assert "outside" in result.stderr
    assert not private.exists()


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS setup precheck")
def test_verify_requires_real_os_permission_matrix_on_supported_host(tmp_path, platform):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    result = command("verify", "--workspace", workspace, "--require-isolation", env=platform[2])
    assert result.returncode == 0, result.stdout
    receipt = json.loads(result.stdout)
    assert receipt["discovery_ready"] is True
    assert receipt["checks"]["isolation"]["discovery"]["permission_matrix"] == "passed"
    assert receipt["checks"]["isolation"]["plugin"]["status"] == "passed"



@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="real macOS Discovery identity")
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_fresh_phase_two_setup_define_sync_and_discovery(tmp_path, platform, authority):
    from test_v2_etf_authority import COLLECTED, configure_both_venues

    responses, calls = authority
    configure_both_venues(responses)
    workspace = tmp_path / "fresh-research"
    initialized = initialize(workspace, platform)
    assert initialized.returncode == 0, initialized.stdout or initialized.stderr
    assert json.loads(initialized.stdout)["status"] == "ready"
    python = workspace / ".venv/bin/python"
    data_cli = workspace / ".venv/bin/prajna-data"
    child_env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}

    def run(*args):
        return subprocess.run([str(arg) for arg in args], cwd=workspace, env=child_env,
                              capture_output=True, text=True, timeout=120)

    imported = run(python, "-c", "import prajna_core.data.cli; print(prajna_core.data.cli.__file__)")
    assert imported.returncode == 0, imported.stderr
    assert Path(imported.stdout.strip()).is_relative_to(workspace / ".venv")
    defined = run(python, "-m", "prajna_core.registry.define", "--workspace", workspace,
                  "--pool", "560001", "159601", "--frequency", "1d", "--date-axis", "authority", "--confirm")
    assert defined.returncode == 0, defined.stdout or defined.stderr
    synced = run(data_cli, "sync", "--workspace", workspace, "--strategy", "etf_daily", "--collected-at", COLLECTED)
    assert synced.returncode == 0, synced.stdout or synced.stderr
    report = json.loads(synced.stdout)
    assert report["status"] == "ready" and report["data_kind"] == "synthetic"
    assert any(path.endswith("/fqkline/get") for path, _, _ in calls)
    script = workspace / "research.py"
    script.write_text(
        "from __future__ import annotations\n"
        "from pathlib import Path\n"
        "from prajna_core.adapters.ml4t_research import ML4TResearchAdapter\n"
        "view = ML4TResearchAdapter(Path(DEV_SNAPSHOT))\n"
        "print(len(view.frame()), view.projection.dev_as_of)\n"
    )
    discovery = run(data_cli, "discover", "--workspace", workspace, "--dev-snapshot", report["dev_snapshot_id"],
                    "--run", "first-research", "--script", script)
    assert discovery.returncode == 0, discovery.stdout or discovery.stderr
    assert json.loads(discovery.stdout)["stdout"].strip() == "4 2025-01-06"

    prepared = module_cli("prajna_core.data", "prepare", "--strategy", "etf_daily",
                          cwd=workspace, timeout=120)
    assert prepared.returncode == 0, prepared.stdout or prepared.stderr
    sealed = json.loads(prepared.stdout)
    lock = workspace / ".prajna/environments" / sealed["environment_lock"] / "lock.json"
    fingerprint = lock.read_bytes()

    # A new process from the next installed wheel can locate the same frozen
    # snapshot and reproduce the original Discovery output without reacquisition.
    calls.clear()
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    upgraded = command("upgrade", "--revision", release[1], "--confirm", cwd=workspace, env=release[2])
    assert upgraded.returncode == 0, upgraded.stderr
    active = Path(json.loads(upgraded.stdout)["python"])
    # Both pinned runtimes use the same Python binary. Neither may silently
    # resolve dependencies again instead of opening the exact archived lock.
    for installed_cli in (data_cli, active.parent / "prajna-data"):
        restored = run(installed_cli, "prepare", "--strategy", "etf_daily",
                       "--environment-lock", sealed["environment_lock"])
        assert restored.returncode == 0, restored.stdout or restored.stderr
        replayed = json.loads(restored.stdout)
        assert replayed["reused"] and replayed["strategy_code_identity"] == sealed["strategy_code_identity"]
        assert lock.read_bytes() == fingerprint and not lock.stat().st_mode & 0o222
    verified = run(active, "-m", "prajna_core.workspace", "verify", "--require-isolation")
    assert verified.returncode == 0, verified.stdout or verified.stderr
    assert json.loads(verified.stdout)["checks"]["snapshots"]["verified"] == 1
    replay = run(active.parent / "prajna-discovery", "run", "--workspace", workspace,
                 "--dev-snapshot", report["dev_snapshot_id"], "--run", "after-upgrade", "--script", script)
    assert replay.returncode == 0, replay.stdout or replay.stderr
    assert json.loads(replay.stdout)["stdout"] == json.loads(discovery.stdout)["stdout"]
    assert not calls


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_discovery_recovers_archived_run_but_cannot_dispatch_operators(tmp_path, platform, capsys):
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    workspace = tmp_path / "research"
    result = initialize(workspace, release)
    assert result.returncode == 0, result.stdout or result.stderr
    # A new, unrelated project can route to this exact installed generation without opening reports.
    from test_etf_study_locator import installed_locate

    project = tmp_path / "ordinary-project"
    project.mkdir()
    for entry in (None, workspace / ".venv/bin/prajna-setup"):
        routed = installed_locate(project, tmp_path, executable=entry)
        assert routed.returncode == 0, routed.stdout or routed.stderr
        route = json.loads(routed.stdout)
        assert route["revision"] == release[1] and route["stage"] == "installation"
        assert route["resume_argv"] == [str(workspace / ".venv/bin/prajna-discovery"), "etf",
                                        "--workspace", str(workspace), "resume"]
    from test_etf_study_locator import check_registered_basket

    check_registered_basket(workspace, project, tmp_path, capsys)
    fixture = repo_root() / "tests/fixtures/issue202"
    data = workspace / "PrajnaData"
    receipt = data / "research_receipts/base.json"
    comparison = data / "research_runs/base/comparison.json"
    comparison.parent.mkdir()
    for path in (receipt, comparison):
        path.write_bytes((fixture / path.name).read_bytes())
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

    def installed(*args):
        return subprocess.run(
            [workspace / ".venv/bin/prajna-discovery", *args], cwd=workspace,
            env=env, text=True, capture_output=True, timeout=60,
        )

    universe = subprocess.run(
        [workspace / ".venv/bin/prajna-universe", "create", "--universe", "example", "--symbols", "000066"],
        cwd=workspace, env={k: v for k, v in env.items() if not k.startswith("PRAJNA_")},
        text=True, capture_output=True, timeout=60,
    )
    assert universe.returncode == 0, universe.stdout or universe.stderr
    assert json.loads(universe.stdout)["rule"] == {"type": "fixed", "symbols": ["000066"]}
    factor = subprocess.run(
        [workspace / ".venv/bin/prajna-factor", "start", "--factor", "momentum"],
        cwd=workspace, env={k: v for k, v in env.items() if not k.startswith("PRAJNA_")},
        text=True, capture_output=True, timeout=60,
    )
    assert factor.returncode == 0, factor.stdout or factor.stderr
    assert json.loads(factor.stdout)["status"] == "definition_pinned"
    found = installed("runs", "--strategy", "etf_daily", "--run", "base")
    assert found.returncode == 0, found.stdout or found.stderr
    archived, = json.loads(found.stdout)["runs"]
    assert archived["research_run"] == "base" and "cycle_id" in archived["not_recorded"]
    assert archived["research_identity"] == "ec0c8d1e8ec3b1a09d616531a5b2dafab53aad2051e2a267820c0d3f2f96190b"
    for args in (("sync", "--help"), ("calendar", "--help"), ("validation", "--help"),
                 ("shadow", "--help"), ("export", "--help"), ("bind", "--help"), ("cancel", "--task", "private")):
        refused = installed(*args)
        assert refused.returncode == 2 and "usage: prajna-discovery" in refused.stderr
    for path in (receipt, comparison):
        assert path.read_bytes() == (fixture / path.name).read_bytes()


def test_existing_shared_storage_is_private_and_supports_first_synthetic_sync(
    tmp_path, platform, authority
):
    from test_v2_etf_authority import COLLECTED, configure_both_venues

    responses, calls = authority
    configure_both_venues(responses)
    workspace = tmp_path / "research"
    data = workspace / "PrajnaData"
    market = data / "market_data"
    notes = market / "private-notes"
    notes.mkdir(parents=True)
    for path in (data, market, notes):
        path.chmod(0o755)
    init = initialize(workspace, platform)
    assert init.returncode == 0, init.stderr
    defined = module_cli(
        "prajna_core.registry.define", "--pool", "560001", "159601",
        "--frequency", "1d", "--confirm", cwd=workspace,
    )
    assert defined.returncode == 0, defined.stderr
    synced = module_cli(
        "prajna_core.data", "sync", "--strategy", "etf_daily", "--date-axis", "authority",
        "--collected-at", COLLECTED, cwd=workspace,
    )
    assert synced.returncode == 0, synced.stdout or synced.stderr
    report = json.loads(synced.stdout)
    assert report["status"] == "ready" and report["data_kind"] == "synthetic"
    assert calls and (data / "dev_snapshots" / report["dev_snapshot_id"]).is_dir()
    assert notes.stat().st_mode & 0o777 == 0o755
    for path in (data, market, data / "knowledge", data / "dev_snapshots"):
        assert path.stat().st_mode & 0o777 == 0o700
    calls.clear()
    checked = command("verify", cwd=workspace, env=platform[2])
    assert checked.returncode == 0, checked.stdout
    assert json.loads(checked.stdout)["checks"]["snapshots"]["verified"] == 1
    projection = data / "dev_snapshots" / report["dev_snapshot_id"] / "projection.json"
    projection.write_text("{}")
    for action in ("verify", "repair"):
        result = command(action, cwd=workspace, env=platform[2])
        assert result.returncode != 0
        assert str(projection.parent) in json.loads(result.stdout)["checks"]["snapshots"]["error"]
        assert projection.read_text() == "{}"
    assert not calls


def test_verify_reports_storage_drift_and_repair_restores_only_managed_paths(tmp_path, platform):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    market = workspace / "PrajnaData/market_data"
    market.chmod(0o755)
    missing = workspace / "PrajnaData/shadow_ledgers"
    missing.rmdir()
    absent_link = workspace / ".agents/skills/prajna-data"
    absent_link.unlink()
    note = market / "user-note"
    note.write_text("synthetic local note")
    note.chmod(0o644)
    user_link = workspace / ".github/skills/custom"
    user_link.symlink_to(note)

    def snapshot():
        return {
            path: (path.lstat().st_mode, path.lstat().st_ctime_ns, path.lstat().st_ino)
            for path in workspace.rglob("*")
        }

    before = snapshot()
    result = command("verify", cwd=workspace, env=platform[2])
    assert result.returncode != 0
    receipt = json.loads(result.stdout)
    assert receipt["discovery_ready"] is False
    diagnostic = receipt["checks"]["storage"]["error"]
    assert str(market) in diagnostic and str(missing) in diagnostic and "repair" in diagnostic
    assert snapshot() == before
    repaired = command("repair", cwd=workspace, env=platform[2])
    assert repaired.returncode == 0, repaired.stdout or repaired.stderr
    assert market.stat().st_mode & 0o777 == missing.stat().st_mode & 0o777 == 0o700
    assert absent_link.is_symlink() and absent_link.is_dir()
    after = snapshot()
    assert note.read_text() == "synthetic local note"
    for path in (note, user_link, workspace / ".prajna/workspace.json", workspace / ".venv"):
        assert after[path] == before[path]
    again = command("repair", cwd=workspace, env=platform[2])
    assert again.returncode == 0, again.stdout or again.stderr
    assert command("verify", cwd=workspace, env=platform[2]).returncode == 0
    assert snapshot() == after


@pytest.mark.parametrize("conflict", ["storage-link", "skill-link", "changed-root", "file"])
def test_repair_stops_before_touching_user_assets(tmp_path, platform, conflict):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    lake = workspace / "PrajnaData"
    lake.chmod(0o755)
    external = tmp_path / "user-directory"
    external.mkdir()
    external.chmod(0o755)
    sentinel = external / "user-file"
    sentinel.write_text("user data")
    if conflict == "changed-root":
        target = workspace / ".prajna/workspace.json"
        state = json.loads(target.read_text())
        state["roots"]["data"] = str(external)
        target.write_text(json.dumps(state))
    elif conflict == "skill-link":
        target = workspace / ".agents/skills/prajna-data"
        target.unlink()
        target.symlink_to(external)
    else:
        target = lake / "market_data"
        target.rmdir()
        if conflict == "file":
            target.write_text("user file")
        else:
            target.symlink_to(external)
    original = target.lstat()
    result = command("repair", cwd=workspace, env=platform[2])
    assert result.returncode != 0, result.stdout
    assert str(target) in json.loads(result.stdout)["error"]
    assert target.lstat().st_ctime_ns == original.st_ctime_ns
    assert lake.stat().st_mode & 0o777 == external.stat().st_mode & 0o777 == 0o755
    assert list(external.iterdir()) == [sentinel]
    assert sentinel.read_text() == "user data"


def publish_skills(platform, *names, historical=False):
    repository, _, env = platform
    if not historical and "prajna-validation" in names:
        shutil.copytree(repo_root() / ".github/skills/prajna-discovery",
                        repository / ".github/skills/prajna-discovery")
    if not historical and ("prajna-validation" in names or "prajna-discovery" in names):
        for skill in ("prajna-universe", "prajna-factor"):
            shutil.copytree(repo_root() / ".github/skills" / skill, repository / ".github/skills" / skill)
    for name in names:
        target = repository / ".github/skills" / name
        target.mkdir()
        (target / "SKILL.md").write_text(f"---\nname: {name}\n---\nSynthetic only.\n")
    subprocess.run(["git", "add", "."], cwd=repository, check=True)
    subprocess.run(
        ["git", "-c", "user.name=Synthetic", "-c", "user.email=synthetic@example.invalid",
         "commit", "--allow-empty", "-qm", "Synthetic release"],
        cwd=repository, check=True,
    )
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repository, text=True)
    return repository, revision.strip(), env


def publish_source_extra(platform):
    repository, _, env = platform
    wheelhouse = repository.parent / "source-wheelhouse"
    wheelhouse.mkdir()
    metadata = "baostock-0.9.4.dist-info/"
    # This inert wheel exercises uv's locked extras selection with no provider code or network.
    files = {
        "baostock/__init__.py": "",
        metadata + "METADATA": "Metadata-Version: 2.3\nName: baostock\nVersion: 0.9.4\n",
        metadata + "WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    with ZipFile(wheelhouse / "baostock-0.9.4-py3-none-any.whl", "w") as wheel:
        for path, data in files.items():
            wheel.writestr(path, data)
        wheel.writestr(metadata + "RECORD", "".join(f"{path},,\n" for path in (*files, metadata + "RECORD")))
    project = repository / "pyproject.toml"
    project.write_text(project.read_text() + 'source = ["baostock==0.9.4"]\n')
    env = {**env, "UV_NO_INDEX": "1", "UV_FIND_LINKS": str(wheelhouse)}
    subprocess.run(["uv", "--no-config", "lock", "--python", sys.executable],
                   cwd=repository, env=env, check=True)
    return publish_skills((repository, None, env), "prajna-validation", "prajna-shadow")


def check_source_install(receipt, dependencies):
    assert dependencies["extras"] == ["ml4t", "source"]
    assert receipt["packages"]["baostock"] == "0.9.4"
    result = subprocess.run(
        [receipt["executable"], "-I", "-c", 'import baostock; from importlib.metadata import version; print(version("baostock"))'],
        check=True, capture_output=True, text=True,
    )
    assert result.stdout.strip() == "0.9.4"


def test_managed_init_installs_and_records_the_locked_source_extra(tmp_path, platform):
    release = publish_source_extra(platform)
    workspace = tmp_path / "research"
    result = initialize(workspace, release)
    assert result.returncode == 0, result.stdout
    setup = json.loads(result.stdout)
    check_source_install(setup["python"], setup["dependencies"])
    checked = command("verify", "--workspace", workspace, env=release[2])
    assert checked.returncode == 0, checked.stdout
    checks = json.loads(checked.stdout)["checks"]
    check_source_install(checks["python"], checks["dependencies"])


def test_same_revision_init_preserves_a_legacy_environment_on_a_source_capable_pin(tmp_path, platform):
    release = publish_source_extra(platform)
    workspace = tmp_path / "research"
    original = initialize(workspace, release)
    assert original.returncode == 0, original.stdout
    initial = json.loads(original.stdout)
    env = {**release[2], "UV_PROJECT_ENVIRONMENT": str(workspace / ".venv")}
    checkout = workspace / "PrajnaTrade"
    # Reproduce the historical setup receipt and its matching locked runtime.
    subprocess.run(
        ["uv", "--no-config", "sync", "--locked", "--no-default-groups", "--no-editable", "--extra", "ml4t",
         "--python", sys.executable],
        cwd=checkout, env=env, check=True,
    )
    state = workspace / ".prajna/workspace.json"
    legacy = json.loads(state.read_text())
    legacy["installation"]["extras"] = ["ml4t"]
    legacy["installation"]["packages"].pop("baostock")
    state.write_text(json.dumps(legacy, indent=2, sort_keys=True) + "\n")
    before = state.read_bytes()
    repeated = command("init", "--workspace", workspace, env=release[2])
    assert repeated.returncode == 0, repeated.stdout
    updated = json.loads(repeated.stdout)
    assert updated["python"]["prefix"] == initial["python"]["prefix"]
    assert updated["dependencies"]["extras"] == ["ml4t"]
    assert "baostock" not in updated["python"]["packages"]
    assert state.read_bytes() == before


def test_invalid_recorded_extras_stop_init_before_restoring_a_missing_checkout(tmp_path, platform):
    workspace = tmp_path / "research"
    state = workspace / ".prajna/workspace.json"
    state.parent.mkdir(parents=True)
    prior = {
        "schema_version": 1,
        "repository": str(platform[0]),
        "revision": platform[1],
        "roots": {k: str(workspace / leaf) for k, leaf in {
            "platform": "PrajnaTrade", "strategies": "PrajnaStrategies",
            "data": "PrajnaData", "environment": ".venv",
        }.items()},
        "installation": {"extras": ["ml4t", "test"]},
    }
    state.write_text(json.dumps(prior))
    before = state.read_bytes()
    rejected = command("init", "--workspace", workspace, env=platform[2])
    assert rejected.returncode != 0
    assert "unsupported installation extras" in json.loads(rejected.stdout)["error"]
    assert state.read_bytes() == before
    assert set(workspace.rglob("*")) == {state.parent, state}


def test_managed_upgrade_adds_source_to_active_generation_and_preserves_legacy(tmp_path, platform):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    state = workspace / ".prajna/workspace.json"
    previous = state.read_bytes()
    legacy = json.loads(previous)
    assert legacy["installation"]["extras"] == ["ml4t"]
    assert "baostock" not in legacy["installation"]["packages"]
    release = publish_source_extra(platform)
    upgrade = ("upgrade", "--workspace", workspace, "--revision", release[1])
    preview = command(*upgrade, env=release[2])
    assert preview.returncode == 0 and json.loads(preview.stdout)["status"] == "preview"
    assert state.read_bytes() == previous
    activated = command(*upgrade, "--confirm", env=release[2])
    assert activated.returncode == 0, activated.stdout
    receipt = json.loads(activated.stdout)
    assert Path(receipt["previous_state"]).read_bytes() == previous
    assert receipt["roots"]["environment"] != legacy["roots"]["environment"]
    checked = command("verify", "--workspace", workspace, env=release[2])
    assert checked.returncode == 0, checked.stdout
    checks = json.loads(checked.stdout)["checks"]
    check_source_install(checks["python"], checks["dependencies"])


def test_workspace_only_registers_v2_skills_and_retro_is_opt_in(tmp_path, platform):
    import yaml

    expected = {"prajna-factor", "prajna-universe", "prajna-define", "prajna-discovery", "prajna-data", "prajna-validation", "prajna-shadow"}
    source = repo_root() / ".github/skills"
    files = [source / name / "SKILL.md" for name in expected | {"prajna-retro", "prajnatrade-research"}]
    files.append(repo_root() / ".agents/skills/prajna-deliver/SKILL.md")
    for file in files:
        assert file.is_file() and not file.is_symlink()
        start, front, body = file.read_text().split("---", 2)
        metadata = yaml.safe_load(front)
        assert not start and body.strip() and metadata["name"] == file.parent.name
        assert isinstance(metadata["description"], str) and metadata["description"].strip()
    shutil.copytree(source, platform[0] / ".github/skills", dirs_exist_ok=True)
    release = publish_skills(platform, "other")
    for name, flags in (("default", []), ("retro", ["--with-retro"])):
        workspace = tmp_path / name
        result = initialize(workspace, release, *flags)
        assert result.returncode == 0, result.stderr
        assert command("verify", cwd=workspace, env=release[2]).returncode == 0
        for client in (".agents", ".github"):
            registered = {p.name for p in (workspace / client / "skills").iterdir()}
            assert registered == (expected | {"prajna-retro"} if flags else expected)
            for entry in registered:
                installed = workspace / client / "skills" / entry / "SKILL.md"
                assert installed.read_bytes() == (source / entry / "SKILL.md").read_bytes()
            skill = workspace / client / "skills/prajna-discovery/SKILL.md"
            assert "name: prajna-discovery" in skill.read_text()
        assert (workspace / "PrajnaTrade/.github/skills/prajnatrade-research/SKILL.md").is_file()


def test_upgrade_previews_and_retains_old_runtime_and_only_removes_managed_research_links(tmp_path, platform):
    old = publish_skills(platform, "prajnatrade-research")
    workspace = tmp_path / "research"
    assert initialize(workspace, old).returncode == 0
    # #172 metadata and exact relative registration, before the V2 allowlist.
    state = workspace / ".prajna/workspace.json"
    legacy = json.loads(state.read_text())
    legacy["installation"].pop("skills")
    legacy["installation"].pop("roots_sha256")
    state.write_text(json.dumps(legacy))
    managed = workspace / ".agents/skills/prajnatrade-research"
    managed.symlink_to("../../PrajnaTrade/.github/skills/prajnatrade-research")
    custom = workspace / ".github/skills/prajnatrade-research"
    custom.symlink_to(tmp_path / "private-v1")
    lock = workspace / "PrajnaTrade/uv.lock"
    evidence = workspace / "PrajnaData/trusted_store/sealed.json"
    evidence.write_bytes(b"synthetic frozen receipt")
    before = {p: p.read_bytes() for p in (lock, evidence, state)}
    release = publish_skills(old, "prajna-validation", "prajna-shadow")
    args = ("upgrade", "--revision", release[1])
    preview = command(*args, cwd=workspace, env=release[2])
    assert preview.returncode == 0, preview.stderr
    plan = json.loads(preview.stdout)
    assert plan["status"] == "preview" and plan["from_revision"] == old[1]
    old_links = [workspace / client / "skills/prajna-research" for client in (".agents", ".github")]
    assert plan["to_revision"] == release[1]
    assert set(plan["remove"]) == {str(managed), *map(str, old_links)}
    assert plan["discovery"]["preserved_custom_links"] == [str(custom)]
    assert plan["discovery"]["current"] == "prajna-research"
    assert plan["discovery"]["target"] == "prajna-discovery"
    assert "V1" in plan["discovery"]["guidance"]
    assert all(link.is_symlink() for link in old_links)
    assert managed.is_symlink() and state.read_bytes() == before[state]
    assert not (workspace / ".prajna/releases").exists()
    assert plan["new_runtime_under"] == str(workspace / ".prajna-runtimes")
    assert not (workspace / ".prajna-runtimes").exists()
    result = command(*args, "--confirm", cwd=workspace, env=release[2])
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert Path(receipt["previous_state"]).read_bytes() == before[state]
    assert lock.read_bytes() == before[lock] and evidence.read_bytes() == before[evidence]
    assert not managed.is_symlink() and custom.readlink() == tmp_path / "private-v1"
    assert all(not link.is_symlink() for link in old_links)
    assert all((link.parent / "prajna-discovery/SKILL.md").is_file() for link in old_links)
    new = json.loads(state.read_text())
    assert new["revision"] == release[1]
    for name in ("platform", "environment"):
        assert new["roots"][name] != legacy["roots"][name]
    environment = Path(new["roots"]["environment"])
    checkout = Path(new["roots"]["platform"])
    assert environment == workspace / ".prajna-runtimes" / checkout.parent.name / ".venv"
    assert Path(receipt["previous_state"]) == checkout.parent / "previous.json"
    paths = subprocess.check_output(
        [environment / "bin/python", "-I", "-c", 'import json,sysconfig; print(json.dumps(sysconfig.get_paths()))'],
        text=True,
    )
    assert all(not Path(json.loads(paths)[kind]).is_relative_to(workspace / ".prajna")
               for kind in ("stdlib", "platstdlib", "purelib", "platlib"))
    for pin in (legacy, new):
        executable = Path(pin["roots"]["environment"]) / "bin/synthetic-operator"
        clean = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
        assert subprocess.check_output([executable], env=clean, text=True).strip() == "synthetic installed command"
    for client in (".agents", ".github"):
        link = workspace / client / "skills/prajna-shadow"
        assert link.resolve() == Path(new["roots"]["platform"]) / ".github/skills/prajna-shadow"
    checked = command("verify", cwd=workspace, env=release[2])
    assert checked.returncode == 0, checked.stdout
    assert json.loads(checked.stdout)["checks"]["platform"]["actual_revision"] == release[1]


def test_upgrade_from_pre_discovery_five_skill_pin_preserves_custom_research(tmp_path, platform):
    old = publish_skills(platform, "prajna-validation", "prajna-shadow", historical=True)
    workspace = tmp_path / "research"
    assert initialize(workspace, old, "--with-retro").returncode == 0
    custom = workspace / ".agents/skills/prajna-research"
    custom.unlink()
    custom.symlink_to(tmp_path / "owner-skill")
    managed = workspace / ".github/skills/prajna-research"
    target = publish_skills(old, "prajna-discovery")
    result = command("upgrade", "--revision", target[1], "--confirm", cwd=workspace, env=target[2])
    assert result.returncode == 0, result.stdout
    receipt = json.loads(result.stdout)
    assert receipt["remove"] == [str(managed)] and not managed.is_symlink()
    assert receipt["discovery"]["preserved_custom_links"] == [str(custom)]
    assert custom.readlink() == tmp_path / "owner-skill"
    for client in (".agents", ".github"):
        for skill in ("prajna-factor", "prajna-universe", "prajna-discovery", "prajna-validation", "prajna-shadow", "prajna-retro"):
            assert (workspace / client / "skills" / skill / "SKILL.md").is_file()
    assert command("verify", cwd=workspace, env=target[2]).returncode == 0


def test_old_manifest_changes_only_on_named_migration_and_archived_code_replays(tmp_path, platform):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    strategies = workspace / "PrajnaStrategies"
    defined = module_cli(
        "prajna_core.registry.define", "--pool", "560001", "159601", "--benchmark", "159601",
        "--confirm", cwd=workspace,
    )
    assert defined.returncode == 0, defined.stderr
    manifest = strategies / "etf_daily/manifest.yaml"
    original = "# Synthetic author's note\n" + "".join(
        line for line in manifest.read_text().splitlines(True) if "date_axis" not in line
    )
    manifest.write_text(original)

    def identity(directory):
        result = module_cli("prajna_core.registry", "--strategies-root", directory, cwd=workspace)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)[0]["code_identity"]

    previous = identity(strategies)
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    plain = command("upgrade", "--revision", release[1], "--confirm", cwd=workspace, env=release[2])
    assert plain.returncode == 0, plain.stderr
    assert manifest.read_text() == original and identity(strategies) == previous
    revision = publish_skills(release)[1]
    args = ("upgrade", "--revision", revision, "--migrate-strategy", "etf_daily")
    preview = command(*args, cwd=workspace, env=release[2])
    assert preview.returncode == 0, preview.stderr
    change, = json.loads(preview.stdout)["strategies"]
    assert change["before"] == "authority" and change["after"] == "observed_union"
    assert change["benchmark"] == "159601" and change["selected"]
    assert manifest.read_text() == original
    result = command(*args, "--confirm", cwd=workspace, env=release[2])
    assert result.returncode == 0, result.stderr
    saved = Path(json.loads(result.stdout)["previous_strategies"])
    assert identity(saved) == previous and identity(strategies) != previous
    assert (saved / "etf_daily/manifest.yaml").read_text() == original
    assert manifest.read_text().startswith("# Synthetic author's note")
    assert "date_axis: observed_union" in manifest.read_text()
    assert command("verify", cwd=workspace, env=release[2]).returncode == 0


def test_failed_install_does_not_switch_or_break_legacy_workspace_and_another_attempt_works(
    tmp_path, platform,
):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    state = workspace / ".prajna/workspace.json"
    # Legacy setups did not create every new managed directory.
    (workspace / "PrajnaData/research_receipts").rmdir()
    user = workspace / ".github/skills/research-note"
    user.write_text("synthetic private file")
    original = state.read_bytes()
    before = {path: path.readlink() for path in workspace.glob(".*/skills/*") if path.is_symlink()}
    lock = platform[0] / "uv.lock"
    valid = lock.read_bytes()
    lock.write_text("invalid synthetic lock")
    broken = publish_skills(platform, "prajna-validation", "prajna-shadow")
    result = command("upgrade", "--confirm", "--revision", broken[1], cwd=workspace, env=broken[2])
    assert result.returncode == 1 and "uv" in json.loads(result.stdout)["error"]
    assert state.read_bytes() == original
    assert {path: path.readlink() for path in workspace.glob(".*/skills/*") if path.is_symlink()} == before
    lock.write_bytes(valid)
    fixed = publish_skills(broken)
    result = command("upgrade", "--confirm", "--revision", fixed[1], cwd=workspace, env=fixed[2])
    assert result.returncode == 0, result.stdout
    assert user.read_text() == "synthetic private file"
    checked = command("verify", cwd=workspace, env=fixed[2])
    assert checked.returncode == 0, checked.stdout


def test_upgrade_rejects_user_skill_collisions_before_publishing(tmp_path, platform):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    state = workspace / ".prajna/workspace.json"
    original = state.read_bytes()
    custom = workspace / ".github/skills/prajna-validation"
    custom.symlink_to(tmp_path / "owner-skill")
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    result = command("upgrade", "--revision", release[1], "--confirm", cwd=workspace, env=release[2])
    assert result.returncode == 1 and str(custom) in json.loads(result.stdout)["error"]
    assert custom.readlink() == tmp_path / "owner-skill"
    assert state.read_bytes() == original and not (workspace / ".prajna/releases").exists()


def test_partial_legacy_retro_registration_is_restored_consistently(tmp_path, platform):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    state = workspace / ".prajna/workspace.json"
    legacy = json.loads(state.read_text())
    legacy["installation"].pop("skills")
    state.write_text(json.dumps(legacy))
    link = workspace / ".github/skills/prajna-retro"
    link.symlink_to("../../PrajnaTrade/.github/skills/prajna-retro")
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    result = command("upgrade", "--revision", release[1], "--confirm", cwd=workspace, env=release[2])
    assert result.returncode == 0, result.stderr
    assert command("verify", cwd=workspace, env=release[2]).returncode == 0


@pytest.mark.parametrize(("option", "relative"), [
    ("--strategies-root", ".prajna/releases"),
    ("--strategies-root", ".prajna-runtimes"),
    ("--data-root", ".prajna-runtimes/PrajnaData"),
])
def test_release_staging_cannot_overlap_a_custom_private_root(tmp_path, platform, option, relative):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform, option, relative).returncode == 0
    private = workspace / relative
    before = set(private.rglob("*"))
    metadata = workspace / ".prajna/workspace.json"
    original = metadata.read_bytes()
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    result = command("upgrade", "--revision", release[1], "--confirm", cwd=workspace, env=release[2])
    assert result.returncode == 1 and str(private) in json.loads(result.stdout)["error"]
    assert set(private.rglob("*")) == before and metadata.read_bytes() == original


def test_upgrade_rejects_runtime_directory_alias_before_staging(tmp_path, platform):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    runtime = workspace / ".prajna-runtimes"
    data = workspace / "PrajnaData"
    runtime.symlink_to(data, target_is_directory=True)
    original = (workspace / ".prajna/workspace.json").read_bytes()
    before = set(data.rglob("*"))
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    refusal = command("upgrade", "--revision", release[1], "--confirm", cwd=workspace, env=release[2])
    assert refusal.returncode == 1 and str(runtime) in json.loads(refusal.stdout)["error"]
    assert (workspace / ".prajna/workspace.json").read_bytes() == original and set(data.rglob("*")) == before
    assert not (workspace / ".prajna/releases").exists() and runtime.readlink() == data


@pytest.mark.parametrize("when", ["install", "activate", "installed_alias"])
def test_upgrade_refuses_a_stale_runtime_binding_before_next_write(tmp_path, platform, capsys, monkeypatch, when):
    from prajna_core.workspace import setup

    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    for key in ("UV_OFFLINE", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR"):
        monkeypatch.setenv(key, release[2][key])
    state = workspace / ".prajna/workspace.json"
    original = state.read_bytes()
    links = {path: path.readlink() for path in workspace.glob(".*/skills/*")}
    runtimes = workspace / ".prajna-runtimes"
    checkout_checks, snapshots = setup._check_sources, setup._snapshots
    replaced = []

    def replace_empty_directory():
        path = next(runtimes.iterdir()) if when == "install" else runtimes
        retired = workspace / "unbound-test-directory"
        path.rename(retired)
        path.mkdir(mode=0o700)
        replaced.append((path, retired))

    def before_install(*args):
        checkout_checks(*args)
        replace_empty_directory()

    def before_activation(roots):
        report = snapshots(roots)
        if when == "installed_alias":
            environment = next(runtimes.iterdir()) / ".venv"
            retained = environment.parent / "retained-test-environment"
            environment.rename(retained)
            environment.symlink_to(workspace / ".venv", target_is_directory=True)
            replaced.append((environment, retained))
        else:
            replace_empty_directory()
        return report

    monkeypatch.setattr(setup, "_check_sources" if when == "install" else "_snapshots",
                        before_install if when == "install" else before_activation)
    rc = setup.main(["upgrade", "--workspace", str(workspace), "--revision", release[1], "--confirm"])
    error = json.loads(capsys.readouterr().out)
    expected = ("Managed Python environment must be a direct owner-managed directory" if when == "installed_alias"
                else "Managed runtime directory changed during upgrade")
    assert rc != 0 and expected in error["error"]
    fresh, retired = replaced[0]
    if when == "installed_alias":
        assert fresh.is_symlink() and (retired / "bin/python").is_file()
    else:
        assert list(fresh.iterdir()) == []
        if when == "install":
            assert list(retired.iterdir()) == []
        else:
            assert any((entry / ".venv/bin/python").is_file() for entry in retired.iterdir())
    assert state.read_bytes() == original
    assert {path: path.readlink() for path in workspace.glob(".*/skills/*")} == links


def test_upgrade_from_colocated_runtime_preserves_verified_lineage_and_locator(tmp_path, platform, capsys, monkeypatch):
    from contextlib import contextmanager
    from dataclasses import replace
    from tempfile import mkdtemp

    from prajna_core.workspace import etf_locator, setup
    from prajna_core.workspace.roots import resolve_workspace
    from prajna_core.workspace.upgrade import release_directory

    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    legacy = publish_skills(platform, "prajna-validation", "prajna-shadow")

    @contextmanager
    def colocated_stage(roots, revision):
        releases = release_directory(roots)
        releases.mkdir(mode=0o700)
        generation = Path(mkdtemp(prefix=f"{revision}-", dir=releases))
        yield replace(roots, platform=generation / "PrajnaTrade", environment=generation / ".venv"), lambda **_: None

    with monkeypatch.context() as old_runner:
        for key in ("UV_OFFLINE", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR"):
            old_runner.setenv(key, legacy[2][key])
        old_runner.setattr(setup, "stage", colocated_stage)
        assert setup.main(["upgrade", "--workspace", str(workspace), "--revision", legacy[1], "--confirm"]) == 0
    capsys.readouterr()
    old = resolve_workspace(workspace)
    old_owner = setup.owner_workspace_reference(old)
    old_state = old.state_path.read_bytes()
    assert old.environment == old.platform.parent / ".venv" and old.python.is_file()

    target = publish_skills(legacy)
    changed = command("upgrade", "--workspace", workspace, "--revision", target[1], "--confirm", env=target[2])
    assert changed.returncode == 0, changed.stdout
    receipt = json.loads(changed.stdout)
    new = resolve_workspace(workspace)
    assert new.environment == workspace / ".prajna-runtimes" / new.platform.parent.name / ".venv"
    assert Path(receipt["previous_state"]).read_bytes() == old_state
    assert old_owner in setup.previous_overlap_owners(new) and old.python.is_file()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PRAJNA_WORKSPACE_DIR", raising=False)
    monkeypatch.delenv("PRAJNA_ETF_WORKSPACES_DIR", raising=False)
    monkeypatch.setattr(sys, "prefix", str(new.environment))
    assert etf_locator._locations() == [workspace]


@pytest.mark.skipif(os.geteuid() == 0, reason="requires ordinary directory write permissions")
def test_second_client_failure_rolls_back_first_client_and_same_revision_can_retry(tmp_path, platform):
    workspace = tmp_path / "research"
    assert initialize(workspace, platform).returncode == 0
    release = publish_skills(platform, "prajna-validation", "prajna-shadow")
    arguments = ("upgrade", "--confirm", "--revision", release[1])
    state = workspace / ".prajna/workspace.json"
    previous = state.read_bytes()
    links = {path: path.readlink() for path in workspace.glob(".*/skills/*")}
    directory = workspace / ".github/skills"
    old_runtime = workspace / ".venv/bin/python"
    assert old_runtime.is_file()
    directory.chmod(0o500)
    try:
        result = command(*arguments, cwd=workspace, env=release[2])
        assert result.returncode == 1 and str(directory) in json.loads(result.stdout)["error"]
        assert state.read_bytes() == previous
        assert {path: path.readlink() for path in workspace.glob(".*/skills/*")} == links
        assert old_runtime.is_file()
    finally:
        directory.chmod(0o700)
    assert command("verify", cwd=workspace, env=release[2]).returncode == 0
    assert command(*arguments, cwd=workspace, env=release[2]).returncode == 0
    assert command("verify", cwd=workspace, env=release[2]).returncode == 0
