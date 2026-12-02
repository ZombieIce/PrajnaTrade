"""Compatibility for exact source revisions preserving legacy ETF behavior.

The report revision adds read-only evidence access; the cost-policy revision
adds an opt-in execution policy. The stock revision uses a separate frozen
universe while retaining the ETF defaults. Other runtime dependencies remain
checked; later source edits disable these exceptions.
"""

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_PRE_REPORT_EXPERIMENT = "877e75e115cf41a5705dd84a3662d2a7c384b80b73fac8077d8bd2a6e915f918"
PROGRESS_EXPERIMENT = "d3753fb747743174495af3bf89fc5e64cc6798b929ddc39b13ad1c27e9d8a733"
_COMPATIBLE_EXPERIMENTS = frozenset({
    PROGRESS_EXPERIMENT,
    "a9d3a3ffdc971d214e978639d11e7b1e5f248c241b0bc4f8b7346be40df0bf9d",
    "3d30832c2a4332bfefc67e826a493c2251d8ca16addffea10a6d77d1a4a4e337",
})

# Exact source-only transitions for ETF runs, verified against CLI artifacts
# from bcf337f and its integration parent c5c0517. Neither tuple admits a stock run.
_STOCK_RUNTIME = {
    "snapshot.py": "0a7387ffa83aa58804bf310c2a2aab378fb8c9e3c77d9544e5ff611b1a992a01",
    "experiment.py": "3de4d42a02ac11d664bd7483b03f9a1565e462903c005e83b5ccc2b10498da69",
    "decision_window.py": "4b6e074b6c5e09cb986e1207ac8635ee2a9b4feef609b34ed074f20ec62b4f63",
    "snapshot_baseline.py": "e1eeb9f15bb2a6d85ec6748bf2f282e124a502ec8fff57e697dc5a7e6ad55fb2",
}
_BEFORE_STOCK_EXECUTION = {
    "experiment.py": "31eec3070c2a0861fb66a2eeabc2c307e93ba7bad80fa1a8d76c51dd91fdaa7c",
    "decision_window.py": "e6ba957fdc2e0f5b2fbfc2b6a840d5b96f35d6d6ec8923d8a99d8fdd7ae08ce3",
    "snapshot_baseline.py": "55656e108aefe3a45799c9640cab917b5656aeb4b546c48af7378c6425c331f8",
}
_BEFORE_STOCK_SNAPSHOT = {
    **_BEFORE_STOCK_EXECUTION,
    "snapshot.py": "ffc302de86c1cc03772329434d8261784f06d1f4300407820cd631ffae7c6034",
    "experiment.py": PROGRESS_EXPERIMENT,
}


def experiment_runtime_source(source_hash: str) -> str:
    """Preserve the engine identity only for known compatible revisions."""
    return _PRE_REPORT_EXPERIMENT if source_hash in _COMPATIBLE_EXPERIMENTS else source_hash


def pre_stock_dependencies(
    dependencies: dict[str, str], execution_rules: Mapping[str, Any] | None,
) -> tuple[dict[str, str], ...]:
    """Reconstruct verified predecessor ETF fingerprints without bypassing drift."""
    if "stock_universe" in (execution_rules or {}):
        return ()
    for name, digest in _STOCK_RUNTIME.items():
        actual = dependencies.get(name)
        if actual is None:
            actual = hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
        if actual != digest:
            return ()
    return tuple(
        {name: previous.get(name, digest) for name, digest in dependencies.items()}
        for previous in (_BEFORE_STOCK_EXECUTION, _BEFORE_STOCK_SNAPSHOT)
    )
