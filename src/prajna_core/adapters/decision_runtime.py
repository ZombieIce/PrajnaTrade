"""The common decision seam; external strategy packages stay in the restricted runner."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from prajna_core.contracts import (
    DecisionContext,
    DecisionIntent,
    DecisionTransitionState,
    StrategyCodeIdentity,
    TargetAllocationIntent,
)
from prajna_core.contracts.schema import (
    FrozenJson,
    JsonValue,
    freeze_json,
    frozen_object,
    json_value,
)
from prajna_core.registry import RestrictedRunner, StrategyPackage

type AuthorizedHistory = Mapping[str, Sequence[Mapping[str, FrozenJson]]]
type DailyHistory = Mapping[str, AuthorizedHistory]
type Decision = tuple[DecisionIntent, JsonValue]


class RuntimeDecision(Protocol):
    def __call__(
        self, context: DecisionContext, strategy_state: JsonValue, /, *,
        history: AuthorizedHistory | None = None,
    ) -> Decision: ...


class PackageDecision:
    """Bind immutable package bytes and parameters to one restricted decision function."""

    def __init__(
        self, package: StrategyPackage, parameters: Mapping[str, FrozenJson] | None = None, *,
        expected_identity: StrategyCodeIdentity | None = None,
        runner: RestrictedRunner | None = None,
        observed_sparse_bars: bool = False,
    ):
        self._package = package
        self._parameters = frozen_object(package.normalized_parameters(parameters), "parameters")
        self._identity = package.identity(self._parameters)
        if expected_identity is not None and expected_identity != self._identity:
            raise ValueError("StrategyCodeIdentity changed; prior approval cannot be reused")
        self._runner = runner if runner is not None else RestrictedRunner()
        self._observed_sparse_bars = observed_sparse_bars

    def replay(self):
        """Bind one independently owned worker to this exact package and parameter set."""
        return self._runner.replay(
            self._package, self._parameters, expected_identity=self._identity,
            observed_sparse_bars=self._observed_sparse_bars,
        )

    @property
    def identity(self) -> StrategyCodeIdentity:
        return self._identity

    def __call__(
        self, context: DecisionContext, strategy_state: JsonValue, /, *,
        history: AuthorizedHistory | None = None,
    ) -> Decision:
        return self._runner.decide(
            self._package, context, strategy_state, self._parameters,
            history=history, expected_identity=self._identity,
            **({"observed_sparse_bars": True} if self._observed_sparse_bars else {}),
        )


class DecisionRuntime:
    """Invoke a bound decision without letting the adapter mutate plugin state."""

    def __init__(self, decision: RuntimeDecision):
        self._decision = decision

    def decide(
        self, context: DecisionContext, strategy_state: JsonValue, *,
        history: AuthorizedHistory | None = None,
    ) -> Decision:
        intent, state = self._decision(context, json_value(freeze_json(strategy_state)), history=history)
        if not isinstance(intent, TargetAllocationIntent):
            raise ValueError("Strategy must return a DecisionIntent")
        return intent, json_value(freeze_json(state))


@dataclass(frozen=True, slots=True)
class RuntimeReplay:
    decisions: dict[str, Decision]
    strategy_state: JsonValue
    platform_state: DecisionTransitionState
    receipt: dict[str, JsonValue]
