"""Calendar-only selection for a fresh ETF ledger inside an existing personal Discovery freeze."""


class ScoringWindowError(ValueError):
    """Safe operator guidance for selecting a strict subset of an authorized calendar."""


def development_sessions(warmup, development, start, end, prefix_length):
    """Take the exact scoring sessions and only the available preceding history."""
    if start not in development or end not in development or start > end or prefix_length < 0:
        raise ScoringWindowError("Score window must use ordered sessions within frozen Development")
    first, last = development.index(start), development.index(end)
    prefix = [*warmup, *development[:first]]
    return prefix[max(0, len(prefix) - prefix_length):], list(development[first:last + 1])


def scoring_sessions(warmup, development, start, end):
    """Both inclusive endpoints must actually exist on this dataset's frozen scoring calendar."""
    if start not in development or end not in development or start >= end:
        raise ScoringWindowError("Choose two ordered scoring sessions inside this dataset's frozen Development.")
    return development_sessions(warmup, development, start, end, len(warmup))


def window_spec(start, end):
    return {"start": start, "end": end, "initial_state": "initial_cash_no_positions"}


def receipt_sessions(warmup, development, row):
    """Reconstruct the saved operation under its current parent, not from a peer calendar."""
    if "scoring_window" not in row:
        return list(warmup), list(development)
    spec = row["scoring_window"]
    if not isinstance(spec, dict) or spec != window_spec(spec.get("start"), spec.get("end")):
        raise ScoringWindowError("Cannot verify the original ETF scoring window or its starting portfolio.")
    return scoring_sessions(warmup, development, spec["start"], spec["end"])
