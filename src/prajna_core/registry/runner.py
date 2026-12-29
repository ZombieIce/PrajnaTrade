"""Fail-closed, multi-file plugin execution, separate from pure source identity."""

import ctypes.util
import json
import math
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, fields, replace
from pathlib import Path
from time import monotonic

from prajna_core import contracts
from prajna_core.contracts import DecisionContext, StrategyCodeIdentity, TargetAllocationIntent
from prajna_core.contracts.schema import (
    FrozenJson,
    JsonValue,
    digest,
    freeze_json,
    frozen_object,
    json_value,
    session,
)

from .packages import StrategyPackage, entrypoint_parts
from .worker_protocol import PluginExecutionError, ReplayChannel


class IsolationUnavailable(ValueError):
    """The host cannot establish the required OS boundary; execution is refused."""


@dataclass(frozen=True, slots=True)
class RunnerLimits:
    wall_seconds: float = 10
    cpu_seconds: float = 5
    input_bytes: int = 4 * 1024 * 1024
    output_bytes: int = 128 * 1024
    init_seconds: float = 120
    total_seconds: float = 1800
    init_cpu_seconds: float = 12
    memory_bytes: int = 1024 * 1024 * 1024
    state_bytes: int = 64 * 1024

    @classmethod
    def compute_defaults(cls):
        # The first decision can still lazily load scientific libraries.
        return cls(wall_seconds=100, cpu_seconds=12)

    @classmethod
    def parse_overrides(cls, raw: str | None) -> dict:
        """Accept only explicit resource settings, never arbitrary worker options."""
        if raw is None:
            return {}
        try:
            settings = json.loads(raw)
            cls(**settings)
            return settings
        except (TypeError, ValueError):
            raise ValueError("Invalid --worker-limits: use a JSON object of positive worker limits") from None

    def __post_init__(self):
        if (
            any(type(value) not in (int, float) or not 0 < value <= 86_400 for value in (
                self.wall_seconds, self.init_seconds, self.total_seconds, self.cpu_seconds, self.init_cpu_seconds,
            ))
            or any(type(value) is not int or not 0 < value < 2**63 for value in (
                self.memory_bytes, self.state_bytes, self.input_bytes, self.output_bytes,
            ))
        ):
            raise ValueError("Runner limits must be positive; clock limits cannot exceed 86400 seconds")


def inject_history(
    package: StrategyPackage, context: DecisionContext,
    history: Mapping[str, Sequence[Mapping[str, FrozenJson]]] | None,
    *, observed_sparse_bars: bool = False,
) -> DecisionContext:
    """Slice orchestrator-supplied prehistory; plugins receive no lake paths."""
    dates, windows = _history_windows(package, context, history, observed_sparse_bars)
    return replace(context, history_windows=dates, warmup_windows=windows)


def _history_windows(package, context, history, observed_sparse_bars):
    counts = dict(package.manifest.history_requirements)
    if package.manifest.warmup_sessions:
        counts["bars"] = max(counts.get("bars", 0), package.manifest.warmup_sessions)
    supplied = history or {}
    if context.history_windows or context.warmup_windows:
        raise ValueError("History must be injected through the orchestrator history argument")
    if set(supplied) != set(counts):
        raise ValueError("Injected history must match declared history_requirements")
    windows = {}
    dates = {}
    for name, count in counts.items():
        rows = supplied[name]
        if isinstance(rows, (str, bytes)) or not isinstance(rows, Sequence):
            raise ValueError("Injected history must contain session rows")
        clean = [frozen_object(row, "history row") for row in rows]
        sessions = [session(row.get("session"), "history session") for row in clean]
        if sessions != sorted(set(sessions)) or any(day >= context.signal_date for day in sessions):
            raise ValueError("Warmup must be ordered, unique, and strictly before signal_date")
        if observed_sparse_bars and name == "bars":
            symbols = {symbol for req in package.manifest.data_requirements for symbol in req.universe}
            per_symbol = dict.fromkeys(symbols, 0)
            for group in clean:
                seen = set()
                for row in group["rows"]:
                    symbol = row["symbol"]
                    if symbol not in symbols or symbol in seen:
                        raise ValueError("Observed history contains an unauthorized or duplicate bar")
                    seen.add(symbol)
                    per_symbol[symbol] += 1
            if any(value > count for value in per_symbol.values()):
                raise ValueError("Observed history exceeds its per-symbol window")
            windows[name], dates[name] = clean, sessions
        else:
            if len(clean) < count:
                raise ValueError("Insufficient declared cold-start history")
            windows[name] = clean[-count:]
            dates[name] = sessions[-count:]
    return dates, windows


