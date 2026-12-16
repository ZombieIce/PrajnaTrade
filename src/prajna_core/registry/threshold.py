"""Pin the existing three-ETF example, not arbitrary plugins, for the fixed Discovery path."""

import json
from hashlib import sha256

from prajna_core.contracts import MonthlyEqualWeightBenchmark
from prajna_core.contracts.schema import digest

SYMBOLS = ("511260", "513300", "518880")
THRESHOLDS = (5, 10, 15, 20)
# Both files are reviewed example inputs, not executable operator imports.
_DECISION = "afee117378ff363f0f6dbab5f1f91887da8043b0e8e501a35228f0e994aff74e"
_FIELDS = "e5fb3fde892f107d23cc4a2d5991a0cb31fa54507bcb2a12772ea05fd77cd89c"


def _checked_decision(content: bytes) -> str:
    normalized = content.replace(b"\r\n", b"\n")
    if sha256(normalized).hexdigest() != _DECISION:
        raise ValueError("Use the matching unmodified examples/threshold files")
    return normalized.decode("utf-8")


def example_files(example, manifest):
    _check_basket(manifest)
    decision = _checked_decision((example / "decision.py").read_bytes())
    fields = json.loads((example / "manifest-fields.json").read_bytes())
    if digest(fields) != _FIELDS:
        raise ValueError("Use the matching unmodified threshold manifest")
    return decision, fields


def _check_basket(manifest):
    benchmark = manifest.benchmark
    requirement, = manifest.data_requirements
    if (manifest.market != "cn_etf" or manifest.execution_policy != "actual-open-lot-v1"
            or requirement.market != "cn_etf" or requirement.frequency != "1d"
            or tuple(sorted(requirement.data_kinds)) != ("bars", "corporate_actions", "status")
            or requirement.price_basis != "unadjusted" or requirement.date_axis != "authority"
            or tuple(sorted(requirement.universe)) != SYMBOLS
            or not isinstance(benchmark, MonthlyEqualWeightBenchmark)
            or tuple(sorted(benchmark.constituents)) != SYMBOLS):
        raise ValueError("Expected the fixed three daily ETFs and their monthly equal-weight benchmark")


def check_package(package):
    manifest = package.manifest
    _check_basket(manifest)
    _checked_decision(package.sources["strategy/decision.py"])
    declaration = manifest.to_json()
    if (manifest.plugin_entrypoint != "strategy.decision:decide" or manifest.history_requirements
            or manifest.warmup_sessions or package.parameters
            or set(package.sources) - {"strategy/decision.py", "manifest.yaml", "config/defaults.json", "brief.md"}
            or digest({k: declaration[k] for k in ("schedule_policy", "parameter_schema")}) != _FIELDS):
        raise ValueError("Use the fixed threshold example without additional code or schedule overrides")
