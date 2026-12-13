"""F9 operator diagnostics over trusted, already checked reports; never a grant."""

from prajna_core.contracts.schema import digest
from prajna_core.data.daily_package import package_instant
from prajna_core.market.pit import available_by

_USE_LIMIT = {
    "L1": "verified_for_stated_use", "L2": "bounded_reconstruction",
    "L3": "exploration_only", "L4": "diagnosis_only",
}


def finding(reason, *, impact="unknown", **evidence):
    return {"reason": reason, "impact": impact, **evidence}


def assessment(day, symbols, decision, dependencies, available, findings):
    """An impact bound describes the named decision only, never account results."""
    levels = {"invalid": "L4", "unknown": "L3", "bounded": "L2", "none": "L1"}
    level = max((levels[f["impact"]] for f in findings), default="L1")
    if not available and level < "L3":
        raise ValueError("Missing dependency without an unresolved finding")
    return {
        "date": day, "symbols": sorted(symbols), "decision": decision,
        "dependencies": dependencies, "available": available,
        "findings": findings, "evidence_level": level, "use_limit": _USE_LIMIT[level],
    }


def use_report(source, purpose, rows, *, coverage, **context):
    """The worst unresolved impact wins. No numerical pass threshold or admission."""
    affected = [r for r in rows if r["evidence_level"] != "L1"]
    level = max((r["evidence_level"] for r in rows), default="L3")
    return {
        "scope": "use_assessment", "data_kind": source["data_kind"], "status": "completed",
        "policy": "f9-dependency-v1", "purpose": purpose, "coverage": coverage,
        "source_scope": source["scope"], "evidence_digest": digest(source),
        "evidence_level": level, "use_limit": _USE_LIMIT[level],
        "assessments": rows, "affected_dates": sorted({r["date"] for r in affected}),
        "affected_symbols": sorted({s for r in affected for s in r["symbols"]}),
        "affected_decisions": sorted({r["decision"] for r in affected}),
        "full_market_verified": False, "formal_validation_eligible": False, **context,
    }


def _receipt_findings(stock, definition, dependencies, cutoff):
    receipts = {}
    filing = stock["filing"]
    if "denominator" in definition and filing["decision_input"]:
        receipts["filing"] = filing["history"][-1]["received_at"]
    for key in dependencies:
        if key in stock["events"]:
            receipts[key] = stock["events"][key]["received_at"]
    if "raw_close" in dependencies and stock["raw_close"] is not None:
        # A later archive is neither proof of a timely first receipt nor proof of leakage.
        receipts["raw_close"] = stock["close_correction_received_at"]
    for key, received in receipts.items():
        if not received:
            yield finding("unverified_receipt", dependency=key)
        elif not available_by(received, cutoff):
            yield finding("late_receipt", impact="invalid", dependency=key)


def assess_indicators(report, purpose):
    rows = []
    for symbol, stock in sorted(report["symbols"].items()):
        for name, definition in report["definitions"].items():
            item = stock["indicators"][name]
            filing = stock["filing"]
            dependencies = []
            for key in definition["dependencies"]:
                dependencies.extend(["raw_close", "total_shares"] if key == "total_market_cap" else [key])
            available = item["status"] == "READY"
            findings = []
            if not available:
                # A ratio can report a missing numerator or filing while a
                # specific share-count dependency is already known invalid.
                for key in dependencies:
                    reason = stock["reasons"].get(key)
                    if reason in ("nonpositive_total_shares", "exceeds_total_shares"):
                        findings.append(finding(reason, impact="invalid", dependency=key))
                if not any(f["reason"] == item["reason"] for f in findings):
                    invalid = item["reason"] in ("zero_denominator", "identity_conflict")
                    impact = "invalid" if invalid else "unknown"
                    findings.append(finding(item["reason"], impact=impact))
            if "raw_close" in dependencies and not report["event_coverage_verified"]:
                findings.append(finding("event_coverage_unverified"))
            if "denominator" in definition and filing["tier"] == "reconstructed_pit":
                findings.append(finding("revision_coverage_unverified"))
            if purpose == "forward":
                cutoff = package_instant(report["as_of"], "cutoff")
                findings.extend(_receipt_findings(stock, definition, dependencies, cutoff))
            rows.append(assessment(report["date"], [symbol], name, dependencies, available, findings))
    for symbol in report["unresolved_listings"]:
        rows.append(assessment(report["date"], [symbol], "directory", ["listing_notice"], False,
                               [finding("listing_unconfirmed")]))
    if not rows:
        rows.append(assessment(report["date"], [], "directory", ["listing_notice"], False,
                               [finding("no_visible_dependencies")]))
    return use_report(report, purpose, rows, coverage="individual_formulas", cutoff=report["as_of"])


def assess_action(report, purpose, *, separate_cash):
    dependencies = ["prior_raw_close", "raw_close"]
    uses_terms = report["basis"] != "raw" or separate_cash
    if uses_terms:
        dependencies.extend(["implemented_terms", "ex_reference"])
    if "reported_version" in report:
        dependencies.append("reported_cash")
    findings = []
    if purpose == "decision" and report["purpose"] != "decision":
        findings.append(finding("retrospective_not_decision_evidence", impact="invalid"))
    available = report["return"] is not None
    if not available:
        impact = "invalid" if report["reason"] == "reported_identity_conflict" else "unknown"
        findings.append(finding(report["reason"], impact=impact))
    elif uses_terms and report.get("reported_cash_check") != "PASS":
        findings.append(finding("independent_terms_unverified"))
    else:
        # Neither a hash nor a corroborated cash amount proves a complete source history.
        findings.append(finding("revision_coverage_unverified"))
    row = assessment(report["date"], [report["symbol"]], report["basis"], dependencies, available, findings)
    return use_report(report, purpose, [row], coverage="single_interval", cutoff=report["cutoff"],
                      source_purpose=report["purpose"])
