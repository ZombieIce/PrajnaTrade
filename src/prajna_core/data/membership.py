"""Operator-owned, immutable whole snapshots. A provider query is not a rebalance event."""

import json
import re
from datetime import date
from hashlib import sha256

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import session, sha256_text, text
from prajna_core.data.calendar_preview import unique_sample_keys
from prajna_core.data.daily_package import check_source_license, package_instant, require_columns
from prajna_core.data.field_catalog import FIELDS
from prajna_core.data.field_diagnostics import plausible_field
from prajna_core.data.historical_directory import read_directory
from prajna_core.data.market_versions import archive_membership, membership_source
from prajna_core.workspace.upgrade import safe_directory

_INDEX_SIZE = {"hs300": 300, "sz50": 50, "zz500": 500}
_CLOCKS = {"query_date", "update_date", "effective_date", "available_at"}
_LIMIT = 32 << 20


def _main_board(symbol):
    # Preserve STAR and ChiNext names in the denominator, never add them to the trading scope.
    if not isinstance(symbol, str) or not re.fullmatch("[0-9]{6}", symbol):
        raise ValueError("Expected six-digit stock code")
    if symbol.startswith(("688", "689", "300", "301")):
        return False
    legacy_v1.stock_code("SSE" if symbol.startswith("6") else "SZSE", symbol)
    return True


def _check_row(row, collected):
    fields = _CLOCKS | {"series", "members"}
    if isinstance(row, dict) and row.get("series") == "industry":
        fields.update({"taxonomy", "taxonomy_version"})
    require_columns(row, fields, "snapshot")
    series = text(row["series"], "series")
    if series not in (*_INDEX_SIZE, "industry"):
        raise ValueError("Unknown membership series")
    query = session(row["query_date"], "query_date")
    if not session(row["update_date"], "update_date") <= query <= collected.date().isoformat():
        raise ValueError("Expected update_date <= query_date <= collection date")
    if row["effective_date"] is not None:
        session(row["effective_date"], "effective_date")
    available = row["available_at"]
    if available is not None:
        if isinstance(available, str) and len(available) == 10:
            late = session(available, "available_at") > collected.date().isoformat()
        else:
            late = package_instant(available, "available_at") > collected
        if late:
            raise ValueError("Availability later than collection")
    if series == "industry":
        _check_industry(row)
    else:
        _check_index(series, row["members"])
    return series, query


def _check_industry(row):
    text(row["taxonomy"], "taxonomy")
    if row["taxonomy_version"] is not None:
        text(row["taxonomy_version"], "taxonomy_version")
    members = row["members"]
    if not isinstance(members, dict) or not members:
        raise ValueError("Expected nonempty industry map")
    for symbol, industry in members.items():
        _main_board(symbol)
        if not plausible_field("industry", industry, symbol):
            raise ValueError("Expected a reported industry; omit missing names")


def _check_index(series, members):
    if not isinstance(members, list) or not members:
        raise ValueError("Expected index roster")
    for symbol in members:
        _main_board(symbol)
        if series == "sz50" and not symbol.startswith("6"):
            raise ValueError("Expected Shanghai stock for sz50")
    if len(set(members)) != len(members) or len(members) > _INDEX_SIZE[series]:
        raise ValueError("Duplicate or oversized index roster")


def _decode(raw):
    history = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_sample_keys)
    require_columns(history, {"schema", "data_kind", "license", "source", "collected_at", "snapshots"}, "history")
    if history["schema"] != "cn-membership-v1" or history["data_kind"] not in ("synthetic", "real", "replay"):
        raise ValueError("Expected cn-membership-v1 with declared data kind")
    check_source_license(history)
    collected = package_instant(history["collected_at"], "collected_at")
    rows = history["snapshots"]
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected nonempty snapshots")
    rows.sort(key=lambda row: _check_row(row, collected))
    for prior, row in zip(rows, rows[1:], strict=False):
        if prior["series"] != row["series"]:
            continue
        if prior["query_date"] == row["query_date"]:
            raise ValueError("Duplicate series and query date")
        if prior["update_date"] > row["update_date"]:
            raise ValueError("Regressing update_date")
    return history


def import_membership(data_root, path, expected):
    path = path.absolute()
    safe_directory(path.parent)
    if ".." in path.parts or path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Expected direct local snapshot file")
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT or sha256(raw).hexdigest() != sha256_text(expected, "snapshot"):
        raise ValueError("Membership file exceeds 32 MiB or SHA-256 mismatch")
    history = _decode(raw)
    return {
        "scope": "membership_snapshots", "status": "recorded",
        **{k: v for k, v in history.items() if k != "snapshots"},
        "snapshot_id": archive_membership(data_root, raw), "snapshot_count": len(history["snapshots"]),
        "formal_validation_eligible": False,
    }


def load_snapshots(data_root, snapshot_id, data_kind):
    """Trusted bind only. Keep all unselected dates and identities out of research projections."""
    history = _decode(membership_source(data_root, snapshot_id))
    if history["data_kind"] != data_kind:
        raise ValueError("Snapshot and directory data kinds differ")
    return history


