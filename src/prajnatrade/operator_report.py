"""Operator-only, read-only handoff for one approved tracking release."""

import hashlib
import json
import math
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from prajnatrade import release, research_loop, shadow
from prajnatrade.decision_window import normalize_decision_policy
from prajnatrade.operator_annotations import committed_annotations
from prajnatrade.operator_portfolio import frozen_pool, portfolio_projection
from prajnatrade.read_only import connect
from prajnatrade.report_io import write_text_atomic
from prajnatrade.stock_income import cash_flow_day, tax_enabled


def _canonical_json_sha256(value: object, *, ensure_ascii: bool) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=ensure_ascii, allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _missing(message: str) -> release.ReleaseRejection:
    return release.ReleaseRejection("REPORT_EVIDENCE_MISSING", "report", "inspect", message)


def _mismatch(message: str) -> release.ReleaseRejection:
    return release.ReleaseRejection("REPORT_BINDING_MISMATCH", "report", "inspect", message)


def _ledger_batch(path: Path, release_ids: list[str]) -> dict[str, shadow.LedgerHistory]:
    database = shadow.Ledger(path, read_only=True)
    try:
        histories: dict[str, shadow.LedgerHistory] = {}
        for release_id in release_ids:
            try:
                days = list(database.iter_days(release_id))
            except shadow.ShadowRejection as error:
                if "has no frozen input snapshot" in str(error):
                    raise _missing(str(error)) from error
                raise
            progress = database.get_progress(release_id)
            for day in days:
                day["frozen"] = database.verified_input(release_id, day["date"])["input"]
            if days and progress is None:
                raise _missing("Shadow progress is missing for the committed days.")
            if progress is not None and progress["release_id"] != release_id:
                raise _mismatch("Shadow progress does not match the release and committed days.")
            if progress is not None and progress["last_committed_date"] != (days[-1]["date"] if days else None):
                if progress["last_committed_date"] and progress["last_committed_date"] not in {
                    day["date"] for day in days
                }:
                    raise _missing("Shadow progress points to a missing committed day.")
                raise _mismatch("Shadow progress does not match the committed days.")
            histories[release_id] = shadow.LedgerHistory(days=days, progress=progress)
        return histories
    finally:
        database.close()


def read_ledger_batch(path: Path, release_ids: list[str]) -> dict[str, shadow.LedgerHistory]:
    """Read and verify the selected releases in one read-only transaction."""
    try:
        return _ledger_batch(path, release_ids)
    except (FileNotFoundError, sqlite3.Error) as error:
        raise _missing(f"Required database evidence is unavailable: {error}") from error
    except (shadow.ShadowRejection, ValueError, KeyError, TypeError) as error:
        raise _mismatch(str(error)) from error


def _scheduler_alerts(path: Path, release_id: str, scope: str) -> list[dict] | None:
    with closing(connect(path / "shadow.sqlite")) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schedule_notifications'"
        ).fetchone():
            return None
        rows = db.execute(
            "SELECT scope, release_id, date, code, message, next_action, observed_at "
            "FROM schedule_notifications WHERE (release_id = ? OR release_id = '') "
            "AND scope IN (?, 'unknown') ORDER BY observed_at, date, release_id, code",
            (release_id, scope),
        )
        return [dict(row) for row in rows]


def _daily_dividends(days: list[dict]) -> dict:
    annotations = {}
    for day in days:
        dividends = day["result"].get("dividends")
        if dividends is None:
            annotations[day["date"]] = None
            continue
        projection = {key: value for key, value in dividends.items() if key.endswith("_total")}
        for key in ("record_entitlements", "entitlements", "payments", "receivables", "booked"):
            projection[key] = [
                {field: event[field] for field in (
                    "event_id", "symbol", "record_date", "ex_date", "pay_date", "date",
                    "quantity", "cash_per_share", "amount", "status",
                ) if field in event}
                for event in dividends.get(key, [])
            ]
        annotations[day["date"]] = projection
    return annotations


def _close(actual: float, expected: float, label: str) -> None:
    if not math.isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-6):
        raise _mismatch(f"Shadow {label} does not reconcile.")


