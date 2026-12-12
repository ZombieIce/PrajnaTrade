"""A single scheduled invocation, with no broker, daemon or mutable research input."""

from dataclasses import replace
from datetime import datetime

from prajna_core.adapters import legacy_v1
from prajna_core.contracts import DateRange
from prajna_core.contracts.schema import session
from prajna_core.data.observed_history import sync_observed_history
from prajna_core.governance.observed_freeze import restore_package
from prajna_core.governance.observed_validation import validation_panel
from prajna_core.market.pit import session_cutoff

from .account import ShadowAccount
from .feed import last_closed_day


def _sync(account: ShadowAccount, through):
    candidate = account.bundle["candidate"]
    rules = candidate["execution_rules"]
    fixture = legacy_v1.provider_test_url()
    if account.mode == "replay":
        if not fixture or account.release.data_kind != "synthetic":
            raise ValueError("Replay sync requires synthetic loopback; use --build for frozen market replay")
        now = session_cutoff(session(through, "through"))
        end = through
    else:
        if fixture or through is not None:
            raise ValueError("Forward sync requires real observations and the trusted clock")
        now = datetime.now(legacy_v1.CN_TZ)
        end = last_closed_day(now, rules["schedule"])
    bound = candidate["data_snapshot"]["trading_calendar"][-1]
    if end < (account.report(include_days=False)["as_of_session"] or bound):
        raise ValueError("Update clock predates the frozen history or committed ledger")
    package = restore_package(account.root, account.bundle)
    requirement, = package.manifest.data_requirements
    # In a sparse pool the last frozen observation can lack a leg. Include
    # an earlier complete anchor so the Build cannot clip the intervening gap.
    history = validation_panel(account.lake, account.bundle)
    start = next((day for day in reversed(history.dates)
                  if all((day, symbol) in history.adjustments for symbol in history.symbols)), history.dates[0])
    request = replace(requirement, history_range=DateRange(start, end), date_axis=rules["date_axis"],
                      universe=rules["symbol_order"])
    # Publish only a checked shared market Build. No cycle clock, no research recut.
    return sync_observed_history(account.lake.parent, request, collected_at=now.isoformat(),
                                 strategy_id=account.bundle["strategy_id"])


def update_account(account: ShadowAccount, *, build_id, through, limits):
    market = None
    if build_id is None:
        market = _sync(account, through)
        if market["status"] != "observed_ready":
            return {**account.report(include_days=False), "advanced": [], "market": market,
                    "update_status": "market_incomplete", "next_action": "Check market progress and retry the update."}
        build_id = market["build_id"]
    result = account.advance(build_id, through=through, limits=limits, one_day=False)
    result["market"] = market or {"build_id": build_id}
    coverage = result["coverage"]
    if coverage["queried_through"] < coverage["requested_through"] or coverage["awaiting_common_interval"]:
        return {**result, "update_status": "market_incomplete",
                "next_action": "Extend the checked Build through the target and retry when common coverage resumes."}
    if not result["advanced"] and any(
        day > (result["as_of_session"] or "") for day in coverage["no_timely_signal_input"]
    ):
        return {**result, "update_status": "no_timely_signal_input"}
    return {**result, "update_status": "advanced" if result["advanced"] else "no_new_observation"}
