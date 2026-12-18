"""Immutable observed release → serial, isolated Shadow ledger. No live order transport."""

from dataclasses import replace

from prajna_core.adapters.decision_runtime import PackageDecision
from prajna_core.adapters.observed_decisions import ObservedDecisionGroups
from prajna_core.adapters.observed_replay import ObservedReplay
from prajna_core.contracts import (
    ShadowAlert,
    ShadowFill,
    ShadowPosition,
    ShadowResult,
    ShadowStatusEvidence,
    StrategyCodeIdentity,
)
from prajna_core.contracts.schema import digest
from prajna_core.data.development import OBSERVED_LIMITS
from prajna_core.governance.native_etf import is_native_etf
from prajna_core.governance.observed_freeze import restore_package
from prajna_core.governance.observed_store import ObservedStore
from prajna_core.governance.observed_validation import validation_panel
from prajna_core.market.pit import observed_signal_cutoff
from prajna_core.registry import RestrictedRunner, RunnerLimits

from .feed import extend_panel, observations
from .ledger import ShadowLedger


def _retry_alert(days):
    """Only an explicit candidate pause backed by its last failed opening is reportable."""
    state = days[-1]["candidate"]["strategy_state"]
    if not isinstance(state, dict) or state.get("phase") != "paused":
        return None
    warning = state.get("warning")
    if not isinstance(warning, dict) or warning.get("code") != "retry_limit_exhausted":
        return None
    attempt = next((row["candidate"]["attempt"] for row in reversed(days) if row["candidate"]["attempt"]), None)
    if not attempt or attempt["batch_complete"] or any(
        warning.get(key) != attempt[key] for key in ("date", "purpose", "expired")
    ):
        return None
    # Only engine-owned reasons enter the alert, never arbitrary strategy text.
    reasons = ", ".join(f"{symbol}: {reason}" for symbol, reason in sorted(attempt["expired"].items()))
    return ShadowAlert(
        source="strategy", category="candidate", code="retry_limit_exhausted", session=attempt["date"],
        message=f"Rebalancing paused after incomplete opening ({reasons or 'incomplete batch'}).",
    )


def _projection(identity, days, side):
    """A dated order is not knowable yet. Report pending intent separately."""
    latest = days[-1][side] if days else None
    binding = {key: identity[key] for key in ("strategy_id", "release_id", "scope", "data_kind")}
    if not latest:
        return ShadowResult(**binding, as_of_session=None, status_evidence=ShadowStatusEvidence()).to_json()
    equity, day = latest["equity"], latest["date"]
    positions = {}
    for symbol, quantity in equity["shares"].items():
        mark = equity["marks"][symbol]
        price = mark["price"]
        positions[symbol] = ShadowPosition(
            quantity=quantity, close=price if mark["source_date"] == day else None,
            market_value=quantity * price if price is not None else None, valuation_price=price,
            valuation_basis=mark["source_date"],
        )
    fields = ("date", "symbol", "side", "quantity", "raw_open", "price", "fee", "slippage", "price_basis")
    fills = [ShadowFill(order_id=digest([identity, side, day, index]), **{k: fill[k] for k in fields})
             for index, fill in enumerate(latest["fills"])]
    warnings = [name for name in ("valuation_gaps", "adjustment_gaps") if equity[name]]
    if latest["attempt"] and not latest["attempt"]["batch_complete"]:
        warnings.append("incomplete_opening_attempt")
    if latest["skipped_decisions"]:
        warnings.append("skipped_decision")
    alerts = [ShadowAlert(source="observed", session=day, code=code, category=side) for code in warnings]
    if side == "candidate" and (alert := _retry_alert(days)):
        alerts.append(alert)
    status = "committed_with_anomalies" if alerts else "committed"
    return ShadowResult(
        **binding, as_of_session=day, status_evidence=ShadowStatusEvidence(committed_status=status),
        cash=equity["cash"], nav=equity["nav"], positions=positions, fills=fills,
        pending_orders=None if latest["signal"] else (), alerts=alerts,
    ).to_json()


