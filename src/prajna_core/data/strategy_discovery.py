"""Operator-side Development replay; only restricted workers execute package code."""

from prajna_core.adapters import legacy_v1
from prajna_core.adapters.decision_runtime import PackageDecision
from prajna_core.adapters.ml4t_research import ML4TResearchAdapter
from prajna_core.adapters.observed_decisions import ObservedDecisionGroups
from prajna_core.adapters.observed_replay import (
    OBSERVED_EXECUTION,
    OBSERVED_VALUATION,
    ObservedPanel,
    run_observed,
)
from prajna_core.adapters.research_replay import (
    authorized_history,
    decision_policy,
    history_counts,
    research_lot_sizes,
    run_research_comparison,
)
from prajna_core.contracts import MonthlyEqualWeightBenchmark
from prajna_core.contracts.data import CN_MARKETS
from prajna_core.contracts.schema import digest, json_value
from prajna_core.data.development import DEVELOPMENT_EXECUTION_EVIDENCE_V1, OBSERVED_AXIS
from prajna_core.governance import ValidationPolicy
from prajna_core.market.pit import observed_signal_clock
from prajna_core.registry import RestrictedRunner, StrategyPackage


def _execution_payload(dev: ML4TResearchAdapter) -> dict:
    """Project only verified Dev rows into the native market vocabulary."""
    statuses = {(row["date"], row["symbol"]): row for row in dev.tables["trading_status"]}
    observed = {(row["date"], row["symbol"]): row for row in dev.tables["bars"]}
    bars = []
    evidence_id = dev.projection.dev_snapshot_id
    for day, symbol in sorted(statuses.keys() | observed.keys()):
        status = statuses.get((day, symbol), {})
        price = observed.get((day, symbol), {})
        row = {
            "date": day, "symbol": symbol, "trading_status": "unknown",
            "open": None, "high": None, "low": None, "close": None, "volume": None,
            **{key: value for key, value in price.items() if not key.startswith("has_")},
            **{key: value for key, value in status.items()
               if value is not None and not key.startswith("has_") and key != "available_at"},
            "available_at": price.get("available_at") or status["available_at"],
        }
        # Receipts cite one checked Development identity, not a raw archive
        # descriptor or a fabricated original vendor source.
        if (price or status).get("has_availability_evidence"):
            row["availability_evidence"] = evidence_id
        if status.get("has_status_evidence"):
            row["status_evidence_id"] = evidence_id
        if status.get("has_opening_evidence"):
            row["open_source"] = {"source": "development_projection", "evidence_id": evidence_id}
        if status.get("has_price_band_evidence"):
            row["price_limits"] = {**row["price_limits"], "evidence": evidence_id}
        elif row.get("execution_price_band_required"):
            # Older projections stripped the originating band proof. A pair of
            # numeric bounds alone cannot authorize an opening order.
            row.pop("price_limits", None)
        bars.append(row)
    # Corporate actions are booked on the native account separately. Price
    # observations below are unadjusted marks, never a second cash credit.
    return {
        "calendar": [{"date": day} for day in dev.projection.dev_calendar],
        "raw_bars": bars,
        "corporate_actions": [
            {
                **{key: value for key, value in row.items() if key != "has_availability_evidence"},
                **({"availability_evidence": evidence_id} if row.get("has_availability_evidence") else {}),
            }
            for row in dev.tables["corporate_actions"]
        ],
        **({"dividend_facts": dev.tables["dividend_facts"]} if "dividend_facts" in dev.tables else {}),
        "derived": [
            {
                "date": row["date"], "symbol": row["symbol"], "value": row["close"],
                "available_at": row.get("close_available_at") or row["available_at"],
                "availability_evidence": dev.projection.dev_snapshot_id,
            }
            for row in bars if legacy_v1.valid_price(row.get("close"))
        ],
        **({"valuation_marks": dev.tables["valuation_marks"]} if "valuation_marks" in dev.tables else {}),
    }


def research_identity(decision, manifest, projection, policy, options, expected):
    """Check the same binding we publish, before starting either restricted replay."""
    binding = {
        "manifest": manifest.to_json(), "strategy": decision.identity.to_json(),
        "dev_snapshot_id": projection.dev_snapshot_id, "runtime_revision": policy.runtime_revision,
        "options": options,
    }
    if projection.quality_metadata.get("date_axis") == OBSERVED_AXIS:
        # Only a checked archival replay requests a pre-daily-feedback identity.
        execution = "observed-open-lot-v1" if expected is not None else OBSERVED_EXECUTION
        binding.update(execution=execution, valuation=OBSERVED_VALUATION)
    identity = digest(binding)
    if expected is not None and identity != expected:
        raise ValueError("Research identity differs from the original run; restore the original package and policy.")
    return identity


