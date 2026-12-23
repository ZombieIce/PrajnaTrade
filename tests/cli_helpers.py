"""Shared helpers for the public-CLI tests.

Every test module in ``tests/`` imports these helpers directly, for example
``from cli_helpers import cli, cli_env``.  Pytest inserts the ``tests``
directory on ``sys.path`` (the suite uses the default prepend import mode), so
this works the same way as the existing ``from test_protected_eval_cli import
...`` cross-imports and does not depend on the working directory.

Only helpers that are genuinely generic live here.  Scenario fixtures stay in
the module that owns them (``synthetic_snapshot`` and ``build_scenario`` in
``test_protected_eval_cli``, ``sealed_snapshot_input`` in
``test_experiment_cli``, and so on).

Test-writing rules this module exists to support:

* Resolve the checkout from ``Path(__file__)``; never hard-code a machine path.
* Build mutable fixtures under ``tmp_path`` (or ``tmp_path_factory``) and make
  every test self-contained.  No test may rely on module-scoped state or on
  another test having run first; see ``tests/README.md`` for the check used to
  guard the #29 receipt regression.
* Tests that require the real macOS sandbox are marked ``isolation`` so the
  fast suite can deselect them with ``-m "not isolation"``.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import traceback
from contextvars import ContextVar
from functools import partial
from pathlib import Path

# Set only while the native CI observer is active in this test context.
native_command_observation = ContextVar("native_command_observation", default=None)


def observed_native():
    return native_command_observation.get() is not None


def observed_run(*args, **kwargs):
    callback = native_command_observation.get()
    if callback is None:
        return subprocess.run(*args, **kwargs)
    return callback(subprocess.run, args, kwargs)


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_PATH = REPO_ROOT / "src"
DEFAULT_TIMEOUT_SECONDS = 60.0
HEX = re.compile(r"[0-9a-f]{64}")
AGENT_COMMAND = (
    sys.executable,
    "-c",
    "from prajnatrade.cli import agent_main; raise SystemExit(agent_main())",
)


def assert_hex(value: object) -> None:
    """Assert that ``value`` is a 64-character lowercase hexadecimal ID."""
    assert isinstance(value, str) and HEX.fullmatch(value), value


def repo_root() -> Path:
    """Return the checkout root that contains ``src`` and ``tests``."""
    return REPO_ROOT


def src_path() -> Path:
    """Return the checkout's ``src`` directory, the value put on PYTHONPATH."""
    return SRC_PATH


def cli_env(
    extra: dict[str, str] | None = None, **env_extra: str
) -> dict[str, str]:
    """Copy the parent environment and prepend this checkout's ``src``.

    ``extra`` (a mapping) and ``env_extra`` (keyword arguments) are merged last,
    so tests can set failpoints or provider variables without losing the
    interpreter's environment.  The keyword form preserves the historical
    ``cli_env(PRAJNATRADE_TEST_FAILPOINT="...")`` call style.
    """
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        (str(SRC_PATH), env.get("PYTHONPATH", ""))
    )
    if extra:
        env.update(extra)
    if env_extra:
        env.update(env_extra)
    return env


def data_report(root: Path, capsys, command: str, *args, code: int = 0) -> dict:
    """Capture one operator invocation, retaining CLI diagnostics on failure."""
    from prajna_core.data.cli import main

    status = main([command, "--workspace", str(root), *map(str, args)])
    result = capsys.readouterr()
    assert status == code, result.out or result.err
    return json.loads(result.out)