def _replay_context(package, context, history, *, observed_sparse_bars):
    """Export a fresh wire frame from a validated context and this decision's checked rows."""
    if (not observed_sparse_bars or type(context) is not DecisionContext
            or package.manifest.market != "cn_etf" or not history or tuple(history) != ("bars",)):
        return inject_history(package, context, history, observed_sparse_bars=observed_sparse_bars).to_json()
    dates, windows = _history_windows(package, context, history, observed_sparse_bars)
    # The context is already frozen. Both new windows have fresh containers,
    # with strictly prior sessions and frozen rows. Export them once in the
    # original field order without reconstructing the entire DecisionContext.
    frame = {f.name: json_value(getattr(context, f.name)) for f in fields(context)}
    frame["history_windows"] = dates
    frame["warmup_windows"] = {"bars": json_value(tuple(windows["bars"]))}
    return frame


def _require_backend() -> str:
    if sys.platform != "darwin":
        raise IsolationUnavailable("OS plugin isolation unavailable on this host")
    library = ctypes.util.find_library("sandbox")
    if not library:
        raise IsolationUnavailable("OS plugin isolation unavailable: sandbox library missing")
    return library


def _profile(stage: Path, output: Path | None, library: Path | None) -> str:
    read_roots = {
        stage,
        Path(sysconfig.get_path("stdlib")).resolve(),
        Path(sysconfig.get_config_var("DESTSHARED")).resolve(),
        Path("/usr/lib"), Path("/System/Library"),
    }
    if library is not None:
        read_roots.add(library)
    reads = "\n".join(
        f"(allow file-read-data (require-all (subpath {json.dumps(str(path))}) "
        '(require-not (regex #"/(site-packages|dist-packages)(/|$)"))))'
        for path in sorted(read_roots)
    )
    return (
        "(version 1)\n(deny default)\n(allow file-read-metadata)\n"
        "(allow sysctl-read)\n" + reads
        + (f"\n(allow file-write-data (literal {json.dumps(str(output))}))\n" if output else "")
    )


