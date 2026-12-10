"""The sole V2 bridge to public V1 capabilities."""

import json
import tempfile
from pathlib import Path

from prajnatrade.asset_class import asset_class as asset_class
from prajnatrade.data_replay import Evidence as Evidence
from prajnatrade.data_replay import evidence_instant as evidence_instant
from prajnatrade.decision_window import AFTER_CLOSE_COMMON_POLICY as AFTER_CLOSE_COMMON_POLICY
from prajnatrade.decision_window import decision_cutoff as decision_cutoff
from prajnatrade.decision_window import normalize_decision_policy as normalize_decision_policy
from prajnatrade.decision_window import scheduled_monthly_session as scheduled_monthly_session
from prajnatrade.etf_acquisition import extract_sina_etf_events as extract_sina_etf_events
from prajnatrade.etf_acquisition import parse_sina_adjust_js as parse_sina_adjust_js
from prajnatrade.etf_acquisition import parse_tdx_daily_package as parse_tdx_daily_package
from prajnatrade.local_data import ProviderBuildWriter as ProviderBuildWriter
from prajnatrade.local_data import export_shadow_feed as export_shadow_feed
from prajnatrade.local_data import export_snapshot as export_snapshot
from prajnatrade.local_data import provider_build_writer as provider_build_writer
from prajnatrade.local_data import rebuild_provider_archive as rebuild_provider_archive
from prajnatrade.local_data import verify as verify
from prajnatrade.lot_execution import normalize_trading_cost_policy as normalize_trading_cost_policy
from prajnatrade.market_provider import TDX_DAILY as TDX_DAILY
from prajnatrade.market_provider import TENCENT as TENCENT
from prajnatrade.market_provider import TENCENT_HOSTS as TENCENT_HOSTS
from prajnatrade.market_provider import ProviderHTTPError as ProviderHTTPError
from prajnatrade.market_provider import decode_market_response as decode_market_response
from prajnatrade.market_provider import fetch_provider_response as fetch_provider_response
from prajnatrade.market_provider import stock_code as stock_code
from prajnatrade.market_replay import confirmed_sessions as confirmed_sessions
from prajnatrade.snapshot import stock_pool_lots as stock_pool_lots
from prajnatrade.snapshot_baseline import run_partition_strategy as run_partition_strategy
from prajnatrade.trading_status import ACTUAL_OPEN_LOT_RULES as ACTUAL_OPEN_LOT_RULES
from prajnatrade.trading_status import ACTUAL_OPEN_RULES as ACTUAL_OPEN_RULES
from prajnatrade.trading_status import (
    CARRY_FORWARD_SUSPENDED_VALUATION as CARRY_FORWARD_SUSPENDED_VALUATION,
)
from prajnatrade.trading_status import ETF_SYMBOLS as ETF_SYMBOLS
from prajnatrade.trading_status import STRICT_CLOSE_VALUATION as STRICT_CLOSE_VALUATION
from prajnatrade.valuation import classify_no_trade_for_valuation as classify_no_trade_for_valuation
from prajnatrade.valuation import instant_by as instant_by
from prajnatrade.valuation import valid_price as valid_price


def read_full_build(data_root: Path, build_id: str) -> tuple[dict, dict]:
    """Verify a pinned Build and export the complete interval, never seal/split it."""
    with tempfile.TemporaryDirectory(prefix="prajna-full-build-") as directory:
        path = Path(directory) / "snapshot.json"
        receipt = export_snapshot(data_root, path, build_id=build_id)
        return receipt, json.loads(path.read_bytes())