def _formal_shadow(days: list[dict], progress: dict | None, artifact: dict) -> dict:
    release_id = artifact["release_id"]
    enabled = artifact["tracking"]["enabled_signal_date"]
    expected_execution = dict(artifact["execution"])
    strategy = expected_execution["strategy"]
    expected_execution["strategy"] = {
        "family": strategy.get("family"), "parameters": expected_execution["parameters"]
    }
    if strategy.get("family") == "python":
        expected_execution["strategy"]["source_sha256"] = strategy["source_sha256"]
    if expected_execution.get("decision_policy") is not None:
        expected_execution["decision_policy"] = normalize_decision_policy(
            expected_execution["decision_policy"]
        )
    by_date = {day["date"]: day for day in days}
    orders = []
    seen = set()
    previous = None
    carry_state = None
    for day in days:
        result, frozen, date = day["result"], day["frozen"], day["date"]
        binding = result["release"]
        required_execution = {
            "strategy", "parameters", "initial_cash", "transaction_cost_bps",
            "slippage_bps", "signal_window_sessions",
        }
        if (date < enabled or result["status"] not in ("committed", "committed_with_anomalies")
                or binding["release_id"] != release_id
                or binding["artifact_hash"] != artifact["artifact_hash"]
                or result["artifact_hash"] != artifact["artifact_hash"]
                or frozen["release"] != binding
                or frozen["artifact_hash"] != artifact["artifact_hash"]
                or result["scope"] != artifact["data_kind"]
                or frozen.get("data_kind", "synthetic") != artifact["data_kind"]
                or not required_execution <= result["execution"].keys()
                or not (required_execution | {"execution_rules"}) <= frozen["execution"].keys()
                or any(frozen["execution"].get(k) != expected_execution.get(k)
                       for k in frozen["execution"])
                or any(result["execution"].get(k) != frozen["execution"].get(k)
                       for k in result["execution"])):
            raise _mismatch(f"Shadow day {date} has a release binding conflict.")
        prior = frozen["previous"]
        if result["previous"]["date"] != prior["date"]:
            raise _mismatch(f"Shadow day {date} has inconsistent previous-day evidence.")
        if prior["nav"] is None:
            if prior["date"] is not None or result["previous"]["nav"] is not None:
                raise _mismatch(f"Shadow day {date} has inconsistent opening NAV evidence.")
        else:
            _close(result["previous"]["nav"], prior["nav"], f"previous NAV on {date}")
        if previous is not None:
            if previous["frozen"]["session"]["next_session"] != date or prior["date"] != previous["date"]:
                raise _missing(f"Missing committed Shadow day before {date}.")
            old = previous["result"]
            if (prior["next_orders"] != old["next_orders"]
                    or prior["committed_at"] != previous["committed_at"]
                    or prior["receivables"] != old["dividends"]["receivables"]):
                raise _mismatch(f"Shadow day {date} has inconsistent prior orders.")
            _close(prior["cash"], old["cash"], f"prior cash on {date}")
            _close(prior["nav"], old["nav"], f"prior NAV on {date}")
            _close(prior["fees_total"], old["fees"]["total"], f"prior fees on {date}")
            _close(prior["slippage_total"], old["slippage"]["total"], f"prior slippage on {date}")
            for symbol, position in old["positions"].items():
                _close(prior["positions"][symbol], position["quantity"], f"prior position {symbol} on {date}")
        elif prior["date"] is not None:
            raise _missing(f"Missing committed Shadow day {prior['date']}.")
        elif prior["next_orders"]:
            raise _missing(f"Missing signal day for pending orders on {date}.")
        if frozen["session"]["date"] != date:
            raise _mismatch(f"Shadow day {date} has inconsistent session evidence.")
        if result["progress"]["last_committed_date"] != date:
            raise _mismatch(f"Shadow day {date} has inconsistent progress evidence.")

        executions = {order["order_id"]: order for order in result["orders"]}
        fills = {fill["order_id"]: fill for fill in result["fills"]}
        if (len(executions) != len(result["orders"]) or len(fills) != len(result["fills"])
                or set(executions) != {o["order_id"] for o in prior["next_orders"]}):
            raise _mismatch(f"Shadow day {date} has missing or duplicate order execution evidence.")
        for order in executions.values():
            fill = order["fill"]
            if (order["status"] not in {
                "filled", "missed_deadline", "missing_open", "insufficient_cash",
                "insufficient_shares", "unfilled", "cash_constrained", "no_trade_required",
                "partially_filled",
            } or fill != fills.get(order["order_id"])
                or (order["status"] == "filled" and fill is None)
                or (order["status"] == "partially_filled" and (
                    fill is None or not isinstance(order.get("lot_execution"), dict)
                ))
                or (fill is not None and order["status"] not in (
                    "filled", "cash_constrained", "partially_filled",
                ))):
                raise _mismatch(f"Shadow order {order['order_id']} has inconsistent fill evidence.")
            if fill is not None:
                _close(order["quantity"], fill["quantity"], f"filled quantity on {date}")
        if set(fills) - set(executions):
            raise _mismatch(f"Shadow day {date} has an unbound fill.")

        cash = prior["cash"] + sum(p["amount"] for p in result["dividends"]["payments"])
        if "external_cash_flows" in result:
            if not tax_enabled(frozen_pool(expected_execution)):
                raise _mismatch(f"Shadow day {date} has external funding without the frozen income policy.")
            _, flows = cash_flow_day(
                frozen["session"]["external_cash_flows"], prior.get("external_cash_flows", {}), prior["cash"],
            )
            if result["external_cash_flows"] != flows:
                raise _mismatch(f"Shadow day {date} has inconsistent external funding evidence.")
            cash += flows["net"]
        cash += sum(c["amount"] for c in result["corrections"] if c["target"] == "cash")
        quantities = dict(prior["positions"])
        if set(quantities) != set(result["positions"]):
            raise _mismatch(f"Shadow day {date} has incomplete position evidence.")
        for action in result["corporate_actions"]:
            if action["type"] == "share_adjustment" and action["status"] == "applied":
                _close(quantities[action["symbol"]], action["shares_before"], f"adjustment on {date}")
                quantities[action["symbol"]] = action["shares_after"]
                _close(action["shares_after"], action["shares_before"] * action["ratio"], f"adjustment on {date}")
        for fill in result["fills"]:
            if (fill["date"] != date or fill["side"] not in ("buy", "sell")
                    or fill["quantity"] <= 0 or fill["fee"] < 0 or fill["price"] <= 0):
                raise _mismatch(f"Shadow fill on {date} has invalid identity.")
            direction = 1 if fill["side"] == "buy" else -1
            _close(fill["raw_open"], frozen["session"]["raw_bars"][fill["symbol"]]["open"], f"open on {date}")
            _close(fill["price"], fill["raw_open"] * (1 + direction * result["execution"]["slippage_bps"] / 10000), f"fill price on {date}")
            _close(fill["fee"], fill["quantity"] * fill["price"] * result["execution"]["transaction_cost_bps"] / 10000, f"fill fee on {date}")
            _close(fill["slippage"], fill["quantity"] * fill["raw_open"] * result["execution"]["slippage_bps"] / 10000, f"fill slippage on {date}")
            quantities[fill["symbol"]] += direction * fill["quantity"]
            cash -= direction * fill["quantity"] * fill["price"] + fill["fee"]
        _close(result["cash"], cash, f"cash on {date}")
        _close(result["fees"]["day"], sum(f["fee"] for f in result["fills"]), f"fees on {date}")
        _close(result["fees"]["total"], prior["fees_total"] + result["fees"]["day"], f"total fees on {date}")
        _close(result["slippage"]["day"], sum(f["slippage"] for f in result["fills"]), f"slippage on {date}")
        _close(result["slippage"]["total"], prior["slippage_total"] + result["slippage"]["day"], f"total slippage on {date}")
        for symbol, position in result["positions"].items():
            _close(position["quantity"], quantities[symbol], f"position {symbol} on {date}")
        carry_state = shadow.report_valuation(frozen, result, carry_state)
        _close(result["market_value"], sum(p["market_value"] for p in result["positions"].values()), f"market value on {date}")
        _close(result["dividend_receivables"], sum(r["amount"] for r in result["dividends"]["receivables"]), f"receivables on {date}")
        _close(result["nav"], result["cash"] + result["market_value"] + result["dividend_receivables"], f"NAV on {date}")

        for opportunity in result["opportunities"]:
            if (opportunity["signal_date"] != date
                    or opportunity["execution_date"] != frozen["session"]["next_session"]):
                raise _mismatch(f"Shadow opportunity on {date} has inconsistent dates.")
            if set(opportunity["order_ids"]) != {o["order_id"] for o in result["next_orders"]}:
                raise _missing(f"Shadow opportunity on {date} is missing persisted orders.")
        for intended in result["next_orders"]:
            order_id = intended["order_id"]
            target = intended["execution_date"]
            if (order_id in seen or intended["version_id"] != release_id
                    or intended["signal_date"] != date
                    or target != frozen["session"]["next_session"]
                    or target <= date
                    or result["signal"] is None or result["signal"]["date"] != date
                    or result["signal"]["execution_date"] != target):
                raise _mismatch(f"Shadow order {order_id} has inconsistent signal binding.")
            seen.add(order_id)
            deadline = datetime.fromisoformat(intended["deadline"])
            persisted = datetime.fromisoformat(day["committed_at"])
            timely = persisted.tzinfo is not None and deadline.tzinfo is not None and persisted < deadline
            if intended["persisted_before_deadline"] != timely:
                raise _mismatch(f"Shadow order {order_id} has inconsistent persistence evidence.")
            target_day = by_date.get(target)
            execution = None
            if target_day:
                matches = [o for o in target_day["result"]["orders"] if o["order_id"] == order_id]
                if len(matches) != 1:
                    raise _missing(f"Missing terminal execution for Shadow order {order_id}.")
                execution = matches[0]
                if (execution["persisted_at"] != day["committed_at"]
                        or execution["persisted_before_deadline"] != timely
                        or any(execution.get(k) != intended.get(k) for k in (
                            "symbol", "signal_date", "execution_date", "submitted_at", "deadline", "target_weight"
                        )) or execution["date"] != target):
                    raise _mismatch(f"Shadow order {order_id} has inconsistent terminal binding.")
                if execution["fill"] and (execution["fill"]["symbol"] != intended["symbol"]
                                          or execution["fill"]["side"] != execution["side"]):
                    raise _mismatch(f"Shadow order {order_id} has inconsistent fill binding.")
                if "quantity" in intended:
                    _close(execution["quantity"], intended["quantity"], f"order quantity {order_id}")
                    if execution["side"] != intended["side"]:
                        raise _mismatch(f"Shadow order {order_id} has inconsistent side.")
            elif target <= days[-1]["date"]:
                raise _missing(f"Missing committed execution day {target} for Shadow order {order_id}.")
            orders.append({
                "order_id": order_id, "signal_date": date, "intended": intended,
                "persistence": {"committed_at": day["committed_at"], "result_hash": day["result_hash"],
                                "persisted_before_deadline": timely},
                "status": execution["status"] if execution else "pending_next_day",
                "execution": execution,
            })
        previous = day
    return {
        "status": "committed", "committed_days": len(days),
        "last_committed_date": days[-1]["date"], "progress": progress,
        "fills": sum(len(day["result"]["fills"]) for day in days),
        "ending_nav": days[-1]["result"]["nav"], "orders": orders,
        "days": [{"date": d["date"], "committed_at": d["committed_at"],
                  "result_hash": d["result_hash"], "result": d["result"]} for d in days],
    }


