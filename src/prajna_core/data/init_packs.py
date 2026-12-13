"""Operator-only bounded initialization. An external collector delivers data, never code."""

import json
import re
from hashlib import sha256

from prajna_core.contracts.schema import sha256_text, text
from prajna_core.data.calendar_preview import unique_sample_keys
from prajna_core.data.market_versions import (
    PackRejected,
    archive_pack_receipt,
    archived_pack,
    import_pack,
)
from prajna_core.data.pack_collector import collect

STANDARD = ("daily", "etf", "universe")
FULL = (*STANDARD, "financial", "industry", "index", "actions", "nav")
_LIMIT = 32 * 1024 * 1024


def _local(path, limit):
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError("Expected local regular file")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise PackRejected("Size limit exceeded")
    return data


def _shard(item):
    if (
        not isinstance(item, dict)
        or item.keys() != {"scope_sha256", "sources"}
        or not isinstance(item["sources"], list)
        or not 1 <= len(item["sources"]) <= 8
    ):
        raise ValueError("Invalid shard")
    sha256_text(item["scope_sha256"], "scope_sha256")
    for entry in item["sources"]:
        if (
            not isinstance(entry, dict)
            or entry.keys() != {"source", "sha256", "bytes", "file"}
            or type(entry["bytes"]) is not int
            or not 0 < entry["bytes"] <= _LIMIT
            or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", text(entry["source"], "source")
            )
            or (
                entry["file"] is not None
                and not re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9_.-]{0,200}", text(entry["file"], "file")
                )
            )
        ):
            raise ValueError("Invalid source descriptor")
        sha256_text(entry["sha256"], "sha256")
    return item


def _plan(catalog, names):
    if (
        not isinstance(catalog, dict)
        or catalog.keys() != {"schema", "data_kind", "packs"}
        or catalog["schema"] != "pack-plan-v1"
        or catalog["data_kind"] not in ("synthetic", "real", "replay")
        or not isinstance(catalog["packs"], dict)
        or not catalog["packs"].keys() <= set(FULL)
        or len(set(names)) != len(names)
    ):
        raise ValueError("Expected pack-plan-v1 and distinct known packs")
    for name in names:
        items = catalog["packs"].get(name)
        if not isinstance(items, list) or not items:
            yield name, {"reason": "no_source"}
            continue
        for item in items:
            try:
                yield name, _shard(item)
            except ValueError:
                yield name, {"reason": "invalid_shard"}


def _load(root, args, name, shard, kind, paused, checkpoint=None):
    attempts = []
    for entry in shard.get("sources", []):
        if checkpoint:
            checkpoint()
        attempt = {"source": entry["source"], "expected_sha256": entry["sha256"]}
        attempts.append(attempt)
        raw = archived_pack(root, entry["sha256"])
        try:
            if raw is not None:
                attempt["reused"] = True
            elif entry["file"] is None:
                raw = collect(args.collector_port, args.timeout, entry, paused, attempt)
                if raw is None:
                    continue
            else:
                raw = _local(args.catalog.parent / entry["file"], entry["bytes"])
            attempt["received_sha256"] = sha256(raw).hexdigest()
            if len(raw) != entry["bytes"]:
                raise PackRejected("Size mismatch")
            if checkpoint:
                checkpoint()
            version = import_pack(
                root,
                raw,
                name=name,
                source=entry["source"],
                data_kind=kind,
                scope_sha256=shard["scope_sha256"],
                expected_sha256=entry["sha256"],
            )
        except PackRejected as error:
            attempt.update(status="quarantined", reason=str(error))
            continue
        except OSError:
            if raw is not None:
                raise  # Failed to persist verified evidence. A backup cannot fix the store.
            attempt.update(status="unavailable", reason="unreadable_source")
            continue
        attempt["status"] = "accepted"
        return {**version, "fallback": len(attempts) > 1, "attempts": attempts}
    return {
        "status": "blocked",
        "reason": shard.get("reason", "sources_exhausted"),
        "attempts": attempts,
        "available_through": None,
        "recovery": "Supply verified snapshots and retry this selection",
    }


def _selection(args):
    if args.timeout is None:
        args.timeout = 5
    if args.profile is None:
        args.profile = "standard"
    if not 0.1 <= args.timeout <= 30 or (
        args.collector_port is not None and not 1 <= args.collector_port <= 65535
    ):
        raise ValueError("Expected a bounded timeout and a valid collector port")
    raw = _local(args.catalog, 4 * 1024 * 1024)
    try:
        catalog = json.loads(raw.decode("utf8"), object_pairs_hook=unique_sample_keys)
    except RecursionError as exc:
        raise ValueError("Catalog nested too deeply") from exc
    names = args.pack or (STANDARD if args.profile == "standard" else FULL)
    jobs = list(_plan(catalog, names))
    return catalog, raw, names, jobs


def update_selection(args):
    """One independently pinned shard, with exactly the initializer's trust checks."""
    catalog, raw, _, jobs = _selection(args)
    if len(jobs) != 1:
        raise ValueError("Expected exactly one shard to update")
    return sha256(raw).hexdigest(), catalog["data_kind"], jobs[0]


def load_update(data_root, args, checkpoint=None):
    fingerprint, kind, (name, item) = update_selection(args)
    if fingerprint != getattr(args, "catalog_sha256", fingerprint):
        raise ValueError("Catalog changed since submission; submit a new pinned request")
    return fingerprint, _load(data_root, args, name, item, kind, set(), checkpoint)


def initialize(data_root, args, emit):
    paused = set()
    catalog, raw, names, jobs = _selection(args)
    sources = [entry for _, item in jobs for entry in item.get("sources", [])]
    sizes = [entry["bytes"] for entry in sources]
    estimate = {
        "input_bytes": sum(sizes),
        "largest_source_bytes": max(sizes, default=0),
        "collector_request_limit": 3 * sum(entry["file"] is None for entry in sources),
        "timeout_seconds": args.timeout,
        "shards": len(jobs),
        "source_count": len(sizes),
        "concurrency": 1,
    }
    context = {"scope": "pack_initialization", "data_kind": catalog["data_kind"]}
    targets = {
        "daily": "2010-01-01",
        "financial": "2007-01-01",
        "etf": "listing",
        "universe": "listing",
    }
    report = {
        **context,
        "requested": list(names),
        "history_targets": {name: targets.get(name, "as_available") for name in names},
        "coverage": "catalog_only",
        "warmup_verified": False,
        "catalog_sha256": sha256(raw).hexdigest(),
        "profile": "selected" if args.pack else args.profile,
        "estimate": estimate,
        "status": "completed",
        "packs": {},
        "formal_validation_eligible": False,
    }
    if args.preview:
        return {
            **report,
            "status": "planned",
            "unconfigured": [k for k, item in jobs if "reason" in item],
        }
    emit({**context, "event": "estimate", **estimate})
    for index, (name, item) in enumerate(jobs, 1):
        result = _load(data_root, args, name, item, catalog["data_kind"], paused)
        report["packs"].setdefault(name, []).append(result)
        if result["status"] != "recorded":
            report["status"] = "partial"
        emit(
            {
                **context,
                "event": "pack",
                "pack": name,
                "processed": index,
                "total": len(jobs),
                "status": result["status"],
                "available_through": result["available_through"],
            }
        )
    return {**report, "receipt_id": archive_pack_receipt(data_root, report)}
