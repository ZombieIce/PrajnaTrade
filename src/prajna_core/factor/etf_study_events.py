"""Confirmed price-breakout episodes, extracted from the retained #413 candidate."""

from collections import Counter

import numpy as np


def event_signals(decisions, spacing):
    """Use only the known decision axis; outcome maturity cannot change event selection."""
    values = np.asarray([np.nan if row["reason"] else row["value"] for row in decisions], dtype=float)
    selected, ignored = set(), Counter()
    prior, last = None, None
    for i, value in enumerate(values):
        if not np.isfinite(value):
            prior = None
        elif not value:
            prior = False
        else:
            if prior is None:
                ignored["unconfirmed_edge"] += 1
            elif prior:
                ignored["continuing_episode"] += 1
            elif last is not None and i - last < spacing:
                ignored["minimum_spacing"] += 1
            else:
                selected.add(i)
                last = i
            prior = True
    return selected, dict(ignored)
