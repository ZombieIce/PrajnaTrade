"""Read-only, multi-release operator overview."""

import json
from pathlib import Path
from typing import Any

from prajnatrade import discovery_compare, operator_report, shadow
from prajnatrade.operator_annotations import committed_annotations
from prajnatrade.operator_comparison import add_benchmark_metrics, release_metrics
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
    return {
        release_id: committed_annotations(
            history.days, history.days[-1]["frozen"]["execution"] if history.days else {},
        )
        for release_id, history in histories.items()
    }


def write_overview(
    project: str | Path,
    store: str | Path,
    ledger: str | Path,
    data: str | Path,
    release_ids: str | list[str] | tuple[str, ...],
    output: str | Path,
    *,
    html: str | Path | None = None,
    benchmark_release: str | None = None,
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
    if benchmark_release is not None and benchmark_release not in requested:
        raise ValueError("The benchmark must belong to the requested release set.")
    benchmark = benchmark_release if benchmark_release is not None else min(requested)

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
    add_benchmark_metrics(shadow_comparison, histories, benchmark)
    for report in reports:
        rid = report["release"]["release_id"]
        report["metrics"] = release_metrics(shadow_comparison["per_version"][rid])
    document = assemble_overview(reports, shadow_comparison)
    document["benchmark_release_id"] = benchmark
    document["common_interval"] = shadow_comparison["common_interval"]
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
