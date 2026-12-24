"""Consume exact native three-book daily snapshots; never run the strategy or read market input."""

from prajna_core.contracts.schema import digest, number

_ROLES = ("candidate", "benchmark", "buy_hold")


def _check_day(identity, row, day):
    accounts = row["accounts"]
    if set(accounts) != set(_ROLES):
        raise ValueError("Expected all three independent named account roles")
    if row["date"] != day:
        raise ValueError("Unexpected exact Shadow session")
    for role in _ROLES:
        book = accounts[role]
        equity = book["equity"]
        if book["date"] != day or equity["date"] != day:
            raise ValueError("Account session differs from exact Shadow session")
        members = set(identity["account_roles"][role]["members"]) - {"CASH"}
        if set(equity["shares"]) != members:
            raise ValueError("Native account positions differ from its admitted members")
        if any(fill["date"] != day or fill["symbol"] not in members or number(fill["fee"], "fee") < 0
               for fill in book["fills"]):
            raise ValueError("Native account contains out-of-session or invalid fills")
        number(equity["cash"], "cash")
        if equity["nav"] is not None:
            number(equity["nav"], "nav")


def next_account_day(identity, committed, computed, sessions):
    """Check one new native day; prior days must reproduce byte-equivalent semantics.

    This is a pure consumer of an already-authorized engine result. It never
    obtains or verifies data authorization and never writes a ledger.
    """
    if len(computed) != len(committed) + 1 or len(computed) != len(sessions):
        raise ValueError("Expected one new session after the committed native prefix")
    for row, day in zip(computed, sessions, strict=True):
        _check_day(identity, row, day)
    if any(digest(a) != digest(b) for a, b in zip(committed, computed[:-1], strict=True)):
        raise ValueError("Native Shadow replay diverged from the committed immutable days")
    return computed[-1]


def project_accounts(identity, days):
    """Daily projections from immutable native snapshots; no reconstructed fills or inferred marks."""
    initial = number(identity["cost_rules"]["initial_cash"], "initial cash")
    accounts, relative = {}, {}
    for row in days:
        _check_day(identity, row, row["date"])
    for role in _ROLES:
        book = days[-1]["accounts"][role] if days else None
        curve = [initial, *(row["accounts"][role]["equity"]["nav"] for row in days)]
        nav = curve[-1]
        complete = None not in curve
        if book:
            equity = book["equity"]
            accounts[role] = {"initial_cash": initial, "cash": equity["cash"], "nav": nav,
                              "positions": equity["shares"], "pending_orders": [book["signal"]] if book["signal"] else [],
                              "order_attempt": book["attempt"], "fills": book["fills"],
                              "fees_today": sum(fill["fee"] for fill in book["fills"]),
                              "fees": sum(fill["fee"] for row in days for fill in row["accounts"][role]["fills"]),
                              "return": nav / initial - 1 if complete else None,
                              "drawdown_from_peak": nav / max(curve) - 1 if complete and max(curve) > 0 else None}
        else:
            accounts[role] = {"initial_cash": initial, "cash": initial, "nav": initial, "positions": {},
                              "pending_orders": [], "fills": [], "fees": 0, "return": None,
                              "drawdown_from_peak": None}
    for role in _ROLES[1:]:
        baseline = accounts[role]
        candidate = accounts["candidate"]
        if candidate["return"] is not None and baseline["return"] is not None and baseline["nav"] > 0:
            relative[role] = candidate["nav"] / baseline["nav"] - 1
        else:
            relative[role] = None
    return accounts, relative
