#!/usr/bin/env python3
"""Reproduce the 1/5/10 synthetic receipt overview render measurements."""

from __future__ import annotations

import argparse
import json
import platform
import time
import tracemalloc
from pathlib import Path

from prajnatrade.operator_html import render_overview_html
from prajnatrade.overview_report import assemble_overview

SESSION_COUNT = 250
SYMBOLS = ("511260", "518880", "513100", "513500", "159915")


def _synthetic_report(index: int) -> dict:
    release_id = f"{index + 1:064x}"
    dates = [f"2024-{(day // 28) + 1:02d}-{(day % 28) + 1:02d}" for day in range(SESSION_COUNT)]
    curve = [{"date": date, "nav": 100_000.0 + day * 12.5} for day, date in enumerate(dates)]
    baseline_curve = [{"date": date, "nav": 100_000.0 + day * 10.0} for day, date in enumerate(dates)]
    run = {
        "snapshot_id": "a" * 64,
        "partition_content_hash": "b" * 64,
        "start_date": dates[0],
        "end_date": dates[-1],
        "metrics": {
            "total_return": 0.03125,
            "ending_equity": 107_500.0,
            "max_drawdown": -0.025,
            "fees_paid": 125.0,
            "slippage_paid": 250.0,
            "sessions": SESSION_COUNT,
            "valued_sessions": SESSION_COUNT,
            "valuation_gaps": 0,
        },
        "equity_curve": curve,
        "baseline_comparison": {
            "baseline": {
                "start_date": dates[0],
                "end_date": dates[-1],
                "metrics": {
                    "total_return": 0.025,
                    "ending_equity": 106_000.0,
                    "max_drawdown": -0.02,
                    "fees_paid": 100.0,
                    "slippage_paid": 200.0,
                    "sessions": SESSION_COUNT,
                    "valued_sessions": SESSION_COUNT,
                    "valuation_gaps": 0,
                },
                "equity_curve": baseline_curve,
            }
        },
    }
    return {
        "scope": "synthetic",
        "release": {
            "release_id": release_id,
            "state": "paused",
            "enabled_signal_date": dates[0],
            "timeline": [],
        },
        "discovery": {"experiment_id": "c" * 64, "discovery": run},
        "execution": {
            "initial_cash": 100_000.0,
            "transaction_cost_bps": 5.0,
            "slippage_bps": 10.0,
            "execution_rules": {"version": "next-open-v1"},
        },
        "approval": {
            "reviewer": "synthetic reviewer",
            "reason": "synthetic measurement fixture",
            "observation": {"review_conditions": ["synthetic condition"]},
        },
        "shadow": {
            "committed_days": SESSION_COUNT,
            "last_committed_date": dates[-1],
            "orders": [],
            "days": [
                {
                    "date": date,
                    "result": {
                        "nav": curve[day]["nav"],
                        "cash": 50_000.0,
                        "signal": {
                            "execution_date": dates[min(day + 1, SESSION_COUNT - 1)],
                            "target_weights": {symbol: 0.1 for symbol in SYMBOLS},
                        },
                        "positions": {
                            symbol: {
                                "quantity": 100.0,
                                "close": 100.0,
                                "valuation_price": 100.0,
                                "valuation_basis": "close",
                                "market_value": 10_000.0,
                                "carry_forward": {},
                            }
                            for symbol in SYMBOLS
                        },
                    },
                }
                for day, date in enumerate(dates)
            ],
        },
    }


def measure(count: int, *, live: bool) -> dict:
    reports = [_synthetic_report(index) for index in range(count)]
    receipt_sizes = [
        len(json.dumps(report, sort_keys=True, allow_nan=False).encode("utf-8"))
        for report in reports
    ]
    if len(set(receipt_sizes)) != 1:
        raise RuntimeError("The synthetic report inputs must be the same size.")
    comparison = {
        "kind": "shadow_forward_comparison",
        "comparable": False,
        "reason": "MEASUREMENT_FIXTURE",
        "common_interval": {"start": None, "end": None, "sessions": 0},
        "per_version": {},
    }
    if live:
        tracemalloc.start()
        started = time.perf_counter()
    document = assemble_overview(reports, comparison)
    html = render_overview_html(document)
    encoded = json.dumps(document, sort_keys=True, allow_nan=False).encode("utf-8")
    result = {
        "inputs": count,
        "days_per_release": SESSION_COUNT,
        "receipt_bytes_each": receipt_sizes[0],
        "input_bytes_total": sum(receipt_sizes),
        "json_output_bytes": len(encoded),
        "html_output_bytes": len(html.encode("utf-8")),
    }
    if live:
        elapsed = time.perf_counter() - started
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        result.update(
            generation_seconds=round(elapsed, 6),
            peak_traced_memory_bytes=peak,
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--measure", action="store_true", help="record host-specific measurements")
    args = parser.parse_args()
    manifest_path = Path(__file__).resolve().parents[1] / "docs/acceptance/issue-97-overview-measurement.json"
    if args.measure and args.output.resolve() == manifest_path:
        parser.error("Live measurements must not overwrite the deterministic manifest.")
    result = {
        "schema_version": 1,
        "measurement": "synthetic multi-release overview assembly and HTML render",
        "conditions": {
            "clock": "time.perf_counter",
            "peak_memory": "tracemalloc peak for assembly, JSON encoding and HTML rendering",
            "inputs_prepared_before_timing": True,
            "input_shape": "250 committed synthetic sessions with five positions each and 250-point candidate/baseline Discovery curves per release",
            "command": "PYTHONPATH=src python scripts/measure_overview.py --output docs/acceptance/issue-97-overview-measurement.json",
        },
        "results": [measure(count, live=args.measure) for count in (1, 5, 10)],
    }
    if args.measure:
        result["conditions"].update(
            python=platform.python_version(),
            platform=platform.platform(),
            command="PYTHONPATH=src python scripts/measure_overview.py --measure --output overview-live.json",
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"status": "written", "output": str(args.output)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