class RestrictedRunner:
    def __init__(self, limits: RunnerLimits | None = None, *, on_decision=None):
        self.on_decision = on_decision
        self.limits = limits or RunnerLimits()
        self._compute_limits = limits or RunnerLimits.compute_defaults()
        self.stats = {}
        self.preflight_passed = False

    def check_available(self) -> None:
        self._invoke(None, {"operation": "probe"})

    def normalize_plugin_parameters(
        self, package: StrategyPackage,
        parameters: Mapping[str, FrozenJson] | None = None,
        *, expected_identity: StrategyCodeIdentity | None = None,
    ) -> dict[str, JsonValue]:
        _require_backend()
        canonical = package.normalized_parameters(parameters)
        if expected_identity is not None and package.identity(parameters) != expected_identity:
            raise ValueError("StrategyCodeIdentity changed; prior approval cannot be reused")
        response = self._invoke(package, {
            "operation": "normalize", "parameters": canonical,
        })
        if digest(frozen_object(response.get("parameters"), "parameters")) != digest(
            frozen_object(canonical, "parameters")
        ):
            raise PluginExecutionError("parameter_normalization_mismatch")
        return json_value(frozen_object(canonical, "parameters"))

    def decide(
        self, package: StrategyPackage, context: DecisionContext, strategy_state: JsonValue,
        parameters: Mapping[str, FrozenJson] | None = None, *,
        history: Mapping[str, Sequence[Mapping[str, FrozenJson]]] | None = None,
        expected_identity: StrategyCodeIdentity | None = None,
        observed_sparse_bars: bool = False,
    ) -> tuple[TargetAllocationIntent, JsonValue]:
        _require_backend()
        if expected_identity is not None and package.identity(parameters) != expected_identity:
            raise ValueError("StrategyCodeIdentity changed; prior approval cannot be reused")
        canonical = package.normalized_parameters(parameters)
        context = inject_history(package, context, history, observed_sparse_bars=observed_sparse_bars)
        response = self._invoke(package, {
            "operation": "decide", "parameters": canonical, "context": context.to_json(),
            "state": json_value(freeze_json(strategy_state)),
        })
        if digest(frozen_object(response.get("parameters"), "parameters")) != digest(
            frozen_object(canonical, "parameters")
        ):
            raise PluginExecutionError("parameter_normalization_mismatch")
        return self._decision(package, response)

    @staticmethod
    def _decision(package, response):
        try:
            intent = response["intent"]
            if intent is None:
                intent = TargetAllocationIntent()
            elif isinstance(intent, dict):
                intent = TargetAllocationIntent(**intent)
            else:
                raise ValueError("invalid_decision_intent")
            state = json_value(freeze_json(response["state"]))
        except (KeyError, TypeError, ValueError):
            raise PluginExecutionError("invalid_decision_response") from None
        symbols = {symbol for item in package.manifest.data_requirements for symbol in item.universe}
        if intent.assets - symbols:
            raise PluginExecutionError("decision_outside_universe")
        return intent, state

    @staticmethod
    def _environment():
        return {
            "PYTHONHASHSEED": "0", "LC_ALL": "C", "JOBLIB_MULTIPROCESSING": "0",
            "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
            "VECLIB_MAXIMUM_THREADS": "1", "POLARS_MAX_THREADS": "1",
        }

    @contextmanager
    def _stage(self, package, request):
        library = _require_backend()
        compute = package.verified_library() if package is not None else None
        limits = self._compute_limits if compute else self.limits
        with tempfile.TemporaryDirectory(prefix="prajna-plugin-") as directory:
            stage = Path(directory).resolve()
            runtime = stage / "runtime/prajna_core"
            runtime.mkdir(parents=True)
            (runtime / "__init__.py").write_text("")
            shutil.copytree(Path(contracts.__file__).parent, runtime / "contracts",
                            ignore=shutil.ignore_patterns("__pycache__"))
            bundle = stage / "package"
            bundle.mkdir()
            if package is not None:
                for name, content in package.sources.items():
                    target = bundle / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)
                if request["operation"] == "factor":
                    request["module"], request["attribute"] = "python_factor", "compute"
                else:
                    request["module"], request["attribute"] = entrypoint_parts(
                        package.manifest.plugin_entrypoint,
                    )
            # Outside every allowlisted read root; verified before importing any plugin.
            with tempfile.NamedTemporaryFile(prefix="prajna-denied-") as canary:
                canary.write(b"synthetic OS isolation canary")
                canary.flush()
                output = stage / "response.json"
                request.update({
                    "runtime": str(runtime.parent), "bundle": str(bundle),
                    "sandbox_library": library,
                    "profile": _profile(stage, None if request["operation"] in ("replay", "factor") else output, compute),
                    "compute": str(compute) if compute else None,
                    "canary": str(Path(canary.name).resolve()),
                    "cpu_seconds": math.ceil(limits.cpu_seconds), "output_bytes": limits.output_bytes,
                })
                yield stage, output, limits

    @contextmanager
    def replay(self, package, parameters, *, expected_identity, observed_sparse_bars=False):
        """Start a new restricted process, even when the same runner or lock is reused."""
        if package.identity(parameters) != expected_identity:
            raise ValueError("StrategyCodeIdentity changed; prior approval cannot be reused")
        canonical = package.normalized_parameters(parameters)
        request = {"operation": "replay", "parameters": canonical}
        with self._replay_channel(package, request) as channel:
            response = channel.exchange({"operation": "load"})
            if response.get("status") != "ok" or digest(response.get("parameters")) != digest(canonical):
                raise PluginExecutionError("plugin_execution_failed")

            def decide(context, state, *, history=None):
                if self.on_decision is not None:
                    self.on_decision(context.signal_date)
                frame = _replay_context(package, context, history, observed_sparse_bars=observed_sparse_bars)
                state = json_value(freeze_json(state))
                channel.check_state(state)
                result = channel.exchange({"context": frame, "state": state},
                                          day=context.signal_date)
                if result.get("status") != "ok":
                    raise PluginExecutionError("plugin_execution_failed")
                intent, state = self._decision(package, result)
                view = context.calendar_cursors.get("observed_inputs", {})
                channel.check_state(state, group=view.get("decision_group"))
                return intent, state

            yield decide

    def factor(self, package, window, parameters, *, before_window=None):
        """One authorized window, one isolated process. Never retain state across cutoffs."""
        request = {"operation": "factor", "parameters": parameters}
        with self._replay_channel(package, request) as channel:
            if channel.exchange({"operation": "load"}) != {"status": "ok"}:
                raise PluginExecutionError("factor_load_failed")
            if before_window is not None:
                before_window()
            result = channel.exchange(window, day=window["sessions"][-1])
            if result.keys() != {"status", "value"} or result["status"] != "ok":
                raise PluginExecutionError("factor_execution_failed")
            return result["value"]

    @contextmanager
    def _replay_channel(self, package, request):
        self.preflight_passed = False
        self.stats = {}
        started = monotonic()
        with self._stage(package, request) as (stage, _, limits):
            request["cpu_seconds"] = math.ceil(limits.total_seconds)
            with subprocess.Popen(
                [sys.executable, "-I", "-S", str(Path(__file__).with_name("_worker.py"))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=stage, env=self._environment(), close_fds=True, bufsize=0,
            ) as process:
                try:
                    channel = ReplayChannel(process, limits, started)
                    self.stats = channel.stats
                    hello = channel.exchange(request)
                    if hello.get("status") == "isolation_unavailable":
                        raise IsolationUnavailable("OS plugin isolation unavailable: preflight failed")
                    if hello != {"status": "ready"}:
                        raise PluginExecutionError("plugin_worker_failed")
                    self.preflight_passed = True
                    yield channel
                    channel.check_usage()
                finally:
                    process.kill()
                    process.wait()
                    self.stats["total_seconds"] = monotonic() - started

    def _invoke(self, package: StrategyPackage | None, request: dict) -> dict:
        with self._stage(package, request) as (stage, output, limits):
            wire = json.dumps(request, allow_nan=False).encode("utf-8")
            if len(wire) > limits.input_bytes:
                raise ValueError("Plugin input exceeds limit")
            with output.open("wb") as stream:
                try:
                    result = subprocess.run(
                        [sys.executable, "-I", "-S", str(Path(__file__).with_name("_worker.py"))],
                        input=wire, stdout=stream, stderr=subprocess.DEVNULL,
                        cwd=stage, env=self._environment(),
                        close_fds=True, timeout=limits.wall_seconds, check=False,
                    )
                except subprocess.TimeoutExpired:
                    raise PluginExecutionError("plugin_timeout") from None
            if result.returncode:
                raise PluginExecutionError("plugin_worker_failed")
            with output.open("rb") as stream:
                raw = stream.read(limits.output_bytes + 1)
            if len(raw) > limits.output_bytes:
                raise PluginExecutionError("plugin_output_limit")
            try:
                response = json.loads(raw)
            except (ValueError, UnicodeError):
                raise PluginExecutionError("invalid_worker_response") from None
            if not isinstance(response, dict):
                raise PluginExecutionError("invalid_worker_response")
            if response.get("status") == "isolation_unavailable":
                raise IsolationUnavailable("OS plugin isolation unavailable: preflight failed")
            if response.get("status") != "ok":
                raise PluginExecutionError("plugin_execution_failed")
            return response