def validate_destinations(path: Path, inputs: list[Path]) -> None:
    target = path.resolve()
    if target.exists() and target.stat().st_nlink > 1:
        raise ValueError("Report outputs cannot be hard-linked files.")
    for source in inputs:
        root = source.resolve()
        if target == root or target.is_relative_to(root):
            raise ValueError("Report outputs must be outside all input locations.")


def _write_controlled(path: Path, text: str) -> None:
    write_text_atomic(
        path, text, mode=0o600, reject_symlink=True, require_unlinked=True,
    )


_COMPACT_RUN_FIELDS = (
    "snapshot_id", "partition_content_hash", "start_date", "end_date",
    "metrics", "valuation_summary",
)


def _compact_run(run: dict | None) -> dict | None:
    if not isinstance(run, dict):
        return None
    result = {key: run[key] for key in _COMPACT_RUN_FIELDS if key in run}
    for key in ("equity_curve", "fills"):
        if key in run:
            result[key] = run[key]
    return result


def _compact_overview_shadow(shadow_report: dict) -> dict:
    days = shadow_report.get("days", [])
    return {
        "progress": shadow_report.get("progress"),
        "days": [
            {
                "date": day["date"],
                "result": {
                    **{
                        key: day["result"].get(key)
                        for key in ("nav", "cash", "market_value", "dividend_receivables")
                    },
                    "positions": {
                        symbol: {
                            **{
                                key: position.get(key)
                                for key in (
                                    "quantity", "close", "valuation_price",
                                    "valuation_basis", "market_value",
                                )
                            },
                            "carry_forward": {
                                "source_close_date": (
                                    position.get("carry_forward") or {}
                                ).get("source_close_date"),
                            },
                        }
                        for symbol, position in (day["result"].get("positions") or {}).items()
                    },
                    "signal": {
                        key: (day["result"].get("signal") or {}).get(key)
                        for key in ("execution_date", "target_weights")
                    },
                },
            }
            for day in days
        ],
        "orders": [
            {
                "order_id": order.get("order_id"),
                "signal_date": order.get("signal_date"),
                "status": order.get("status"),
                "intended": {
                    "execution_date": (order.get("intended") or {}).get("execution_date")
                },
            }
            for order in shadow_report.get("orders", [])
        ],
    }


