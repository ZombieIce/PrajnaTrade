"""Explicit same-session dependencies for independently evaluated observed groups."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from math import fsum

from prajna_core.contracts import TargetAllocationIntent


@dataclass(frozen=True)
class _Group:
    name: str
    inputs: frozenset[str]
    targets: frozenset[str]


def _declared_symbols(values, declared):
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)) or not values:
        raise ValueError("Observed decision groups require nonempty inputs and targets")
    if any(not isinstance(symbol, str) or symbol not in declared for symbol in values):
        raise ValueError("Observed decision groups must use declared symbols")
    if len(values) != len(set(values)):
        raise ValueError("Observed decision group symbols must be unique")
    return frozenset(values)


class ObservedDecisionGroups:
    """Evaluate only eligible groups; combine declared outputs without renormalizing."""

    def __init__(self, config, symbols):
        if not isinstance(config, Mapping) or not config:
            raise ValueError("observed_decision_groups must be a nonempty mapping")
        groups, owned = [], set()
        declared = set(symbols)
        for name, group in sorted(config.items()):
            if not name.strip() or not isinstance(group, Mapping) or set(group) != {"inputs", "targets"}:
                raise ValueError("Observed decision group requires a name, inputs, and targets")
            inputs = _declared_symbols(group["inputs"], declared)
            targets = _declared_symbols(group["targets"], declared)
            if targets & owned:
                raise ValueError("Observed decision groups cannot share order targets")
            owned.update(targets)
            groups.append(_Group(name, inputs, targets))
        self._groups = tuple(groups)

    def decide(self, decision, context, state, history, view, skipped):
        current, missing_history = view["same_session_bars"], view["missing_history_bars"]
        next_state = {} if state is None else dict(state)
        evaluated = False
        allocations, orders, fixed, decision_targets = {}, {}, {}, set()
        amounts = {}
        rule = None
        for group in self._groups:
            missing_current = sorted(group.inputs - current.keys())
            missing_prior = {s: n for s, n in missing_history.items() if s in group.inputs}
            if missing_current or missing_prior:
                skipped.append({
                    "date": context.signal_date, "reason": "declared_group_input_unavailable",
                    "group": group.name, "missing_same_session": missing_current,
                    "missing_history_bars": missing_prior,
                })
                continue
            group_view = {
                **view, "same_session_bars": {s: row for s, row in current.items() if s in group.inputs},
                "decision_group": group.name, "missing_same_session": [], "missing_history_bars": {},
            }
            group_context = replace(context, calendar_cursors={"observed_inputs": group_view})
            group_history = {}
            if "bars" in history:
                group_history["bars"] = [
                    {"session": session["session"], "rows": rows}
                    for session in history["bars"]
                    if (rows := [row for row in session["rows"] if row["symbol"] in group.inputs])
                ]
            intent, next_state[group.name] = decision(group_context, next_state.get(group.name),
                                                     history=group_history)
            evaluated = True
            if intent.to_legacy() is None:
                continue
            if intent.assets - group.targets:
                raise ValueError("Observed decision returned a target outside its group")
            mode = "weights" if intent.weights is not None else "targets" if intent.target_amounts else "orders"
            intent_rule = mode, intent.purpose, intent.cycle
            if rule is not None and rule != intent_rule:
                raise ValueError("Observed decision groups returned incompatible intent types or schedules")
            rule = intent_rule
            decision_targets.update(group.targets)
            allocations.update((s, w) for s, w in (intent.weights or {}).items() if s != "CASH")
            fixed.update(intent.fixed_amounts or {})
            orders.update(intent.purpose_orders or {})
            amounts.update(intent.target_amounts or {})
        if amounts:
            combined = TargetAllocationIntent(target_amounts=amounts, purpose=rule[1], cycle=rule[2])
        elif orders:
            combined = TargetAllocationIntent(purpose_orders=orders)
        elif rule is not None:
            invested = fsum(allocations.values())
            if invested > 1 + 1e-8:
                raise ValueError("Observed decision groups exceed full-account weights")
            combined = TargetAllocationIntent(
                weights={**allocations, "CASH": max(0.0, 1 - invested)}, purpose=rule[1], cycle=rule[2],
                fixed_amounts=fixed or None,
            )
        else:
            combined = TargetAllocationIntent()
        return evaluated, combined, next_state, decision_targets
