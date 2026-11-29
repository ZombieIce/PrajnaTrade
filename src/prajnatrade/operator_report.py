"""Operator-only, read-only handoff for one approved tracking release."""

import json
import math
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from prajnatrade import experiment, release, research_loop, shadow
from prajnatrade.decision_window import normalize_decision_policy
from prajnatrade.discovery_summary import summarize_discovery_quarters, summarize_signal_pauses
from prajnatrade.read_only import connect


def _missing(message: str) -> release.ReleaseRejection:
    return release.ReleaseRejection("REPORT_EVIDENCE_MISSING", "report", "inspect", message)


def _mismatch(message: str) -> release.ReleaseRejection:
    return release.ReleaseRejection("REPORT_BINDING_MISMATCH", "report", "inspect", message)


def _row(connection: sqlite3.Connection, sql: str, values: tuple, label: str):
    row = connection.execute(sql, values).fetchone()
    if row is None:
        raise _missing(f"Missing {label}.")
    return row


def _ledger(path: Path, release_id: str) -> tuple[list[dict], dict | None]:
    database = shadow.Ledger(path, read_only=True)
    try:
        database.connection.execute("BEGIN")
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
        return days, progress
    finally:
        database.close()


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
            } or fill != fills.get(order["order_id"])
                or (order["status"] == "filled" and fill is None)
                or (fill is not None and order["status"] not in ("filled", "cash_constrained"))):
                raise _mismatch(f"Shadow order {order['order_id']} has inconsistent fill evidence.")
            if fill is not None:
                _close(order["quantity"], fill["quantity"], f"filled quantity on {date}")
        if set(fills) - set(executions):
            raise _mismatch(f"Shadow day {date} has an unbound fill.")

        cash = prior["cash"] + sum(p["amount"] for p in result["dividends"]["payments"])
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
            if position["close"] is not None:
                _close(position["market_value"], position["quantity"] * position["close"], f"valuation {symbol} on {date}")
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


def _destination(path: Path, inputs: list[Path]) -> None:
    target = path.resolve()
    if target.exists() and target.stat().st_nlink > 1:
        raise ValueError("Report outputs cannot be hard-linked files.")
    for source in inputs:
        root = source.resolve()
        if target == root or target.is_relative_to(root):
            raise ValueError("Report outputs must be outside all input locations.")


