"""Restricted aggregate evidence for a frozen Validation request."""

import re


def summary(name, kind, data_kind, complete, final_nav):
    """Do not pass through strategy state, observations or an unverified blind claim."""
    if (data_kind not in ("synthetic", "real") or kind not in ("unverified", "revalidation")
            or type(complete) is not bool or not isinstance(name, str)):
        raise ValueError("Unsupported Validation evidence")
    if complete and (not isinstance(final_nav, str) or not re.fullmatch(
            r"-?[0-9]+(?:\.[0-9]+)?(?:E[+-]?[0-9]+)?", final_nav)):
        raise ValueError("Invalid final NAV")
    return dict(name=name, mode="validation", kind=kind, data_kind=data_kind, complete=complete,
                final_nav=final_nav if complete else None)
