"""Owner-only projection of the authorized part of an existing named freeze."""
import json
import os
from dataclasses import dataclass

from prajna_core.contracts.schema import canonical_json, digest
from prajna_core.data.etf_members import materialize, write_frozen_member
from prajna_core.data.local_evidence import read_local_packet
from prajna_core.data.market_versions import (
    archive_market_object,
    market_key,
    market_lake,
    market_object,
    read_market_object,
    read_pack_receipt,
)


def binding(record):
    return {key: record[key] for key in ("dataset_id", "version_id", "build_id", "frozen_id", "dev_snapshot_id")}


def _reference(lake, record, group):
    path = market_object(lake, market_key(group, record["dataset_id"]))
    if not os.path.lexists(path):
        return None
    return read_local_packet(path, "frozen ETF layout binding", limit=64).decode("ascii")


def _pinned(lake, record, key):
    body = json.loads(read_market_object(lake, "etf_layouts", key))
    if (body["schema"] != "etf_frozen_layout_v1" or body["binding"] != binding(record)
            or set(body["member_indexes"]) != set(record["projection_reference"]["selection"]["symbols"])):
        raise ValueError("Invalid frozen ETF layout binding")
    return body["member_indexes"]


@dataclass(frozen=True)
class FrozenLayout:
    """The exact checked index set and publication state for a single plan."""
    key: str
    committed: bool
    indexes: tuple[tuple[str, str], ...]

    def proof(self):
        return {"frozen_layout": self.key, "committed": self.committed}

    def check(self, data, record):
        if observe_frozen_layout(data, record) != self:
            raise ValueError("Changed ETF plan layout")


def observe_frozen_layout(data, record):
    """Read both references and authenticate the object selected by those same references."""
    lake = market_lake(data)
    link = _reference(lake, record, "etf_frozen_links")
    committed = _reference(lake, record, "etf_frozen_commits")
    if committed is not None and link != committed:
        raise ValueError("Missing or conflicting committed ETF layout link")
    if link is None:
        return None
    indexes = _pinned(lake, record, link)
    return FrozenLayout(link, committed is not None, tuple(sorted(indexes.items())))


def _same_custody(target, candidate, parent_version):
    """Compare the recorded references only. The target supplies every live fact and right."""
    plan = candidate["plan"]
    if plan.get("date_view", {}).get("parents") != [parent_version]:
        return False
    if any(plan[key] != target["plan"][key] for key in (
            "interval", "data_kind", "archive_reference", "evidence_purpose")):
        return False
    if plan["date_view"]["fields"] != target["plan"]["date_view"]["fields"]:
        raise ValueError("Conflicting ETF column fields")
    for required, available in ((target["shards"], candidate["shards"]),
                                (target["plan"]["field_references"], plan["field_references"])):
        by_version = {row["version_id"]: row for row in available}
        if len(by_version) != len(available) or any(by_version.get(r["version_id"]) != r for r in required):
            raise ValueError("Conflicting ETF column custody")
    return True


def shared_columns(data, candidates, target, selection, days, checkpoint):
    """Resolve only direct, committed references in the already authenticated cycle index."""
    parent = candidates[0]
    lake = market_lake(data)
    # Prefer the longest continuous suffix. A tie keeps the direct parent first.
    start = min(days)
    for row in sorted(candidates, key=lambda r: max(start, r["warmup"][0])):
        first = row["warmup"][0]
        recorded = row["projection_reference"]["selection"]
        if (not set(selection["symbols"]) <= set(recorded["symbols"])
                or not set(selection["fields"]) <= set(recorded["fields"])
                or first > selection["end"]
                or not {d for d in days if d >= first} <= set(row["warmup"] + row["development"])):
            continue
        checkpoint()
        if _reference(lake, row, "etf_frozen_commits") is None:
            continue
        if row is not parent:
            checkpoint()
            other = read_pack_receipt(data, row["version_id"])
            if not _same_custody(target, other, parent["version_id"]):
                continue
        checkpoint()
        layout = observe_frozen_layout(data, row)
        if layout is None or not layout.committed:
            raise ValueError("Changed committed ETF column source")
        return row, layout
    return None, None


def frozen_layout(data, record):
    layout = observe_frozen_layout(data, record)
    return None if layout is None else dict(layout.indexes)


def recovery_pins(data, record):
    """Only Data intake can repair a missing reference. Never replace a conflicting one."""
    lake = market_lake(data)
    if _reference(lake, record, "etf_frozen_links") is not None:
        return None
    key = _reference(lake, record, "etf_frozen_commits")
    return None if key is None else _pinned(lake, record, key)


def commit_layout(data, record, pins, checkpoint):
    lake = market_lake(data)
    body = {"schema": "etf_frozen_layout_v1", "binding": binding(record), "member_indexes": pins}
    key = digest(body)
    checkpoint()
    archive_market_object(lake, market_key("etf_layouts", key), canonical_json(body).encode("ascii"))
    for group in ("etf_frozen_links", "etf_frozen_commits"):
        checkpoint()
        archive_market_object(lake, market_key(group, record["dataset_id"]), key.encode("ascii"))


def _rows(values):
    members = {}
    for row in values:
        field = row["field"].removeprefix("etf_")
        if field not in {"open", "close", "suspended"}:
            raise ValueError("Unexpected frozen field")
        day = members.setdefault(row["symbol"], {}).setdefault(row["session"], {})
        target = day.setdefault("status" if field == "suspended" else "daily", {})
        clock = row["system"]["received_at"]
        if field in target or target.setdefault("available_at", clock) != clock:
            raise ValueError("Conflicting frozen observations")
        target[field] = row["value"]
    return members


def publish_frozen(data, record, report, objects, values, checkpoint):
    """Caller holds the lake writer and workspace locks. Publish the reference last."""
    lake = market_lake(data)
    members = _rows(values)
    days = set(record["warmup"] + record["development"])
    if (set(members) != set(record["projection_reference"]["selection"]["symbols"])
            or any(set(series) != days or any("status" not in day for day in series.values())
                   for series in members.values())):
        raise ValueError("Incomplete frozen ETF coverage")
    pins = {symbol: write_frozen_member(lake, symbol, series, checkpoint)
            for symbol, series in sorted(members.items())}
    actual = materialize(data, {**report, "member_indexes": pins}, objects, checkpoint)
    if sorted(values, key=digest) != sorted(actual, key=digest):
        raise ValueError("Frozen layout disagrees with source evidence")
    commit_layout(data, record, pins, checkpoint)
