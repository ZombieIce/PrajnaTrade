"""Read-only comparison of recorded, pre-approval Discovery experiments."""

import hashlib
import itertools
import json
import math
import re
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prajnatrade.discovery_compare import assess_discovery, compare_discovery
from prajnatrade.discovery_summary import summarize_signal_pauses
from prajnatrade.performance_html import performance_series
from prajnatrade.read_only import connect
from prajnatrade.report_io import write_text_atomic
from prajnatrade.strategies import STRATEGY_FAMILIES

_RUN_FIELDS = (
    "snapshot_id", "partition_content_hash", "start_date", "end_date", "initial_cash",
    "costs", "execution", "execution_rules", "price_roles", "calendar",
    "valid_valuation_dates",
)
_METRICS = (
    "total_return", "ending_equity", "max_drawdown", "sharpe", "turnover",
    "fees_paid", "slippage_paid", "fills", "orders_filled", "orders_unfilled",
    "sessions", "valued_sessions", "valuation_gaps", "signal_gaps",
)
_RANKING_DIRECTIONS = {
    "total_return": "descending",
    "abs_max_drawdown": "ascending",
    "sharpe": "descending",
    "excess_total_return": "descending",
}
_VALIDATION_TABLES = {
    "research_loop_rounds",
    "research_loop_submissions",
    "research_loop_validations",
    "research_loop_validation_attempts",
    "research_loop_validation_uses",
    "research_loop_revalidations",
}
_PUBLISHED_VALIDATION_FIELDS = (
    "schema_version", "round_id", "version_id", "validation_id", "status", "outcome",
    "reason", "metrics", "checks", "observation", "replay", "receipt_hash",
    "opened_protected_source", "query_debited",
)
_OPTIONAL_VALIDATION_FIELDS = (
    "evidence", "original_discovery", "recomputed_discovery", "affected",
    "prior_validation_id", "validation_kind", "protocol", "development", "trailing",
    "scoring", "warmup", "provenance", "usage", "summary", "runs",
    "original_validation", "recomputed_validation", "discovery_precheck",
    "signal_pauses",
)
_VALIDATION_METRICS = (
    "total_return", "ending_equity", "max_drawdown", "sharpe", "turnover",
    "fees_paid", "slippage_paid", "fills", "orders_filled", "orders_unfilled",
    "orders_partially_filled", "shortfall_lots", "signal_gaps", "valuation_gaps",
    "sessions", "valued_sessions",
)
_HOST_PATH = re.compile(r"""(?<![\w:])(?:[A-Za-z]:[\\/]|/(?!/)|\\\\)[^\s"'<>|,;]*""")


class ValidationEvidenceError(ValueError):
    """A selected Research Loop receipt is missing, unbound, or untrusted."""


def _fingerprint(value: object, *, ensure_ascii: bool = True) -> str:
    encoder = json.JSONEncoder(
        sort_keys=True, separators=(",", ":"), ensure_ascii=ensure_ascii, allow_nan=False,
    )
    digest = hashlib.sha256()
    for chunk in encoder.iterencode(value):
        digest.update(chunk.encode("utf-8"))
    return digest.hexdigest()


def _redact(value: Any, *, strategy_context: bool = False) -> Any:
    if isinstance(value, dict):
        redacted = {}
        for key, item in value.items():
            name = key.lower() if isinstance(key, str) else ""
            if name in {"decision_records", "source_code", "strategy_source", "paths"} or name.endswith("_path"):
                continue
            if name == "source" and (
                strategy_context or not isinstance(item, str)
                or not re.fullmatch(r"[a-zA-Z0-9._-]+", item)
            ):
                continue
            nested_strategy = strategy_context or name in {"strategy", "parameters", "parameter_schema"}
            redacted[_redact(key)] = _redact(item, strategy_context=nested_strategy)
        return redacted
    if isinstance(value, list):
        return [_redact(item, strategy_context=strategy_context) for item in value]
    if isinstance(value, str):
        return _HOST_PATH.sub("[redacted-host-path]", value)
    return value


def _compact_run(run: object) -> dict[str, Any] | None:
    if not isinstance(run, dict):
        return None
    result = {key: run[key] for key in _RUN_FIELDS if key in run}
    metrics = run.get("metrics")
    if metrics is not None and not isinstance(metrics, dict):
        raise ValueError("Recorded Discovery metrics must be an object.")
    if isinstance(metrics, dict):
        result["metrics"] = {key: metrics[key] for key in _METRICS if key in metrics}
    curve = run.get("equity_curve")
    if curve is not None and not isinstance(curve, list):
        raise ValueError("Recorded Discovery equity curve must be an array.")
    if isinstance(curve, list):
        result["equity_curve"] = [
            {"date": point.get("date"), "nav": point.get("nav")} if isinstance(point, dict) else {}
            for point in curve
        ]
    return result


