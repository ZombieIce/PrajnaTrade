"""Subprocess smoke tests and lazy-import guards for the public CLI (#66)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from cli_helpers import AGENT_COMMAND, agent_cli, cli, cli_env, ok, src_path

HEAVY_MODULES = ("numpy", "pandas", "pyarrow")


def _run_probe(code: str) -> dict[str, object]:
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=cli_env(),
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    return json.loads(result.stdout)


def test_cli_import_and_help_do_not_load_heavy_dependencies() -> None:
    payload = _run_probe(
        """
import contextlib, io, json, sys
from prajnatrade.cli import build_parser, main

build_parser(agent_only=False)
build_parser(agent_only=True)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    try:
        main(["--help"])
    except SystemExit as exc:
        code = exc.code
loaded = sorted({"numpy", "pandas", "pyarrow"} & set(sys.modules))
print(json.dumps({"code": code, "loaded": loaded, "has_usage": "usage:" in buf.getvalue()}))
"""
    )
    assert payload == {"code": 0, "loaded": [], "has_usage": True}


def test_lightweight_project_and_snapshot_commands_stay_free_of_heavy_imports(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    payload = _run_probe(
        f"""
import contextlib, io, json, sys
from prajnatrade.cli import agent_main, main

out = io.StringIO()
with contextlib.redirect_stdout(out):
    init_code = main(["project", "init", "--project", {str(project)!r}])
    status_code = agent_main(["project", "status", "--project", {str(project)!r}])
loaded = sorted({{"numpy", "pandas", "pyarrow"}} & set(sys.modules))
print(json.dumps({{"init_code": init_code, "status_code": status_code, "loaded": loaded}}))
"""
    )
    assert payload == {"init_code": 0, "status_code": 0, "loaded": []}


def test_real_subprocess_cli_and_agent_entry_points(tmp_path: Path) -> None:
    help_result = cli("--help", use_subprocess=True)
    assert help_result.returncode == 0, help_result.stderr
    assert "usage: prajnatrade" in help_result.stdout

    agent_help = subprocess.run(
        [*AGENT_COMMAND, "--help"],
        capture_output=True,
        text=True,
        env=cli_env(),
        timeout=30,
        check=False,
    )
    assert agent_help.returncode == 0, agent_help.stderr
    assert "usage: prajnatrade-agent" in agent_help.stdout

    project = tmp_path / "subproc-project"
    initialized = ok(cli("project", "init", "--project", str(project), use_subprocess=True))
    inspected = ok(agent_cli("project", "status", "--project", str(project), use_subprocess=True))
    assert inspected["project_id"] == initialized["project_id"]


def test_cli_helper_subprocess_env_toggle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "env-toggle-project"
    monkeypatch.setenv("PRAJNATRADE_TEST_CLI_SUBPROCESS", "1")
    initialized = ok(cli("project", "init", "--project", str(project)))
    inspected = ok(agent_cli("project", "status", "--project", str(project)))
    assert inspected["project_id"] == initialized["project_id"]


def test_in_process_cli_captures_exit_codes_stderr_env_and_cwd(
    tmp_path: Path,
) -> None:
    bad_args = cli("project", "nonexistent")
    assert bad_args.returncode == 2
    assert bad_args.stdout == ""
    assert "invalid choice" in bad_args.stderr

    rel_project = tmp_path / "nested" / "rel-proj"
    rel_project.parent.mkdir(parents=True)
    before_cwd = Path.cwd()
    initialized = ok(cli("project", "init", "--project", "rel-proj", cwd=rel_project.parent))
    assert Path.cwd() == before_cwd
    assert (rel_project / ".prajnatrade" / "project.sqlite").is_file()
    inspected = ok(agent_cli("project", "status", "--project", str(rel_project)))
    assert inspected["project_id"] == initialized["project_id"]

    # Passing env must not leak into the parent process environment.
    env = cli_env(PRAJNATRADE_TEST_SENTINEL="temporary-value")
    _ = ok(agent_cli("project", "status", "--project", str(rel_project), env=env))
    assert "PRAJNATRADE_TEST_SENTINEL" not in __import__("os").environ


@pytest.mark.parametrize("entries", [0, 2])
@pytest.mark.parametrize("invalid_cwd", [False, True])
def test_in_process_cli_restores_sys_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entries: int, invalid_cwd: bool,
) -> None:
    original = [entry for entry in sys.path if entry != str(src_path())]
    original[1:1] = [str(src_path())] * entries
    monkeypatch.setattr(sys, "path", original)
    before = sys.path.copy()

    if invalid_cwd:
        with pytest.raises(FileNotFoundError):
            cli("--help", cwd=tmp_path / "missing")
    else:
        assert cli("--help").returncode == 0
    assert sys.path == before


def test_cli_helper_auto_falls_back_for_threads_and_custom_pythonpath(
    tmp_path: Path,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    project = tmp_path / "thread-project"
    initialized = ok(cli("project", "init", "--project", str(project)))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: ok(agent_cli("project", "status", "--project", str(project))),
                range(2),
            )
        )
    assert all(item["project_id"] == initialized["project_id"] for item in results)

    custom_env = cli_env()
    custom_env["PYTHONPATH"] = f"{tmp_path}:{custom_env['PYTHONPATH']}"
    inspected = ok(agent_cli("project", "status", "--project", str(project), env=custom_env))
    assert inspected["project_id"] == initialized["project_id"]


@pytest.mark.parametrize("agent", [False, True], ids=["operator", "agent"])
@pytest.mark.parametrize("preload", [False, True], ids=["uncached", "cached-b"])
def test_cli_helper_uses_current_checkout_and_allows_explicit_upgrade(
    tmp_path: Path, agent: bool, preload: bool
) -> None:
    checkout_a, checkout_b = (tmp_path / name for name in ("a", "b"))
    for checkout, version in ((checkout_a, "A"), (checkout_b, "B")):
        package = checkout / "src" / "prajnatrade"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (package / "version.py").write_text(f"VERSION = '{version}'\n", encoding="utf-8")
        (package / "cli.py").write_text(
            "import json, os\n"
            "from .version import VERSION\n"
            "def main(args=None):\n"
            "    print(json.dumps({'checkout': VERSION, "
            "'sentinel': os.environ.get('SENTINEL'), 'pid': os.getpid()}))\n"
            "def agent_main(args=None):\n"
            "    return main(args)\n",
            encoding="utf-8",
        )
        (package / "__main__.py").write_text(
            "from .cli import main\nmain()\n", encoding="utf-8"
        )
    (checkout_a / "tests").mkdir()
    shutil.copyfile(Path(__file__).with_name("cli_helpers.py"), checkout_a / "tests" / "cli_helpers.py")

    harness = """
