"""Owner-local favorites and manual evaluations; receipt bodies remain immutable."""

import json
from argparse import Namespace

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.factor import etf_multi_study
from prajna_core.factor.storage import checked_file, study_archive
from prajna_core.workspace.setup import owner_workspace_reference

_STATES = {"pending", "observing", "candidate", "adopted", "archived"}


def _read(path, owner):
    if not checked_file(path).exists():
        return {"schema": "etf-multi-collection-v1", "workspace_ref": owner, "entries": {}}
    value = json.loads(path.read_bytes())
    if value.pop("checksum", None) != digest(value) or value.get("workspace_ref") != owner:
        raise ValueError("ETF collection integrity or owner mismatch")
    if value["schema"] != "etf-multi-collection-v1" or not isinstance(value["entries"], dict):
        raise ValueError("Invalid ETF collection")
    return value


def _summary(report):
    return {k: report[k] for k in ("receipt_id", "study_id", "factor", "parameters", "factor_version",
                                   "version_id", "frozen_id", "selection", "windows", "status")}


def operate(roots, args):
    owner = owner_workspace_reference(roots)
    base = study_archive(roots, create=args.collection_action != "list")
    path = base / "etf-multi-collection.json"
    if args.collection_action == "list":
        index = _read(path, owner)
        return {"status": "ok", "entries": list(index["entries"].values())}
    if not args.receipt:
        raise ValueError("Select an existing ETF research receipt")
    key = sha256_text(args.receipt, "ETF receipt")
    report = etf_multi_study.read(roots, Namespace(receipt=key))
    with legacy_v1.writer_lock(base):
        index = _read(path, owner)
        entry = index["entries"].get(key, {"receipt": _summary(report), "favorite": False,
                                          "evaluation": "pending", "reason": ""})
        if entry["receipt"] != _summary(report):
            raise ValueError("ETF collection receipt no longer matches")
        if args.collection_action == "save":
            horizon = getattr(args, "horizon", None)
            if horizon is not None and horizon not in report["windows"]:
                raise ValueError("Unknown ETF study horizon")
            entry = {**entry, "favorite": True,
                     "favorite_horizon": horizon or entry.get("favorite_horizon") or report["windows"][-1]}
        elif args.collection_action == "remove":
            entry = {**entry, "favorite": False}
        elif args.collection_action == "rate":
            if args.evaluation not in _STATES or not args.reason or len(args.reason) > 1000:
                raise ValueError("A manual evaluation requires a valid status and reason")
            entry = {**entry, "evaluation": args.evaluation, "reason": args.reason}
        else:
            raise ValueError("Unknown ETF collection action")
        index["entries"][key] = entry
        legacy_v1.write_text_atomic(path, canonical_json({**index, "checksum": digest(index)})+"\n",
                                    mode=0o600, reject_symlink=True, require_unlinked=True)
        return {"status": "ok", "entry": entry}