def discover_strategy(
    package: StrategyPackage, dev: ML4TResearchAdapter, policy: ValidationPolicy, *,
    expected_identity: str | None = None, runner: RestrictedRunner | None = None,
) -> dict:
    """Replay a sealed package through the same A-share adapter as Formal Validation."""
    runner = runner or RestrictedRunner()
    projection = dev.projection
    kind = projection.quality_metadata["data_kind"]
    if kind not in ("synthetic", "real"):
        raise ValueError("Invalid Development provenance")
    if projection.quality_metadata.get("date_axis") == OBSERVED_AXIS:
        return _discover_observed(package, dev, policy, kind, expected_identity, runner)
    if projection.quality_metadata.get("execution_evidence_version") != DEVELOPMENT_EXECUTION_EVIDENCE_V1:
        raise ValueError("Development projection lacks execution evidence; refresh the authorized data projection")
    manifest = package.manifest
    declared = {symbol for req in manifest.data_requirements for symbol in req.universe}
    symbols = {row["symbol"] for rows in dev.tables.values() for row in rows}
    pool = json_value(policy.stock_pool)
    lots = research_lot_sizes(pool, kind, manifest.market)
    if declared != set(lots) or symbols - declared or manifest.market != "cn_etf" or any(
        requirement.frequency not in ("1d", "daily") or requirement.price_basis != "unadjusted"
        for requirement in manifest.data_requirements
    ) or (
        isinstance(manifest.benchmark, str) and manifest.benchmark not in declared
    ) or manifest.execution_policy not in (legacy_v1.ACTUAL_OPEN_RULES, legacy_v1.ACTUAL_OPEN_LOT_RULES) or (
        (pool is not None or policy.trading_cost_policy is not None
         or isinstance(manifest.benchmark, MonthlyEqualWeightBenchmark))
        and manifest.execution_policy != legacy_v1.ACTUAL_OPEN_LOT_RULES
    ):
        raise ValueError("Discovery execution rules, benchmark and authorized universe do not match")
    if history_counts(package).keys() - {"bars", "status", "corporate_actions"}:
        raise ValueError("Unsupported Discovery history requirement")
    if len(projection.dev_calendar) < 2:
        raise ValueError("Discovery comparison needs at least two Development sessions")
    data = _execution_payload(dev)
    decision = PackageDecision(package, runner=runner)
    options = {
        "partition_name": "discovery", "data_kind": kind,
        "execution_rule_version": manifest.execution_policy,
        "valuation_policy_version": policy.valuation_policy_version,
        "decision_policy": decision_policy(package), "stock_pool": pool,
        "symbol_order": tuple(lots), "lot_sizes": lots,
        "schema_version": 3 if kind == "real" else None,
        "initial_cash": policy.initial_cash, "transaction_cost_bps": policy.transaction_cost_bps,
        "slippage_bps": policy.slippage_bps, "trading_cost_policy": json_value(policy.trading_cost_policy),
    }
    identity = research_identity(decision, manifest, projection, policy, options, expected_identity)
    history = authorized_history(
        package, projection.dev_calendar, dev, None, projection.dev_calendar[:-1],
        allow_cold_start=True,
    )
    with decision.replay() as worker:
        candidate, baseline = run_research_comparison(
            manifest.benchmark, worker, data, projection.dev_snapshot_id, projection.dev_slice_digest,
            history_by_session=history, options=options, allow_cold_start=True,
        )
    return {
        "scope": "development", "data_kind": kind,
        "dev_snapshot_id": projection.dev_snapshot_id,
        "research_identity": identity,
        "strategy_id": manifest.strategy_id, "scoring_sessions": list(projection.dev_calendar),
        "candidate_state": candidate.strategy_state, "candidate": candidate.receipt,
        "benchmark": baseline.receipt,
    }



