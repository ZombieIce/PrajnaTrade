"""Discovery and return-linked chart projections for verified Round receipts."""

import hashlib
import json

from prajnatrade.discovery_summary import summarize_discovery_quarters, summarize_signal_pauses
from prajnatrade.performance_html import chain_performance_series, performance_series
from prajnatrade.snapshot import canonical_hash, verify_discovery_split

_SIDES = ("candidate", "benchmark")
_INTERVAL_FIELDS = ("start", "end", "sessions")


def _interval(record: dict) -> tuple:
    return tuple(record.get(key) for key in _INTERVAL_FIELDS)


def _curve_dates(curve: list[dict]) -> list[str]:
    return [point["date"] for point in curve]


def discovery_group(record: dict, version: dict, benchmark_name: str) -> dict:
    """Project the locked Discovery run and its own frozen benchmark."""
    discovery = version["discovery"]
    if discovery is None:
        raise ValueError(version["discovery_error"] or "Matching Discovery evidence is unavailable.")
    campaign, receipt = discovery["campaign"], discovery["receipt"]
    frozen = record["kickoff"]["frozen_campaign"]
    candidate = receipt["discovery"]
    benchmark = json.loads(campaign["baseline_json"])
    if candidate["baseline_comparison"]["baseline"] != benchmark:
        raise ValueError("Discovery's recorded benchmark differs from the frozen Campaign benchmark.")
    raw_snapshot = campaign["snapshot"]
    if hashlib.sha256(raw_snapshot).hexdigest() != campaign["snapshot_hash"]:
        raise ValueError("The recorded Discovery snapshot failed its content-address check.")
    start, end = candidate["start_date"], candidate["end_date"]
    calendar = [
        row["date"] for row in json.loads(raw_snapshot)["calendar"] if start <= row["date"] <= end
    ]
    if not calendar or calendar != sorted(set(calendar)) or (calendar[0], calendar[-1]) != (start, end):
        raise ValueError("Discovery's frozen scoring calendar is unavailable.")
    if (benchmark["start_date"], benchmark["end_date"]) != (start, end):
        raise ValueError("The candidate and frozen Discovery benchmark have different scoring intervals.")
    cash = frozen["initial_cash"]
    if any(run.get("initial_cash") != cash for run in (candidate, benchmark)):
        raise ValueError("A Discovery account does not start at the Campaign's frozen opening cash.")
    benchmark_id = "benchmark-" + canonical_hash(benchmark)
    costs = version["submission"]["locked"]["base_costs"]
    series = [
        performance_series(
            name, run["equity_curve"], initial_cash=cash, metrics=run.get("metrics"),
            sessions=calendar, role=side, series_id=series_id, status=receipt["status"],
            validated=version["receipt"] is not None,
        )
        for side, name, run, series_id in (
            ("candidate", f'{version["submission_id"]} · {version["version_id"][:12]}',
             candidate, version["version_id"]),
            ("benchmark", benchmark_name, benchmark, benchmark_id),
        )
    ]
    for item in series:
        item["benchmark_id"] = benchmark_id
    return {
        "basis_id": canonical_hash({
            "snapshot_id": frozen["snapshot_id"], "snapshot_hash": campaign["snapshot_hash"],
            "partition": receipt["fingerprints"].get("partition"),
            "calendar": calendar, "evaluation": campaign["evaluation_hash"],
            "costs": costs, "benchmark": benchmark_id,
        }),
        "interval": (start, end), "series": series, "calendar": calendar,
    }


def _verify_discovery_curves(discovery: dict, precheck: dict) -> None:
    candidate = discovery["discovery"]
    benchmark = candidate["baseline_comparison"]["baseline"]
    quarterly = discovery["quarterly_summary"]
    recomputed = summarize_discovery_quarters(candidate, benchmark, identity=quarterly["identity"])
    # Preserve the legacy, pause-free summary accepted by the Validation writer.
    if "signal_pauses" not in quarterly and all(
        summarize_signal_pauses(run)["paused_signal_days"] == 0 for run in (candidate, benchmark)
    ):
        recomputed.pop("signal_pauses", None)
    if recomputed != quarterly:
        raise ValueError("Discovery curves differ from their recorded quarterly summary.")

    position = (precheck.get("scoring_prerequisites") or {}).get("position") or {}
    for side, run in zip(_SIDES, (candidate, benchmark), strict=True):
        account = position.get(side) or {}
        if "daily_account" in account:
            recorded = [(point["date"], point["nav"]) for point in account["daily_account"]]
            curve = [(point["date"], point["nav"]) for point in run["equity_curve"]]
            if curve != recorded:
                raise ValueError(f"Discovery {side} curve differs from its trusted daily account.")


