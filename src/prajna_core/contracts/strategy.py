"""Strategy Package declarations and deterministic pre-validation identities."""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import Literal

from .data import CN_MARKETS, DataRequirement, DataSnapshot, validate_market
from .schema import FrozenJson, JsonContract, digest, frozen_object, sha256_text, text

type ExecutionPolicy = Literal["actual-open-v1", "actual-open-lot-v1", "fractional"]


@dataclass(frozen=True, slots=True, kw_only=True)
class MonthlyEqualWeightBenchmark(JsonContract):
    """A fixed v1 ruleset over canonical, unordered ETF membership."""

    constituents: Sequence[str]
    kind: Literal["monthly-equal-weight-v1"] = "monthly-equal-weight-v1"
    schedule_version: Literal["first-session-close-v1"] = "first-session-close-v1"
    execution_version: Literal["actual-open-lot-v1"] = "actual-open-lot-v1"
    pending_version: Literal["frozen-target-next-open-v1"] = "frozen-target-next-open-v1"
    dividend_cash_version: Literal["confirmed-credit-next-cycle-v1"] = "confirmed-credit-next-cycle-v1"
    cost_basis: Literal["shared-with-candidate-v1"] = "shared-with-candidate-v1"

    def __post_init__(self) -> None:
        if (
            self.kind != "monthly-equal-weight-v1"
            or self.schedule_version != "first-session-close-v1"
            or self.execution_version != "actual-open-lot-v1"
            or self.pending_version != "frozen-target-next-open-v1"
            or self.dividend_cash_version != "confirmed-credit-next-cycle-v1"
            or self.cost_basis != "shared-with-candidate-v1"
        ):
            raise ValueError("Unsupported benchmark kind or rule version")
        if not isinstance(self.constituents, Sequence) or isinstance(self.constituents, (str, bytes)):
            raise ValueError("Benchmark constituents must be a sequence of symbols")
        members = tuple(text(symbol, "benchmark constituent") for symbol in self.constituents)
        if len(members) < 2 or len(members) != len(set(members)):
            raise ValueError("A monthly benchmark requires at least two unique constituents")
        object.__setattr__(self, "constituents", tuple(sorted(members)))

    @classmethod
    def from_json(cls, value: Mapping[str, object]) -> "MonthlyEqualWeightBenchmark":
        """Require an explicit kind on the wire; never infer a mode from malformed input."""
        if "kind" not in value:
            raise ValueError("A benchmark object requires a kind")
        try:
            return cls(**value)
        except TypeError:
            raise ValueError("Invalid benchmark fields") from None


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyManifest(JsonContract):
    strategy_id: str
    market: str
    data_requirements: Sequence[DataRequirement]
    warmup_sessions: int
    history_requirements: Mapping[str, int]
    benchmark: str | MonthlyEqualWeightBenchmark
    plugin_entrypoint: str
    parameter_schema: Mapping[str, FrozenJson]
    execution_policy: ExecutionPolicy
    schedule_policy: Mapping[str, FrozenJson]

    def __post_init__(self) -> None:
        text(self.strategy_id, "strategy_id")
        validate_market(self.market)
        target, sep, attribute = text(self.plugin_entrypoint, "plugin_entrypoint").rpartition(":")
        if not sep or not target.strip() or ":" in target or not attribute.isidentifier():
            raise ValueError("plugin_entrypoint must use <file_or_module>:<attribute>")
        if (
            not isinstance(self.data_requirements, Sequence)
            or not self.data_requirements
            or any(
                not isinstance(requirement, DataRequirement) or requirement.market != self.market
                for requirement in self.data_requirements
            )
        ):
            raise ValueError("data_requirements must contain requirements for the same market")
        object.__setattr__(self, "data_requirements", tuple(self.data_requirements))
        benchmark = self.benchmark
        if isinstance(benchmark, MonthlyEqualWeightBenchmark):
            declared = {symbol for requirement in self.data_requirements for symbol in requirement.universe}
            if not set(benchmark.constituents) <= declared:
                raise ValueError("Benchmark constituents must be declared in the Strategy Package")
            if (
                self.market != "cn_etf" or self.execution_policy != benchmark.execution_version
                or any(requirement.frequency not in ("1d", "daily") or requirement.price_basis != "unadjusted"
                       for requirement in self.data_requirements)
            ):
                raise ValueError("Monthly benchmarks require daily unadjusted ETF data and whole-lot execution")
        else:
            text(benchmark, "benchmark")
        if type(self.warmup_sessions) is not int or self.warmup_sessions < 0:
            raise ValueError("warmup_sessions must be a nonnegative integer")
        if not isinstance(self.history_requirements, Mapping) or any(
            not isinstance(name, str) or not name.strip() or type(count) is not int or count < 1
            for name, count in self.history_requirements.items()
        ):
            raise ValueError("history_requirements must map names to positive session counts")
        object.__setattr__(self, "history_requirements", MappingProxyType(dict(self.history_requirements)))
        if self.execution_policy not in ("actual-open-v1", "actual-open-lot-v1", "fractional"):
            raise ValueError("Unsupported execution_policy")
        if self.execution_policy == "actual-open-lot-v1" and self.market not in CN_MARKETS:
            raise ValueError("Whole-lot execution is allowed only for supported CN markets")
        schema = frozen_object(self.parameter_schema, "parameter_schema")
        schedule = frozen_object(self.schedule_policy, "schedule_policy")
        if "monthly_decision_session" in schedule:
            index = schedule["monthly_decision_session"]
            if type(index) is not int or index < 1:
                raise ValueError("monthly_decision_session must be a positive integer")
        object.__setattr__(self, "parameter_schema", schema)
        object.__setattr__(self, "schedule_policy", schedule)


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyCodeIdentity(JsonContract):
    plugin_id: str
    dependencies_hash: str
    parameter_digest: str

    def __post_init__(self) -> None:
        text(self.plugin_id, "plugin_id")
        sha256_text(self.dependencies_hash, "dependencies_hash")
        sha256_text(self.parameter_digest, "parameter_digest")

    @classmethod
    def from_sources(
        cls, plugin_id: str, sources: Mapping[str, bytes], normalized_params: Mapping[str, FrozenJson]
    ) -> "StrategyCodeIdentity":
        """Hash a caller-supplied static import closure and already normalized parameters."""
        if not isinstance(sources, Mapping) or not sources:
            raise ValueError("sources must map package-relative filenames to bytes")
        files = {}
        for name, content in sources.items():
            path = PurePosixPath(text(name, "source path"))
            if path.is_absolute() or not path.parts or ".." in path.parts or path.as_posix() != name:
                raise ValueError("source paths must be normalized and package-relative")
            if type(content) is not bytes:
                raise ValueError("source contents must be bytes")
            files[name] = hashlib.sha256(content).hexdigest()
        return cls(
            plugin_id=plugin_id,
            dependencies_hash=digest(files),
            parameter_digest=digest(frozen_object(normalized_params, "normalized_params")),
        )

    @property
    def identity(self) -> str:
        return digest(self)


