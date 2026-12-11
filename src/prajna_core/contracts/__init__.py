"""Shared schemas and validation types."""

from .data import DataRequirement, DataSnapshot, DateRange, DevDataProjection, SplitDescriptor
from .decision import (
    DecisionContext,
    DecisionIntent,
    DecisionStateReducer,
    DecisionTransition,
    DecisionTransitionEvent,
    DecisionTransitionState,
    StrategyDecisionContract,
    TargetAllocationIntent,
    decide_json,
)
from .release import ReleaseLifecycleEvent, StrategyRelease
from .shadow import (
    PendingOrder,
    ShadowAlert,
    ShadowFill,
    ShadowPosition,
    ShadowResult,
    ShadowStatusEvidence,
)
from .strategy import (
    CandidateDigest,
    MonthlyEqualWeightBenchmark,
    StrategyCodeIdentity,
    StrategyManifest,
)
from .validation import ValidationReceipt

__all__ = [
    "CandidateDigest",
    "DataRequirement",
    "DataSnapshot",
    "DateRange",
    "DecisionContext",
    "DecisionIntent",
    "DecisionStateReducer",
    "DecisionTransition",
    "DecisionTransitionEvent",
    "DecisionTransitionState",
    "DevDataProjection",
    "MonthlyEqualWeightBenchmark",
    "PendingOrder",
    "ReleaseLifecycleEvent",
    "ShadowAlert",
    "ShadowFill",
    "ShadowPosition",
    "ShadowResult",
    "ShadowStatusEvidence",
    "SplitDescriptor",
    "StrategyCodeIdentity",
    "StrategyDecisionContract",
    "StrategyManifest",
    "StrategyRelease",
    "TargetAllocationIntent",
    "ValidationReceipt",
    "decide_json",
]
