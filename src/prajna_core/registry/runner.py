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
from dataclasses import dataclass, replace
from pathlib import Path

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


class IsolationUnavailable(ValueError):
    """The host cannot establish the required OS boundary; execution is refused."""


class PluginExecutionError(ValueError):
    """A fixed-code failure without plugin logs or private exception details."""


@dataclass(frozen=True, slots=True)
class RunnerLimits:
    wall_seconds: float = 10
    cpu_seconds: int = 5
    input_bytes: int = 4 * 1024 * 1024
    output_bytes: int = 128 * 1024

    def __post_init__(self):
        if (
            not isinstance(self.wall_seconds, (int, float))
            or not math.isfinite(self.wall_seconds) or self.wall_seconds <= 0
            or any(type(value) is not int or value <= 0 for value in (
                self.cpu_seconds, self.input_bytes, self.output_bytes,
            ))
        ):
            raise ValueError("Runner limits must be finite and positive")


def inject_history(
    package: StrategyPackage, context: DecisionContext,
    history: Mapping[str, Sequence[Mapping[str, FrozenJson]]] | None,
    *, observed_sparse_bars: bool = False,
) -> DecisionContext:
    """Slice orchestrator-supplied prehistory; plugins receive no lake paths."""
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
    return replace(context, history_windows=dates, warmup_windows=windows)


def _require_backend() -> str:
    if sys.platform != "darwin":
        raise IsolationUnavailable("OS plugin isolation unavailable on this host")
    library = ctypes.util.find_library("sandbox")
    if not library:
        raise IsolationUnavailable("OS plugin isolation unavailable: sandbox library missing")
    return library


def _profile(stage: Path, output: Path, library: Path | None) -> str:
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
        + f"\n(allow file-write-data (literal {json.dumps(str(output))}))\n"
    )


class RestrictedRunner:
    def __init__(self, limits: RunnerLimits | None = None):
        self.limits = limits or RunnerLimits()
        # Cold loading native scientific libraries can take longer than a stdlib decision.
        self._compute_limits = limits or RunnerLimits(wall_seconds=100, cpu_seconds=12)
        self._prepared = (None, None)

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
        if (
            (intent.weights and set(intent.weights) - {*symbols, "CASH"})
            or (intent.fixed_amounts and set(intent.fixed_amounts) - symbols)
            or (intent.purpose_orders and set(intent.purpose_orders) - symbols)
        ):
            raise PluginExecutionError("decision_outside_universe")
        return intent, state

    def _invoke(self, package: StrategyPackage | None, request: dict) -> dict:
        library = _require_backend()
        prepared, compute = self._prepared
        if prepared is not package:
            compute = package.verified_library() if package is not None else None
            self._prepared = (package, compute)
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
                    "sandbox_library": library, "profile": _profile(stage, output, compute),
                    "compute": str(compute) if compute else None,
                    "canary": str(Path(canary.name).resolve()),
                    "cpu_seconds": limits.cpu_seconds, "output_bytes": limits.output_bytes,
                })
                wire = json.dumps(request, allow_nan=False).encode("utf-8")
                if len(wire) > limits.input_bytes:
                    raise ValueError("Plugin input exceeds limit")
                with output.open("wb") as stream:
                    try:
                        result = subprocess.run(
                            [sys.executable, "-I", "-S", str(Path(__file__).with_name("_worker.py"))],
                            input=wire, stdout=stream, stderr=subprocess.DEVNULL,
                            cwd=stage, env={
                                "PYTHONHASHSEED": "0", "LC_ALL": "C", "JOBLIB_MULTIPROCESSING": "0",
                                "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1",
                                "VECLIB_MAXIMUM_THREADS": "1", "POLARS_MAX_THREADS": "1",
                            },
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
