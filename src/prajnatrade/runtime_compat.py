"""Compatibility for exact source revisions preserving declared-history behavior.

The report revision adds read-only evidence access; the cost-policy revision
adds an opt-in execution policy. Other runtime dependencies remain checked.
Pin complete source hashes so later experiment.py edits disable the exception.
"""

_PRE_REPORT_EXPERIMENT = "877e75e115cf41a5705dd84a3662d2a7c384b80b73fac8077d8bd2a6e915f918"
PROGRESS_EXPERIMENT = "d3753fb747743174495af3bf89fc5e64cc6798b929ddc39b13ad1c27e9d8a733"
_COMPATIBLE_EXPERIMENTS = frozenset({
    PROGRESS_EXPERIMENT,
    "a9d3a3ffdc971d214e978639d11e7b1e5f248c241b0bc4f8b7346be40df0bf9d",
    "3d30832c2a4332bfefc67e826a493c2251d8ca16addffea10a6d77d1a4a4e337",
})


def experiment_runtime_source(source_hash: str) -> str:
    """Preserve the engine identity only for known compatible revisions."""
    return _PRE_REPORT_EXPERIMENT if source_hash in _COMPATIBLE_EXPERIMENTS else source_hash
