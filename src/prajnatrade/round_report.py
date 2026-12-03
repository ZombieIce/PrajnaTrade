"""Read and publish operator-only reports from committed Research Loop receipts."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Sequence
from contextlib import closing
from html import escape
from pathlib import Path

from prajnatrade.controlled_report_io import publish_controlled_report, refresh_controlled_report
from prajnatrade.experiment import ProtocolError, report_discovery_evidence
from prajnatrade.performance_html import performance_series, render_performance_html
from prajnatrade.protected_eval import evaluation_store
from prajnatrade.research_loop import SCHEMA_VERSION, load_round, load_tracking_receipt
from prajnatrade.round_report_chain import chain_group, discovery_group
from prajnatrade.snapshot import canonical_hash

_ROUND_METADATA = {"opened_at", "reuse_disclosure"}
_SIDES = ("candidate", "benchmark")
_EVIDENCE_ERRORS = (KeyError, OSError, TypeError, ValueError, ProtocolError)


def _fingerprint(value: str, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError(f"Invalid {label} fingerprint.")
    return value


def _verified_submission(record: dict, row: sqlite3.Row) -> dict:
    submission = json.loads(row["submission_json"])
    locked = submission["locked"]
    kickoff = record["kickoff"]
    campaign = kickoff["frozen_campaign"]
    # Verify the historical immutable version address and the approved
    # protocol using the same canonical JSON serialization as their writer.
    protocol = {
        "schema_version": SCHEMA_VERSION,
        **{key: kickoff[key] for key in ("comparison", "hard_conditions", "selection_rules")},
    }
    if "protocol" in kickoff:
        protocol["protocol"] = kickoff["protocol"]
        protocol["research_partition"] = {
            key: kickoff["research_partition"][key] for key in ("split_hash", "development", "trailing")
        }
        if "position_policy" in kickoff:
            protocol["position_policy"] = kickoff["position_policy"]
    version_id = canonical_hash({
        "round_id": record["round_id"],
        "strategy_fingerprint": submission["strategy_fingerprint"],
        "experiment_hash": submission["experiment_hash"],
        **{key: locked[key] for key in (
            "snapshot_hash", "evaluation_hash", "execution_rules", "base_costs", "protocol_hash",
        )},
    })
    if (
        version_id != row["version_id"] or version_id != submission["version_id"]
        or submission["round_id"] != record["round_id"]
        or submission["submission_id"] != row["submission_id"]
        or locked["protocol_hash"] != canonical_hash(protocol)
        or locked.get("protocol") != kickoff.get("protocol")
        or locked.get("research_partition") != kickoff.get("research_partition")
        or locked["snapshot_id"] != campaign["snapshot_id"]
        or locked["snapshot_hash"] != campaign["snapshot_hash"]
        or locked["evaluation_hash"] != campaign["campaign_evaluation_hash"]
        or locked["execution_rules"] != campaign["execution_rules"]
        or locked["base_costs"] != {
            key: campaign[key] for key in ("initial_cash", "transaction_cost_bps", "slippage_bps")
        }
    ):
        raise ValueError("Locked version and frozen Round fingerprints differ.")
    return submission


def _effective_receipt(store: Path, submission: dict, row: sqlite3.Row) -> tuple[dict, str | None]:
    validation_id = row["validation_id"]
    receipt = load_tracking_receipt(store, validation_id)
    published = json.loads(row["receipt_json"])
    if (
        receipt["round_id"] != submission["round_id"]
        or receipt["version_id"] != submission["version_id"]
        or published["receipt_hash"] != receipt["receipt_hash"]
        or published["validation_id"] != validation_id
        or any(key not in receipt or receipt[key] != value for key, value in published.items())
    ):
        raise ValueError("Effective Validation receipt and project binding differ.")
    revalidation_id = row["revalidation_id"]
    if revalidation_id is None:
        if receipt.get("prior_validation_id") is not None:
            raise ValueError("The effective revalidation binding is missing.")
        return receipt, None
    _fingerprint(revalidation_id, "revalidation")
    path = store / "research-loop-revalidations" / f"{revalidation_id}.json"
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValueError("The trusted effective revalidation record is missing.") from error
    if (
        body["revalidation_id"] != revalidation_id
        or canonical_hash({key: value for key, value in body.items() if key != "revalidation_id"})
        != revalidation_id
        or json.loads(row["revalidation_json"]) != body
        or body["strategy_fingerprint"] != submission["strategy_fingerprint"]
        or body.get("evidence") != receipt.get("evidence")
        or body["prior_validation_id"] != row["prior_validation_id"]
        or body["prior_validation_id"] != receipt.get("prior_validation_id", body["prior_validation_id"])
        or any(body[key] != receipt[key] for key in (
            "round_id", "version_id", "validation_id", "receipt_hash", "outcome",
        ))
    ):
        raise ValueError("Effective revalidation and Validation receipt fingerprints differ.")
    return receipt, revalidation_id


def _discovery_binding(connection: sqlite3.Connection, record: dict, submission: dict) -> dict:
    campaign, receipt = report_discovery_evidence(
        connection, record["project_id"], record["campaign_id"], submission,
    )
    locked = submission["locked"]
    fingerprints = receipt["fingerprints"]
    if (
        locked["evaluation_hash"] != campaign["evaluation_hash"]
        or locked["snapshot_hash"] != campaign["snapshot_hash"]
        or fingerprints["snapshot"] != locked["snapshot_hash"]
        or fingerprints["evaluation"] != locked["evaluation_hash"]
        or fingerprints["strategy_and_parameters"] != submission["strategy_fingerprint"]
    ):
        raise ValueError("Discovery and locked version fingerprints differ.")
    return {"campaign": dict(campaign), "receipt": receipt}


def load_round_report(project: Path, store: Path, round_id: str) -> dict:
    """Read the Round and its current bindings in a single project read transaction."""
    trusted = evaluation_store(store, read_only=True)
    if not trusted.is_dir():
        raise ValueError("The trusted Round store is missing.")
    record = load_round(trusted, round_id)
    database = (project / ".prajnatrade" / "project.sqlite").resolve()
    if not database.is_relative_to(project.resolve()):
        raise ValueError("The Round database must be inside the project.")
    versions = []
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=30)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        project_id = connection.execute("SELECT project_id FROM project").fetchone()
        project_round = connection.execute(
            "SELECT campaign_id, kickoff_json FROM research_loop_rounds WHERE round_id = ?", (round_id,),
        ).fetchone()
        if (
            project_id is None or project_id["project_id"] != record["project_id"]
            or project_round is None or project_round["campaign_id"] != record["campaign_id"]
            or {k: v for k, v in json.loads(project_round["kickoff_json"]).items() if k not in _ROUND_METADATA}
            != {k: v for k, v in record.items() if k not in _ROUND_METADATA}
        ):
            raise ValueError("Project and trusted Round identities differ.")
        for row in connection.execute(
            "SELECT s.version_id, s.submission_id, s.submission_json, v.validation_id, v.receipt_json, "
            "r.revalidation_id, r.prior_validation_id, r.revalidation_json "
            "FROM research_loop_submissions AS s "
            "LEFT JOIN research_loop_validations AS v ON v.version_id = s.version_id "
            "LEFT JOIN research_loop_revalidations AS r "
            "ON r.version_id = s.version_id AND r.validation_id = v.validation_id "
            "WHERE s.round_id = ? ORDER BY s.submission_id, s.version_id",
            (round_id,),
        ):
            item = {
                "version_id": row["version_id"], "submission_id": row["submission_id"],
                "validation_id": row["validation_id"], "revalidation_id": None,
                "submission": None, "receipt": None, "discovery": None,
                "validation_error": None, "discovery_error": None,
            }
            versions.append(item)
            try:
                item["submission"] = _verified_submission(record, row)
                if row["validation_id"] is not None:
                    item["receipt"], item["revalidation_id"] = _effective_receipt(
                        trusted, item["submission"], row,
                    )
            except _EVIDENCE_ERRORS as error:
                item["validation_error"] = str(error)
            if item["submission"] is not None:
                try:
                    item["discovery"] = _discovery_binding(connection, record, item["submission"])
                except _EVIDENCE_ERRORS as error:
                    item["discovery_error"] = str(error)
    return {"round": record, "versions": versions}


def _opening_basis(frozen: dict, run: dict) -> float | None:
    account = frozen.get("validation_opening_account")
    if account is None:
        return frozen["initial_cash"] if run.get("initial_cash") == frozen["initial_cash"] else None
    if run.get("opening_account_id") != account["opening_account_id"]:
        return None
    if account["kind"] == "cash_only":
        return account["cash"] if run.get("initial_cash") == account["cash"] else None
    return run.get("opening_equity")


def _validation_series(
    record: dict, version: dict, benchmark_name: str,
) -> tuple[tuple, list[dict], list[str]]:
    frozen = record["kickoff"]["frozen_campaign"]
    identifier = version["version_id"]
    label = f'{version["submission_id"]} · {identifier[:12]}'
    receipt = version["receipt"]
    if receipt is None:
        status = "Evidence error" if version["validation_error"] else "No effective Validation receipt"
        return ((None, None), "unavailable"), [
            performance_series(label, (), initial_cash=None, series_id=identifier, status=status),
        ], [version["validation_error"] or status]

    warnings = []
    status = receipt["outcome"]
    if status != "passed":
        warnings.append(f'{status}: {receipt["reason"]}' if receipt["reason"] else status)
    curves = receipt.get("curves") or {}
    scoring = receipt.get("scoring") or {}
    interval = (scoring.get("start"), scoring.get("end"))
    runs = receipt.get("runs") or {}
    metrics = receipt.get("metrics") or {}
    formal = receipt.get("validation_kind") == "trailing_validation"
    points = {side: list(curves.get(side) or ()) for side in _SIDES} if formal else {}
    dates = [[point["date"] for point in rows] for rows in points.values()]
    sessions = sorted({day for side_dates in dates for day in side_dates})
    if not sessions:
        warnings.append("Independent trailing Validation curves are unavailable.")
    elif (
        len(sessions) != scoring.get("sessions") or (sessions[0], sessions[-1]) != interval
        or any(side_dates != sorted(set(side_dates)) for side_dates in dates)
    ):
        warnings.append("Incomplete or inconsistent session dates prevent plotting the independent Validation curves.")
        points = {}
        sessions = []
    opening = {side: _opening_basis(frozen, runs.get(side) or {}) for side in _SIDES}
    benchmark_id = "benchmark-" + canonical_hash({
        "curve": points.get("benchmark"), "metrics": metrics.get("benchmark"),
        "opening_basis": opening["benchmark"],
    })
    series = []
    for side, name, series_id in (
        ("candidate", label, identifier), ("benchmark", benchmark_name, benchmark_id),
    ):
        side_points = points.get(side, ())
        item = performance_series(
            name, side_points, initial_cash=opening[side], metrics=metrics.get(side), sessions=sessions,
            role=side, series_id=series_id, status=status if side == "candidate" else None, validated=True,
        )
        if side_points and opening[side] is None:
            warnings.append(f"The {side} opening equity is unavailable or differs from the frozen account.")
        if item["method"] == "opening_cash" and (frozen.get("validation_opening_account") or {}).get("kind") == "imported":
            item["method"] = "opening_equity"
        if item["points"] and any(point["normalized"] is None for point in item["points"]):
            warnings.append(f"The {side} curve has missing valuations.")
        item["benchmark_id"] = benchmark_id
        item["validation_id"] = receipt["validation_id"]
        item["receipt_hash"] = receipt["receipt_hash"]
        series.append(item)
    provenance = receipt.get("provenance") or {}
    basis = canonical_hash({
        "costs": version["submission"]["locked"]["base_costs"], "execution_rules": frozen["execution_rules"],
        "campaign_evaluation_hash": frozen["campaign_evaluation_hash"],
        "snapshot_id": provenance.get("snapshot_id", frozen["snapshot_id"]),
        "partition_content_hash": provenance.get("partition_content_hash"),
        "trailing": receipt.get("trailing"), "scoring": interval,
        "scoring_sessions": scoring.get("sessions"), "calendar": sessions,
        "opening_account": frozen.get("validation_opening_account"),
        "benchmark": frozen.get("dividend_baseline", "Equal-weight benchmark"),
        "benchmark_id": benchmark_id,
    })
    return (interval, basis), series, warnings


def _add_group(groups: dict, basis: dict, label: str) -> None:
    group = groups.setdefault(basis["basis_id"], {**basis, "label": label, "series": []})
    existing = {item["id"] for item in group["series"]}
    group["series"].extend(item for item in basis["series"] if item["id"] not in existing)


def _report_groups(groups: dict) -> list[dict]:
    label_counts = Counter(group["label"] for group in groups.values())
    for group in groups.values():
        if label_counts[group["label"]] > 1:
            group["label"] += f' · {group["basis_id"][:8]}'
        statuses = [item["status"] for item in group["series"] if item["role"] == "candidate"]
        group["status"] = " · ".join(f"{statuses.count(status)} {status}" for status in sorted(set(statuses)))
    return sorted(groups.values(), key=lambda group: (group["basis_id"] == "unavailable", group["basis_id"]))


def round_report_sections(evidence: dict) -> tuple[list[dict], list[str]]:
    """Project independent stages and every eligible development/trailing pair."""
    record = evidence["round"]
    kickoff = record["kickoff"]
    frozen = kickoff["frozen_campaign"]
    benchmark_name = (frozen.get("dividend_baseline") or {}).get("name") or "Equal-weight benchmark"
    label = f'{frozen["transaction_cost_bps"]:g} bps fees · {frozen["slippage_bps"]:g} bps slippage'
    validation, development, linked = {}, {}, {}
    warnings = []
    trailing = kickoff.get("research_partition", {}).get("trailing", {})
    trailing_interval = [trailing.get("start"), trailing.get("end")]
    for version in evidence["versions"]:
        interval_and_basis, series, issues = _validation_series(record, version, benchmark_name)
        interval, basis = interval_and_basis
        name = version["submission_id"]
        warnings.extend(f'{name}: {issue}' for issue in issues)
        _add_group(validation, {
            "basis_id": basis, "interval": interval if all(interval) else trailing_interval,
            "series": series,
        }, "Unavailable evidence" if basis == "unavailable" else label)
        try:
            discovery = discovery_group(record, version, benchmark_name)
        except _EVIDENCE_ERRORS as error:
            warnings.append(f"{name}: Discovery and chain-linking unavailable. {error}")
            continue
        _add_group(development, discovery, label)
        try:
            chain = chain_group(kickoff, version, discovery, basis, series)
        except _EVIDENCE_ERRORS as error:
            warnings.append(f"{name}: Chain-linking unavailable. {error}")
        else:
            _add_group(linked, chain, label)

    if not validation:
        warnings.append("No locked versions have been recorded for this Round.")
    scope = " · ".join(dict.fromkeys((record["scope"], record["data_kind"])))
    sections = [{
        "label": "Independent Validation", "stage": "Formal trailing Validation",
        "scope": scope,
        "interval": trailing_interval,
        "status": "No effective Validation receipts",
        "groups": _report_groups(validation),
        "disclosure": "Each Validation account starts independently at its frozen opening basis.",
    }]
    if linked:
        sections.append({
            "label": "Discovery + Validation", "stage": "Chain-linked performance",
            "scope": scope, "groups": _report_groups(linked),
            "disclosure": "The comparison table contains derived chain-linked metrics. "
                          "The independent views show the recorded metrics for each stage.",
        })
    if development:
        sections.append({
            "label": "Discovery only", "stage": "Discovery", "scope": scope,
            "groups": _report_groups(development),
            "disclosure": "Discovery metrics use the version's locked development evidence.",
        })
    return sections, warnings


def _audit_json(details: dict | list) -> str:
    body = escape(json.dumps(details, indent=2, sort_keys=True, ensure_ascii=False))
    return f"<pre>{body}</pre>"


def _valuation_audit(receipt: dict) -> list[dict]:
    return [
        {"side": side, "date": point["date"], "symbol": symbol, **holding["carry_forward"]}
        for side, curve in (receipt.get("curves") or {}).items()
        for point in curve
        for symbol, holding in (point.get("holdings") or {}).items()
        if holding.get("carry_forward")
    ]


def render_round_report(evidence: dict) -> str:
    """Render a self-contained operator dashboard and collapsed receipt disclosures."""
    record = evidence["round"]
    sections, warnings = round_report_sections(evidence)
    audits = [
        ("Round evidence", f'<p>Round {escape(record["round_id"])} · Kickoff {escape(record["kickoff_hash"])}</p>'),
    ]
    for version in evidence["versions"]:
        receipt = version["receipt"]
        if receipt is None:
            continue
        label = f'Version {version["submission_id"]}'
        details = {
            "revalidation_id": version["revalidation_id"],
            **{key: value for key, value in receipt.items() if key not in {"curves", "signals", "signal_pauses"}},
        }
        audits.append((f"{label} · Validation receipt audit", _audit_json(details)))
        if receipt.get("signal_pauses"):
            audits.append((f"{label} · Signal-pause audit", _audit_json(receipt["signal_pauses"])))
        carried = _valuation_audit(receipt)
        if carried:
            audits.append((f"{label} · Carry-forward valuation audit", _audit_json(carried)))
    return render_performance_html(
        "PrajnaTrade Round Validation report", sections, warnings=warnings, audit_sections=audits,
    )


def _report_path(store: Path, round_id: str) -> Path:
    return store / "reports" / f"round_{_fingerprint(round_id, 'research round')}.html"


def refresh_round_report(project: Path, store: Path, round_id: str) -> None:
    """Refresh the fixed operator report from the effective post-commit binding."""
    refresh_controlled_report(
        _report_path(store, round_id), lambda: render_round_report(load_round_report(project, store, round_id)),
        project=project, store=store,
    )


def write_round_report(
    project: Path, store: Path, round_id: str, output: Path | None = None,
    *, agent_roots: Sequence[Path] = (),
) -> dict:
    """Explicitly render existing evidence to a validated operator destination."""
    output = output if output is not None else _report_path(store, round_id)
    summary = {}

    def render() -> str:
        evidence = load_round_report(project, store, round_id)
        summary["scope"] = evidence["round"]["scope"]
        summary["data_kind"] = evidence["round"]["data_kind"]
        return render_round_report(evidence)

    publish_controlled_report(output, render, project=project, store=store, agent_roots=agent_roots)
    return {
        "schema_version": 1, "status": "generated", "format": "html",
        "round_id": round_id, "output": str(output), **summary,
    }
