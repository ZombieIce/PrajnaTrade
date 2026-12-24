"""Data-owned current-reference scope; no reader, grant or strategy authority."""
from contextvars import ContextVar
from threading import get_ident

from prajna_core.contracts.schema import digest
from prajna_core.workspace.setup import owner_workspace_reference

# Shared state only for the Data implementation's verified reference opener.
# There is deliberately no public function that accepts a caller checkpoint
# and creates a lease. Governance consumes only require_active_validation_reference.
ACTIVE_VALIDATION_REFERENCE = ContextVar("active_personal_validation_reference", default=None)


def require_no_validation_reference_lease():
    if ACTIVE_VALIDATION_REFERENCE.get() is not None:
        raise ValueError("A personal Validation reference lease is already active")


def require_active_validation_reference(roots, reference):
    """Check the Data opener's actual current lease, no caller callback or returned token."""
    active = ACTIVE_VALIDATION_REFERENCE.get()
    if (active is None or active[:2] != (roots, get_ident())
            or active[2:4] != (owner_workspace_reference(roots), digest(reference))):
        raise ValueError("Real personal admission requires the exact active checked source lease")
    active[-1]()