@dataclass(frozen=True, slots=True, kw_only=True)
class CandidateDigest(JsonContract):
    strategy_code_identity: StrategyCodeIdentity
    runtime_identity: Mapping[str, FrozenJson]
    execution_rules: Mapping[str, FrozenJson]
    valuation_rules: Mapping[str, FrozenJson]
    cost_rules: Mapping[str, FrozenJson]
    data_snapshot: DataSnapshot
    split_identity: str
    identity: str = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.strategy_code_identity, StrategyCodeIdentity):
            raise ValueError("strategy_code_identity must be a StrategyCodeIdentity")
        if not isinstance(self.data_snapshot, DataSnapshot):
            raise ValueError("data_snapshot must be a DataSnapshot")
        if self.split_identity != self.data_snapshot.split_identity:
            raise ValueError("split_identity must match the trusted snapshot")
        for name in ("runtime_identity", "execution_rules", "valuation_rules", "cost_rules"):
            object.__setattr__(self, name, frozen_object(getattr(self, name), name))
        if not self.runtime_identity:
            raise ValueError("runtime_identity must identify the runtime")
        object.__setattr__(self, "identity", digest(frozen_object(self._payload(), "candidate")))

    def _payload(self) -> dict[str, object]:
        return {
            "strategy_code_identity": self.strategy_code_identity.to_json(),
            "runtime_identity": self.runtime_identity,
            "execution_rules": self.execution_rules,
            "valuation_rules": self.valuation_rules,
            "cost_rules": self.cost_rules,
            "data_snapshot": self.data_snapshot.to_json(),
            "split_identity": self.split_identity,
        }
