"""Daily raw price and volume indicators for the synthetic planner."""

from prajna_core.factor.builtin import CLOSE_FIELDS, asset_expression


def market_definitions():
    definitions = {}
    for prefix, price in CLOSE_FIELDS:
        daily = f"{price} / lag({price}, 1) - 1"
        definitions[prefix + "volatility"] = asset_expression(
            "volatility", f"rolling_std({daily}, days)", 20, fields=(price,)
        )
        volume = prefix + "volume"
        weighted = f"rolling_sum(({daily}) * {volume}, days) / rolling_sum({volume}, days)"
        definitions[prefix + "price_volume"] = asset_expression(
            "price_volume", weighted, 20, fields=(price, volume)
        )
    return definitions
