"""Private operator trials, outside generic Discovery's run and write grants."""

import json
import re
from hashlib import sha256
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

from prajna_core.contracts.schema import canonical_json, sha256_text
from prajna_core.data.etf_threshold_model import L3_OPEN
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.registry.threshold import THRESHOLDS
from prajna_core.workspace.storage import validate_private_directory
from prajna_core.workspace.upgrade import safe_directory

_SCHEMA = "native_etf_threshold_report_v2"
_LIMIT = 32 * 1024 * 1024
_PROVIDERS = {"synthetic": "synthetic-baostock-sdk", "real": "baostock-public-daily"}
_METRICS = ("raw_price_return", "max_drawdown", "turnover", "fees", "slippage")
_LIMITS = {"no_price_band_or_fill_proof", "raw_price_only_no_dividend_or_adjustment",
           "historical_daily_close_availability_assumed_at_1531", "historical_open_status_unknown",
           "published_at_and_revision_lineage_unknown"}


def report_path(roots, cycle_id, run):
    return operator_trial_path(roots, cycle_id, run, portfolio=False)


def operator_trial_path(roots, cycle_id, run, *, portfolio, personal_scope=None):
    """Resolve an exact, owner-bound trial without enumerating generic runs."""
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", run):
        raise ValueError("Use a distinct lower-case ETF trial name")
    from prajna_core.data.market_storage import validate_market_roots
    validate_market_roots(roots)
    metadata = roots.state_path.parent
    cycle_id = sha256_text(cycle_id, "ETF cycle")
    if personal_scope is not None:
        if not portfolio:
            raise ValueError("Personal datasets only support portfolio reports")
        operator = metadata / "etf-personal-dataset-reports"
        parent = operator / sha256_text(personal_scope, "ETF personal trial scope")
    else:
        operator = metadata / ("etf-portfolio-reports" if portfolio else "etf-threshold-reports")
        parent = operator / cycle_id
    safe_directory(parent)
    for directory in (metadata, operator, parent):
        validate_private_directory(directory)
    return parent / run


def require_fresh(path):
    if path.exists() or path.is_symlink():
        raise ValueError("Use --resume to inspect an existing trial; never overwrite it")


def seal(path, report, binding, checkpoint):
    """Publish report and authority pin together under current market and grant locks."""
    export_summary(report)
    seal_trial(path, report, binding, checkpoint, schema=_SCHEMA)


def seal_trial(path, report, binding, checkpoint, *, schema):
    """Shared atomic storage; callers validate their own report schema."""
    from prajna_core.adapters import legacy_v1
    text = canonical_json(report) + "\n"
    raw = text.encode("ascii")
    if len(raw) > _LIMIT:
        raise ValueError("ETF trial report exceeds the supported local artifact size")
    pin = {"schema": schema, "binding": binding, "checksum": sha256(raw).hexdigest(), "name": path.name}
    safe_directory(path.parent)
    checkpoint()
    for directory in (path.parent.parent, path.parent):
        directory.mkdir(mode=0o700, exist_ok=True)
        validate_private_directory(directory)
    require_fresh(path)
    with TemporaryDirectory(prefix=".pending-etf-", dir=path.parent) as temp:
        staged = Path(temp)
        for filename, content in (("comparison.json", text), ("authority.json", canonical_json(pin))):
            legacy_v1.write_text_atomic(staged / filename, content, mode=0o600,
                                        reject_symlink=True, require_unlinked=True)
        checkpoint()
        require_fresh(path)
        staged.rename(path)


def reopen_trial(path, binding, checkpoint, *, schema):
    """Confirm current authority and the immutable packet before decoding."""
    checkpoint()
    safe_directory(path)
    validate_private_directory(path)
    pin = json.loads(read_local_packet(path / "authority.json", "ETF trial authority", limit=16384))
    if (pin.keys() != {"schema", "binding", "checksum", "name"} or pin["schema"] != schema
            or pin["binding"] != binding or pin["name"] != path.name):
        raise ValueError("ETF trial is not bound to its current operator authority")
    checksum = sha256_text(pin["checksum"], "ETF report checksum")
    checkpoint()
    raw = read_local_packet(path / "comparison.json", "ETF trial")
    if sha256(raw).hexdigest() != checksum:
        raise ValueError("ETF trial report differs from its original authority pin")
    return json.loads(raw)


def reopen(path, binding, checkpoint):
    report = reopen_trial(path, binding, checkpoint, schema=_SCHEMA)
    if (report["research_identity"] != binding["research_identity"] or report["cycle_id"] != binding["cycle_id"]
            or report["run_name"] != path.name):
        raise ValueError("ETF trial report differs from its authorized inputs")
    export_summary(report)
    checkpoint()
    return report


def _boolean(value):
    if type(value) is not bool:
        raise ValueError("Invalid ETF summary boolean")
    return value