class ShadowAccount:
    """Verify the complete chain on each operator invocation, including reporting."""

    def __init__(self, roots, release_id, mode):
        store = ObservedStore(roots.data)
        receipt = store.release_reference(release_id)
        identity, _ = store.report_reference(receipt)
        self.bundle = store.bundle(identity)
        if is_native_etf(self.bundle):
            # Native Validation authorization/admission does not enable a
            # Shadow account. Reject before loading its private report.
            raise ValueError("Native ETF Validation releases are not supported by Shadow")
        self.release = store.release(release_id)
        if mode not in ("forward", "replay") or (mode == "forward" and self.release.data_kind != "real"):
            raise ValueError("Forward tracking requires real data and the trusted clock")
        self.root, self.lake = roots.root, roots.data.resolve() / "market_data"
        self.mode = mode
        kind = self.release.data_kind if mode == "forward" else "replay"
        self.identity = {
            "strategy_id": self.bundle["strategy_id"], "release_id": release_id, "mode": mode,
            "candidate_digest": self.release.candidate_digest, "validation_receipt_id": self.release.validation_receipt_id,
            "scope": self.release.scope, "data_kind": "synthetic" if self.release.data_kind == "synthetic" else kind,
        }
        self.ledger = ShadowLedger(roots.data, self.identity)

    def report(self, *, include_days=True):
        days, head = self.ledger.days()
        return {
            **self.identity, "simulated_tracking": True, "limits": list(OBSERVED_LIMITS),
            "variant": self.bundle["variant"], "cycle_id": self.bundle["candidate"]["runtime_identity"]["cycle_id"],
            "status": "committed" if days else "not_started", "ledger_digest": head,
            "as_of_session": days[-1]["date"] if days else None, "sessions": len(days),
            "availability_basis": "assumed_initial_settlement",
            "admission_basis": "simulated_at_frozen_final_signal" if self.mode == "replay" else "trusted_approval_time",
            **{name: _projection(self.identity, days, name) for name in ("candidate", "benchmark")},
            "pending_intents": {name: days[-1][name]["signal"] for name in ("candidate", "benchmark")} if days else None,
            **({"days": days} if include_days else {}),
        }

    def advance(self, build_id, *, through=None, limits=None, one_day=True):
        package = restore_package(self.root, self.bundle)
        committed, head = self.ledger.days()
        if committed and through is not None and through < committed[-1]["date"]:
            raise ValueError("Replay clock predates this ledger; select an independent replay workspace")
        approved, warmup, available, coverage = observations(
            self.lake, build_id, self.release, self.bundle, self.mode, through,
        )
        fresh = [row for row in available if not committed or row["date"] > committed[-1]["date"]]
        if one_day:
            fresh = fresh[:1]
        if not fresh:
            return {**self.report(include_days=False), "coverage": coverage, "advanced": []}
        if committed:
            warmup = committed[0]["warmup"]
        # Reconstruct from the exact recorded observations, not today's revisions.
        # Replaying prior days verifies all state transitions before another append.
        records = [row["observation"] for row in committed] + fresh
        prefix = validation_panel(self.lake, self.bundle)
        panel = extend_panel(prefix, warmup + records)
        prior = warmup[-1]["date"] if warmup else prefix.dates[-1]
        candidate = self.bundle["candidate"]
        rules = candidate["execution_rules"]
        options = {
            **candidate["cost_rules"], "schedule": rules["schedule"], "score_start": records[0]["date"],
            "prior_authorized": approved <= observed_signal_cutoff(prior, rules["schedule"]), "open_ended": True,
        }
        defaults = RunnerLimits.compute_defaults() if package.environment else RunnerLimits()
        decision = PackageDecision(
            package, self.bundle["parameters"], expected_identity=StrategyCodeIdentity(**candidate["strategy_code_identity"]),
            runner=RestrictedRunner(replace(defaults, **(limits or {}))), observed_sparse_bars=True,
        )
        groups = package.manifest.schedule_policy.get("observed_decision_groups")
        with decision.replay() as worker:
            strategy = ObservedReplay(
                panel, decision=worker, benchmark=None, history_counts=rules["history_requirements"],
                decision_groups=ObservedDecisionGroups(groups, panel.symbols) if groups is not None else None, **options,
            )
            benchmark = ObservedReplay(
                panel, decision=None, benchmark=package.manifest.benchmark, history_counts={}, **options,
            )
            initial = {
                name: account.signals[0] if account.signals else None
                for name, account in (("candidate", strategy), ("benchmark", benchmark))
            }
            for index, observation in enumerate(records):
                sides = {"candidate": strategy.step(), "benchmark": benchmark.step()}
                if index < len(committed):
                    if any(digest(side) != digest(committed[index][name]) for name, side in sides.items()):
                        raise ValueError("Frozen Shadow replay diverged; restore the original runtime and inputs")
                    continue
                row = {
                    **self.identity, "date": observation["date"], "build_id": build_id,
                    "observation": observation, **sides,
                }
                if index == 0:
                    row.update(warmup=warmup, prior_close=prior, prior_authorized=options["prior_authorized"],
                               initial_intents=initial)
                head = self.ledger.append(head, row)
        return {**self.report(include_days=False), "coverage": coverage, "advanced": [row["date"] for row in fresh]}
