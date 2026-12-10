"""Pure synthetic StrategyDecisionContract implementation."""

from prajna_core.contracts import TargetAllocationIntent

from .helpers import allocation


def normalize_plugin_parameters(parameters):
    return parameters


def decide(context, strategy_state, params):
    return TargetAllocationIntent(weights=allocation(params["cash_weight"])), strategy_state
