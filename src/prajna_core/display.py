"""V2 CLI vocabulary. Never include display metadata in evidence or identities."""

import json


def daily_display(report: dict) -> dict:
    """Label the existing wire terms without translating keys or opening any data."""
    return {
        **report,
        "display_labels": {
            "development": "Discovery 数据",
            "trailing": "Validation 数据",
            "strategy_code": "策略代码",
        },
    }


def daily_report_json(report: dict) -> str:
    """Human-facing CLI report, not the canonical wire format used for hashes."""
    return json.dumps(daily_display(report), ensure_ascii=False, sort_keys=True, allow_nan=False)