def _campaign(connection, campaign_id: str) -> dict[str, Any]:
    row = connection.execute(
        "SELECT snapshot, snapshot_hash, snapshot_id, evaluation_json, evaluation_hash "
        "FROM campaigns WHERE campaign_id = ?", (campaign_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"Experiment references an unknown Campaign: {campaign_id}")
    evaluation = json.loads(row["evaluation_json"])
    if not isinstance(evaluation, dict):
        raise ValueError(f"Campaign evaluation is not an object: {campaign_id}")
    if _fingerprint(evaluation) != row["evaluation_hash"]:
        raise ValueError(f"Campaign evaluation fingerprint differs: {campaign_id}")
    snapshot_bytes = bytes(row["snapshot"])
    if hashlib.sha256(snapshot_bytes).hexdigest() != row["snapshot_hash"]:
        raise ValueError(f"Campaign Discovery snapshot fingerprint differs: {campaign_id}")
    if row["snapshot_id"] and row["snapshot_id"] != evaluation.get("snapshot_id"):
        raise ValueError(f"Campaign snapshot identity differs: {campaign_id}")
    snapshot = json.loads(snapshot_bytes)
    if (
        not isinstance(snapshot, dict)
        or not isinstance(snapshot.get("calendar"), list)
        or any(not isinstance(item, dict) for item in snapshot["calendar"])
    ):
        raise ValueError(f"Campaign Discovery calendar is malformed: {campaign_id}")
    calendar = [item.get("date") for item in snapshot["calendar"]]
    evaluation_hash, snapshot_hash = row["evaluation_hash"], row["snapshot_hash"]
    del row, snapshot, snapshot_bytes
    baseline_row = connection.execute(
        "SELECT baseline_json FROM campaigns WHERE campaign_id = ?", (campaign_id,),
    ).fetchone()
    baseline = json.loads(baseline_row["baseline_json"])
    baseline_record = (
        {key: baseline[key] for key in ("name", "dividend_baseline") if key in baseline}
        if isinstance(baseline, dict) else {}
    )
    return {
        "evaluation": evaluation,
        "evaluation_hash": evaluation_hash,
        "snapshot_hash": snapshot_hash,
        "calendar": calendar,
        "baseline": _compact_run(baseline),
        "baseline_record": baseline_record,
    }


def _recorded_disagreement(left: object, right: object) -> bool:
    if isinstance(left, dict) and isinstance(right, dict):
        return any(
            _recorded_disagreement(left[key], right[key])
            for key in left.keys() & right.keys()
        )
    return left != right


def _strategy_identity(
    strategy: dict, parameters: object, evaluation: dict, result: dict,
) -> dict:
    family = strategy.get("family")
    runtime = evaluation.get("runtime")
    dependencies = evaluation.get("runtime_dependencies")
    identity: dict[str, Any] = {
        "family": family,
        "parameters": parameters,
        "history_requirements": strategy.get("history_requirements", []),
        "history_requirements_present": "history_requirements" in strategy,
        "runtime": runtime,
    }
    reason = None
    kind = "builtin"
    if not isinstance(parameters, dict) or not isinstance(identity["history_requirements"], list):
        reason = "STRATEGY_PARAMETERS_UNAVAILABLE"
    elif not isinstance(dependencies, dict) or not isinstance(runtime, str) or _fingerprint(dependencies) != runtime:
        reason = "FROZEN_RUNTIME_UNAVAILABLE_OR_CONFLICT"
    elif (
        (result.get("fingerprints") or {}).get("runtime_dependencies") is None
        or result.get("runtime_dependencies") is None
    ):
        reason = "MISSING_RECORDED_RUNTIME_IDENTITY"
    if family == "python":
        kind = "container_python"
        executor = evaluation.get("strategy_executor")
        if not isinstance(executor, dict) or executor.get("kind") != "container":
            reason = reason or "CONTAINER_EXECUTOR_IDENTITY_UNAVAILABLE"
        source_hash = strategy.get("source_sha256")
        source = strategy.get("source")
        if not isinstance(source_hash, str) or not re.fullmatch(r"[0-9a-f]{64}", source_hash):
            reason = reason or "MISSING_FROZEN_PYTHON_IDENTITY"
        elif isinstance(source, str) and hashlib.sha256(source.encode()).hexdigest() != source_hash:
            reason = reason or "FROZEN_PYTHON_IDENTITY_CONFLICT"
        if not isinstance(strategy.get("parameter_schema"), dict):
            reason = reason or "MISSING_FROZEN_PYTHON_IDENTITY"
        identity["source_sha256"] = source_hash
        identity["parameter_schema"] = strategy.get("parameter_schema")
        identity["parameter_schema_present"] = "parameter_schema" in strategy
    elif family not in STRATEGY_FAMILIES or "plugin" in strategy:
        kind = "local_plugin"
        plugin = strategy.get("plugin")
        if not isinstance(plugin, dict) or not isinstance(plugin.get("plugin_id"), str):
            reason = reason or "MISSING_FROZEN_PLUGIN_IDENTITY"
        else:
            plugin_id = plugin["plugin_id"]
            payload = {
                "family": family,
                "entrypoint": plugin.get("entrypoint"),
                "entrypoint_sha256": plugin.get("entrypoint_sha256"),
                "dependencies_hash": plugin.get("dependencies_hash"),
            }
            if plugin.get("normalize_parameters") is not None:
                payload["normalize_parameters"] = plugin["normalize_parameters"]
            if (
                not re.fullmatch(r"[0-9a-f]{64}", plugin_id)
                or not all(isinstance(payload[key], str) and payload[key] for key in payload)
                or plugin.get("family") != family
                or not isinstance(plugin.get("dependencies"), list)
                or _fingerprint(plugin["dependencies"]) != plugin.get("dependencies_hash")
                or _fingerprint(payload) != plugin_id
            ):
                reason = reason or "FROZEN_PLUGIN_IDENTITY_CONFLICT"
            identity["plugin_id"] = plugin_id
    if not isinstance(family, str) or not family:
        reason = reason or "STRATEGY_IDENTITY_UNAVAILABLE"
    return {
        "kind": kind,
        "fingerprint": _fingerprint(identity) if reason is None else None,
        "strict_pairable": reason is None,
        "reason": reason,
        "parameters_sha256": _fingerprint(parameters) if isinstance(parameters, dict) else None,
        "history_requirements_sha256": _fingerprint(identity["history_requirements"]),
        "history_requirements_recorded": identity["history_requirements_present"],
        "runtime_sha256": runtime,
        **({"plugin_id": identity["plugin_id"]} if "plugin_id" in identity else {}),
        **({"source_sha256": identity["source_sha256"]} if "source_sha256" in identity else {}),
        **({
            "parameter_schema_sha256": (
                _fingerprint(identity["parameter_schema"])
                if identity["parameter_schema"] is not None else None
            ),
            "parameter_schema_recorded": identity["parameter_schema_present"],
        } if "parameter_schema" in identity else {}),
    }


def _recorded_strategy_fingerprint(request: dict, evaluation: dict) -> str | None:
    strategy, parameters = request.get("strategy"), request.get("parameters")
    if not isinstance(strategy, dict) or not isinstance(parameters, dict):
        return None
    family = strategy.get("family")
    if not isinstance(family, str) or not family:
        return None
    identity: dict[str, Any] = {"family": family, "parameters": parameters}
    if family == "python":
        if not strategy.get("source_sha256"):
            return None
        identity["source_sha256"] = strategy["source_sha256"]
        if "parameter_schema" in strategy:
            identity["parameter_schema"] = strategy["parameter_schema"]
    if "history_requirements" in strategy:
        identity["history_requirements"] = strategy["history_requirements"]
    return _fingerprint({"strategy": identity, "runtime": evaluation.get("runtime")})


def _verify_result_identity(result: dict, request: dict, row, evaluation: dict, run: dict) -> None:
    summary = result.get("quarterly_summary")
    if summary is None:
        return
    if not isinstance(summary, dict):
        raise ValueError(f"Experiment {row['experiment_id']} has a malformed Discovery summary.")
    identity = summary.get("identity")
    if identity is None:
        return
    if not isinstance(identity, dict):
        raise ValueError(f"Experiment {row['experiment_id']} has a malformed Discovery identity.")
    expected = {
        "experiment_id": row["experiment_id"],
        "submission_id": row["submission_id"],
        "campaign_id": row["campaign_id"],
        "snapshot_id": evaluation.get("snapshot_id"),
        "execution_rules": evaluation.get("execution_rules"),
        "evaluation_protocol": result["fingerprints"].get("evaluation"),
    }
    if any(key in identity and identity[key] != value for key, value in expected.items()):
        raise ValueError(f"Experiment {row['experiment_id']} has conflicting Discovery identity.")
    recorded_fingerprints = identity.get("fingerprints")
    if recorded_fingerprints is not None and (
        not isinstance(recorded_fingerprints, dict)
        or any(
            key in result["fingerprints"] and value != result["fingerprints"][key]
            for key, value in recorded_fingerprints.items()
        )
    ):
        raise ValueError(f"Experiment {row['experiment_id']} has conflicting Discovery identity fingerprints.")
    recorded_strategy = identity.get("strategy")
    if recorded_strategy is not None and (
        not isinstance(recorded_strategy, dict)
        or ("family" in recorded_strategy and recorded_strategy["family"] != request["strategy"].get("family"))
        or ("parameters" in recorded_strategy and recorded_strategy["parameters"] != request.get("parameters"))
    ):
        raise ValueError(f"Experiment {row['experiment_id']} has conflicting Discovery strategy identity.")
    interval = identity.get("interval")
    if interval is not None and (
        not isinstance(interval, dict)
        or ("start_date" in interval and interval["start_date"] != run.get("start_date"))
        or ("end_date" in interval and interval["end_date"] != run.get("end_date"))
    ):
        raise ValueError(f"Experiment {row['experiment_id']} has conflicting Discovery interval identity.")


def _cross_check_candidates(
    connection, tables: set[str], project_id: str, row, request: dict, result: dict, campaign: dict,
) -> list[str]:
    if "frozen_candidates" not in tables:
        return []
    evaluation = campaign["evaluation"]
    expected = {
        "project_id": project_id,
        "campaign_id": row["campaign_id"],
        "experiment_id": row["experiment_id"],
        "submission_id": row["submission_id"],
        "hypothesis": request.get("hypothesis"),
        "strategy": request.get("strategy"),
        "parameters": request.get("parameters"),
        "fingerprints": result.get("fingerprints"),
        "snapshot_id": evaluation.get("snapshot_id"),
        "evaluation": evaluation,
        "runtime_dependencies": result.get("runtime_dependencies"),
        "execution_rules": evaluation.get("execution_rules"),
    }
    checked = []
    for candidate_row in connection.execute(
        "SELECT candidate_id, campaign_id, candidate_hash, candidate_json "
        "FROM frozen_candidates WHERE experiment_id = ?", (row["experiment_id"],),
    ):
        candidate = json.loads(candidate_row["candidate_json"])
        if not isinstance(candidate, dict):
            raise ValueError(f"Frozen candidate is malformed for {row['experiment_id']}.")
        fingerprint = _fingerprint({
            key: value for key, value in candidate.items() if key != "candidate_hash"
        })
        if (
            candidate_row["campaign_id"] != row["campaign_id"]
            or candidate_row["candidate_id"] != candidate.get("candidate_id")
            or candidate_row["candidate_hash"] != fingerprint
            or candidate.get("candidate_hash") != fingerprint
            or any(candidate.get(key) != value for key, value in expected.items())
        ):
            raise ValueError(f"Frozen candidate differs from experiment {row['experiment_id']}.")
        checked.append("frozen_candidate")
    return checked


def _protocol_hash(kickoff: dict) -> str:
    body = {
        "schema_version": 1,
        "comparison": kickoff["comparison"],
        "hard_conditions": kickoff["hard_conditions"],
        "selection_rules": kickoff["selection_rules"],
    }
    if "protocol" in kickoff:
        body["protocol"] = kickoff["protocol"]
        split = kickoff["research_partition"]
        body["research_partition"] = {
            key: split[key] for key in ("split_hash", "development", "trailing")
        }
        if "position_policy" in kickoff:
            body["position_policy"] = kickoff["position_policy"]
    return _fingerprint(body, ensure_ascii=False)


def _cross_check_submissions(
    connection, tables: set[str], project_id: str, row, request: dict, result: dict, campaign: dict,
) -> list[str]:
    if "research_loop_submissions" not in tables:
        return []
    submissions = connection.execute(
        """SELECT s.version_id, s.round_id, s.submission_id, s.submission_json,
                  r.campaign_id, r.kickoff_json
           FROM research_loop_submissions s
           LEFT JOIN research_loop_rounds r ON r.round_id = s.round_id
           WHERE json_extract(s.submission_json, '$.experiment_id') = ?
              OR (r.campaign_id = ?
                  AND json_extract(s.submission_json, '$.experiment_submission_id') = ?)""",
        (row["experiment_id"], row["campaign_id"], row["submission_id"]),
    )
    first_submission = submissions.fetchone()
    if first_submission is None:
        return []
    evaluation = campaign["evaluation"]
    body = {
        "schema_version": 1,
        "project_id": project_id,
        "campaign_id": row["campaign_id"],
        "experiment_id": row["experiment_id"],
        "submission_id": row["submission_id"],
        "hypothesis": request["hypothesis"],
        "strategy": request["strategy"],
        "parameters": request["parameters"],
        "fingerprints": result["fingerprints"],
        "snapshot_id": evaluation["snapshot_id"],
        "evaluation": evaluation,
        "runtime_dependencies": result["runtime_dependencies"],
        "execution_rules": evaluation["execution_rules"],
    }
    subject = {
        **body,
        "candidate_id": row["experiment_id"],
        "name": row["submission_id"],
        "conclusion": request["hypothesis"],
        "frozen_at": datetime.fromtimestamp(row["started_at"], UTC).isoformat(),
    }
    expected_hash = _fingerprint(subject)
    strategy = {
        "family": request["strategy"]["family"],
        "parameters": request["parameters"],
    }
    for key in ("plugin", "source", "source_sha256", "parameter_schema"):
        if key in request["strategy"]:
            strategy[key] = request["strategy"][key]
    costs = {
        key: evaluation[key]
        for key in ("initial_cash", "transaction_cost_bps", "slippage_bps")
    }
    checked = []
    for stored in itertools.chain((first_submission,), submissions):
        try:
            submission = json.loads(stored["submission_json"])
            record = json.loads(stored["kickoff_json"])
            locked = submission["locked"]
            kickoff = record["kickoff"]
            round_body = {
                key: value for key, value in record.items()
                if key not in {"kickoff_hash", "opened_at", "reuse_disclosure"}
            }
            version_body = {
                "round_id": stored["round_id"],
                "strategy_fingerprint": submission["strategy_fingerprint"],
                "experiment_hash": submission["experiment_hash"],
                "snapshot_hash": locked["snapshot_hash"],
                "evaluation_hash": locked["evaluation_hash"],
                "execution_rules": locked["execution_rules"],
                "base_costs": locked["base_costs"],
                "protocol_hash": locked["protocol_hash"],
            }
            valid = (
                stored["campaign_id"] == row["campaign_id"]
                and record["project_id"] == project_id
                and record["campaign_id"] == row["campaign_id"]
                and record["round_id"] == stored["round_id"]
                and record["kickoff_hash"] == _fingerprint(round_body, ensure_ascii=False)
                and stored["round_id"] == submission["round_id"]
                and stored["submission_id"] == submission["submission_id"]
                and stored["version_id"] == submission["version_id"]
                and stored["version_id"] == _fingerprint(version_body, ensure_ascii=False)
                and submission["experiment_id"] == row["experiment_id"]
                and submission["experiment_submission_id"] == row["submission_id"]
                and submission["experiment_hash"] == expected_hash
                and submission["strategy_fingerprint"] == result["fingerprints"]["strategy_and_parameters"]
                and locked["snapshot_id"] == evaluation["snapshot_id"]
                and locked["snapshot_hash"] == campaign["snapshot_hash"]
                and locked["evaluation_hash"] == campaign["evaluation_hash"]
                and locked["execution_rules"] == evaluation["execution_rules"]
                and locked["base_costs"] == costs
                and locked["runtime"] == evaluation["runtime"]
                and locked["strategy"] == strategy
                and locked["history_requirements"] == request["strategy"].get("history_requirements", [])
                and locked["history_policy"] == kickoff["scoring_policy"]["frozen"]
                and locked["strategy_executor"] == evaluation.get("strategy_executor", {"kind": "none"})
                and locked.get("decision_policy") == evaluation.get("decision_policy")
                and locked.get("protocol") == kickoff.get("protocol")
                and locked.get("research_partition") == kickoff.get("research_partition")
                and locked["protocol_hash"] == _protocol_hash(kickoff)
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Invalid locked research submission for {row['experiment_id']}.") from error
        if not valid:
            raise ValueError(f"Locked research submission differs from experiment {row['experiment_id']}.")
        checked.append("research_loop_submission")
    return checked


def _discovery_chart_evidence(
    experiment_id: str, run: dict, comparison: dict | None, campaign: dict,
    subject: dict, assessment: dict,
) -> dict:
    embedded = (comparison or {}).get("baseline") or {}
    recorded = campaign["baseline_record"]
    evaluation = campaign["evaluation"]
    frozen_benchmark = evaluation.get("dividend_baseline")
    benchmark = recorded.get("dividend_baseline") or frozen_benchmark or {}
    benchmark_name = benchmark.get("name") or recorded.get("name") or embedded.get("name")
    conflict = assessment["baseline_status"] == "conflict"
    start, end = subject["interval"]
    sessions = [day for day in subject["calendar"] if day and start and end and start <= day <= end]
    initial_cash = subject["costs"]["initial_cash"]
    candidate = performance_series(
        f"Candidate {experiment_id}", run.get("equity_curve") or (),
        initial_cash=initial_cash, metrics=subject["candidate"].get("metrics"),
        sessions=sessions, series_id=experiment_id,
        status="basis conflict" if conflict else assessment["baseline_status"],
    )
    baseline = performance_series(
        benchmark_name or "Equal-weight benchmark", embedded.get("equity_curve") or (),
        initial_cash=initial_cash, metrics=(subject["baseline"] or {}).get("metrics"),
        sessions=sessions, role="benchmark",
    )
    return {
        "candidate": {**candidate, "excluded": conflict, "comparable": assessment["strict_ranking_eligible"]},
        "benchmark": baseline if not conflict else None,
        "basis": _fingerprint({
            "benchmark_identity": benchmark or benchmark_name,
            "benchmark_curve": baseline["points"],
        }),
        "carried": (run.get("valuation_summary") or {}).get("carried_forward_sessions"),
        "signal_pauses": {
            "candidate": summarize_signal_pauses(run),
            **({"benchmark": summarize_signal_pauses(embedded or recorded)} if not conflict else {}),
        },
    }


def _experiment(
    connection, project_id: str, experiment_id: str, campaigns: dict, tables: set[str],
    charts: dict | None = None,
) -> dict:
    row = connection.execute(
        "SELECT experiment_id, campaign_id, submission_id, request_json, status, started_at "
        "FROM experiments WHERE experiment_id = ?", (experiment_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"Unknown experiment: {experiment_id}")
    if row["status"] != "succeeded":
        raise ValueError(f"Experiment {experiment_id} is not succeeded.")
    campaign_id = row["campaign_id"]
    if campaign_id not in campaigns:
        campaigns[campaign_id] = _campaign(connection, campaign_id)
    campaign = campaigns[campaign_id]
    evaluation = campaign["evaluation"]
    request = json.loads(row["request_json"])
    if not isinstance(request, dict) or not isinstance(request.get("strategy"), dict):
        raise ValueError(f"Experiment {experiment_id} has a malformed request.")
    if (
        request.get("campaign_id") != campaign_id
        or request.get("submission_id") != row["submission_id"]
    ):
        raise ValueError(f"Experiment {experiment_id} has inconsistent Campaign membership.")
    result_row = connection.execute(
        "SELECT result_json FROM experiments WHERE experiment_id = ?", (experiment_id,),
    ).fetchone()
    if not result_row["result_json"]:
        raise ValueError(f"Experiment {experiment_id} has no result.")
    result = json.loads(result_row["result_json"])
    del result_row
    if not isinstance(result, dict):
        raise ValueError(f"Experiment {experiment_id} has a malformed result.")
    request_hash = _fingerprint(request)
    result_hash = _fingerprint(result)
    fingerprints = result.get("fingerprints") or {}
    if not isinstance(fingerprints, dict):
        raise ValueError(f"Experiment {experiment_id} has malformed fingerprints.")
    if (
        fingerprints.get("evaluation") != campaign["evaluation_hash"]
        or fingerprints.get("snapshot") != campaign["snapshot_hash"]
        or fingerprints.get("partition") != evaluation.get("partition_content_hash")
        or result.get("data_kind") != evaluation.get("data_kind")
    ):
        raise ValueError(f"Experiment {experiment_id} differs from its Campaign.")
    if (
        fingerprints.get("runtime_dependencies") is not None
        and fingerprints["runtime_dependencies"] != evaluation.get("runtime")
    ) or (
        result.get("runtime_dependencies") is not None
        and result["runtime_dependencies"] != evaluation.get("runtime_dependencies")
    ):
        raise ValueError(f"Experiment {experiment_id} has conflicting frozen runtime evidence.")
    expected_strategy = _recorded_strategy_fingerprint(request, evaluation)
    if (
        expected_strategy is not None
        and fingerprints.get("strategy_and_parameters") is not None
        and fingerprints["strategy_and_parameters"] != expected_strategy
    ):
        raise ValueError(f"Experiment {experiment_id} has conflicting recorded strategy identity.")
    run = result.get("discovery")
    if not isinstance(run, dict):
        raise ValueError(f"Experiment {experiment_id} has no Discovery result.")
    _verify_result_identity(result, request, row, evaluation, run)
    comparison = run.get("baseline_comparison")
    if comparison is not None and not isinstance(comparison, dict):
        raise ValueError(f"Experiment {experiment_id} has a malformed baseline comparison.")
    baseline = comparison.get("baseline") if comparison is not None else None
    if baseline is not None and not isinstance(baseline, dict):
        raise ValueError(f"Experiment {experiment_id} has a malformed baseline.")
    run.pop("decision_records", None)
    if isinstance(baseline, dict):
        baseline.pop("decision_records", None)
    if isinstance(result.get("strategy"), dict):
        result["strategy"].pop("source", None)
    candidate, baseline = _compact_run(run), _compact_run(baseline)
    cross_checks = _cross_check_candidates(
        connection, tables, project_id, row, request, result, campaign,
    )
    cross_checks.extend(_cross_check_submissions(
        connection, tables, project_id, row, request, result, campaign,
    ))
    subject = {
        "subject_id": experiment_id,
        "subject_kind": "experiment",
        "scope": evaluation.get("data_kind"),
        "snapshot_id": evaluation.get("snapshot_id"),
        "partition_content_hash": evaluation.get("partition_content_hash"),
        "interval": [run.get("start_date"), run.get("end_date")],
        "calendar": campaign["calendar"],
        "costs": {
            key: evaluation.get(key)
            for key in ("initial_cash", "transaction_cost_bps", "slippage_bps")
        },
        "execution_rules": evaluation.get("execution_rules"),
        "candidate": candidate,
        "baseline": baseline,
    }
    assessment = assess_discovery(subject)
    baseline_record = campaign["baseline_record"]
    embedded = (comparison or {}).get("baseline") or {}
    if campaign["baseline"] is None and assessment["baseline_status"] != "conflict":
        assessment["baseline_status"] = "limited_evidence"
        assessment["strict_ranking_eligible"] = False
        assessment["unverified_dimensions"].append("campaign_baseline_record")
        assessment["basis_warnings"].append(
            "The Campaign baseline record is unavailable; strict ranking is not eligible."
        )
    elif (
        baseline is not None and campaign["baseline"] is not None
        and _recorded_disagreement(baseline, campaign["baseline"])
    ) or _recorded_disagreement(embedded, baseline_record) or (
        baseline_record.get("dividend_baseline") is not None
        and evaluation.get("dividend_baseline") is not None
        and _recorded_disagreement(baseline_record["dividend_baseline"], evaluation["dividend_baseline"])
    ):
        assessment["baseline_status"] = "conflict"
        assessment["strict_ranking_eligible"] = False
        assessment["vs_baseline"] = None
        assessment["basis_warnings"].append(
            "The embedded baseline conflicts with the Campaign baseline record."
        )
    if charts is not None:
        charts[experiment_id] = _discovery_chart_evidence(
            experiment_id, run, comparison, campaign, subject, assessment,
        )
    strategy = request.get("strategy") or {}
    identity = _strategy_identity(strategy, request.get("parameters"), evaluation, result)
    frozen_basis = {
        "evaluation": {
            key: value for key, value in evaluation.items()
            if key not in ("transaction_cost_bps", "slippage_bps")
        },
        "campaign_snapshot_hash": campaign["snapshot_hash"],
        "interval": subject["interval"],
        "calendar": subject["calendar"],
    }
    return {
        "experiment_id": experiment_id,
        "campaign_id": campaign_id,
        "submission_id": row["submission_id"],
        "scope": subject["scope"],
        "strategy": {
            "family": strategy.get("family"),
            "parameters": request.get("parameters"),
            "history_requirements": strategy.get("history_requirements", []),
        },
        "strategy_identity": identity,
        "basis": {
            **{
                key: subject[key]
                for key in (
                    "snapshot_id", "partition_content_hash", "interval", "costs", "execution_rules",
                )
            },
            "decision_policy": evaluation.get("decision_policy"),
            "history_policy": evaluation.get("history_policy"),
            "valuation_policy": (
                evaluation.get("valuation_policy")
                or (
                    subject["execution_rules"].get("valuation")
                    if isinstance(subject["execution_rules"], dict) else None
                )
            ),
            "runtime_sha256": evaluation.get("runtime"),
            "research_protocol": evaluation.get("research_protocol", "discovery-replay"),
            "as_of": evaluation.get("as_of"),
        },
        "candidate": candidate,
        "baseline": baseline,
        **{key: value for key, value in assessment.items() if key not in ("candidate", "baseline")},
        "trust": {
            "campaign_evaluation_hash_verified": True,
            "project_campaign_membership": True,
            "locked_or_trusted_cross_checked": bool(cross_checks),
            "cross_checked_records": sorted(set(cross_checks)),
            "cross_checked_scope": (
                "Project-local frozen identity and configuration only; "
                "Discovery result contents are not cross-checked."
            ),
            "unavailable_cross_check_tables": sorted(
                {"frozen_candidates", "research_loop_submissions"} - tables
            ),
            "note": "Report-time fingerprints do not prove earlier database immutability.",
        },
        "fingerprints": {
            "campaign_evaluation_sha256": campaign["evaluation_hash"],
            "campaign_snapshot_sha256": campaign["snapshot_hash"],
            "request_normalized_sha256": request_hash,
            "result_normalized_sha256": result_hash,
            "canonicalization": (
                "UTF-8 JSON; sort_keys=true; separators=(',', ':'); "
                "ensure_ascii=true; allow_nan=false"
            ),
        },
        "_subject": subject,
        "_frozen_basis": _fingerprint(frozen_basis),
        "_basis_values": frozen_basis,
    }


def _research_loop_hash(value: object) -> str:
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _trusted_json(path: Path, label: str, *, root: Path) -> dict:
    trusted_root = root.resolve()
    if not path.resolve().is_relative_to(trusted_root):
        raise ValidationEvidenceError(f"The trusted {label} is outside its store.")
    if path.is_symlink():
        raise ValidationEvidenceError(f"The trusted {label} is a symbolic link.")
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise ValidationEvidenceError(f"The trusted {label} is missing.") from error
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValidationEvidenceError(f"The trusted {label} is unreadable.") from error
    if not isinstance(body, dict):
        raise ValidationEvidenceError(f"The trusted {label} is malformed.")
    return body


def _published_validation_receipt(receipt: dict) -> dict:
    return {
        key: receipt[key]
        for key in (*_PUBLISHED_VALIDATION_FIELDS, *_OPTIONAL_VALIDATION_FIELDS)
        if key in receipt
    }


def _load_validation_receipt(store: Path, validation_id: str) -> dict:
    if not isinstance(validation_id, str) or not re.fullmatch(r"[0-9a-f]{64}", validation_id):
        raise ValidationEvidenceError("A Validation receipt has an invalid identity.")
    receipt_path = store / "research-loop-validations" / f"{validation_id}.json"
    if receipt_path.is_symlink() or not receipt_path.resolve().is_relative_to(store.resolve()):
        raise ValidationEvidenceError("The trusted Validation receipt is outside its store.")
    from prajnatrade.research_loop import load_tracking_receipt

    try:
        receipt = load_tracking_receipt(store, validation_id)
    except (OSError, UnicodeError, ValueError, TypeError, OverflowError) as error:
        raise ValidationEvidenceError(
            f"The trusted Validation receipt {validation_id} failed verification."
        ) from error
    if not isinstance(receipt, dict):
        raise ValidationEvidenceError("The trusted Validation receipt is malformed.")
    return receipt


def _verify_validation_receipt(
    connection,
    store: Path,
    round_id: str,
    version_id: str,
    experiment_id: str,
) -> dict:
    rows = list(
        connection.execute(
            "SELECT validation_id, version_id, receipt_json FROM research_loop_validations "
            "WHERE version_id = ?",
            (version_id,),
        )
    )
    if len(rows) != 1:
        raise ValidationEvidenceError("The project Validation receipt is ambiguous.")
    row = rows[0]
    validation_id = row["validation_id"]
    try:
        published = json.loads(row["receipt_json"])
    except (TypeError, json.JSONDecodeError) as error:
        raise ValidationEvidenceError("The project Validation receipt is malformed.") from error
    if not isinstance(published, dict) or row["version_id"] != version_id:
        raise ValidationEvidenceError("The project Validation receipt is unbound.")
    receipt = _load_validation_receipt(store, validation_id)
    if (
        receipt.get("validation_id") != validation_id
        or receipt.get("round_id") != round_id
        or receipt.get("version_id") != version_id
        or receipt.get("status") != "completed"
        or published != _published_validation_receipt(receipt)
    ):
        raise ValidationEvidenceError(
            "The trusted Validation receipt does not match the project's bound receipt."
        )
    provenance = receipt.get("provenance")
    if isinstance(provenance, dict) and provenance.get("experiment_id") not in (
        None,
        experiment_id,
    ):
        raise ValidationEvidenceError(
            "The Validation receipt is bound to another Discovery experiment."
        )
    return receipt


def _verify_revalidation_history(
    connection,
    store: Path,
    round_id: str,
    version_id: str,
    current_receipt: dict,
) -> dict:
    rows = list(
        connection.execute(
            "SELECT revalidation_id, version_id, validation_id, prior_validation_id, "
            "revalidation_json FROM research_loop_revalidations "
            "WHERE version_id = ? ORDER BY rowid",
            (version_id,),
        )
    )
    current_id = current_receipt["validation_id"]
    if not rows:
        if "prior_validation_id" in current_receipt or "evidence" in current_receipt:
            raise ValidationEvidenceError(
                "The current Validation receipt has no recorded revalidation binding."
            )
        provenance = current_receipt.get("provenance")
        provenance = provenance if isinstance(provenance, dict) else {}
        return {
            "status": "initial",
            "current_validation_id": current_id,
            "initial_validation_id": current_id,
            "prior_validation_id": None,
            "revalidation_id": None,
            "reason": None,
            "evidence_source": {
                "kind": "validation_provenance",
                "snapshot_id": provenance.get("snapshot_id"),
                "as_of": provenance.get("as_of"),
            },
        }

    previous_id = None
    latest = None
    for row in rows:
        try:
            body = json.loads(row["revalidation_json"])
        except (TypeError, json.JSONDecodeError) as error:
            raise ValidationEvidenceError("A project revalidation record is malformed.") from error
        if not isinstance(body, dict):
            raise ValidationEvidenceError("A project revalidation record is malformed.")
        revalidation_id = row["revalidation_id"]
        if not isinstance(revalidation_id, str) or not re.fullmatch(
            r"[0-9a-f]{64}", revalidation_id
        ):
            raise ValidationEvidenceError("A project revalidation identity is invalid.")
        record_path = store / "research-loop-revalidations" / f"{revalidation_id}.json"
        trusted = _trusted_json(record_path, "revalidation record", root=store)
        try:
            expected = _research_loop_hash(
                {key: value for key, value in body.items() if key != "revalidation_id"}
            )
        except (TypeError, ValueError, OverflowError) as error:
            raise ValidationEvidenceError(
                "A project revalidation record cannot be fingerprinted."
            ) from error
        if (
            body.get("revalidation_id") != revalidation_id
            or revalidation_id != expected
            or trusted != body
            or row["version_id"] != version_id
            or body.get("round_id") != round_id
            or body.get("version_id") != version_id
            or body.get("validation_id") != row["validation_id"]
            or body.get("prior_validation_id") != row["prior_validation_id"]
        ):
            raise ValidationEvidenceError(
                "A trusted revalidation record failed its identity or binding check."
            )
        prior_id = body.get("prior_validation_id")
        prior_receipt = _load_validation_receipt(store, prior_id)
        if (
            prior_receipt.get("round_id") != round_id
            or prior_receipt.get("version_id") != version_id
            or body.get("prior_receipt_hash") != prior_receipt.get("receipt_hash")
            or body.get("prior_receipt") != _published_validation_receipt(prior_receipt)
            or (previous_id is not None and prior_id != previous_id)
        ):
            raise ValidationEvidenceError(
                "The revalidation history does not match its prior Validation receipt."
            )
        result = body.get("result")
        evidence = body.get("evidence")
        if (
            not isinstance(result, dict)
            or not isinstance(evidence, dict)
            or result.get("status") != "revalidated"
            or result.get("round_id") != round_id
            or result.get("version_id") != version_id
            or result.get("validation_id") != row["validation_id"]
            or result.get("receipt_hash") != body.get("receipt_hash")
            or result.get("evidence") != evidence
            or body.get("receipt_hash") is None
        ):
            raise ValidationEvidenceError("A revalidation result is not bound to its record.")
        previous_id = row["validation_id"]
        latest = body

    if latest is None or previous_id != current_id:
        raise ValidationEvidenceError(
            "The current Validation receipt does not match its revalidation history."
        )
    if (
        current_receipt.get("receipt_hash") != latest.get("receipt_hash")
        or current_receipt.get("prior_validation_id") != latest.get("prior_validation_id")
        or current_receipt.get("evidence") != latest.get("evidence")
    ):
        raise ValidationEvidenceError(
            "The current Validation receipt differs from its revalidation record."
        )
    evidence = latest["evidence"]
    evidence_source = {
        "kind": "revalidation_evidence",
        **{
            key: evidence[key]
            for key in (
                "snapshot_id",
                "previous_snapshot_id",
                "snapshot_changed",
                "as_of",
                "corrected",
                "runtime_changed",
                "validation_kind",
            )
            if key in evidence
        },
    }
    return {
        "status": "revalidated",
        "current_validation_id": current_id,
        "initial_validation_id": rows[0]["prior_validation_id"],
        "prior_validation_id": latest["prior_validation_id"],
        "revalidation_id": latest["revalidation_id"],
        "reason": latest.get("reason"),
        "validation_reason": latest.get("validation_reason"),
        "evidence_source": evidence_source,
    }


def _validation_attempt_state(
    connection,
    round_id: str,
    version_id: str,
) -> dict:
    attempts = []
    for row in connection.execute(
        "SELECT validation_id, attempt, status, attempt_json "
        "FROM research_loop_validation_attempts ORDER BY rowid"
    ):
        try:
            detail = json.loads(row["attempt_json"])
        except (TypeError, json.JSONDecodeError) as error:
            raise ValidationEvidenceError("A Validation attempt record is malformed.") from error
        if not isinstance(detail, dict) or detail.get("version_id") != version_id:
            continue
        if detail.get("round_id") != round_id:
            raise ValidationEvidenceError("A Validation attempt is bound to another round.")
        attempts.append(row)
    if not attempts:
        return {"phase": "not_run", "attempts": 0}
    latest = attempts[-1]
    if latest["status"] == "completed":
        raise ValidationEvidenceError(
            "A completed Validation attempt is missing its project receipt."
        )
    if latest["status"] not in {"running", "interrupted"}:
        raise ValidationEvidenceError("A Validation attempt has an unknown state.")
    return {
        "phase": latest["status"],
        "validation_id": latest["validation_id"],
        "attempts": len(attempts),
    }


def _round_validation_uses(connection, round_id: str) -> tuple[dict[str, dict], dict]:
    fields = (
        "use_id",
        "round_id",
        "version_id",
        "sequence",
        "kind",
        "admission_id",
        "validation_id",
        "consumed_at",
    )
    uses: dict[str, dict] = {}
    rows = list(
        connection.execute(
            "SELECT use_id, round_id, version_id, sequence, kind, admission_id, "
            "validation_id, consumed_at FROM research_loop_validation_uses "
            "WHERE round_id = ? ORDER BY sequence",
            (round_id,),
        )
    )
    for row in rows:
        use = {field: row[field] for field in fields}
        try:
            expected = _research_loop_hash(
                {key: value for key, value in use.items() if key != "use_id"}
            )
        except (TypeError, ValueError, OverflowError) as error:
            raise ValidationEvidenceError(
                "The Validation usage ledger cannot be fingerprinted."
            ) from error
        if (
            use["use_id"] != expected
            or use["kind"] not in {"automatic", "manual"}
            or not isinstance(use["sequence"], int)
            or use["sequence"] < 1
            or use["version_id"] in uses
        ):
            raise ValidationEvidenceError("The Validation usage ledger is inconsistent.")
        uses[use["version_id"]] = use
    automatic = sum(use["kind"] == "automatic" for use in uses.values())
    manual = sum(use["kind"] == "manual" for use in uses.values())
    return uses, {
        "automatic_used": automatic,
        "manual_used": manual,
        "total_used": len(uses),
    }


def _matching_round_submission(
    connection,
    round_id: str,
    experiment: dict,
) -> dict | None:
    matches = []
    for row in connection.execute(
        "SELECT version_id, submission_id, submission_json "
        "FROM research_loop_submissions WHERE round_id = ? ORDER BY rowid",
        (round_id,),
    ):
        try:
            submission = json.loads(row["submission_json"])
        except (TypeError, json.JSONDecodeError) as error:
            raise ValidationEvidenceError(
                "A locked Research Loop submission is malformed."
            ) from error
        if not isinstance(submission, dict):
            raise ValidationEvidenceError("A locked Research Loop submission is malformed.")
        if (
            submission.get("round_id") != round_id
            or submission.get("version_id") != row["version_id"]
            or submission.get("submission_id") != row["submission_id"]
        ):
            raise ValidationEvidenceError("A locked Research Loop submission is unbound.")
        if submission.get("experiment_id") != experiment["experiment_id"]:
            continue
        if submission.get("experiment_submission_id") != experiment["submission_id"]:
            raise ValidationEvidenceError(
                "The locked Research Loop submission differs from the selected experiment."
            )
        matches.append(
            {
                "version_id": row["version_id"],
                "submission": submission,
            }
        )
    if len(matches) > 1:
        raise ValidationEvidenceError(
            "More than one locked Research Loop version matches the selected experiment."
        )
    return matches[0] if matches else None


def _project_validation_metrics(metrics: object) -> dict:
    if not isinstance(metrics, dict):
        return {key: None for key in _VALIDATION_METRICS}
    return {key: metrics.get(key) for key in _VALIDATION_METRICS}


def _derived_validation_references(metrics: dict) -> dict:
    total_return = metrics.get("total_return")
    sessions = metrics.get("sessions")
    valued_sessions = metrics.get("valued_sessions")
    gaps = metrics.get("valuation_gaps")
    annualized = None
    if (
        _number(total_return)
        and total_return >= -1
        and _number(sessions)
        and sessions > 0
        and _number(valued_sessions)
        and valued_sessions == sessions
        and _number(gaps)
        and gaps == 0
    ):
        try:
            candidate = (1 + total_return) ** (252 / sessions) - 1
            if _number(candidate):
                annualized = candidate
        except (OverflowError, ZeroDivisionError):
            annualized = None
    drawdown = metrics.get("max_drawdown")
    calmar = None
    if annualized is not None and _number(drawdown) and drawdown != 0:
        candidate = annualized / abs(drawdown)
        calmar = candidate if _number(candidate) else None
    return {"annualized_return": annualized, "calmar_ratio": calmar}


def _validated_comparison_entry(
    connection,
    store: Path,
    round_id: str,
    campaign_id: str,
    experiment: dict,
    uses: dict[str, dict],
    *,
    formal_round: bool,
) -> dict:
    experiment_id = experiment["experiment_id"]
    if experiment["campaign_id"] != campaign_id:
        return {
            "experiment_id": experiment_id,
            "campaign_id": experiment["campaign_id"],
            "status": "not_applicable",
            "reason": "campaign_mismatch",
            "message": (
                "This experiment belongs to another Campaign and is not applicable "
                "to this round's Validation."
            ),
        }
    match = _matching_round_submission(connection, round_id, experiment)
    if match is None:
        return {
            "experiment_id": experiment_id,
            "campaign_id": experiment["campaign_id"],
            "status": "not_validated",
            "phase": "no_locked_submission",
            "validation_state": "not_submitted",
        }
    version_id = match["version_id"]
    rows = list(
        connection.execute(
            "SELECT validation_id, version_id, receipt_json FROM research_loop_validations "
            "WHERE version_id = ?",
            (version_id,),
        )
    )
    if not rows:
        result = _validation_attempt_state(connection, round_id, version_id)
        if version_id in uses and result["phase"] == "not_run":
            result = {"phase": "reserved", "attempts": 0}
        return {
            "experiment_id": experiment_id,
            "campaign_id": experiment["campaign_id"],
            "version_id": version_id,
            "status": "not_validated",
            "validation_state": result["phase"],
            **result,
        }
    receipt = _verify_validation_receipt(
        connection,
        store,
        round_id,
        version_id,
        experiment_id,
    )
    revalidation = _verify_revalidation_history(
        connection,
        store,
        round_id,
        version_id,
        receipt,
    )
    if formal_round:
        use = uses.get(version_id)
        usage = receipt.get("usage")
        if (
            use is None
            or not isinstance(usage, dict)
            or any(
                usage.get(key) != use.get(key)
                for key in (
                    "use_id",
                    "kind",
                    "admission_id",
                    "sequence",
                )
            )
            or use["validation_id"] != revalidation["initial_validation_id"]
        ):
            raise ValidationEvidenceError(
                "The formal Validation receipt differs from its counted usage record."
            )
    receipt_metrics = receipt.get("metrics")
    if not isinstance(receipt_metrics, dict):
        receipt_metrics = {}
    candidate_raw = receipt_metrics.get("candidate")
    benchmark_raw = receipt_metrics.get("benchmark")
    candidate = _project_validation_metrics(candidate_raw)
    benchmark = _project_validation_metrics(benchmark_raw)
    candidate_derived = _derived_validation_references(candidate)
    benchmark_derived = _derived_validation_references(benchmark)
    candidate_return = candidate.get("total_return")
    benchmark_return = benchmark.get("total_return")
    excess = None
    if _number(candidate_return) and _number(benchmark_return):
        candidate_excess = (candidate_return - benchmark_return) * 100
        excess = candidate_excess if _number(candidate_excess) else None
    hard_conditions = []
    checks = receipt.get("checks")
    checks = checks if isinstance(checks, dict) else {}
    conditions = checks.get("hard_conditions") or []
    if not isinstance(conditions, list):
        raise ValidationEvidenceError("Validation hard-condition evidence is malformed.")
    for condition in conditions:
        if not isinstance(condition, dict):
            raise ValidationEvidenceError("Validation hard-condition evidence is malformed.")
        hard_conditions.append(
            {
                "id": condition.get("id"),
                "metric": condition.get("metric"),
                "operator": condition.get("operator"),
                "threshold": condition.get("value"),
                "measured": condition.get("observed"),
                "result": condition.get("status"),
            }
        )
    trailing = receipt.get("trailing")
    scoring = receipt.get("scoring")
    interval_source = trailing if isinstance(trailing, dict) else scoring
    interval = (
        {
            key: interval_source[key]
            for key in ("start", "end", "sessions")
            if key in interval_source
        }
        if isinstance(interval_source, dict)
        else None
    )
    return {
        "experiment_id": experiment_id,
        "campaign_id": experiment["campaign_id"],
        "version_id": version_id,
        "status": "validated",
        "phase": "completed",
        "validation_id": receipt["validation_id"],
        "validation_kind": receipt.get("validation_kind"),
        "receipt_hash": receipt["receipt_hash"],
        "outcome": receipt.get("outcome"),
        "reason": receipt.get("reason"),
        "validation_interval": interval,
        "metrics": {
            "candidate": candidate,
            "benchmark": benchmark,
            "excess_total_return_pp": excess,
        },
        "derived_reference": {
            "annualized_return": {
                "candidate": candidate_derived["annualized_return"],
                "benchmark": benchmark_derived["annualized_return"],
            },
            "calmar_ratio": {
                "candidate": candidate_derived["calmar_ratio"],
                "benchmark": benchmark_derived["calmar_ratio"],
            },
            "classification": "derived_reference",
        },
        "hard_conditions": hard_conditions,
        "revalidation": revalidation,
        "opened_protected_source": receipt.get("opened_protected_source"),
        "query_debited": receipt.get("query_debited"),
    }


def _validation_comparison(
    connection,
    tables: set[str],
    project_id: str,
    round_id: str,
    store: Path,
    experiments: list[dict],
    campaigns: dict,
) -> dict:
    missing = _VALIDATION_TABLES - tables
    if missing:
        raise ValidationEvidenceError(
            f"Research Loop evidence tables are missing: {', '.join(sorted(missing))}."
        )
    if not isinstance(round_id, str) or not re.fullmatch(r"[0-9a-f]{64}", round_id):
        raise ValidationEvidenceError("The selected research round ID is invalid.")
    round_row = connection.execute(
        "SELECT campaign_id, kickoff_json FROM research_loop_rounds WHERE round_id = ?",
        (round_id,),
    ).fetchone()
    if round_row is None:
        raise ValidationEvidenceError("The selected research round is not in this project.")
    try:
        project_record = json.loads(round_row["kickoff_json"])
    except (TypeError, json.JSONDecodeError) as error:
        raise ValidationEvidenceError("The project research round is malformed.") from error
    if not isinstance(project_record, dict):
        raise ValidationEvidenceError("The project research round is malformed.")
    trusted_round = _trusted_json(
        store / "research-loop-rounds" / f"{round_id}.json",
        "research round",
        root=store,
    )
    round_body = {
        key: value
        for key, value in trusted_round.items()
        if key not in {"kickoff_hash", "opened_at", "reuse_disclosure"}
    }
    try:
        round_hash = _research_loop_hash(round_body)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValidationEvidenceError(
            "The trusted research round cannot be fingerprinted."
        ) from error
    if (
        trusted_round.get("round_id") != round_id
        or trusted_round.get("kickoff_hash") != round_hash
        or trusted_round != project_record
        or trusted_round.get("project_id") != project_id
        or trusted_round.get("campaign_id") != round_row["campaign_id"]
    ):
        raise ValidationEvidenceError(
            "The trusted research round does not match the project binding."
        )
    campaign_id = trusted_round["campaign_id"]
    try:
        campaign = campaigns.get(campaign_id)
        if campaign is None:
            campaign = _campaign(connection, campaign_id)
            campaigns[campaign_id] = campaign
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        raise ValidationEvidenceError(
            "The research round's Campaign evidence is invalid."
        ) from error
    kickoff = trusted_round.get("kickoff")
    frozen_campaign = kickoff.get("frozen_campaign") if isinstance(kickoff, dict) else None
    if not isinstance(frozen_campaign, dict) or any(
        frozen_campaign.get(key) != expected
        for key, expected in {
            "snapshot_id": campaign["evaluation"].get("snapshot_id"),
            "snapshot_hash": campaign["snapshot_hash"],
            "campaign_evaluation_hash": campaign["evaluation_hash"],
            "partition_content_hash": campaign["evaluation"].get("partition_content_hash"),
            "data_kind": campaign["evaluation"].get("data_kind"),
            "execution_rules": campaign["evaluation"].get("execution_rules"),
        }.items()
    ):
        raise ValidationEvidenceError(
            "The approved research round differs from its frozen Campaign."
        )
    uses, used_counts = _round_validation_uses(connection, round_id)
    if not isinstance(kickoff, dict):
        raise ValidationEvidenceError("The approved research round is malformed.")
    formal_round = "research_partition" in kickoff
    validation_policy = kickoff.get("validation_policy")
    auto_limit = (
        validation_policy.get("auto_validation_limit")
        if isinstance(validation_policy, dict)
        else None
    )
    if auto_limit is not None and (
        not isinstance(auto_limit, int) or isinstance(auto_limit, bool) or auto_limit < 1
    ):
        raise ValidationEvidenceError("The round's Validation allowance is malformed.")
    usage = {
        "auto_limit": auto_limit,
        **used_counts,
        "remaining": max(0, auto_limit - used_counts["automatic_used"])
        if auto_limit is not None
        else None,
    }
    reuse = trusted_round.get("reuse_disclosure") or {}
    if not isinstance(reuse, dict):
        raise ValidationEvidenceError("The round's reuse disclosure is malformed.")
    previous_rounds = reuse.get("previous_rounds") or []
    feedback = reuse.get("feedback") or []
    if not isinstance(previous_rounds, list) or not isinstance(feedback, list):
        raise ValidationEvidenceError("The round's reuse disclosure is malformed.")
    interval = None
    partition = kickoff.get("research_partition")
    trailing = partition.get("trailing") if isinstance(partition, dict) else None
    if isinstance(trailing, dict):
        interval = {
            key: trailing[key]
            for key in ("start", "end", "sessions", "content_hash")
            if key in trailing
        }
    return {
        "round": {
            "round_id": round_id,
            "campaign_id": campaign_id,
            "validation_interval": interval,
            "usage": usage,
            "reuse_disclosure": {
                "previous_round_count": len(previous_rounds),
                "feedback_reference_count": len(feedback),
                "overlapping": reuse.get("overlapping"),
            },
        },
        "experiments": [
            _validated_comparison_entry(
                connection,
                store,
                round_id,
                campaign_id,
                item,
                uses,
                formal_round=formal_round,
            )
            for item in experiments
        ],
    }


def _basis_mismatches(left: dict, right: dict) -> list[str]:
    left_evaluation, right_evaluation = left["evaluation"], right["evaluation"]
    fields = sorted(set(left_evaluation) | set(right_evaluation))
    changed = [
        key for key in fields
        if key not in left_evaluation or key not in right_evaluation
        or left_evaluation[key] != right_evaluation[key]
    ]
    changed.extend(
        key for key in ("campaign_snapshot_hash", "interval", "calendar")
        if left[key] != right[key]
    )
    return changed


def _guard_comparisons(comparisons: list[dict], experiments: list[dict]) -> None:
    by_id = {item["experiment_id"]: item for item in experiments}
    for comparison in comparisons:
        left, right = [by_id[identifier] for identifier in comparison["versions"]]
        mismatches = _basis_mismatches(left["_basis_values"], right["_basis_values"])
        comparison["strict_basis_mismatches"] = mismatches
        for item in (left, right):
            entry = comparison["per_version"][item["experiment_id"]]
            for key in ("baseline_status", "strict_ranking_eligible", "unverified_dimensions", "vs_baseline"):
                entry[key] = item[key]
            for warning in item["basis_warnings"]:
                if warning not in entry["basis_warnings"]:
                    entry["basis_warnings"].append(warning)
        reason = None
        if mismatches:
            reason = "FROZEN_BASIS_MISMATCH"
        elif any(item["baseline_status"] == "conflict" for item in (left, right)):
            reason = "BASELINE_MISMATCH"
        elif left["baseline"] != right["baseline"]:
            reason = "BASELINE_MISMATCH"
        if reason and comparison["comparable"]:
            comparison.update({
                "comparable": False,
                "reason": reason,
                "basis": None,
                "candidate_delta": None,
                "baseline_delta": None,
                "candidate_vs_baseline": None,
            })
            for entry in comparison["per_version"].values():
                entry["basis_warnings"].append(
                    "Cross-experiment basis differs; excess is only against this version's baseline."
                )


def _number(value: object) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _metric(item: dict, metric: str) -> float | None:
    if metric == "excess_total_return":
        value = (item.get("vs_baseline") or {}).get("total_return")
    elif metric == "abs_max_drawdown":
        value = (item.get("candidate") or {}).get("metrics", {}).get("max_drawdown")
        value = abs(value) if _number(value) else None
    else:
        value = (item.get("candidate") or {}).get("metrics", {}).get(metric)
    return float(value) if _number(value) else None


def _rankings(items: list[dict]) -> dict:
    rankings = {}
    excluded = [
        {"experiment_id": item["experiment_id"], "reason": "BASELINE_CONFLICT"}
        for item in items if item["baseline_status"] == "conflict"
    ]
    for metric, direction in _RANKING_DIRECTIONS.items():
        present = [
            (item, _metric(item, metric))
            for item in items if item["baseline_status"] != "conflict"
        ]
        missing = sorted(item["experiment_id"] for item, value in present if value is None)
        present = [(item, value) for item, value in present if value is not None]
        present.sort(key=lambda pair: (
            pair[1] if direction == "ascending" else -pair[1], pair[0]["experiment_id"],
        ))
        counts = Counter(value for _, value in present)
        rows = []
        prior = object()
        rank = 0
        for index, (item, value) in enumerate(present, 1):
            if value != prior:
                rank = index
            rows.append({
                "experiment_id": item["experiment_id"],
                "rank": rank,
                "value": value,
                "tied": counts[value] > 1,
                "baseline_status": item["baseline_status"],
                "strict_ranking_eligible": item["strict_ranking_eligible"],
            })
            prior = value
        rankings[metric] = {
            "direction": direction, "rows": rows, "missing": missing,
            "excluded": excluded,
        }
    return rankings


def _cost_groups(experiments: list[dict]) -> list[dict]:
    grouped: dict[str, dict] = {}
    for item in experiments:
        costs = item["basis"]["costs"]
        group_id = _fingerprint({
            "basis": item["_frozen_basis"],
            "costs": costs,
            "baseline": item["baseline"],
        })
        if group_id not in grouped:
            grouped[group_id] = {
                "group_id": group_id,
                "costs": costs,
                "basis": {
                    "scope": item["scope"],
                    "snapshot_id": item["basis"]["snapshot_id"],
                    "partition_content_hash": item["basis"]["partition_content_hash"],
                    "interval": item["basis"]["interval"],
                    "campaign_snapshot_hash": item["_basis_values"]["campaign_snapshot_hash"],
                    "frozen_basis_fingerprint": item["_frozen_basis"],
                },
                "experiment_ids": [],
                "_basis": item["_frozen_basis"],
                "_basis_values": item["_basis_values"],
                "_items": [],
            }
        grouped[group_id]["experiment_ids"].append(item["experiment_id"])
        grouped[group_id]["_items"].append(item)
    groups = sorted(grouped.values(), key=lambda group: group["group_id"])
    for group in groups:
        group["experiment_ids"].sort()
        group["rankings"] = _rankings(group["_items"])
    return groups


def _cost_order(left: dict, right: dict) -> tuple[dict, dict] | None:
    keys = ("transaction_cost_bps", "slippage_bps")
    first = [left["costs"].get(key) for key in keys]
    second = [right["costs"].get(key) for key in keys]
    if not all(_number(value) and value >= 0 for value in (*first, *second)):
        return None
    if first != second and all(a <= b for a, b in zip(first, second, strict=True)):
        return left, right
    if first != second and all(b <= a for a, b in zip(first, second, strict=True)):
        return right, left
    return None


def _strict_pairs(base: dict, stress: dict, groups: list[dict]) -> tuple[list[dict], list[dict]]:
    indexes: list[dict[str, list[dict]]] = []
    issues = []
    multiplicities: list[dict[str, int]] = []
    for selected in (base, stress):
        counts: dict[str, int] = {}
        for group in groups:
            if group["_basis"] != selected["_basis"] or group["costs"] != selected["costs"]:
                continue
            for item in group["_items"]:
                identity = item["strategy_identity"]
                if identity["strict_pairable"]:
                    fingerprint = identity["fingerprint"]
                    counts[fingerprint] = counts.get(fingerprint, 0) + 1
        multiplicities.append(counts)
    for group in (base, stress):
        index: dict[str, list[dict]] = {}
        for item in group["_items"]:
            if item["baseline_status"] != "verified":
                issues.append({
                    "experiment_id": item["experiment_id"],
                    "reason": "BASELINE_NOT_VERIFIED",
                })
            elif not item["strict_ranking_eligible"]:
                issues.append({
                    "experiment_id": item["experiment_id"],
                    "reason": "NO_COMPARABLE_FINANCIAL_METRIC",
                })
            identity = item["strategy_identity"]
            if not identity["strict_pairable"]:
                issues.append({
                    "experiment_id": item["experiment_id"],
                    "reason": identity.get("reason", "STRATEGY_IDENTITY_UNAVAILABLE"),
                })
                continue
            if any(counts.get(identity["fingerprint"], 0) > 1 for counts in multiplicities):
                issues.append({
                    "experiment_id": item["experiment_id"],
                    "reason": "AMBIGUOUS_DUPLICATE",
                })
                continue
            if item["baseline_status"] != "verified" or not item["strict_ranking_eligible"]:
                continue
            index.setdefault(identity["fingerprint"], []).append(item)
        indexes.append(index)
    pairs = []
    for identity in sorted(set(indexes[0]) | set(indexes[1])):
        first, second = indexes[0].get(identity, []), indexes[1].get(identity, [])
        if len(first) == len(second) == 1:
            pairs.append({
                "strategy_fingerprint": identity,
                "base_experiment_id": first[0]["experiment_id"],
                "stress_experiment_id": second[0]["experiment_id"],
            })
        else:
            reason = "AMBIGUOUS_DUPLICATE" if len(first) > 1 or len(second) > 1 else "NO_STRICT_MATCH"
            issues.extend(
                {"experiment_id": item["experiment_id"], "reason": reason}
                for item in first + second
            )
    return pairs, sorted(issues, key=lambda issue: (issue["experiment_id"], issue["reason"]))


def _reversals(pairs: list[dict], experiments: dict[str, dict]) -> list[dict]:
    reversals = []
    for first, second in itertools.combinations(pairs, 2):
        for metric, direction in _RANKING_DIRECTIONS.items():
            base_ids = [first["base_experiment_id"], second["base_experiment_id"]]
            stress_ids = [first["stress_experiment_id"], second["stress_experiment_id"]]
            base_values = [_metric(experiments[identifier], metric) for identifier in base_ids]
            stress_values = [_metric(experiments[identifier], metric) for identifier in stress_ids]
            reason = None
            if any(value is None for value in (*base_values, *stress_values)):
                reason = "METRIC_MISSING"
            elif base_values[0] == base_values[1] or stress_values[0] == stress_values[1]:
                reason = "TIED_RANK"
            if reason:
                flipped = None
                base_order = stress_order = None
            else:
                reverse = direction == "descending"
                base_order = [identifier for _, identifier in sorted(
                    zip(base_values, base_ids, strict=True), reverse=reverse,
                )]
                stress_order = [identifier for _, identifier in sorted(
                    zip(stress_values, stress_ids, strict=True), reverse=reverse,
                )]
                flipped = (base_order[0] == base_ids[0]) != (stress_order[0] == stress_ids[0])
            reversals.append({
                "metric": metric,
                "strategy_fingerprints": [first["strategy_fingerprint"], second["strategy_fingerprint"]],
                "base_order": base_order,
                "stress_order": stress_order,
                "flipped": flipped,
                "reason": reason,
            })
    return reversals


def _stress_comparisons(groups: list[dict], experiments: list[dict]) -> list[dict]:
    by_id = {item["experiment_id"]: item for item in experiments}
    comparisons = []
    for left, right in itertools.combinations(groups, 2):
        if left["_basis"] != right["_basis"]:
            continue
        ordered = _cost_order(left, right)
        if ordered is None:
            continue
        base, stress = ordered
        pairs, issues = _strict_pairs(base, stress, groups)
        comparisons.append({
            "base_cost_group_id": base["group_id"],
            "stress_cost_group_id": stress["group_id"],
            "strict_pairs": pairs,
            "pairing_issues": issues,
            "ranking_reversals": _reversals(pairs, by_id),
        })
    return comparisons


def _excluded_cost_comparisons(groups: list[dict]) -> list[dict]:
    excluded = []
    for left, right in itertools.combinations(groups, 2):
        mismatches = _basis_mismatches(left["_basis_values"], right["_basis_values"])
        if mismatches:
            reason = "FROZEN_BASIS_MISMATCH"
        elif left["costs"] != right["costs"] and _cost_order(left, right) is None:
            reason = "COST_DIRECTION_AMBIGUOUS"
        elif left["costs"] == right["costs"]:
            reason = "BASELINE_VARIANT"
        else:
            continue
        excluded.append({
            "cost_group_ids": [left["group_id"], right["group_id"]],
            "reason": reason,
            "mismatched_dimensions": mismatches,
        })
    return excluded


def _validate_destinations(
    project: Path, destinations: list[Path], *, protected_roots: tuple[Path, ...] = (),
) -> None:
    resolved = [destination.resolve() for destination in destinations]
    if len(set(resolved)) != len(resolved):
        raise ValueError("Comparison outputs must be distinct.")
    project_root = project.resolve()
    for destination, target in zip(destinations, resolved, strict=True):
        if destination.is_symlink():
            raise ValueError("Comparison outputs cannot be symbolic links.")
        if destination.exists() and destination.stat().st_nlink > 1:
            raise ValueError("Comparison outputs cannot be hard-linked files.")
        if target == project_root or target.is_relative_to(project_root):
            raise ValueError("Comparison outputs must be outside the input project.")
        if any(
            target == root.resolve() or target.is_relative_to(root.resolve())
            for root in protected_roots
        ):
            raise ValueError("Comparison outputs must be outside trusted input stores.")
        if destination.exists() and not destination.is_file():
            raise ValueError("Comparison outputs must be regular files.")


def write_preapproval_comparison(
    project: str | Path, experiment_ids: list[str], output: str | Path,
    *, html: str | Path | None = None, round_id: str | None = None,
    store: str | Path | None = None,
) -> dict[str, Any]:
    """Write a compact report without changing the research project."""
    if (
        len(experiment_ids) < 2
        or any(not isinstance(identifier, str) or not identifier.strip() for identifier in experiment_ids)
        or len(set(experiment_ids)) != len(experiment_ids)
    ):
        raise ValueError("Select at least two distinct experiment IDs.")
    if (round_id is None) != (store is None):
        raise ValueError("Pass --round-id and --store together to include Validation evidence.")
    project_path, destination = Path(project), Path(output)
    trusted_store = None
    if store is not None:
        from prajnatrade.protected_eval import evaluation_store

        trusted_store = evaluation_store(store, read_only=True)
        if trusted_store.is_relative_to(project_path.resolve()):
            raise ValueError("Trusted evaluation store must be outside the research project.")
    destinations = [destination] + ([Path(html)] if html is not None else [])
    protected_roots = (trusted_store,) if trusted_store is not None else ()
    _validate_destinations(
        project_path, destinations, protected_roots=protected_roots,
    )
    charts = {} if html is not None else None
    with closing(connect(project_path / ".prajnatrade" / "project.sqlite")) as connection:
        tables = {
            row["name"] for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table'"
            )
        }
        missing = {"project", "campaigns", "experiments", "frozen_candidates"} - tables
        if missing:
            raise ValueError(f"Required project tables are missing: {', '.join(sorted(missing))}.")
        loop_tables = {"research_loop_rounds", "research_loop_submissions"}
        if tables & loop_tables and not loop_tables <= tables:
            raise ValueError("Required research loop tables are missing.")
        projects = connection.execute("SELECT project_id FROM project").fetchall()
        if len(projects) != 1 or not projects[0]["project_id"]:
            raise ValueError("Project identity is missing or ambiguous.")
        project_id = projects[0]["project_id"]
        campaigns: dict[str, dict] = {}
        experiments = [
            _experiment(connection, project_id, experiment_id, campaigns, tables, charts)
            for experiment_id in sorted(experiment_ids)
        ]
        validation_comparison = None
        if round_id is not None and trusted_store is not None:
            try:
                validation_comparison = _validation_comparison(
                    connection, tables, project_id, round_id,
                    trusted_store, experiments, campaigns,
                )
            except ValidationEvidenceError:
                raise
            except (sqlite3.Error, ValueError, KeyError, TypeError, OverflowError) as error:
                raise ValidationEvidenceError(
                    "The selected Research Loop Validation evidence is malformed."
                ) from error
    comparisons = compare_discovery([item.pop("_subject") for item in experiments])
    _guard_comparisons(comparisons, experiments)
    groups = _cost_groups(experiments)
    stress_comparisons = _stress_comparisons(groups, experiments)
    excluded = _excluded_cost_comparisons(groups)
    for item in experiments:
        del item["_frozen_basis"], item["_basis_values"]
    for group in groups:
        del group["_basis"], group["_basis_values"], group["_items"]
    document = {
        "schema_version": 1,
        "kind": "preapproval_discovery_comparison",
        "project_id": project_id,
        "experiments": experiments,
        "discovery_comparisons": comparisons,
        "cost_groups": groups,
        "stress_comparisons": stress_comparisons,
        "excluded_cost_comparisons": excluded,
    }
    if validation_comparison is not None:
        document["validation_comparison"] = validation_comparison
    document = _redact(document)
    encoded = json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if html is not None:
        from prajnatrade.preapproval_html import render_preapproval_html

        html_text = render_preapproval_html(document, _redact(charts))
    _validate_destinations(
        project_path, destinations, protected_roots=protected_roots,
    )
    write_text_atomic(destination, encoded, reject_symlink=True, require_unlinked=True)
    if html is not None:
        try:
            _validate_destinations(
                project_path, destinations, protected_roots=protected_roots,
            )
            write_text_atomic(Path(html), html_text, reject_symlink=True, require_unlinked=True)
        except (OSError, ValueError) as error:
            raise OSError(
                f"Published {destination}; failed to publish {html}: {error}"
            ) from error
    return {
        "schema_version": 1, "status": "written", "kind": document["kind"],
        "output": str(destination), "html": str(html) if html is not None else None,
    }
