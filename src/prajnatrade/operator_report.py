"""Operator-only, read-only handoff for one approved zero-day release."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from prajnatrade import experiment, release, research_loop, shadow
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
        days = list(database.iter_days(release_id))
        progress = database.get_progress(release_id)
        if (days and progress is None) or (progress is not None and (
            progress["release_id"] != release_id
            or progress["last_committed_date"] != (days[-1]["date"] if days else None)
        )):
            raise _mismatch("Shadow progress does not match the release and committed days.")
        return days, progress
    finally:
        database.close()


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
        if days:
            raise release.ReleaseRejection(
                "REPORT_NONZERO_DAYS", "report", "inspect",
                "This report supports zero committed days only.",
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
            "schema_version": 1, "kind": "zero_day_operator_report",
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
            "shadow": {"status": "zero_days", "committed_days": 0, "fills": 0,
                       "ending_nav": None, "progress": progress},
            "historical_preview": preview,
            "interpretation": {
                "validation_allowance": "A counted trailing Validation use is distinct from a protected query debit.",
                "partial_fills": "Partial-fill summary categories may overlap; interpret each batch rather than adding category counts.",
                "discovery": "Discovery is the selected project's recorded receipt; it is not a trusted daily Validation curve.",
                "reuse": "Reuse disclosure is a recorded round disclosure outside the kickoff hash.",
            },
        }
        text = (
            f"# Operator handoff\n\nRelease: `{release_id}`\n\n"
            f"Approved by {decision['reviewer']}: {decision['reason']}\n\n"
            f"Enabled: {artifact['tracking']['enabled_signal_date']}. "
            "Formal Shadow: zero committed days; no fills or NAV.\n\n"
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
                "release_id": release_id, "committed_days": 0}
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
