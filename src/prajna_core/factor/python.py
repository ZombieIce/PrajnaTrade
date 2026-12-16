"""Trusted operator bridge from a pinned Python declaration to the shared compute store."""

from dataclasses import dataclass

from packaging.utils import canonicalize_name
from packaging.version import Version

from prajna_core.contracts.schema import digest, sha256_text
from prajna_core.data.field_catalog import FIELDS
from prajna_core.factor.sample import check_sample, check_scalar
from prajna_core.registry.compute import DEFAULTS, ComputeEnvironment, prepare_library
from prajna_core.registry.runner import RestrictedRunner


@dataclass(frozen=True)
class PythonSource:
    formula: str
    requirements: str
    environment: ComputeEnvironment | None = None

    def verified_library(self):
        if self.environment is None:
            raise ValueError("Python execution requires a prepared factor environment")
        return self.environment.verify(self)[0]

    @property
    def sources(self):
        # No user-controlled entry point or staging path.
        return {"python_factor.py": self.formula.encode(), "requirements.txt": self.requirements.encode()}


def _source(resolved, environment=None):
    definition = resolved["definition"]
    if definition["kind"] != "python":
        raise ValueError("Expected a Python factor")
    if (definition["output"]["shape"] != "Asset" or definition["price_basis"] != "raw"
            or definition["timing"] != "close" or definition["quality"] != "missing_with_reason"):
        raise ValueError("Expected a raw close Asset factor with missing_with_reason")
    for name in definition["inputs"]:
        if "decision" not in FIELDS[name].uses:
            raise ValueError(f"Field unavailable at decision: {name}")
    dependencies = definition["dependencies"]
    if dependencies["upstream"]:
        raise ValueError("Python sample requires field inputs, not upstream factors")
    pins = {}
    for name, version in dependencies["compute"].items():
        key = canonicalize_name(name)
        if key not in DEFAULTS or key in pins:
            raise ValueError("Declare each platform numerical distribution once")
        pins[key] = str(Version(version))
    requirements = "\n".join(f"{key}=={version}" for key, version in sorted(pins.items()))
    return PythonSource(definition["formula"], requirements, environment)


def _binding(resolved, lock):
    # Multi-input v1 exposed caller key order, which the window digest never captured.
    protocol = "python-factor-v2" if len(resolved["definition"]["inputs"]) > 1 else "python-factor-v1"
    execution = {"protocol": protocol, "calculation_id": resolved["calculation_id"],
                 "environment_lock": lock}
    return {**execution, "execution_id": digest(execution), "version": resolved["version"],
            "parameters": resolved["parameters"], "output": resolved["definition"]["output"]}


def prepare_python(roots, resolved):
    _, report = prepare_library(roots.root, _source(resolved), scope="factor_compute")
    return {**report, **_binding(resolved, report["environment_lock"])}


def run_python(roots, resolved, environment_lock, sample, *, before_window=None):
    environment = ComputeEnvironment(roots.root, sha256_text(environment_lock, "environment lock"), "factor_compute")
    source = _source(resolved, environment)
    definition = resolved["definition"]
    check_sample(definition, sample)
    history = definition["history"]
    if len(sample["sessions"]) < history:
        raise ValueError(f"Insufficient history: need {history} sessions including today")
    # Give Python the same canonical field order as the content-addressed window.
    fields = {name: sample["fields"][name][-history:] for name in sorted(definition["inputs"])}
    for name, values in fields.items():
        if None in values:
            raise ValueError(f"Missing declared history input: {name}")
    window = {"sessions": sample["sessions"][-history:], "fields": fields}
    runner = RestrictedRunner()
    if before_window is None:
        value = runner.factor(source, window, resolved["parameters"])
    else:
        value = runner.factor(source, window, resolved["parameters"], before_window=before_window)
    check_scalar(definition["output"]["type"], value, "Python result")
    return {
        "status": "computed", "scope": "synthetic", "data_kind": "synthetic",
        **_binding(resolved, environment.key), "window_digest": digest(window),
        "session": window["sessions"][-1], "history": history, "value": value,
    }


def verify_python_binding(roots, resolved, environment_lock):
    """Check the exact environment *before* granting a data read; runner rechecks on use."""
    environment = ComputeEnvironment(roots.root, sha256_text(environment_lock, "environment lock"), "factor_compute")
    _source(resolved, environment).verified_library()
    return _binding(resolved, environment.key)["execution_id"]