def _verify_predecessor(version: dict, split: dict) -> None:
    receipt = version["receipt"]
    locked = version["submission"]["locked"]
    discovery = version["discovery"]["receipt"]
    development = split["development"]
    provenance = receipt["provenance"]
    protocol = receipt["protocol"]
    precheck = receipt.get("discovery_precheck") or {}
    if (
        receipt.get("validation_kind") != "trailing_validation"
        or protocol.get("name") != "trailing-70-30"
        or protocol.get("split_hash") != split["split_hash"]
        or receipt.get("development") != development
        or locked["snapshot_hash"] != development["content_hash"]
        or provenance.get("development_content_hash") != development["content_hash"]
        or provenance.get("frozen_partition_content_hash") != discovery["fingerprints"].get("partition")
        or provenance.get("version_id") != version["version_id"]
        or provenance.get("experiment_id") != discovery["experiment_id"]
        or precheck.get("quarterly_summary_hash") != canonical_hash(discovery["quarterly_summary"])
    ):
        raise ValueError("The effective receipt's predecessor Discovery fingerprint or binding differs.")

    _verify_discovery_curves(discovery, precheck)

    if version["revalidation_id"] is None:
        if provenance.get("snapshot_id") != locked["snapshot_id"]:
            raise ValueError("The effective receipt is bound to a different snapshot.")
        return

    effective = receipt["evidence"]
    replay = receipt.get("recomputed_validation") or {}
    if (
        effective.get("verified") is not True
        or effective.get("development") != development
        or effective.get("split_hash") != split["split_hash"]
        or effective.get("previous_snapshot_id") != locked["snapshot_id"]
        or effective.get("snapshot_id") != provenance.get("snapshot_id")
        or effective.get("partition_content_hash") != provenance.get("partition_content_hash")
        or effective.get("trailing") != receipt.get("trailing")
        or replay.get("development") != development
    ):
        raise ValueError("The effective revalidation's predecessor Discovery fingerprint or binding differs.")
    if effective["snapshot_id"] != locked["snapshot_id"] and (
        effective.get("successor") is not True
        or locked["snapshot_id"] not in effective.get("lineage", [])[1:]
    ):
        raise ValueError("The effective revalidation is not bound to a verified successor snapshot.")


def _verify_scoring(
    kickoff: dict, version: dict, split: dict, development: dict,
) -> None:
    receipt = version["receipt"]
    frozen = kickoff["scoring_policy"]["frozen"]
    trailing = split["trailing"]
    calendar = development["calendar"]
    first, last, count = _interval(trailing)
    if (
        development["interval"] != (frozen["scoring_start"], split["development"]["end"])
        or len(calendar) != split["development"]["sessions"] - frozen["warmup_sessions"]
        or calendar[-1] >= first
        or _interval(receipt["scoring"]) != (first, last, count)
        or _interval(receipt["trailing"]) != (first, last, count)
        or receipt["provenance"].get("trailing_content_hash") != receipt["trailing"]["content_hash"]
    ):
        raise ValueError("The effective scoring intervals do not meet at the frozen split.")

    discovery = version["discovery"]["receipt"]["discovery"]
    discovery_curves = (discovery["equity_curve"], discovery["baseline_comparison"]["baseline"]["equity_curve"])
    trailing_dates = [_curve_dates(receipt["curves"][side]) for side in _SIDES]
    if (
        any(_curve_dates(curve) != calendar for curve in discovery_curves)
        or trailing_dates[0] != trailing_dates[1]
        or len(trailing_dates[0]) != count
        or trailing_dates[0] != sorted(set(trailing_dates[0]))
        or (trailing_dates[0][0], trailing_dates[0][-1]) != (first, last)
        or any(
            (receipt["runs"][side]["start_date"], receipt["runs"][side]["end_date"],
             receipt["runs"][side]["sessions"]) != (first, last, count)
            for side in _SIDES
        )
    ):
        raise ValueError("The recorded scoring sessions do not meet at the frozen split.")


def chain_group(
    kickoff: dict, version: dict, development: dict, validation_basis: str, validation: list[dict],
) -> dict:
    """Join only effective receipts bound to the verified predecessor and split."""
    if kickoff.get("protocol", {}).get("name") != "trailing-70-30":
        raise ValueError("The Round has no frozen trailing-70-30 protocol.")
    if version["receipt"] is None:
        raise ValueError("No verified effective Validation receipt is available.")
    split = verify_discovery_split(kickoff["research_partition"])
    _verify_predecessor(version, split)
    _verify_scoring(kickoff, version, split, development)
    linked = [
        chain_performance_series(before, after)
        for before, after in zip(development["series"], validation, strict=True)
    ]
    benchmark_id = "benchmark-" + canonical_hash([
        development["series"][1]["id"], validation[1]["id"],
    ])
    linked[1]["id"] = benchmark_id
    for item in linked:
        item["benchmark_id"] = benchmark_id
    return {
        "basis_id": canonical_hash([development["basis_id"], validation_basis, split["split_hash"]]),
        "interval": (development["interval"][0], split["trailing"]["end"]),
        "series": linked,
        "metrics_caption": "Derived chain-linked performance metrics",
        "divider": {
            "date": split["trailing"]["start"], "label": "70% | 30%",
            "disclosure": "The segments use independent accounts, chain-linked by return (not carried-over positions).",
        },
    }
