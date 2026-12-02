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
_BEFORE_PURPOSE_RUNTIME = {
    **_STOCK_RUNTIME,
    "lot_execution.py": "107b28bcfeef1fe90b7c0b0aee273972e4e297abab5c4947b8e7790ba73d3a90",
}
# The purpose ledger is stock-only. Keep ETF fingerprints from 2bd3dcf
# byte-identical for these exact source transitions (including the matcher).
_PURPOSE_RUNTIME = {
    "snapshot.py": "fb49db962b150119abfdf1c2c64048ff940f05400535465b7c22ce61dd17c3b8",
    "experiment.py": "78f95bddab6353abb7586044d5ceb5b608c7239790a6abb86e5bf7bd654b7bd9",
    "decision_window.py": "40087b90bb60786ef533bc2336bea9d62757669d870572b2512007d34a574e9c",
    "snapshot_baseline.py": "62e09ced62b0750cd1ba43a8c98222292d08b4142d5269cccdf4b7a4ab5832d3",
    "lot_execution.py": "23e1f999fdf549574710fabe7eea976b26b9a1fd6624094084b42e1f52efb6b1",
}
# These exact revisions add stock-only sell eligibility and price limits.
_STOCK_CONSTRAINT_RUNTIME = {
    "experiment.py": "0f5645acfd6a40e508133923ddfb72fc0c170420dca195b5ff8550623dd1ef56",
    "lot_execution.py": "44f4d0326e0bbef78296a1eae97b2ba81774de9294d39f31f3b57c1963ff0a9c",
    "snapshot.py": "9a6fac3040c8b46d9a1084247a191630ee218dc137b6f99742a81c61d37fbb33",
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


def _source_hash(name: str) -> str:
    return hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()


def etf_runtime_dependencies(
    dependencies: dict[str, str], execution_rules: Mapping[str, Any] | None,
) -> dict[str, str]:
    """Keep the immediate predecessor's identity without accepting source drift."""
    if "stock_universe" in (execution_rules or {}):
        return dependencies
    return {
        name: (
            _BEFORE_PURPOSE_RUNTIME[name]
            if digest in (_PURPOSE_RUNTIME.get(name), _STOCK_CONSTRAINT_RUNTIME.get(name))
            else digest
        )
        for name, digest in dependencies.items()
    }


def pre_stock_dependencies(
    dependencies: dict[str, str], execution_rules: Mapping[str, Any] | None,
) -> tuple[dict[str, str], ...]:
    """Reconstruct verified predecessor ETF fingerprints without bypassing drift."""
    if "stock_universe" in (execution_rules or {}):
        return ()
    missing = etf_runtime_dependencies(
        {name: _source_hash(name) for name in _STOCK_RUNTIME if name not in dependencies},
        execution_rules,
    )
    actual_sources = {**missing, **dependencies}
    for name, digest in _STOCK_RUNTIME.items():
        if actual_sources[name] != digest:
            return ()
    return tuple(
        {name: previous.get(name, digest) for name, digest in dependencies.items()}
        for previous in (_BEFORE_STOCK_EXECUTION, _BEFORE_STOCK_SNAPSHOT)
    )