def _discover_observed(package, dev, policy, kind, expected_identity, runner):
    projection, manifest = dev.projection, package.manifest
    quality = projection.quality_metadata
    symbols = tuple(quality["symbols"])
    declared = {symbol for req in manifest.data_requirements for symbol in req.universe}
    members = (manifest.benchmark,) if isinstance(manifest.benchmark, str) else manifest.benchmark.constituents
    if (
        set(symbols) != declared or set(members) - declared or manifest.market not in CN_MARKETS
        or manifest.execution_policy != legacy_v1.ACTUAL_OPEN_LOT_RULES
        or any(req.frequency not in ("1d", "daily") or req.price_basis != "unadjusted"
               for req in manifest.data_requirements)
        or policy.stock_pool is not None
        or policy.valuation_policy_version != legacy_v1.STRICT_CLOSE_VALUATION
        or quality.get("formal_validation_eligible") is not False
    ):
        raise ValueError("Observed Discovery needs the declared universe and built-in observed lot/mark policy")
    if len(projection.dev_calendar) < 2:
        raise ValueError("Observed Discovery needs at least two Development sessions")
    raw = dev.tables["bars"] + dev.tables.get("recovered_bars", [])
    bars = {(row["date"], row["symbol"]): row for row in raw}
    adjusted = {(row["date"], row["symbol"]): row["adjusted_close"] for row in dev.tables["adjusted_marks"]}
    adjusted_opens = {(row["date"], row["symbol"]): row["adjusted_open"] for row in dev.tables["adjusted_marks"]
                      if row.get("adjusted_open") is not None}
    if (
        len(bars) != len(raw) or len(adjusted) != len(dev.tables["adjusted_marks"])
        or any(symbol not in declared for _, symbol in bars) or adjusted.keys() - bars.keys()
        or not all(legacy_v1.valid_price(level) for level in adjusted.values())
        or not all(legacy_v1.valid_price(level) for level in adjusted_opens.values())
        or any(row.get("availability_basis") not in ("assumed_initial_settlement", "observed_at_collection")
               for row in bars.values())
    ):
        raise ValueError("Invalid observed market or adjustment rows")
    groups = (
        ObservedDecisionGroups(manifest.schedule_policy["observed_decision_groups"], symbols)
        if "observed_decision_groups" in manifest.schedule_policy else None
    )
    clock = observed_signal_clock(manifest.schedule_policy)
    if clock != quality.get("observed_signal_clock"):
        raise ValueError("Observed strategy clock differs from its Development projection; restore it or authorize sync --new-cycle")
    schedule = {**decision_policy(package), **clock}
    decision = PackageDecision(package, runner=runner, observed_sparse_bars=True)
    panel = ObservedPanel(projection.dev_calendar, symbols, bars, adjusted, adjusted_opens)
    options = observed_options(schedule, policy)
    identity = research_identity(decision, manifest, projection, policy, options, expected_identity)
    options["legacy"] = expected_identity is not None
    with decision.replay() as worker:
        candidate = run_observed(
            panel, decision=worker, benchmark=None, history_counts=history_counts(package),
            decision_groups=groups, **options,
        )
        baseline = run_observed(
            panel, decision=None, benchmark=manifest.benchmark, history_counts={}, **options,
        )
    a, b = (result["metrics"]["total_return"] for result in (candidate, baseline))
    for result in (candidate, baseline):
        result.update(scope="development", data_kind=kind, date_axis=OBSERVED_AXIS,
                      formal_validation_eligible=False)
    return {
        "scope": "development", "data_kind": kind, "date_axis": OBSERVED_AXIS,
        **({"freeze_inputs": {
            "runtime_revision": policy.runtime_revision, "parameters": package.normalized_parameters(),
            "transaction_cost_bps": policy.transaction_cost_bps,
        }} if expected_identity is None else {}),
        "formal_validation_eligible": False, "limits": list(quality["limits"]),
        "development_quality": json_value(quality["observed_gaps"]),
        "return_basis": "retrospective_backward_adjusted_holding_endpoint_difference",
        "execution_basis": "observed_open_proxy", "opening_eligibility": "unverified",
        "corporate_actions_basis": "factor_only_no_inferred_cash_or_entitlement",
        "dev_snapshot_id": projection.dev_snapshot_id,
        "research_identity": identity,
        "strategy_id": manifest.strategy_id, "scoring_sessions": list(projection.dev_calendar),
        "candidate_state": candidate["strategy_state"], "candidate": candidate, "benchmark": baseline,
        "comparison": {
            "relative_return": a - b if a is not None and b is not None else None,
            "rank_eligible": a is not None and b is not None,
        },
    }


def observed_options(schedule, policy):
    """Exact observed-account inputs shared by Discovery and operator freeze."""
    return {
        "initial_cash": policy.initial_cash, "transaction_cost_bps": policy.transaction_cost_bps,
        "slippage_bps": policy.slippage_bps, "trading_cost_policy": json_value(policy.trading_cost_policy),
        "schedule": schedule,
    }