def _visible(row, day, cutoff, purpose):
    if row["query_date"] > day:
        return False
    effective, stamp = row["effective_date"], row["available_at"]
    if effective is not None and effective > day:
        return False
    if purpose == "decision" and (effective is None or stamp is None):
        return False
    if stamp is None:
        return True  # Review only. Never use this branch to prepare a decision.
    return stamp < day if len(stamp) == 10 else package_instant(stamp, "available_at") <= cutoff


def _index(row, main_symbols):
    members = row["members"]
    selected = sorted(main_symbols.intersection(members))
    outside = sum(not _main_board(symbol) for symbol in members)
    unmatched = len(members) - len(selected) - outside
    issues = []
    if len(members) != _INDEX_SIZE[row["series"]]:
        issues.append("incomplete_index_roster")
    if unmatched:
        issues.append("main_board_names_outside_visible_scope")
    return {
        "members": [{"symbol": symbol} for symbol in selected],
        "excluded_count": len(members) - len(selected), "outside_main_board_count": outside,
        "unmatched_main_count": unmatched,
    }, issues


def _industry(row, main_symbols):
    members = row["members"]
    missing = sorted(main_symbols.difference(members))
    selected = sorted(main_symbols.intersection(members))
    issues = ["missing_industry"] if missing else []
    if row["taxonomy_version"] is None:
        issues.append("unverified_taxonomy_version")
    return {
        "taxonomy": row["taxonomy"], "taxonomy_version": row["taxonomy_version"],
        "members": [{"symbol": symbol, "industry": members[symbol]} for symbol in selected],
        "missing_symbols": missing, "missing_count": len(missing),
        "excluded_count": len(members) - len(selected),
    }, issues


def select_membership(history, *, series, day, as_of, main_symbols, purpose="decision", max_age_days=0):
    """Join to already visible, authorized identities for a single open session."""
    cutoff = package_instant(as_of, "as_of")
    if day != cutoff.date().isoformat() or purpose not in ("decision", "review"):
        raise ValueError("Expected same-session cutoff and decision or review purpose")
    if series not in (*_INDEX_SIZE, "industry") or type(max_age_days) is not int or max_age_days < 0:
        raise ValueError("Expected a known series and nonnegative snapshot age")
    # The checked archive is sorted by series/query. Stop at the first eligible
    # period; never combine its missing industries with an older period.
    row = next((r for r in reversed(history["snapshots"])
                if r["series"] == series and _visible(r, day, cutoff, purpose)), None)
    common = {
        "max_age_days": max_age_days, "full_index_verified": False,
        "reserved": {
            "index_weights": {"status": "RESERVED", "reason": FIELDS["index_weights"].reserved_reason},
            "exact_effective_time": {"status": "RESERVED", "reason": "unverified_rebalance_timing"},
        },
    }
    age = (cutoff.date() - date.fromisoformat(row["query_date"])).days if row else None
    if row is None or age > max_age_days:
        return {
            **common, "coverage": "STALE" if row else "UNAVAILABLE", "members": [], "member_count": 0,
            "age_days": age, "source_count": None, "excluded_count": None,
            "quality": "BLOCKED", "decision_eligible": False, "evidence_level": None,
            "issues": ["snapshot_too_old" if row else "no_eligible_snapshot"],
        }
    if series == "industry":
        result, issues = _industry(row, set(main_symbols))
        if row["taxonomy_version"] is None:
            common["reserved"]["taxonomy_version"] = {"status": "RESERVED", "reason": "unverified_taxonomy"}
    else:
        result, issues = _index(row, set(main_symbols))
    if row["effective_date"] is None or row["available_at"] is None:
        issues.append("unknown_effect_or_publication")
    if age:
        issues.append("prior_snapshot")
    return {
        **common, **{key: row[key] for key in _CLOCKS}, **result,
        "member_count": len(result["members"]), "source_count": len(row["members"]),
        "age_days": age, "update_age_days": (cutoff.date() - date.fromisoformat(row["update_date"])).days,
        "coverage": "STALE" if age else "PARTIAL" if issues else "READY",
        "quality": "WARNING", "issues": [*issues, "snapshot_only"],
        "evidence_level": "L3", "decision_eligible": purpose == "decision",
    }


def read_membership(data_root, args):
    directory = read_directory(data_root, args.version, day=args.date, as_of=args.as_of)
    history = load_snapshots(data_root, args.snapshots, directory["data_kind"])
    purpose = args.purpose or "decision"
    result = select_membership(
        history, series=args.series, day=args.date, as_of=args.as_of, purpose=purpose,
        max_age_days=args.max_age_days or 0, main_symbols={r["symbol"] for r in directory["members"]},
    )
    return {
        "scope": "historical_membership", "status": "completed", "data_kind": history["data_kind"],
        "license": history["license"], "directory_source": directory["source"],
        "snapshot_id": args.snapshots, "source": history["source"], "collected_at": history["collected_at"],
        "version_id": args.version, "date": args.date, "as_of": directory["as_of"], "purpose": purpose,
        "series": args.series, "directory_count": directory["member_count"],
        "directory_unresolved_count": len(directory["unresolved"]),
        "formal_validation_eligible": False, **result,
    }
