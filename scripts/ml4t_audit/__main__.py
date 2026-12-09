"""Reproduce the Phase 0 #152 audit from the worktree root."""

import argparse
import base64
import hashlib
import json
import sys
from collections import Counter
from datetime import date
from importlib.metadata import distribution
from pathlib import Path

from .cases import A, build_cases
from .native import run_native
from .report import reconcile

PIN = "0.2.2"
BRANCHES = {
    "normal-daily-cn-etf", "partial-halt-open", "suspended-holding", "a-share-whole-lot",
    "cash-dividend", "partial-basket", "late-after-close", "corporate-action-suspension",
    "dividend-disposal-tax",
}


def _package_integrity():
    dist = distribution("ml4t-backtest")
    if dist.version != PIN:
        raise RuntimeError(f"Expected ml4t-backtest=={PIN}, installed {dist.version}")
    checked = {}
    for path in dist.files or []:
        if not (str(path).startswith("ml4t/backtest/") and path.suffix == ".py"):
            continue
        algorithm = path.hash
        if algorithm is None or algorithm.mode != "sha256":
            raise RuntimeError(f"No wheel RECORD SHA-256 for {path}")
        source_hash = hashlib.sha256(path.locate().read_bytes()).digest()
        if base64.urlsafe_b64encode(source_hash).decode().rstrip("=") != algorithm.value:
            raise RuntimeError(f"Wheel source changed: {path}")
        checked[str(path)] = source_hash.hex()
    if not checked:
        raise RuntimeError("No wheel source was verified")
    return {
        "version": dist.version, "source_files_verified": len(checked),
        "source_digest": hashlib.sha256(json.dumps(checked, sort_keys=True).encode()).hexdigest(),
    }


def _verify_suspension(cases):
    probes = {case["case"]: case for case in cases if case["branch"] == "suspended-holding"}
    confirmed, unknown = (probes[key] for key in ("confirmed", "missing-row-evidence"))
    day, proof = next(
        (day, account)
        for day, account in confirmed["prajna"]["account"].items()
        if account.get("valuation_basis") == "carried_forward"
    )
    a, b = [probe["ml4t"]["account"][day] for probe in (confirmed, unknown)]
    gap = unknown["prajna"]["account"][day]
    feed_symbols = [probe["ml4t"]["callbacks"][day]["priced_symbols"] for probe in (confirmed, unknown)]
    if (proof["nav"] != 1000 or gap["nav"] is not None
            or gap.get("valuation_basis") != "missing" or any(A in items for items in feed_symbols)):
        raise RuntimeError("Suspension/gap controls did not exercise the promised input boundary")
    return {
        "date": day, "symbol": A,
        "prajna_confirmed_nav": proof["nav"], "prajna_missing_nav": gap["nav"],
        "prajna_missing_reason": gap["valuation_gaps"][0]["valuation_gap_reason"],
        "ml4t_confirmed_nav": a["nav"], "ml4t_missing_nav": b["nav"],
        "ml4t_confirmed_stale_marks": a["stale_marks"], "ml4t_missing_stale_marks": b["stale_marks"],
        "target_visible_in_native_price_callback": [A in items for items in feed_symbols],
    }


def _serialize(value):
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"Unsupported evidence value {type(value)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch", type=Path, required=True, help="New synthetic fixture directory")
    parser.add_argument("--output", type=Path, required=True, help="JSON evidence file")
    parser.add_argument("--require-parity", action="store_true", help="Exit 1 on a completed mismatch")
    args = parser.parse_args()
    wheel = _package_integrity()
    cases = []
    for case in build_cases(args.scratch.resolve()):
        evidence = reconcile(case, run_native(case))
        cases.append(evidence)
        print(f"{case.branch}/{case.name}: {len(evidence['mismatches'])} mismatches", flush=True)
    if wheel != _package_integrity():
        raise RuntimeError("Wheel source changed during reconciliation")
    summary = Counter()
    for case in cases:
        summary[case["branch"]] += len(case["mismatches"])
    if set(summary) != BRANCHES:
        raise RuntimeError(f"Unexpected audit branch coverage: {sorted(BRANCHES ^ set(summary))}")
    mismatch_count = sum(summary.values())
    report = {
        "wheel": wheel,
        "scope": "synthetic",
        "tolerances": {"currency_cny": 0.01, "ratio": 0.000001, "exact": 0},
        "mismatches_by_branch": dict(summary),
        "suspension_gap_control": _verify_suspension(cases),
        "verdict": "retain_prajnatrade" if mismatch_count else "eligible_for_human_review",
        "shadow_authority": "not_decided_by_this_audit",
        "cases": cases,
    }
    args.output.write_text(json.dumps(report, indent=2, default=_serialize, allow_nan=False) + "\n")
    print(f"{report['verdict']}: {mismatch_count} mismatches; evidence: {args.output}")
    return int(args.require_parity and mismatch_count > 0)


if __name__ == "__main__":
    sys.exit(main())
