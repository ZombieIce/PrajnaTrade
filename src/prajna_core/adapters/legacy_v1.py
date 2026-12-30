"""The sole V2 bridge to public V1 capabilities."""

import json
import tempfile
from pathlib import Path

from prajnatrade.asset_class import asset_class as asset_class
from prajnatrade.data_replay import ACTION_KINDS as ACTION_KINDS
from prajnatrade.data_replay import EVIDENCE_KINDS as EVIDENCE_KINDS
from prajnatrade.data_replay import Evidence as Evidence
from prajnatrade.data_replay import derive_stock_series as derive_stock_series
from prajnatrade.data_replay import dividend_gaps as dividend_gaps
from prajnatrade.data_replay import evidence_instant as evidence_instant
from prajnatrade.data_replay import normalize_dividends as normalize_dividends
from prajnatrade.data_replay import normalize_shares as normalize_shares
from prajnatrade.data_replay import replay as replay
from prajnatrade.decision_window import AFTER_CLOSE_COMMON_POLICY as AFTER_CLOSE_COMMON_POLICY
from prajnatrade.decision_window import decision_cutoff as decision_cutoff
from prajnatrade.decision_window import normalize_decision_policy as normalize_decision_policy
from prajnatrade.decision_window import scheduled_monthly_session as scheduled_monthly_session
from prajnatrade.dividend_facts import for_decision as for_decision
from prajnatrade.etf_acquisition import CN_TZ as CN_TZ
from prajnatrade.etf_acquisition import FINALIZATION as FINALIZATION
from prajnatrade.etf_acquisition import build_szse_trading_status as build_szse_trading_status
from prajnatrade.etf_acquisition import extract_pdf_text as extract_pdf_text
from prajnatrade.etf_acquisition import extract_sina_etf_events as extract_sina_etf_events
from prajnatrade.etf_acquisition import is_etf_dividend_title as is_etf_dividend_title
from prajnatrade.etf_acquisition import is_etf_halt_title as is_etf_halt_title
from prajnatrade.etf_acquisition import (
    is_etf_share_adjustment_title as is_etf_share_adjustment_title,
)
from prajnatrade.etf_acquisition import latest_settled_day as latest_settled_day
from prajnatrade.etf_acquisition import parse_etf_dividend_pdf as parse_etf_dividend_pdf
from prajnatrade.etf_acquisition import (
    parse_etf_share_adjustment_pdf as parse_etf_share_adjustment_pdf,
)
from prajnatrade.etf_acquisition import parse_sina_adjust_js as parse_sina_adjust_js
from prajnatrade.etf_acquisition import parse_sse_halt_pdf as parse_sse_halt_pdf
from prajnatrade.etf_acquisition import parse_tdx_daily_package as parse_tdx_daily_package
from prajnatrade.local_data import archive_acquisition as archive_acquisition
from prajnatrade.local_data import archive_raw as archive_raw
from prajnatrade.local_data import archived_evidence as archived_evidence
from prajnatrade.local_data import build_identity as build_identity
from prajnatrade.local_data import build_path as build_path
from prajnatrade.local_data import checked_bytes as checked_bytes
from prajnatrade.local_data import content_evidence as content_evidence
from prajnatrade.local_data import evidence_id as evidence_id
from prajnatrade.local_data import export_shadow_feed as export_shadow_feed
from prajnatrade.local_data import export_snapshot as export_snapshot
from prajnatrade.local_data import publish_build as publish_build
from prajnatrade.local_data import raw_archive_path as raw_archive_path
from prajnatrade.local_data import read_evidence_inputs as read_evidence_inputs
from prajnatrade.local_data import store_root as store_root
from prajnatrade.local_data import verify as verify
from prajnatrade.local_data import writer_lock as writer_lock
from prajnatrade.lot_execution import StockLots as StockLots
from prajnatrade.lot_execution import match_open_lot_day as match_open_lot_day
from prajnatrade.lot_execution import normalize_trading_cost_policy as normalize_trading_cost_policy
from prajnatrade.market_provider import EXCHANGE_RECORDS as EXCHANGE_RECORDS
from prajnatrade.market_provider import MARKET_EVIDENCE_KINDS as MARKET_EVIDENCE_KINDS
from prajnatrade.market_provider import SZSE_MONTH as SZSE_MONTH
from prajnatrade.market_provider import TDX_DAILY as TDX_DAILY
from prajnatrade.market_provider import TENCENT as TENCENT
from prajnatrade.market_provider import TENCENT_HOSTS as TENCENT_HOSTS
from prajnatrade.market_provider import ProviderHTTPError as ProviderHTTPError
from prajnatrade.market_provider import decode_market_response as decode_market_response
from prajnatrade.market_provider import fetch_provider_response as fetch_provider_response
from prajnatrade.market_provider import provider_test_url as provider_test_url
from prajnatrade.market_provider import stock_code as stock_code
from prajnatrade.market_replay import confirmed_sessions as confirmed_sessions
from prajnatrade.market_replay import normalize_provider_market as normalize_provider_market
from prajnatrade.report_io import write_text_atomic as write_text_atomic
from prajnatrade.snapshot import stock_pool_lots as stock_pool_lots
from prajnatrade.snapshot_baseline import is_executable_open as is_executable_open
from prajnatrade.snapshot_baseline import run_partition_strategy as run_partition_strategy
from prajnatrade.stock_dividends import ISSUER_ANNOUNCEMENT as ISSUER_ANNOUNCEMENT
from prajnatrade.stock_dividends import VENDOR as VENDOR
from prajnatrade.stock_dividends import dividend_cutoff as dividend_cutoff
from prajnatrade.stock_dividends import settle_stock_dividends as settle_stock_dividends
from prajnatrade.strategies import momentum_strategy as momentum_strategy
from prajnatrade.strategies import trend_filter_strategy as trend_filter_strategy
from prajnatrade.trading_status import ACTUAL_OPEN_LOT_RULES as ACTUAL_OPEN_LOT_RULES
from prajnatrade.trading_status import ACTUAL_OPEN_RULES as ACTUAL_OPEN_RULES
from prajnatrade.trading_status import (
    CARRY_FORWARD_SUSPENDED_VALUATION as CARRY_FORWARD_SUSPENDED_VALUATION,
)
from prajnatrade.trading_status import ETF_SYMBOLS as ETF_SYMBOLS
from prajnatrade.trading_status import STRICT_CLOSE_VALUATION as STRICT_CLOSE_VALUATION
from prajnatrade.valuation import CarryState as CarryState
from prajnatrade.valuation import classify_no_trade_for_valuation as classify_no_trade_for_valuation
from prajnatrade.valuation import close_available as close_available
from prajnatrade.valuation import instant_by as instant_by
from prajnatrade.valuation import valid_price as valid_price
from prajnatrade.valuation import value_carry_forward_session as value_carry_forward_session


def read_full_build(data_root: Path, build_id: str) -> tuple[dict, dict]:
    """Verify a pinned Build and export the complete interval, never seal/split it."""
    with tempfile.TemporaryDirectory(prefix="prajna-full-build-") as directory:
        path = Path(directory) / "snapshot.json"
        receipt = export_snapshot(data_root, path, build_id=build_id)
        return receipt, json.loads(path.read_bytes())