def module_cli(
    module: str, *args: str, cwd: Path | None = None,
    env: dict[str, str] | None = None, timeout: float = DEFAULT_TIMEOUT_SECONDS,
    launcher: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    """Run a public Python module command in a fresh checkout-aware process."""
    child = cli_env(env)
    prefix = str(SRC_PATH)
    if child.get("PYTHONPATH", "").split(os.pathsep)[0] != prefix:
        child["PYTHONPATH"] = os.pathsep.join((prefix, child.get("PYTHONPATH", "")))
    return observed_run(
        [*launcher, sys.executable, "-m", module, *map(os.fspath, args)],
        cwd=cwd, env=child, capture_output=True, text=True, timeout=timeout,
    )


@contextlib.contextmanager
def _checkout_modules():
    cached = {
        name: module for name, module in sys.modules.copy().items()
        if name == "prajnatrade" or name.startswith("prajnatrade.")
    }
    package_path = (SRC_PATH / "prajnatrade").resolve()
    if all(
        (filename := getattr(module, "__file__", None))
        and Path(filename).resolve().is_relative_to(package_path)
        for module in cached.values()
    ):
        yield
        return

    # Keep the caller's package graph intact, including its module identities.
    for name in cached:
        del sys.modules[name]
    try:
        yield
    finally:
        for name in list(sys.modules):
            if name == "prajnatrade" or name.startswith("prajnatrade."):
                del sys.modules[name]
        sys.modules.update(cached)


def _run_in_process(
    *args: str,
    agent: bool,
    env: dict[str, str] | None,
    cwd: Path | None,
) -> subprocess.CompletedProcess[str]:
    from prajnatrade.cli import agent_main, main

    argv = [os.fspath(arg) for arg in args]
    command = AGENT_COMMAND if agent else (sys.executable, "-m", "prajnatrade")
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    saved_env = os.environ.copy() if env is not None else None
    saved_cwd = os.getcwd() if cwd is not None else None
    try:
        if env is not None:
            os.environ.clear()
            os.environ.update(env)
        if cwd is not None:
            os.chdir(cwd)
        entry = agent_main if agent else main
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            try:
                raw_code = entry(argv)
                returncode = 0 if raw_code is None else int(raw_code)
            except SystemExit as exc:
                if exc.code is None:
                    returncode = 0
                elif isinstance(exc.code, int):
                    returncode = exc.code
                else:
                    print(exc.code, file=stderr_buf)
                    returncode = 1
            except Exception:
                traceback.print_exc(file=stderr_buf)
                returncode = 1
    finally:
        if saved_cwd is not None:
            os.chdir(saved_cwd)
        if saved_env is not None:
            os.environ.clear()
            os.environ.update(saved_env)
    return subprocess.CompletedProcess(
        args=[*command, *argv],
        returncode=returncode,
        stdout=stdout_buf.getvalue(),
        stderr=stderr_buf.getvalue(),
    )


def _requires_subprocess(
    *, use_subprocess: bool, env: dict[str, str] | None
) -> bool:
    if use_subprocess or os.environ.get("PRAJNATRADE_TEST_CLI_SUBPROCESS") == "1":
        return True
    if threading.current_thread() is not threading.main_thread():
        return True
    if env is not None and env.get("PYTHONPATH") != cli_env()["PYTHONPATH"]:
        return True
    return False


def cli(
    *args: str,
    agent: bool = False,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    use_subprocess: bool = False,
    clock_at: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the public CLI and capture text output.

    ``agent=True`` runs the research/agent entry point
    (``prajnatrade-agent`` equivalent) instead of ``python -m prajnatrade``.

    By default this invokes ``prajnatrade.cli.main`` / ``agent_main`` in
    process to avoid thousands of cold interpreter startups across the test
    suite, while returning an equivalent ``subprocess.CompletedProcess``.
    Calls automatically fall back to a real child Python process when
    ``use_subprocess=True``, when ``PRAJNATRADE_TEST_CLI_SUBPROCESS=1`` is set,
    when called from a non-main thread (e.g. concurrent ``ThreadPoolExecutor``
    tests), or when ``env`` overrides ``PYTHONPATH`` (e.g. runtime-upgrade
    fingerprint tests).  ``timeout`` applies in subprocess mode (default 60s).
    A cached package from another checkout is isolated for the in-process call
    and restored afterward.

    A subprocess environment without ``PYTHONPATH``, or with the unchanged
    parent value, gets this checkout's ``src`` prepended. To select a different
    checkout deliberately, supply a changed ``PYTHONPATH``, for example by
    prepending its ``src`` to the path returned by ``cli_env()``.
    """
    if clock_at is not None or _requires_subprocess(use_subprocess=use_subprocess, env=env):
        command = AGENT_COMMAND if agent else (sys.executable, "-m", "prajnatrade")
        child_env = env.copy() if env else cli_env()
        if clock_at is not None:
            if agent:
                raise ValueError("The isolated clock is an operator CLI test seam.")
            command = (
                sys.executable, "-c",
                """from contextlib import ExitStack
from datetime import datetime
from unittest.mock import patch
import sys
from prajnatrade.cli import main
instant = datetime.fromisoformat(sys.argv.pop(1))
if instant.tzinfo is None:
    raise ValueError('The isolated test clock requires a timezone.')
with ExitStack() as stack:
    for module in ('shadow', 'shadow_schedule'):
        clock = stack.enter_context(patch('prajnatrade.' + module + '.datetime', wraps=datetime))
        clock.now.side_effect = lambda tz=None: instant.astimezone(tz)
    raise SystemExit(main())
""", clock_at,
            )
            child_env["PRAJNATRADE_TEST_NOW"] = clock_at
        if "PYTHONPATH" not in child_env or child_env["PYTHONPATH"] == os.environ.get("PYTHONPATH"):
            parent_path = child_env.get("PYTHONPATH")
            child_env["PYTHONPATH"] = (
                os.pathsep.join((str(SRC_PATH), parent_path)) if parent_path else str(SRC_PATH)
            )
        return observed_run(
            [*command, *args],
            capture_output=True,
            text=True,
            env=child_env,
            cwd=cwd,
            timeout=timeout,
            check=False,
        )
    original_path = sys.path
    original_entries = original_path[:]
    try:
        sys.path.insert(0, str(SRC_PATH))
        with _checkout_modules():
            return _run_in_process(*args, agent=agent, env=env, cwd=cwd)
    finally:
        original_path[:] = original_entries
        sys.path = original_path


subprocess_cli = partial(cli, use_subprocess=True)

def agent_cli(
    *args: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    use_subprocess: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run the agent entry point; shorthand for ``cli(..., agent=True)``."""
    return cli(
        *args,
        agent=True,
        timeout=timeout,
        env=env,
        cwd=cwd,
        use_subprocess=use_subprocess,
    )


def ok(result: subprocess.CompletedProcess[str]) -> dict:
    """Assert a successful CLI result and return its JSON payload."""
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    return json.loads(result.stdout)


def validation_service(project: Path, store: Path, snapshots: Path, round_id: str) -> dict:
    """Process pending proposals and details through the trusted Validation CLI."""
    return ok(cli(
        "validation", "service", "--project", str(project), "--store", str(store),
        "--snapshot-store", str(snapshots), "--round-id", round_id,
    ))


def rejected(
    result: subprocess.CompletedProcess[str],
    code: str,
    *,
    phase: str | None = None,
) -> dict:
    """Assert a protocol rejection with ``code`` (and ``phase`` when given)."""
    assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
    payload = json.loads(result.stdout)
    assert payload["status"] == "rejected", payload
    assert payload["error"]["code"] == code, payload
    if phase is not None:
        assert payload["error"]["phase"] == phase, payload
    return payload


def write_json(path: Path, payload: object) -> Path:
    """Write ``payload`` as JSON (creating parents) and return ``path``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def canonical(value: object) -> bytes:
    """Canonical JSON bytes, an independent oracle for the repo's content hashes."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def digest(value: object) -> str:
    """SHA-256 hex of ``canonical(value)``; the test-side content address."""
    return hashlib.sha256(canonical(value)).hexdigest()


def round_validate_argv(
    project: Path, store: Path, snapshots: Path, round_id: str,
) -> list[str]:
    """The argv prefix every ``round validate`` race participant shares.

    Callers append the version ID under test, so two subprocesses can race the
    same round from one command definition instead of hand-building it in each
    test module.  The explicit interpreter and ``-m`` keep the run hermetic.
    """
    return [
        sys.executable, "-m", "prajnatrade", "round", "validate",
        "--project", str(project), "--store", str(store),
        "--snapshot-store", str(snapshots), "--round-id", round_id,
        "--version-id",
    ]


class PreviewLayoutHint:
    """One successful synthetic preview per fixture; never emit its identifier."""
    def __init__(self):
        self.pin = None
        self.layout = None

    def remember(self, reply):
        self.pin = self.layout = None
        if type(reply) is not dict:
            return
        pin, layout = reply.get("preview_id"), reply.get("data_layout")
        if type(pin) is str and HEX.fullmatch(pin) and type(layout) is str and layout in ("member_file", "frozen_columns"):
            self.pin, self.layout = pin, layout

    def for_run(self, options):
        if self.pin is not None and options.count("--preview-id") == 1:
            i = options.index("--preview-id") + 1
            if i < len(options) and options[i] == self.pin:
                return {"PRAJNA_TEST_ETF_LAYOUT": self.layout}
        return {}


def offline_env(tmp_path: Path, *, stage_observation=False) -> dict[str, str]:
    # A network attempt fails the process even if the CLI would catch the error.
    (tmp_path / "sitecustomize.py").write_text(
        "import os, sys\n"
        "sys.addaudithook(lambda event, args: os._exit(86) if event.startswith('socket.') else None)\n"
    )
    env = {"PYTHONPATH": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}
    if stage_observation:
        try:
            module = REPO_ROOT / "scripts" / "ci_etf_stages.py"
            (tmp_path / "synthetic_etf_stages.py").write_bytes(module.read_bytes())
            with (tmp_path / "sitecustomize.py").open("a") as script:
                script.write("if 'PRAJNA_TEST_ETF_STAGE_FD' in os.environ:\n"
                             "    try:\n        from synthetic_etf_stages import install\n        install()\n"
                             "    except Exception:\n        pass\n")
            env["PRAJNA_TEST_ETF_STAGE_CAPABLE"] = "1"
        except OSError:
            pass  # The pre-existing network refusal hook is already installed.
    return env