def compact_report(report: dict, *, overview_details: bool = False) -> dict:
    """Project the legacy audit document to the explicit, path-free compact form."""
    discovery = report["discovery"]
    run = discovery["discovery"]
    baseline = (run.get("baseline_comparison") or {}).get("baseline")
    strategy = discovery.get("strategy") or {}
    shadow_report = report["shadow"]
    days = shadow_report.get("days", [])
    trades = [
        {
            "date": day["date"],
            **{
                key: fill.get(key)
                for key in (
                    "order_id", "symbol", "side", "quantity", "price", "fee",
                    "slippage",
                )
            },
        }
        for day in days
        for fill in day["result"].get("fills", [])
    ]
    pauses = []
    for day in days:
        result = day["result"]
        if isinstance(result.get("signal_pause"), dict):
            pauses.append({"date": day["date"], **result["signal_pause"]})
        elif result.get("release_state_at_signal_point") == "paused":
            pauses.append({
                "date": day["date"],
                "kind": "release_pause",
                "state": "paused",
            })
    shadow_curve = [
        {"date": day["date"], "nav": day["result"].get("nav")}
        for day in days
    ]
    compact = {
        "format_version": "compact-v1",
        "kind": "operator_compact_report",
        "scope": report.get("scope"),
        "release": {
            key: report["release"].get(key)
            for key in (
                "release_id", "artifact_hash", "state", "enabled_signal_date",
                "timeline",
            )
        },
        "discovery": {
            "experiment_id": discovery.get("experiment_id"),
            "hypothesis": discovery.get("hypothesis"),
            "strategy": {
                key: strategy.get(key) for key in ("family", "parameters")
                if key in strategy
            },
            "candidate": _compact_run(run),
            "baseline": _compact_run(baseline),
            "quarterly_summary": discovery.get("quarterly_summary"),
        },
        "execution": {
            key: report["execution"].get(key)
            for key in (
                "initial_cash", "transaction_cost_bps", "slippage_bps",
                "signal_window_sessions", "execution_rules", "decision_policy",
            )
            if key in report["execution"]
        },
        "validation": {
            key: report["validation"].get(key)
            for key in (
                "receipt_hash", "outcome", "reason", "scoring", "metrics",
                "checks", "signal_pauses", "usage", "query_debited",
            )
            if key in report["validation"]
        },
        "approval": {
            key: report["approval"].get(key)
            for key in ("decision", "reviewer", "reason", "decided_at", "observation")
            if key in report["approval"]
        },
        "shadow": {
            "status": shadow_report.get("status"),
            "committed_days": shadow_report.get("committed_days", 0),
            "last_committed_date": shadow_report.get("last_committed_date"),
            "fills": shadow_report.get("fills", 0),
            "ending_nav": shadow_report.get("ending_nav"),
            "equity_curve": shadow_curve,
            "trades": trades,
            "pauses": pauses,
            "orders": [
                {
                    key: order.get(key)
                    for key in ("order_id", "signal_date", "status")
                }
                for order in shadow_report.get("orders", [])
            ],
        },
        "historical_preview": (
            {
                key: report["historical_preview"].get(key)
                for key in ("classification", "scopes", "summary")
            }
            if report.get("historical_preview") is not None else None
        ),
        "sources": {
            "release": "trusted_release_artifact",
            "discovery": "project_discovery_record",
            "validation": "trusted_validation_receipt",
            "approval": "trusted_approval_record",
            "shadow": "formal_shadow_ledger",
        },
        "source_fingerprints": [],
        **{
            key: report[key] for key in (
                "symbols", "cost_policy", "latest_portfolio", "rebalance_history",
                "pending_orders", "daily_annotations",
                "daily_dividends",
                "release_id", "display_label", "data_kind", "admission_workflow",
            ) if key in report
        },
    }
    compact["scheduler_alerts"] = (
        [{key: notice[key] for key in ("scope", "release_id", "date", "code", "observed_at")}
         for notice in report["scheduler_alerts"]]
        if report.get("scheduler_alerts") is not None else None
    )
    normalized_canonicalization = (
        "UTF-8 JSON; sort_keys=true; separators=(',', ':'); "
        "ensure_ascii=true; allow_nan=false"
    )
    receipt_canonicalization = (
        "UTF-8 JSON; sort_keys=true; separators=(',', ':'); "
        "ensure_ascii=false; allow_nan=false"
    )

    def fingerprint(source: str, pointer: str) -> None:
        value = compact
        for part in pointer.strip("/").split("/"):
            value = value[part]
        compact["source_fingerprints"].append({
            "source": source,
            "covers": "normalized_object_bytes",
            "json_pointer": pointer,
            "canonicalization": normalized_canonicalization,
            "sha256": _canonical_json_sha256(value, ensure_ascii=True),
        })

    for source, pointer in (
        ("release_record", "/release"),
        ("validation_receipt", "/validation"),
        ("approval_projection", "/approval"),
        ("formal_shadow_summary", "/shadow"),
    ):
        fingerprint(source, pointer)

    compact["source_fingerprints"].append({
        "source": "discovery_record",
        "covers": "normalized_object_bytes",
        "record_id": discovery.get("experiment_id"),
        "record_field": "discovery_receipt",
        "canonicalization": normalized_canonicalization,
        "sha256": _canonical_json_sha256(discovery, ensure_ascii=True),
    })

    compact["source_fingerprints"].extend([
        {
            "source": "trusted_release_artifact",
            "covers": "normalized_object_bytes",
            "record_id": report["release"]["release_id"],
            "record_field": "artifact_without_artifact_hash",
            "canonicalization": receipt_canonicalization,
            "sha256": report["release"]["artifact_hash"],
        },
        {
            "source": "trusted_validation_receipt",
            "covers": "normalized_object_bytes",
            "record_id": report["validation"].get("validation_id"),
            "record_field": "receipt_without_receipt_hash",
            "canonicalization": receipt_canonicalization,
            "sha256": report["validation"]["receipt_hash"],
        },
    ])
    approval_record = report["approval"]
    compact["source_fingerprints"].append({
        "source": "approval_record",
        "covers": "normalized_object_bytes",
        "record_id": approval_record["decision_id"],
        "record_field": "decision_record",
        "canonicalization": receipt_canonicalization,
        "sha256": _canonical_json_sha256(approval_record, ensure_ascii=False),
    })
    partition_hash = run.get("partition_content_hash")
    if partition_hash:
        compact["source_fingerprints"].append({
            "source": "sealed_snapshot_partition",
            "covers": "normalized_object_bytes",
            "record_id": run.get("snapshot_id"),
            "record_field": "partition_content_hash",
            "canonicalization": receipt_canonicalization,
            "sha256": partition_hash,
        })

    for day in days:
        if day.get("result_hash"):
            compact["source_fingerprints"].append({
                "source": "formal_shadow_ledger.days.result_json",
                "covers": "database_record",
                "record_field": "result_json",
                "record_id": {
                    "release_id": report["release"]["release_id"],
                    "date": day["date"],
                },
                "canonicalization": receipt_canonicalization,
                "sha256": day["result_hash"],
            })
    if overview_details:
        compact["overview_shadow"] = _compact_overview_shadow(shadow_report)
    return compact


