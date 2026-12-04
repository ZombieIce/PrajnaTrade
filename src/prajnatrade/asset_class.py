"""Asset class scope of a frozen stock_pool, kept outside the hashed Snapshot codec."""

import re

MAIN_BOARD = "cn_a_share_main_board"
ETF = "cn_etf"
ASSET_CLASSES = (MAIN_BOARD, ETF)
_ETF_CODES = {"SSE": r"51\d{4}|56\d{4}|588\d{3}", "SZSE": r"15[89]\d{3}"}
_ETF_PREFIXES = "SSE 51xxxx/56xxxx/588xxx and SZSE 158xxx/159xxx"


def asset_class(stock_pool: dict) -> str:
    """The declared asset class; pools that omit it are main-board A-share pools."""
    return stock_pool.get("asset_class", MAIN_BOARD)


def is_etf_code(exchange: str, symbol: str) -> bool:
    pattern = _ETF_CODES.get(exchange)
    return pattern is not None and re.fullmatch(pattern, symbol) is not None


def check_asset_class(stock_pool: dict) -> None:
    """Reject unknown classes, ETF/stock mixtures and out-of-scope ETF codes."""
    declared = asset_class(stock_pool)
    if declared not in ASSET_CLASSES:
        raise ValueError(f"Unsupported stock_pool asset_class {declared!r}.")
    etf_pool = declared == ETF
    if etf_pool and "dividend_tax_policy" in stock_pool:
        raise ValueError("A cn_etf stock_pool has no A-share holding-period dividend tax policy.")
    for security in stock_pool["securities"]:
        symbol, exchange = security["symbol"], security["exchange"]
        is_etf = is_etf_code(exchange, symbol)
        if etf_pool and not is_etf:
            other_exchange = "SZSE" if exchange == "SSE" else "SSE"
            if is_etf_code(other_exchange, symbol):
                raise ValueError(f"{symbol} is not a {exchange} ETF code; expected {_ETF_PREFIXES}.")
            if re.fullmatch(r"60[0135]\d{3}|00[0-3]\d{3}", symbol):
                raise ValueError(f"A cn_etf stock_pool rejects stock {symbol}: mixed ETF and stock pools are unsupported.")
            raise ValueError(f"{symbol} is outside the supported ETF scope: {_ETF_PREFIXES}.")
        if not etf_pool and (is_etf or is_etf_code("SZSE" if exchange == "SSE" else "SSE", symbol)):
            raise ValueError(
                f"{symbol} is an ETF code in a main-board stock_pool: mixed ETF and stock pools are unsupported."
            )
