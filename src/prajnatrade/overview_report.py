"""Read-only, multi-release operator overview."""

import json
from pathlib import Path
from typing import Any

from prajnatrade import discovery_compare, operator_report, shadow
from prajnatrade.report_io import write_text_atomic


def compare_discovery(reports: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare selected candidate records only when their frozen basis matches."""
    return discovery_compare.compare_discovery(reports)


def assemble_overview(
    reports: list[dict[str, Any]], shadow_comparison: dict[str, Any]
) -> dict[str, Any]:
    """Assemble deterministic overview data from independently verified reports."""
    ordered = sorted(reports, key=lambda report: report["release"]["release_id"])
    return {
        "schema_version": 1,
        "kind": "operator_multi_release_overview",
        "scope": sorted({report.get("scope", "unknown") for report in ordered}),
        "release_ids": [report["release"]["release_id"] for report in ordered],
        "discovery_comparisons": compare_discovery(ordered),
        "shadow_comparison": shadow_comparison,
        "releases": ordered,
    }


def _shadow_coverage(report: dict[str, Any]) -> dict[str, Any]:
    details = report.get("overview_shadow", report["shadow"])
    days = details.get("days", [])
    return {
        "sessions": len(days),
        "first_committed_date": days[0]["date"] if days else None,
        "last_committed_date": days[-1]["date"] if days else None,
        "progress": details.get("progress"),
    }


def _html_shadow_annotations(histories: dict[str, shadow.LedgerHistory]) -> dict[str, dict[str, str]]:
    """Extract only display-safe, date-bound hints from already verified histories."""
    known_anomalies = {
        "corporate_action_terms_unavailable", "signal_window_incomplete",
        "SIGNAL_PAUSED_UNTRUSTED_OBSERVATION", "cash_deficit",
    }
    annotations = {}
    for release_id, history in histories.items():
        dates = {}
        for day in history.days:
            frozen = day.get("frozen") or {}
            bars = (frozen.get("session") or {}).get("raw_bars")
            messages = []
            if isinstance(bars, dict):
                for symbol in sorted(shadow.ETF_SYMBOLS):
                    row = bars.get(symbol)
                    if isinstance(row, dict) and row.get("trading_status") in ("partial_halt", "suspended"):
                        messages.append(f"{symbol}: {row['trading_status']}")
                complete = all(
                    isinstance(bars.get(symbol), dict)
                    and bars[symbol].get("trading_status") in ("trading", "partial_halt", "suspended")
                    for symbol in shadow.ETF_SYMBOLS
                )
                if not complete:
                    messages.append("halt status evidence incomplete")
                elif not messages:
                    messages.append("no halts recorded in frozen bars")
            else:
                messages.append("halt status evidence unavailable")
            result = day.get("result") or {}
            anomalies = result.get("anomalies")
            if isinstance(anomalies, list):
                codes = set()
                for item in anomalies:
                    code = item.get("code") if isinstance(item, dict) else None
                    codes.add(code if isinstance(code, str) and code in known_anomalies else "other recorded anomaly")
                messages.extend(sorted(codes))
                if not codes and result.get("status") == "committed":
                    messages.append("no recorded anomalies")
            else:
                messages.append("anomaly evidence unavailable")
            if result.get("status") == "committed_with_anomalies":
                messages.append("committed_with_anomalies")
            elif result.get("status") != "committed":
                messages.append("commit status unavailable")
            dates[day["date"]] = f"{day['date']}: " + "; ".join(messages)
        annotations[release_id] = dates
    return annotations


def write_overview(
    project: str | Path,
    store: str | Path,
    ledger: str | Path,
    data: str | Path,
    release_ids: str | list[str] | tuple[str, ...],
    output: str | Path,
    *,
    html: str | Path | None = None,
) -> dict[str, Any]:
    """Write a deterministic, self-contained view of the selected releases."""
    if isinstance(release_ids, str):
        requested = [item.strip() for item in release_ids.split(",")]
    else:
        requested = [item.strip() for item in release_ids if isinstance(item, str)]
    if not requested or any(not item for item in requested):
        raise ValueError("An overview needs at least one release ID.")
    if len(set(requested)) != len(requested):
        raise ValueError("Each selected release may be requested only once.")

    project_path, store_path, ledger_path, data_path = map(
        Path, (project, store, ledger, data)
    )
    inputs = [project_path, store_path, ledger_path, data_path]
    destinations = [Path(output)] + ([Path(html)] if html is not None else [])
    for destination in destinations:
        operator_report.validate_destinations(destination, inputs)
    if len({destination.resolve() for destination in destinations}) != len(destinations):
        raise ValueError("Overview outputs must be distinct.")

    histories = operator_report.read_ledger_batch(ledger_path, requested)
    reports = [
        operator_report.build_report(
            project_path, store_path, ledger_path, release_id,
            ledger_history=histories[release_id], format_version="compact-v1",
            overview_details=True,
        )
        for release_id in requested
    ]
    coverage = {
        report["release"]["release_id"]: _shadow_coverage(report)
        for report in reports
    }
    committed = [
        release_id for release_id, item in coverage.items()
        if item["sessions"] or item["progress"] is not None
    ]
    if len(committed) >= 2:
        shadow_comparison = shadow.compare_histories(
            shadow.load_feed(data_path), committed, histories
        )
        shadow_comparison["requested_versions"] = sorted(coverage)
        shadow_comparison.setdefault("per_version", {}).update({
            release_id: {
                "release_id": release_id,
                "committed_coverage": item,
                "included": False,
                "reason": "NO_COMMITTED_COMPARISON_HISTORY",
            }
            for release_id, item in coverage.items()
            if release_id not in shadow_comparison["per_version"]
        })
    else:
        shadow_comparison = {
            "kind": "shadow_forward_comparison",
            "comparable": False,
            "reason": "INSUFFICIENT_TRACKING_HISTORY",
            "requested_versions": sorted(coverage),
            "common_interval": {"start": None, "end": None, "sessions": 0},
            "per_version": {
                release_id: {
                    "release_id": release_id,
                    "committed_coverage": item,
                    "included": False,
                    "reason": "NO_COMMITTED_COMPARISON_PARTNER",
                }
                for release_id, item in coverage.items()
            },
        }
    document = assemble_overview(reports, shadow_comparison)
    encoded = json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"
    destination = Path(output)
    write_text_atomic(destination, encoded)
    if html is not None:
        from prajnatrade.operator_html import render_overview_html

        html_path = Path(html)
        write_text_atomic(html_path, render_overview_html(document, _html_shadow_annotations(histories)))
    return {
        "schema_version": 1,
        "status": "written",
        "kind": document["kind"],
        "release_ids": document["release_ids"],
        "output": str(destination),
        "html": str(html) if html is not None else None,
    }
