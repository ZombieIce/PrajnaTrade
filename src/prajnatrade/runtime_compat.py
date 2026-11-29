"""Compatibility for exact source revisions that only add report access.

The report revision adds a read-only evidence seam and this compatibility
check, but does not change the declared-history engine. Pin both complete
source hashes so any later experiment.py edit disables the exception.
"""

_PRE_REPORT_EXPERIMENT = "877e75e115cf41a5705dd84a3662d2a7c384b80b73fac8077d8bd2a6e915f918"
_REPORT_EXPERIMENT = "a9d3a3ffdc971d214e978639d11e7b1e5f248c241b0bc4f8b7346be40df0bf9d"


def experiment_runtime_source(source_hash: str) -> str:
    """Preserve the engine identity only for the known report-only revision."""
    return _PRE_REPORT_EXPERIMENT if source_hash == _REPORT_EXPERIMENT else source_hash