import json, os, sys
sys.path.insert(0, sys.argv[1])
from cli_helpers import cli, cli_env
cached_cli = None
if sys.argv[4] == "True":
    import prajnatrade.cli as cached_cli
    assert cached_cli.VERSION == "B"
agent = sys.argv[2] == "True"
def run(**kwargs):
    result = cli("probe", agent=agent, **kwargs)
    if result.returncode:
        raise RuntimeError(result.stderr)
    return json.loads(result.stdout)
default = run()
if cached_cli is not None:
    assert sys.modules["prajnatrade.cli"] is cached_cli
plain = run(use_subprocess=True)
inherited = os.environ.copy()
inherited["SENTINEL"] = "business"
override = run(env=inherited, use_subprocess=True)
assert inherited["PYTHONPATH"] == os.environ["PYTHONPATH"]
partial = run(env={"SENTINEL": "partial"}, use_subprocess=True)
explicit = cli_env()
explicit["PYTHONPATH"] = os.pathsep.join((sys.argv[3], explicit["PYTHONPATH"]))
upgrade = run(env=explicit)
after = run()
if cached_cli is not None:
    assert sys.modules["prajnatrade.cli"] is cached_cli
print(json.dumps({"default": default, "plain": plain, "override": override, "partial": partial,
                  "upgrade": upgrade, "after": after, "pid": os.getpid()}))
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join((str(checkout_b / "src"), str(checkout_a / "src")))
    env.pop("PRAJNATRADE_TEST_CLI_SUBPROCESS", None)
    result = subprocess.run(
        [sys.executable, "-c", harness, str(checkout_a / "tests"), str(agent),
         str(checkout_b / "src"), str(preload)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    observed = json.loads(result.stdout)
    assert observed["default"]["checkout"] == "A"
    assert observed["default"]["pid"] == observed["pid"]
    assert observed["plain"]["checkout"] == "A"
    assert observed["plain"]["pid"] != observed["pid"]
    assert observed["override"]["checkout"] == "A"
    assert observed["override"]["sentinel"] == "business"
    assert observed["override"]["pid"] != observed["pid"]
    assert observed["partial"]["checkout"] == "A"
    assert observed["partial"]["sentinel"] == "partial"
    assert observed["partial"]["pid"] != observed["pid"]
    assert observed["upgrade"]["checkout"] == "B"
    assert observed["upgrade"]["pid"] != observed["pid"]
    assert observed["after"]["checkout"] == "A"
    assert observed["after"]["pid"] == observed["pid"]

