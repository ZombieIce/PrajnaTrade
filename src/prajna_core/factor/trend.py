"""Raw close-based trend, breakout and downside risk declarations."""

from prajna_core.factor.builtin import CLOSE_FIELDS, asset_expression


def trend_definitions():
    definitions = {}
    for prefix, price in CLOSE_FIELDS:
        # A flat decimal window must not acquire a tiny trend after averaging.
        flat = f"rolling_min({price}, days) == rolling_max({price}, days)"
        mean = f"where({flat}, {price}, rolling_mean({price}, days))"
        prior_high = f"rolling_max(lag({price}, 1), days)"
        daily = f"{price} / lag({price}, 1) - 1"
        downside = f"rolling_rms(where({daily} < 0, {daily}, 0), days)"
        definitions[prefix + "trend"] = asset_expression(
            "trend", f"{price} / {mean} - 1", 20, fields=(price,)
        )
        definitions[prefix + "breakout"] = asset_expression(
            "breakout", f"{price} > {prior_high}", 20, fields=(price,), flag=True
        )
        definitions[prefix + "downside_risk"] = asset_expression(
            "risk", downside, 20, fields=(price,)
        )
    return definitions
