"""Field definitions, not evidence that any provider delivers a field."""

from dataclasses import dataclass

from prajna_core.contracts.schema import JsonContract

PACKAGES = {"daily": "日频基础", "universe": "市值与股票池", "financial": "财务与估值", "etf": "ETF"}
ACTION_BASES = ("raw", "total_return", "pit_adjusted", "retrospective")
PURPOSES = ("decision", "review", "valuation", "label")
_RETROSPECTIVE = ("review", "valuation", "label")


@dataclass(frozen=True)
class Field(JsonContract):
    package: str
    unit: str
    uses: tuple[str, ...] = PURPOSES
    kind: str = "raw"
    reserved_reason: str | None = None


def _reserved(package: str, unit: str, reason: str) -> Field:
    return Field(package, unit, (), reserved_reason=reason)


FIELDS = {
    "calendar": Field("daily", "open_flag"),
    "security": Field("daily", "symbol"),
    **{name: Field("daily", "CNY/share") for name in ("open", "high", "low", "close", "previous_close")},
    "volume": Field("daily", "shares"),
    "amount": Field("daily", "CNY"),
    "turnover": Field("daily", "ratio"),
    "st": Field("daily", "flag"),
    "delisting_period": Field("daily", "flag"),
    "suspended": Field("daily", "flag"),
    "dividend": Field("daily", "CNY/share", _RETROSPECTIVE),
    "bonus_ratio": Field("daily", "ratio", _RETROSPECTIVE),
    "split_ratio": Field("daily", "ratio", _RETROSPECTIVE),
    "adjusted_close": Field("daily", "CNY/share", _RETROSPECTIVE, "derived"),
    "pit_adjusted_close": _reserved("daily", "CNY/share", "unverified_adjustment_timing"),
    "total_return_history": _reserved("daily", "ratio", "unverified_distribution_and_conversion_history"),
    "bonus_transfer_history": _reserved("daily", "ratio", "unverified_share_event_history"),
    "etf_conversion_history": _reserved("etf", "ratio", "unverified_conversion_history"),
    "etf_dividend_history": _reserved("etf", "CNY/unit", "unverified_distribution_history"),
    "rights_issue": _reserved("daily", "ratio", "incomplete_rights_history"),
    "total_shares": Field("universe", "shares"),
    "total_market_cap": Field("universe", "CNY", kind="derived"),
    "circulating_a_shares": Field("universe", "shares"),
    "free_float_shares": _reserved("universe", "shares", "unverified_free_float_definition"),
    "industry": Field("universe", "classification"),
    "index_members": Field("universe", "index_codes"),
    "index_weights": _reserved("universe", "ratio", "unverified_rebalance_timing"),
    **{name: Field("financial", "CNY", _RETROSPECTIVE) for name in (
        "total_assets", "revenue", "net_profit", "attributable_net_profit", "attributable_equity", "operating_cash_flow",
    )},
    **{name: Field("financial", "multiple", _RETROSPECTIVE) for name in ("pe", "pb", "ps")},
    "financial_revision_chain": _reserved("financial", "versions", "incomplete_filing_history"),
    **{f"etf_{name}": Field("etf", "CNY/unit") for name in ("open", "high", "low", "close", "previous_close")},
    "etf_volume": Field("etf", "units"),
    "etf_amount": Field("etf", "CNY"),
    "etf_nav": Field("etf", "CNY/unit", _RETROSPECTIVE),
    "etf_shares": _reserved("etf", "units", "unverified_historical_units"),
    "etf_size": _reserved("etf", "CNY", "unverified_historical_assets"),
    "etf_tracking_index": _reserved("etf", "index_code", "unverified_tracking_history"),
}


def catalog(names: list[str] | None, package: str | None) -> dict:
    selected = {key: f.to_json() for key, f in FIELDS.items()
                if (not package or f.package == package) and (not names or key in names)}
    if names and len(selected) != len(names):
        raise ValueError("Expected distinct fields within the selected package")
    return {
        "status": "planned", "scope": "field_catalog", "packages": PACKAGES,
        "fields": selected,
    }
