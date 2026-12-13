"""Discovery target previews. No simulated position changes, proceeds or fills."""

from prajna_core.contracts.decision import TargetAllocationIntent
from prajna_core.data.daily_builds import read_daily_build
from prajna_core.data.historical_directory import visible_notice
from prajna_core.data.market_versions import read_market_version
from prajna_core.market.pit import observed_signal_cutoff
from prajna_core.universe.cycles import checked_universe, selection_evidence
from prajna_core.universe.schedule import scheduled, visible_policy


def _known(projection, day):
    cutoff = observed_signal_cutoff(day, projection["clock"])
    return {
        row["symbol"]: row for row in projection["intervals"]
        if row["effective_from"] <= day and (not row["listing_announced_at"] or
                                             visible_notice(row["listing_announced_at"], day, cutoff))
    }


def _status(data, grant, projection, day, known):
    scope = sorted(s for s, row in known.items() if row["exchange"] in projection["open_exchanges"][day]
                   and (not row["until"] or day < row["until"]))
    if not scope or not grant["plan_fields"]:
        return {s: {} for s in scope}
    view = read_daily_build(data, grant["build_id"], start=day, end=day, symbols=scope,
                            fields=grant["plan_fields"], signal_clock=grant["clock"])
    result = {s: {} for s in scope}
    result.update({r["symbol"]: r for r in view["rows"]["status"]})
    return result


def _retired(data, build, known, day, cutoff, held):
    ended = [s for s in held if known[s]["until"] and known[s]["until"] <= day]
    if not ended:
        return []
    _, rows = read_market_version(data, build["version_id"], symbols=ended, columns={"securities": None})
    return sorted(r["symbol"] for r in rows["securities"]
                  if visible_notice(r["delisting_announced_at"], day, cutoff))


def _exclusions(evidence):
    reasons = {}
    for step in evidence.get("steps", []):
        for cause, symbols in step.get("excluded_by", {}).items():
            for symbol in symbols:
                reasons[symbol] = cause
    return reasons


def _targets(policy, triggers, evidence, held, status, retired, day, boards):
    blocked = evidence.get("status") == "blocked"
    candidates = set() if blocked else set(evidence["steps"][-1]["members"])
    known = set(evidence.get("scope_members", [])) - set(evidence["unknown"])
    exclusions = _exclusions(evidence)
    amounts, reasons, waiting = {}, {}, []
    risk = False
    for symbol in sorted(held | candidates):
        flags = status.get(symbol, {})
        suspended = flags.get("suspended")
        selected = symbol in candidates
        if suspended:
            waiting.append(symbol)
        alerts = [flag for flag in ("delisting_period", "st")
                  if flags.get(flag) and policy[flag] != "selection"]
        urgent = next((flag for flag in alerts if policy[flag] == "next_open"), None)
        cause = exclusions.get(symbol, "membership")
        if symbol in retired:
            reasons[symbol] = "delisted_unresolved"
        elif urgent and symbol in held and triggers["risk"]:
            # A queued exit is not proof of tradability at any opening.
            amounts[symbol] = 0
            reasons[symbol] = f"{urgent}_exit"
            risk = True
        elif suspended:
            reasons[symbol] = "suspended_wait"
        elif alerts and symbol in held:
            if triggers["rebalance"]:
                amounts[symbol] = 0
                reasons[symbol] = f"{alerts[0]}_exit"
            else:
                reasons[symbol] = f"{alerts[0]}_wait_rebalance"
        elif alerts:
            reasons[symbol] = f"{alerts[0]}_veto"
        elif (suspended is None or symbol not in known
              or boards[symbol] == "main" and policy["st"] != "selection" and flags.get("st") is None):
            reasons[symbol] = "missing_wait"
        elif blocked:
            reasons[symbol] = "blocked_wait"
        elif not selected and cause == "suspended":
            reasons[symbol] = "wait_fresh_screen"
        elif triggers["rebalance"]:
            amounts[symbol] = policy["amount"] if selected else 0
            reasons[symbol] = "selected" if selected else f"{cause}_exit"
        elif not selected and policy["removal"] == "next_open" and triggers["risk"]:
            amounts[symbol] = 0
            reasons[symbol] = f"{cause}_exit"
            risk = True
        else:
            reasons[symbol] = "selected_wait_rebalance" if selected else f"{cause}_wait_rebalance"
    purpose = "risk_control" if risk else "rebalance"
    intent = (TargetAllocationIntent(target_amounts=amounts, purpose=purpose, cycle=day)
              if amounts else TargetAllocationIntent())
    return {
        "selection_status": "blocked" if blocked else "completed", "candidates": sorted(candidates),
        "dispositions": reasons, "intent": intent.to_legacy(), "waiting_suspended": waiting,
        "unresolved_delisted": retired, "funds_released": False,
        "attempt": "next_eligible_open" if amounts else None,
    }


def plan_universe(roots, name, cycle_id, day, held, *, strategy_id=None):
    grant, rule, build, projection = checked_universe(roots, name, cycle_id, day, strategy_id=strategy_id)
    policy = grant.get("plan_policy")
    if not policy:
        raise ValueError("No planning authorization")
    known = _known(projection, day)
    if len(held) != len(set(held)) or not set(held) <= known.keys():
        raise ValueError("Unavailable holding")
    cutoff = observed_signal_cutoff(day, grant["clock"])
    days = projection["dev_calendar"]
    status = _status(roots.data, grant, projection, day, known)
    event_cache = {}

    def events(on):
        if on not in event_cache:
            rows = status if on == day else _status(roots.data, grant, projection, on, _known(projection, on))
            event_cache[on] = {}
            for flag in grant["plan_fields"]:
                values = {row.get(flag) for symbol, row in rows.items()
                          if flag == "suspended" or projection["boards"][symbol] == "main"}
                event_cache[on][flag] = True if True in values else None if None in values else False
        return event_cache[on]

    triggers, inputs = scheduled(policy, days, day, grant["selection"]["start"], events)
    evidence = {"status": "blocked", "unknown": [], "reason": "not_ready"}
    if inputs["update"]:
        evidence = selection_evidence(roots, grant, rule, build, projection, inputs["update"], inputs["calculate"])
    retired = _retired(roots.data, build, known, day, cutoff, held)
    return {
        "scope": "development", "data_kind": projection["data_kind"], "date": day,
        "as_of": cutoff.isoformat(), "evidence_level": "L3",
        "formal_validation_eligible": False, "policy": visible_policy(policy, days, day), "due": triggers,
        "screen_inputs": inputs, "selection_reason": evidence.get("reason"),
        "selection_unknown": evidence["unknown"],
        "directory_unknown_count": evidence.get("directory_unknown_count"),
        "rank_scope": [step["rank_scope"] for step in evidence.get("steps", []) if "rank_scope" in step],
        **_targets(policy, triggers, evidence, set(held), status, retired, day, projection["boards"]),
    }
