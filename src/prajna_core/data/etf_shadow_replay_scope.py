"""Pure planning contract for the independent synthetic Shadow source."""

from prajna_core.contracts.schema import session
from prajna_core.data.etf_shadow_fixture import fixture_metadata


def replay_prefix(metadata, identity, committed_dates):
    """Derive next day from a verified account, never user-supplied date options.

    This is a contract helper only. It neither verifies an account nor grants
    or opens a data object. The trusted reader must obtain identity and dates
    from the live account verifier and independently check the Data grant.
    """
    if (metadata != fixture_metadata(metadata["recipe"]) or identity["scope"] != "named_synthetic_shadow_account_v1"
            or identity["data_kind"] != "synthetic" or identity["mode"] != "replay"
            or identity["clock"] != metadata["clock"]):
        raise ValueError("Shadow replay requires the matching independent synthetic source and account")
    members = set(metadata["symbols"])
    roles = identity["account_roles"]
    if set(roles) != {"candidate", "benchmark", "buy_hold"} or any(
        (set(role["members"]) - {"CASH"}) != members or len(role["members"]) != len(set(role["members"]))
        for role in roles.values()
    ):
        raise ValueError("Only the independently observed exact admitted ETF basket is supported")
    validation = list(identity["validation_scoring_sessions"])
    calendar = metadata["calendar"]
    if (not validation or validation != sorted(set(validation)) or
            any(session(day, "original Validation date") != day for day in validation)
            or calendar[0] <= validation[-1]):
        raise ValueError("Independent Shadow replay source must follow the complete original Validation window")
    count = identity["warmup_sessions"]
    if type(count) is not int or not 0 <= count < len(calendar):
        raise ValueError("Independent Shadow source has insufficient original strategy warmup")
    warmup, scoring = calendar[:count], calendar[count:]
    previous = list(committed_dates)
    if len(previous) >= len(scoring) or previous != scoring[:len(previous)]:
        raise ValueError("Cannot advance outside the exact next independent Shadow replay session")
    return warmup, scoring[:len(previous) + 1]
