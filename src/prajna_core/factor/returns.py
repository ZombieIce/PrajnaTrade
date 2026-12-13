"""Close-to-close price changes, not dividend-inclusive total returns."""

from prajna_core.factor.builtin import CLOSE_FIELDS, asset_expression


def return_definitions():
    definitions = {}
    for prefix, price in CLOSE_FIELDS:
        change = f"{price} / lag({price}, days) - 1"
        for family, days in (("returns", 1), ("momentum", 20), ("reversal", 5)):
            formula = f"-({change})" if family == "reversal" else change
            definitions[prefix + family] = asset_expression(family, formula, days, fields=(price,))
    return definitions
