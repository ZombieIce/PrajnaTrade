"""The asset_class contract keeps pre-ETF-pool runtime identities."""

from prajnatrade import experiment, runtime_compat
from prajnatrade.lot_execution import ACTUAL_OPEN_LOT_RULES

# snapshot.py as it was before stock_pool gained asset_class (e3075ec).
PRE_ASSET_CLASS_SNAPSHOT = "f86ba283ad2a17aa3e4bb3250f01184cae300b56c760994ba483b1d1cc4c279a"


def test_pre_asset_class_campaign_identity_inputs_are_unchanged():
    rules = {"version": ACTUAL_OPEN_LOT_RULES, "stock_universe": {"custom": True}}
    assert experiment._runtime_components(None, execution_rules=rules)["snapshot.py"] == PRE_ASSET_CLASS_SNAPSHOT

def test_personal_history_source_revision_preserves_formal_runtime_only_for_exact_tuple():
    dependencies = dict(runtime_compat._PERSONAL_STOCK_RUNTIME)
    before = dict(runtime_compat._ETF_SHADOW_RUNTIME)
    for rules in ({"version": ACTUAL_OPEN_LOT_RULES},
                  {"version": ACTUAL_OPEN_LOT_RULES, "stock_universe": {"custom": True}}):
        assert runtime_compat.etf_runtime_dependencies(dependencies, rules) == (
            runtime_compat.etf_runtime_dependencies(before, rules)
        )
        # All guarded source edits must invalidate the compatible identity, not
        # merely the snapshot codec change that first exposed the regression.
        for name in dependencies:
            drift = {**dependencies, name: "0" * 64}
            assert runtime_compat.etf_runtime_dependencies(drift, rules) == drift