def _number(value, *, min_value=0, max_value=float("inf"), optional=False):
    if optional and value is None:
        return value
    if type(value) not in (int, float) or not isfinite(value) or not min_value <= value <= max_value:
        raise ValueError("Invalid bounded ETF summary value")
    return value


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError("Invalid ETF summary count")
    return value


def _metrics(values):
    if set(values) != set(_METRICS):
        raise ValueError("Unexpected ETF metrics")
    price_return = _number(values["raw_price_return"], min_value=-1, optional=True)
    drawdown = _number(values["max_drawdown"], min_value=-1, max_value=0, optional=True)
    if (price_return is None) != (drawdown is None):
        raise ValueError("Incomplete ETF return and drawdown pair")
    return {"raw_price_return": price_return, "max_drawdown": drawdown,
            **{key: _number(values[key]) for key in ("turnover", "fees", "slippage")}}


def _ledger(account, expected_variant, *, l3, max_retries):
    if account["variant"] != expected_variant:
        raise ValueError("Unexpected ETF trial portfolio")
    state, proxy = account["execution_state"], account["proxy_fills"]
    if set(state) != {"paused", "retry_limit"} or set(proxy) != {"l3_count", "fill_count", "l3_share"}:
        raise ValueError("Unexpected ETF summary keys")
    paused, settled = _boolean(state["paused"]), _boolean(account["settled"])
    signals, attempts = account["signals"], account["order_attempts"]
    if ((paused and settled) or _count(state["retry_limit"]) != max_retries
            or not isinstance(signals, list) or not isinstance(attempts, list)):
        raise ValueError("Inconsistent ETF trial state")
    count, total = _count(proxy["l3_count"]), _count(proxy["fill_count"])
    share = _number(proxy["l3_share"], max_value=1, optional=True)
    if (total != sum(len(row["fills"]) for row in attempts) or count != (total if l3 else 0)
            or share != (count / total if total else None)):
        raise ValueError("Inconsistent ETF proxy-fill counts")
    return {
        "variant": expected_variant, "metrics": _metrics(account["metrics"]), "settled": settled,
        "execution_state": {"paused": paused, "retry_limit": max_retries},
        "proxy_fills": {"l3_count": count, "fill_count": total, "l3_share": share},
        "signal_count": len(signals), "order_attempt_count": len(attempts),
        "failed_attempt_count": sum(not _boolean(row["batch_complete"]) for row in attempts),
    }


def _configuration(report, kind):
    provider = _PROVIDERS[kind]
    strategy = report["strategy_id"]
    if report["source"] != [provider] or not re.fullmatch(r"[a-z][a-z0-9_]{0,254}", strategy):
        raise ValueError("ETF export requires the original known source and strategy label")
    options = report["options"]
    bps = {k: _number(options[k], max_value=10_000) for k in ("transaction_cost_bps", "slippage_bps")}
    if options["trading_cost_policy"] is not None or max(bps.values()) >= 10_000:
        raise ValueError("Invalid ETF comparison cost model")
    return {"source": provider, "strategy_id": strategy, "cost_model": {"kind": "flat_bps", **bps}}


def export_summary(report):
    """Return only explicitly validated aggregates, never nested values by reference."""
    kind, basis = report["data_kind"], report["execution_basis"]
    if (kind not in ("synthetic", "real") or report["scope"] != "development"
            or basis != (L3_OPEN if kind == "real" else "observed_open_proxy")
            or report["formal_validation_eligible"] is not False or report["shadow_eligible"] is not False
            or report["strict_execution_eligible"] is not False
            or report["opening_eligibility"] != "unverified"):
        raise ValueError("Invalid ETF summary scope or eligibility")
    exploration = _boolean(report["exploration_only"])
    limits, days, candidates = report["limits"], report["dev_calendar"], report["candidates"]
    if (kind == "real" and not exploration or not isinstance(limits, list) or not set(limits) <= _LIMITS
            or len(limits) != len(set(limits)) or not isinstance(days, list) or not isinstance(candidates, list)):
        raise ValueError("Invalid ETF trial portfolio or disclosure")
    expected = [f"threshold_{pct:02d}" for pct in THRESHOLDS] + ["monthly_equal_weight"]
    config = _configuration(report, kind)
    retries = _count(report["options"]["max_retries"])
    portfolios = [_ledger(account, name, l3=kind == "real", max_retries=retries) for account, name in
                  zip([*candidates, report["benchmark"]], expected, strict=True)]
    status = "completed" if all(a["settled"] for a in portfolios) else "partial"
    if report["status"] != status:
        raise ValueError("Inconsistent ETF report completeness")
    return {
        "scope": "development", "data_kind": kind, "status": status, "exploration_only": exploration,
        "research_identity": sha256_text(report["research_identity"], "ETF research identity"),
        "format": "native_etf_threshold_aggregate_v1", "sessions": len(days), **config,
        "formal_validation_eligible": False, "shadow_eligible": False,
        "execution_basis": basis, "limits": list(limits), "portfolios": portfolios,
    }
