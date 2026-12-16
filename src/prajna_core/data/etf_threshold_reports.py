"""Owner-local trial artifacts protected by the original, current ETF authority."""

import json
import re

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.market_storage import validate_market_roots
from prajna_core.workspace.storage import validate_private_directory
from prajna_core.workspace.upgrade import safe_directory

_SCHEMA = "native_etf_threshold_report_v1"
_LIMIT = 32 * 1024 * 1024


def report_path(roots, cycle_id, run):
    """Resolve one exact name under the authorized cycle. Do not list neighbor runs."""
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", run):
        raise ValueError("Use a distinct lower-case ETF trial name")
    validate_market_roots(roots)
    parent = roots.data / "research_runs" / "etf-thresholds" / sha256_text(cycle_id, "ETF cycle")
    safe_directory(parent)
    for directory in (parent.parent.parent, parent.parent, parent):
        validate_private_directory(directory)
    return parent / (run + ".json")


def require_fresh(path):
    if path.exists() or path.is_symlink():
        raise ValueError("Use --resume to inspect an existing trial; never overwrite it")


def seal(path, report, binding, checkpoint):
    """Publish under the caller-held market and grant locks, only after serialization."""
    envelope = {"schema": _SCHEMA, "binding": binding, "report": report, "checksum": digest(report)}
    text = canonical_json(envelope) + "\n"
    if len(text) > _LIMIT:
        raise ValueError("ETF trial report exceeds the supported local artifact size")
    safe_directory(path.parent)
    checkpoint()
    for directory in (path.parent.parent.parent, path.parent.parent, path.parent):
        directory.mkdir(mode=0o700, exist_ok=True)
        validate_private_directory(directory)
    require_fresh(path)
    checkpoint()
    legacy_v1.write_text_atomic(path, text, mode=0o600, reject_symlink=True, require_unlinked=True)


def reopen(path, binding, checkpoint):
    checkpoint()
    envelope = json.loads(read_local_packet(path, "ETF trial"))
    checkpoint()
    report = envelope["report"]
    if (envelope.keys() != {"schema", "binding", "report", "checksum"}
            or envelope["schema"] != _SCHEMA or envelope["binding"] != binding
            or envelope["checksum"] != digest(report)
            or report["research_identity"] != binding["research_identity"]
            or report["cycle_id"] != binding["cycle_id"] or report["run_name"] != path.stem):
        raise ValueError("ETF trial report differs from its authorized inputs")
    return report


def export_summary(report):
    """White-listed aggregate comparison; no per-day or per-symbol values leave storage."""
    return {
        **{key: report[key] for key in ("scope", "data_kind", "research_identity", "exploration_only", "status")},
        "format": "native_etf_threshold_aggregate_v1", "sessions": len(report["dev_calendar"]),
        "formal_validation_eligible": False, "shadow_eligible": False,
        "execution_basis": report["execution_basis"], "limits": report["limits"],
        "portfolios": [
            {"variant": account["variant"], "metrics": account["metrics"],
             "settled": account["settled"], "execution_state": account["execution_state"],
             "proxy_fills": account["proxy_fills"],
             "signal_count": len(account["signals"]), "order_attempt_count": len(account["order_attempts"]),
             "failed_attempt_count": sum(not a["batch_complete"] for a in account["order_attempts"])}
            for account in [*report["candidates"], report["benchmark"]]
        ],
    }