def _build_report(
    project: Path, store: Path, ledger: Path, release_id: str, output: Path | None = None, *,
    preview_ledger: Path | None = None, markdown: Path | None = None,
    html: Path | None = None, controlled_validation_curves: bool = False,
    ledger_history: shadow.LedgerHistory | None = None,
    format_version: str = "legacy-v1",
    overview_details: bool = False,
) -> dict:
    if format_version not in {"legacy-v1", "compact-v1"}:
        raise ValueError(f"Unsupported operator report format: {format_version}")
    inputs = [project, store, ledger] + ([preview_ledger] if preview_ledger else [])
    destinations = ([output] if output else []) + ([markdown] if markdown else []) + ([html] if html else [])
    for destination in destinations:
        validate_destinations(destination, inputs)
    if len({destination.resolve() for destination in destinations}) != len(destinations):
        raise ValueError("Report outputs must be distinct.")
    if controlled_validation_curves and not html:
        raise ValueError("Controlled Validation curves require an HTML output.")
    if not store.is_dir():
        raise _missing(f"Missing trusted store: {store}")
    try:
        try:
            fetched = release.fetch(store, release_id, read_only=True)
        except release.ReleaseRejection as error:
            if error.details["code"] == "EVIDENCE_INVALID":
                message = error.details["message"]
                raise (_missing(message) if "missing" in message else _mismatch(message)) from error
            raise
        artifact = fetched["artifact"]
        if artifact.get("workflow") != release.TRACKING_WORKFLOW:
            raise _mismatch("Only manual simulated-tracking releases are supported.")
        lifecycle = release.status(store, release_id, read_only=True)
        validation_id = artifact["validation_id"]
        with closing(connect(project / ".prajnatrade" / "project.sqlite")) as db:
            evidence = research_loop.report_tracking_evidence(store, db, artifact)
        receipt, decision = evidence["receipt"], evidence["decision"]
        record, submission = evidence["round"], evidence["submission"]
        discovery, use = evidence["discovery"], evidence["use"]

        if not lifecycle["timeline"] or (
            lifecycle["timeline"][0]["action"] != "enable"
            or lifecycle["timeline"][0]["effective_signal_date"]
            != artifact["tracking"]["enabled_signal_date"]
        ):
            raise _mismatch("Release enablement event is missing or inconsistent.")

        history = (
            ledger_history
            if ledger_history is not None
            else _ledger_batch(ledger, [release_id])[release_id]
        )
        days, progress = history.days, history.progress
        shadow_report = (
            _formal_shadow(days, progress, artifact) if days else
            {"status": "zero_days", "committed_days": 0, "fills": 0,
             "ending_nav": None, "progress": progress}
        )
        preview = None
        if preview_ledger:
            formal_db = ledger / "shadow.sqlite"
            preview_db = preview_ledger / "shadow.sqlite"
            if (preview_ledger.resolve() == ledger.resolve()
                    or (preview_db.is_file() and preview_db.samefile(formal_db))):
                raise ValueError("Preview ledger must be independent of the formal ledger.")
            preview_history = _ledger_batch(preview_ledger, [release_id])[release_id]
            preview_days, preview_progress = preview_history.days, preview_history.progress
            if any(day["date"] >= artifact["tracking"]["enabled_signal_date"]
                   for day in preview_days):
                raise ValueError("Preview days must precede the release enablement date.")
            preview = {
                "source": str(preview_ledger),
                "classification": "independent_historical_preview",
                "scopes": sorted({day["result"].get("scope", "unknown") for day in preview_days}),
                "summary": shadow.report_summary(preview_days, preview_progress),
            }
        report = {
            "schema_version": 1, "kind": (
                "operator_report" if days else "zero_day_operator_report"
            ),
            "scope": artifact["scope"],
            "release_id": release_id,
            "display_label": f"{artifact['execution']['strategy']['family']} · {release_id}",
            "data_kind": artifact["data_kind"],
            "admission_workflow": artifact["workflow"],
            "sources": {"release": fetched["artifact_path"], "project": str(project),
                        "trusted_store": str(store), "formal_ledger": str(ledger),
                        "approval": str(evidence["decision_path"]),
                        "project_database": str(project / ".prajnatrade" / "project.sqlite"),
                        "validation": str(evidence["validation_path"]),
                        "round": str(evidence["round_path"])},
            "release": {"release_id": release_id, "artifact_hash": artifact["artifact_hash"],
                        "state": lifecycle["current_state"], "admission": artifact["admission"],
                        "enabled_signal_date": artifact["tracking"]["enabled_signal_date"],
                        "timeline": lifecycle["timeline"]},
            "discovery": discovery, "locked_version": submission,
            "frozen_round": record, "execution": artifact["execution"],
            "validation": evidence["published"],
            "validation_use": {"counted": use is not None, "record": use},
            "approval": decision,
            "shadow": shadow_report,
            "historical_preview": preview,
            **portfolio_projection(days, artifact["execution"]),
            "daily_annotations": committed_annotations(days, artifact["execution"]),
            "daily_dividends": _daily_dividends(days),
            "scheduler_alerts": _scheduler_alerts(ledger, release_id, artifact["scope"]),
            "interpretation": {
                "validation_allowance": "A counted trailing Validation use is distinct from a protected query debit.",
                "partial_fills": "Partial-fill summary categories may overlap; interpret each batch rather than adding category counts.",
                "discovery": "Discovery is the selected project's recorded receipt; it is not a trusted daily Validation curve.",
                "reuse": "Reuse disclosure is a recorded round disclosure outside the kickoff hash.",
            },
        }
        shadow_text = (
            f"Formal Shadow: {len(days)} committed days; last {days[-1]['date']}; "
            f"{shadow_report['fills']} fills; ending NAV {shadow_report['ending_nav']}.\n\n"
            + "".join(
                f"Order `{item['order_id']}`: signal {item['signal_date']}, "
                f"persisted {item['persistence']['committed_at']}, "
                f"execution {item['intended']['execution_date']}: {item['status']}"
                f"{' (' + str(item['execution']['reason']) + ')' if item['execution'] and item['execution']['reason'] else ''}. "
                f"Fill: {json.dumps(item['execution']['fill'], sort_keys=True) if item['execution'] else 'pending'}.\n\n"
                for item in shadow_report["orders"]
            )
            + "".join(
                f"Day {day['date']}: cash {day['result']['cash']}, "
                f"fees {day['result']['fees']['day']}, NAV {day['result']['nav']}, "
                f"positions {json.dumps(day['result']['positions'], sort_keys=True)}.\n\n"
                for day in shadow_report["days"]
            )
            if days else "Formal Shadow: zero committed days; no fills or NAV.\n\n"
        )
        text = (
            f"# Operator handoff\n\nRelease: `{release_id}`\n\n"
            f"Approved by {decision['reviewer']}: {decision['reason']}\n\n"
            f"Enabled: {artifact['tracking']['enabled_signal_date']}. "
            f"{shadow_text}"
            f"Validation: {receipt['outcome']} (`{validation_id}`). "
            "See the JSON evidence for frozen rules, observation conditions and provenance.\n"
        )
        report["handoff"] = text
        if html:
            from prajnatrade.operator_html import render_html

            html_text = render_html(report, receipt if controlled_validation_curves else None)
        if output is None:
            if markdown or html or controlled_validation_curves:
                raise ValueError("Document-only reports cannot request output formats.")
            return compact_report(report, overview_details=overview_details) if format_version == "compact-v1" else report
        output.parent.mkdir(parents=True, exist_ok=True)
        document = compact_report(report) if format_version == "compact-v1" else report
        encoded = json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"
        write_text_atomic(output, encoded)
        if markdown:
            write_text_atomic(markdown, text)
        if html:
            if controlled_validation_curves:
                _write_controlled(html, html_text)
            else:
                write_text_atomic(html, html_text)
        return {"schema_version": 1, "status": "written", "output": str(output),
                "release_id": release_id, "committed_days": len(days),
                **({"format_version": format_version} if format_version != "legacy-v1" else {})}
    except FileNotFoundError as error:
        raise _missing(str(error)) from error
    except shadow.ShadowRejection as error:
        raise _mismatch(str(error)) from error
    except research_loop.ProtocolError as error:
        code = error.details["code"]
        raise (_missing(str(error)) if code.endswith("NOT_FOUND") else _mismatch(str(error))) from error
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise _mismatch(f"Invalid evidence: {error}") from error
    except sqlite3.Error as error:
        raise _missing(f"Required database evidence is unavailable: {error}") from error
    except ValueError as error:
        raise _mismatch(str(error)) from error


def build_report(
    project: Path, store: Path, ledger: Path, release_id: str, *,
    preview_ledger: Path | None = None,
    ledger_history: shadow.LedgerHistory | None = None,
    format_version: str = "legacy-v1",
    overview_details: bool = False,
) -> dict:
    """Build verified single-release handoff data without writing output."""
    return _build_report(
        project, store, ledger, release_id, preview_ledger=preview_ledger,
        ledger_history=ledger_history, format_version=format_version,
        overview_details=overview_details,
    )


def write_report(
    project: Path, store: Path, ledger: Path, release_id: str, output: Path, *,
    preview_ledger: Path | None = None, markdown: Path | None = None,
    html: Path | None = None, controlled_validation_curves: bool = False,
    format_version: str = "legacy-v1",
) -> dict:
    """Write a verified single-release operator handoff."""
    return _build_report(
        project, store, ledger, release_id, output,
        preview_ledger=preview_ledger,
        markdown=markdown,
        html=html,
        controlled_validation_curves=controlled_validation_curves,
        format_version=format_version,
    )