def write_report(
    project: Path, store: Path, ledger: Path, release_id: str, output: Path, *,
    preview_ledger: Path | None = None, markdown: Path | None = None,
) -> dict:
    inputs = [project, store, ledger] + ([preview_ledger] if preview_ledger else [])
    for destination in [output] + ([markdown] if markdown else []):
        _destination(destination, inputs)
    if markdown and output.resolve() == markdown.resolve():
        raise ValueError("JSON and Markdown outputs must be distinct.")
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
        binding = artifact["binding"]
        round_id, version_id = artifact["round_id"], artifact["candidate_hash"]
        validation_id = artifact["validation_id"]
        if not research_loop._validation_path(store, validation_id).is_file():
            raise _missing("The bound Validation receipt is missing.")
        try:
            receipt = research_loop.verify_tracking_binding(
                store, validation_id, version_id, binding["receipt_hash"]
            )
        except ValueError as error:
            raise _mismatch(str(error)) from error
        trusted_round = research_loop._load_round_file(
            research_loop._round_path(store, round_id), round_id
        )
        decision_id = artifact["decision"]["decision_id"]
        decision_path = research_loop._review_path(store, decision_id)
        decision = research_loop._verify_decision(json.loads(decision_path.read_text()))
        if (
            decision["decision_id"] != decision_id
            or decision["decision"] != "approve"
            or decision["round_id"] != round_id
            or decision["version_id"] != version_id
            or any(artifact["tracking"].get(k) != v for k, v in decision["tracking"].items())
        ):
            raise _mismatch("Approval decision does not bind this release.")
        if (
            decision["observation"] != artifact["observation"]
            or decision["calendar"] != artifact["admission"]["calendar"]
            or any(binding.get(k) != v for k, v in decision["binding"].items())
            or any(artifact["decision"].get(k) != decision[k]
                   for k in ("decision_id", "reviewer", "reason", "decided_at"))
        ):
            raise _mismatch("Approval record differs from the release.")

        with closing(connect(project / ".prajnatrade" / "project.sqlite")) as db:
            db.execute("BEGIN")
            project_id = _row(db, "SELECT project_id FROM project", (), "project identity")[0]
            record = research_loop._project_round(db, round_id)
            if record != trusted_round or project_id != artifact["project_id"]:
                raise _mismatch("Project and trusted round identities differ.")
            if (record["kickoff_hash"] != binding["kickoff_hash"]
                    or record["campaign_id"] != artifact["campaign_id"]
                    or receipt.get("round_id") != round_id):
                raise _mismatch("Release, round and Validation identities differ.")
            submission = research_loop._submission(db, round_id, version_id)
            locked = submission["locked"]
            if research_loop._tracking_artifact(record, submission, receipt, decision) != artifact:
                raise _mismatch("Release differs from its approval and locked evidence.")
            expected_version = research_loop._version_identity(
                record, submission["strategy_fingerprint"], submission["experiment_hash"],
                locked["snapshot_hash"], locked["evaluation_hash"], locked["execution_rules"],
                locked["base_costs"], locked["protocol_hash"],
            )
            if expected_version != version_id:
                raise _mismatch("Locked version fingerprint differs.")
            if any(binding.get(k) != submission.get(k) for k in (
                "submission_id", "experiment_id", "experiment_hash", "strategy_fingerprint"
            )):
                raise _mismatch("Release and locked experiment identities differ.")
            if any(binding.get(k) != locked.get(k) for k in (
                "snapshot_id", "snapshot_hash", "evaluation_hash", "protocol_hash"
            )):
                raise _mismatch("Release and locked evidence fingerprints differ.")

            campaign = experiment._campaign(db, record["campaign_id"])
            evaluation = json.loads(campaign["evaluation_json"])
            if experiment._fingerprint(evaluation) != campaign["evaluation_hash"]:
                raise _mismatch("Campaign evaluation fingerprint differs.")
            subject, attempt = experiment._candidate_body(
                db, project_id, record["campaign_id"], submission["experiment_submission_id"]
            )
            if (attempt["experiment_id"] != submission["experiment_id"]
                    or experiment._evaluation_subject(subject, attempt)["candidate_hash"]
                    != submission["experiment_hash"]):
                raise _mismatch("Selected Discovery experiment differs from the locked version.")
            discovery = experiment._receipt(project_id, db, campaign, attempt)
            discovery.pop("budget", None)
            if (
                research_loop._locked_strategy(discovery) != locked["strategy"]
                or discovery["fingerprints"]["strategy_and_parameters"]
                != submission["strategy_fingerprint"]
                or locked["protocol_hash"] != research_loop._protocol_hash(record["kickoff"])
                or locked["evaluation_hash"] != campaign["evaluation_hash"]
                or locked["snapshot_hash"] != campaign["snapshot_hash"]
            ):
                raise _mismatch("Discovery strategy or frozen campaign differs from the version.")
            published = _row(
                db, "SELECT receipt_json FROM research_loop_validations "
                "WHERE validation_id = ? AND version_id = ?",
                (validation_id, version_id), "published Validation receipt",
            )[0]
            if json.loads(published) != research_loop._published(receipt):
                raise _mismatch("Published and trusted Validation receipts differ.")
            review_copy = _row(
                db, "SELECT review_json FROM research_loop_reviews "
                "WHERE decision_id = ? AND version_id = ?",
                (decision_id, version_id), "project approval record",
            )[0]
            if json.loads(review_copy) != decision:
                raise _mismatch("Project and trusted approval records differ.")
            use = None
            if receipt.get("usage") is not None:
                use = research_loop._validation_use_for_version(db, round_id, version_id)
                if (use is None or use["validation_id"] != validation_id
                        or research_loop._formal_usage(use) != receipt["usage"]
                        or use["use_id"] != research_loop._hash(
                            {k: v for k, v in use.items() if k != "use_id"}
                        )):
                    raise _mismatch("Validation use does not match the receipt.")
            precheck = receipt.get("discovery_precheck")
            if precheck and precheck.get("quarterly_summary_hash") != research_loop._hash(
                discovery["quarterly_summary"]
            ):
                raise _mismatch("Discovery summary differs from Validation evidence.")
            if precheck:
                result = discovery["discovery"]
                quarterly = discovery["quarterly_summary"]
                recomputed = summarize_discovery_quarters(
                    result, result["baseline_comparison"]["baseline"],
                    identity=quarterly["identity"],
                )
                legacy = dict(recomputed)
                legacy.pop("signal_pauses", None)
                baseline = result["baseline_comparison"]["baseline"]
                legacy_matches = (
                    "signal_pauses" not in quarterly
                    and all(summarize_signal_pauses(run)["paused_signal_days"] == 0
                            for run in (result, baseline))
                    and legacy == quarterly
                )
                if recomputed != quarterly and not legacy_matches:
                    raise _mismatch("Discovery receipt differs from its recorded summary.")

        if not lifecycle["timeline"] or (
            lifecycle["timeline"][0]["action"] != "enable"
            or lifecycle["timeline"][0]["effective_signal_date"]
            != artifact["tracking"]["enabled_signal_date"]
        ):
            raise _mismatch("Release enablement event is missing or inconsistent.")

        days, progress = _ledger(ledger, release_id)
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
            preview_days, preview_progress = _ledger(preview_ledger, release_id)
            if any(day["date"] >= artifact["tracking"]["enabled_signal_date"]
                   for day in preview_days):
                raise ValueError("Preview days must precede the release enablement date.")
            preview = {
                "source": str(preview_ledger),
                "classification": "independent_historical_preview",
                "scopes": sorted({day["result"].get("scope", "unknown") for day in preview_days}),
                "summary": shadow._report_summary(preview_days, preview_progress),
            }
        report = {
            "schema_version": 1, "kind": (
                "operator_report" if days else "zero_day_operator_report"
            ),
            "scope": artifact["scope"],
            "sources": {"release": fetched["artifact_path"], "project": str(project),
                        "trusted_store": str(store), "formal_ledger": str(ledger),
                        "approval": str(decision_path),
                        "project_database": str(project / ".prajnatrade" / "project.sqlite"),
                        "validation": str(research_loop._validation_path(store, validation_id)),
                        "round": str(research_loop._round_path(store, round_id))},
            "release": {"release_id": release_id, "artifact_hash": artifact["artifact_hash"],
                        "state": lifecycle["current_state"], "admission": artifact["admission"],
                        "enabled_signal_date": artifact["tracking"]["enabled_signal_date"]},
            "discovery": discovery, "locked_version": submission,
            "frozen_round": record, "execution": artifact["execution"],
            "validation": research_loop._published(receipt),
            "validation_use": {"counted": use is not None, "record": use},
            "approval": decision,
            "shadow": shadow_report,
            "historical_preview": preview,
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
        encoded = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(encoded, encoding="utf-8")
        if markdown:
            markdown.parent.mkdir(parents=True, exist_ok=True)
            markdown.write_text(text, encoding="utf-8")
        return {"schema_version": 1, "status": "written", "output": str(output),
                "release_id": release_id, "committed_days": len(days)}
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
