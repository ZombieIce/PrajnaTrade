"""The asset_class contract keeps pre-ETF-pool runtime identities."""

from prajnatrade.experiment import _runtime_components
from prajnatrade.lot_execution import ACTUAL_OPEN_LOT_RULES

# snapshot.py as it was before stock_pool gained asset_class (e3075ec).
PRE_ASSET_CLASS_SNAPSHOT = "f86ba283ad2a17aa3e4bb3250f01184cae300b56c760994ba483b1d1cc4c279a"


def test_pre_asset_class_campaign_identity_inputs_are_unchanged():
    rules = {"version": ACTUAL_OPEN_LOT_RULES, "stock_universe": {"custom": True}}
    assert _runtime_components(None, execution_rules=rules)["snapshot.py"] == PRE_ASSET_CLASS_SNAPSHOT
