"""Private ETF member objects. Only a committed handoff pins their indexes."""
import fcntl
import io
import json
import os
import sys
from collections import defaultdict
from functools import partial
from hashlib import sha256

import pyarrow as pa
import pyarrow.parquet as pq

from prajna_core.adapters import legacy_v1
from prajna_core.contracts.schema import canonical_json, digest, sha256_text
from prajna_core.data.daily_package import package_instant
from prajna_core.data.market_objects import file_identity, read_pinned_market_object
from prajna_core.data.market_versions import (
    MarketObjectIntegrityError,
    market_lake,
)
from prajna_core.data.market_versions import archive_market_object as _archive
from prajna_core.data.market_versions import market_key as _key
from prajna_core.data.market_versions import market_object as _object
from prajna_core.data.market_versions import read_market_object as _checked

_FIELDS = ("open", "high", "low", "close", "previous_close", "volume", "amount")


def collect(members, rows, plan):
    interval = plan["interval"]
    for role in ("daily", "status"):
        for row in rows[role]:
            symbol, day = row["symbol"], row["date"]
            if symbol not in plan["etf_symbols"] or not interval["start"] <= day <= interval["end"]:
                continue
            slot = members.setdefault(symbol, {}).setdefault(day, {})
            if slot.setdefault(role, row) != row:
                raise ValueError("Conflicting ETF session")


def _records(symbol, days):
    for day, pair in sorted(days.items()):
        status = pair["status"]
        price = pair.get("daily", {})
        yield {"symbol": symbol, "session": day, "suspended": status["suspended"],
               "status_available_at": status["available_at"], "available_at": price.get("available_at"),
               **{field: price.get(field) for field in _FIELDS}}


def _hash(raw):
    return sha256(raw).hexdigest()


def _encode(symbol, days, *, column_layout=False):
    table = pa.Table.from_pylist(list(_records(symbol, days)))
    output = io.BytesIO()
    pq.write_table(table, output, row_group_size=1, write_statistics=False, use_dictionary=False)
    raw = output.getvalue()
    if column_layout:
        from prajna_core.data.etf_layout_component import reorder_columns

        raw = reorder_columns(raw)
        reader = pq.ParquetFile(pa.BufferReader(raw))
        if reader.num_row_groups != len(days) or not reader.read(use_threads=False).equals(table):
            raise ValueError("Changed ETF values")
    return raw, _index(symbol, days, raw, table.column_names, column_layout=column_layout)


def _index(symbol, days, raw, names, *, column_layout=False):
    footer = len(raw) - 8 - int.from_bytes(raw[-8:-4], "little")
    meta = pq.read_metadata(pa.BufferReader(raw))
    locations = {}
    ends = {}
    for i, day in enumerate(sorted(days)):
        columns = locations[day] = {}
        for j, name in enumerate(names):
            chunk = meta.row_group(i).column(j)
            begin = chunk.data_page_offset
            end = begin + chunk.total_compressed_size
            if not 4 <= begin < end <= footer:
                raise ValueError("Unbounded ETF column")
            if column_layout and i and ends[name] != begin:
                raise ValueError("Noncontiguous ETF column")
            ends[name] = end
            columns[name] = [begin, end, _hash(raw[begin:end])]
    index = {"symbol": symbol, "file": _hash(raw), "size": len(raw), "footer": footer,
             "footer_hash": _hash(raw[footer:]), "locations": locations}
    return index


def _file(index):
    return _key("etf_members", index["file"]) + ".parquet"


def contiguous_members(data, pins, checkpoint):
    """Can an explicit layout publication reference these existing members unchanged?"""
    lake = market_lake(data)
    for symbol, pin in pins.items():
        checkpoint()
        index = json.loads(_checked(lake, "etf_indexes", pin))
        if index["symbol"] != symbol:
            raise MarketObjectIntegrityError("Changed ETF member")
        locations = index["locations"]
        days = sorted(locations)
        for left, right in zip(days, days[1:], strict=False):
            if any(locations[left][name][1] != locations[right][name][0] for name in locations[left]):
                return False
    return True


def write_frozen_member(lake, symbol, days, checkpoint):
    """Publish one contiguous immutable member under the caller's existing writer lock."""
    return _write_member(lake, symbol, days, checkpoint, column_layout=True)


def _write_member(lake, symbol, days, checkpoint, *, column_layout):
    checkpoint()
    raw, index = _encode(symbol, days, column_layout=column_layout)
    encoded = canonical_json(index).encode("ascii")
    pin = _hash(encoded)
    checkpoint()
    _archive(lake, _file(index), raw)
    _archive(lake, _key("etf_indexes", pin), encoded)
    return pin


def _bind(bindings, key, info):
    identity = file_identity(info)
    if bindings.setdefault(key, identity) != identity:
        raise MarketObjectIntegrityError("Changed admitted ETF member or index")
    return identity


def check_member_bindings(data, bindings):
    """Check this view's physical dependencies without reopening indexes or price data."""
    lake = market_lake(data)
    for key, identity in bindings.items():
        if file_identity(_object(lake, key).lstat()) != identity:
            raise MarketObjectIntegrityError("Changed admitted ETF member or index")


def _member_index(lake, pin, bindings):
    if bindings is None:
        return json.loads(_checked(lake, "etf_indexes", pin))
    key = _key("etf_indexes", pin)
    identity = _bind(bindings, key, _object(lake, key).lstat())
    return json.loads(read_pinned_market_object(lake, "etf_indexes", pin, identity))


def check_member_targets(data, pins, symbols, checkpoint, *, bindings=None):
    """Preflight every selected physical target before opening the first price range."""
    lake = market_lake(data)
    for symbol in symbols:
        checkpoint()
        index = _member_index(lake, pins[symbol], bindings)
        path = _object(lake, _file(index))
        info = path.lstat()
        if index["symbol"] != symbol or info.st_nlink != 1 or info.st_size != index["size"]:
            raise MarketObjectIntegrityError("Invalid ETF member target")
        if bindings is not None:
            _bind(bindings, _file(index), info)


def check_member_ranges(data, pins, objects, checkpoint, *, bindings=None):
    """Verify all admitted day/column ranges in the pinned member index, without opening the member body."""
    lake = market_lake(data)
    wanted = defaultdict(lambda: defaultdict(set))
    for (_, day, table), members in objects.items():
        clock = "status_available_at" if table == "status" else "available_at"
        for symbol, columns in members.items():
            wanted[symbol][day].update((*columns, clock))
    check_member_targets(data, pins, wanted, checkpoint, bindings=bindings)
    for symbol, sessions in wanted.items():
        checkpoint()
        index = _member_index(lake, pins[symbol], bindings)
        footer, size = index["footer"], index["size"]
        if not 4 <= footer < size:
            raise MarketObjectIntegrityError("Invalid ETF member footer boundary")
        for day, names in sessions.items():
            locations = index["locations"].get(day, {})
            if not names <= locations.keys():
                raise MarketObjectIntegrityError("Missing ETF day or column in the original member")
            for name in names:
                start, end, fingerprint = locations[name]
                if not 4 <= start < end <= footer:
                    raise MarketObjectIntegrityError("Unbounded original ETF member range")
                sha256_text(fingerprint, "ETF member range")
    checkpoint()


def publish(data, members, *, column_layout=False):
    lake = market_lake(data)
    pins = {}
    for symbol, days in sorted(members.items()):
        raw, index = _encode(symbol, days, column_layout=True) if column_layout else _encode(symbol, days)
        encoded = canonical_json(index).encode("ascii")
        pins[symbol] = _hash(encoded)
        with legacy_v1.writer_lock(lake):
            _archive(lake, _file(index), raw)
            _archive(lake, _key("etf_indexes", pins[symbol]), encoded)
    return pins


class _Chunks(io.BytesIO):
    """Serve Arrow exclusively from authenticated in-memory column chunks."""

    def __init__(self, size):
        super().__init__()
        self.size = size
        self.parts = {}

    def seek(self, offset, whence=0):
        if whence == 2:
            return super().seek(self.size + offset)
        return super().seek(offset, whence)

    def read(self, size=-1):
        data = self.parts.get(self.tell())
        if data is None or len(data) != size:
            raise ValueError("Unexpected Parquet read")
        self.seek(size, 1)
        return data


def _ranges(locations, requested):
    """Never bridge an unselected column, session, page gap or footer."""
    batch = []
    for span in sorted(locations[day][name] for day, names in requested.items() for name in names):
        if batch and batch[-1][1] != span[0]:
            yield batch
            batch = []
        batch.append(span)
    if batch:
        yield batch


def _disable_readahead(fd):
    if sys.platform == "darwin":
        # Darwin sys/fcntl.h defines F_RDAHEAD even when Python omits it.
        fcntl.fcntl(fd, getattr(fcntl, "F_RDAHEAD", 45), 0)
    elif hasattr(os, "posix_fadvise"):
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
    else:
        raise ValueError("Cannot disable ETF member read-ahead")


def _read_member(data, report, symbol, requested, check, *, bindings=None):
    """Only called with the frozen view's admitted cell map."""
    check()
    if report.get("coverage_status") != "complete":
        raise ValueError("No verified ETF member")
    return _read_columns(data, report, symbol, requested, check, bindings=bindings)


def _read_columns(data, report, symbol, requested, check, *, bindings=None):
    sessions = sorted(requested)
    pin = report.get("member_indexes", {}).get(symbol)
    if not pin:
        raise ValueError("No verified ETF member")
    lake = market_lake(data)
    try:
        index = _member_index(lake, pin, bindings)
    except ValueError as exc:
        raise MarketObjectIntegrityError("Missing or damaged ETF member index") from exc
    locations = index["locations"]
    if index["symbol"] != symbol or any(not set(requested[d]) <= locations.get(d, {}).keys() for d in sessions):
        raise ValueError("Unavailable ETF session or column")
    if not 4 <= index["footer"] < index["size"]:
        raise ValueError("Invalid ETF footer boundary")
    path = _object(lake, _file(index))
    chunks = _Chunks(index["size"])
    check()
    try:
        stream = open(path, "rb", buffering=0, opener=lambda p, f: os.open(p, f | os.O_NOFOLLOW))
    except FileNotFoundError as exc:
        raise MarketObjectIntegrityError("Missing ETF member") from exc
    with stream:
        fd = stream.fileno()
        initial = os.fstat(fd)
        if bindings is not None:
            _bind(bindings, _file(index), initial)
        if initial != path.lstat() or initial.st_size != index["size"] or initial.st_nlink != 1:
            raise MarketObjectIntegrityError("Changed ETF object")

        def current():
            if os.fstat(fd).st_ctime_ns != initial.st_ctime_ns or not os.path.samestat(initial, path.lstat()):
                raise MarketObjectIntegrityError("Replaced ETF member")

        _disable_readahead(fd)
        check()
        current()
        footer = os.pread(fd, index["size"] - index["footer"], index["footer"])
        if _hash(footer) != index["footer_hash"]:
            raise MarketObjectIntegrityError("Damaged ETF footer")
        meta = pq.read_metadata(pa.BufferReader(b"PAR1" + footer))
        for batch in _ranges(locations, requested):
            check()
            offset, limit = batch[0][0], batch[-1][1]
            if not 4 <= offset < limit <= index["footer"]:
                raise ValueError("Invalid ETF member range")
            current()
            raw = os.pread(fd, limit - offset, offset)
            for start, stop, expected in batch:
                part = raw[start - offset:stop - offset]
                if len(part) != stop - start or _hash(part) != expected:
                    raise MarketObjectIntegrityError("Damaged ETF member")
                chunks.parts[start] = part
        current()
    groups = {day: i for i, day in enumerate(sorted(locations))}
    reader = pq.ParquetFile(chunks, metadata=meta, pre_buffer=False)
    batches = defaultdict(list)
    for day in sessions:
        batches[tuple(sorted(requested[day]))].append(day)
    result = {}
    for columns, dates in batches.items():
        rows = reader.read_row_groups([groups[d] for d in dates], columns=list(columns), use_threads=False)
        result.update(zip(dates, rows.to_pylist(), strict=True))
    check()
    return result


def materialize(data, report, objects, check, *, bindings=None):
    """Read only admitted columns, including their capture clocks. No fallback on corruption."""
    read = _read_member if bindings is None else partial(_read_member, bindings=bindings)
    return _materialize(data, report, objects, check, read)


def materialize_research(data, report, objects, check):
    """Legacy grants admit individual facts and retain gaps for quarantined quotes."""
    from prajna_core.data.etf_evidence_refs import PURPOSE, SCOPE
    from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE

    if report.get("coverage_status") != "partial":
        return materialize(data, report, objects, check)
    check()
    plan = report["plan"]
    if (report["status"] != "recorded" or report["scope"] != SCOPE or report["data_kind"] != "real"
            or plan["archive_reference"] != PERSONAL_ARCHIVE or plan["evidence_purpose"] != PURPOSE
            or report["gaps"] or not report["quarantined"]):
        raise ValueError("No verified ETF member")
    isolated = {(row["symbol"], row["session"]) for row in report["quarantined"]}
    for (_, day, table), members in objects.items():
        for symbol, fields in members.items():
            if (symbol, day) in isolated and (table != "status" or set(fields) != {"suspended"}):
                raise ValueError("Cannot read a quarantined ETF quote")

    def read(root, source, symbol, requested, current):
        current()
        return _read_columns(root, source, symbol, requested, current)

    return _materialize(data, report, objects, check, read)


def _materialize(data, report, objects, check, read):
    requests = defaultdict(lambda: defaultdict(dict))
    for (_, day, table), members in objects.items():
        clock = "status_available_at" if table == "status" else "available_at"
        for symbol, columns in members.items():
            request = requests[symbol][day]
            for column, fact in columns.items():
                if column in request:
                    raise ValueError("Ambiguous ETF observation")
                request[column] = clock, fact
    values = []
    for symbol, dates in requests.items():
        wanted = {day: set(columns) | {clock for clock, _ in columns.values()} for day, columns in dates.items()}
        rows = read(data, report, symbol, wanted, check)
        for day, columns in dates.items():
            for name, (clock, fact) in columns.items():
                value = rows[day][name]
                if (value is None or digest({"value": value, "unit": fact["unit"]}) != fact["value_sha256"]
                        or package_instant(rows[day][clock], "ETF capture") != package_instant(
                            fact["system"]["received_at"], "ETF receipt")):
                    raise ValueError("ETF member differs from source evidence")
                values.append({**fact, "value": value})
    check()
    return sorted(values, key=lambda row: (row["session"], row["symbol"], row["field"]))


def _layout_id(lake, group, version, *, suffix=""):
    from prajna_core.data.local_evidence import read_local_packet

    link = _object(lake, _key(group, version) + suffix)
    if not os.path.lexists(link):
        return None
    return read_local_packet(link, "ETF layout binding", limit=64).decode("ascii")


def _layout_body(lake, version, key):
    body = json.loads(_checked(lake, "etf_layouts", key))
    if (body["source"] != version or body["schema"] != "etf_member_layout_v1" or not body["member_indexes"]
            or "commit_required" in body and body["commit_required"] is not True):
        raise ValueError("Wrong ETF layout source")
    return body


def layout(data, version):
    """Resolve only the exact, immutable legacy publication. No inventory scan."""
    lake = market_lake(data)
    key = _layout_id(lake, "etf_layout_links", version)
    committed = _layout_id(lake, "etf_layout_commits", version)
    if key is None:
        if committed is None:
            return None
        if _layout_id(lake, "etf_layout_links", version, suffix=".pending") == committed:
            _layout_body(lake, version, committed)
            return None  # Even a previous release cannot see a staged link.
        raise ValueError("Missing committed ETF source layout")
    body = _layout_body(lake, version, key)
    if (committed is not None or body.get("commit_required")) and key != committed:
        raise ValueError("Missing or conflicting committed ETF source layout")
    return body["member_indexes"]


def organize(data, version, members, checkpoint):
    """Commit the binding last. Existing bytes must match even after an interrupted write."""
    lake = market_lake(data)
    checkpoint()
    existing = layout(data, version)
    if existing is not None:
        verify_members(data, existing, members, checkpoint)
        return
    if _layout_id(lake, "etf_layout_links", version, suffix=".pending") is not None:
        raise ValueError("Resume the interrupted named ETF archive maintenance")
    pins = publish(data, members)
    body = {"source": version, "schema": "etf_member_layout_v1", "member_indexes": pins}
    raw = canonical_json(body).encode("ascii")
    key = _hash(raw)
    checkpoint()
    with legacy_v1.writer_lock(lake):
        if _layout_id(lake, "etf_layout_links", version, suffix=".pending") is not None:
            raise ValueError("Resume the interrupted named ETF archive maintenance")
        _archive(lake, _key("etf_layouts", key), raw)
        _archive(lake, _key("etf_layout_links", version), key.encode("ascii"))


def organize_locked(data, version, members, checkpoint, reusable):
    """Data maintenance under the existing lake writer lock. Verify every row before linking."""
    from prajna_core.data.etf_layout_component import supported_target

    lake = market_lake(data)
    checkpoint()
    link = _layout_id(lake, "etf_layout_links", version)
    committed = _layout_id(lake, "etf_layout_commits", version)
    pending = _layout_id(lake, "etf_layout_links", version, suffix=".pending")
    known = {key for key in (link, committed, pending) if key is not None}
    if len(known) > 1 or (pending is not None and link is not None):
        raise ValueError("Conflicting ETF source commitment")
    if known:
        key, = known
        existing = _layout_body(lake, version, key)["member_indexes"]
        verify_members(data, existing, members, checkpoint, for_publication=True)
        if committed is None:
            checkpoint()
            _archive(lake, _key("etf_layout_commits", version), key.encode("ascii"))
        if pending is not None:
            _finish_layout(lake, version, key, checkpoint)
        elif link is None:
            # Restore a missing link only after a fresh full comparison.
            checkpoint()
            _archive(lake, _key("etf_layout_links", version), key.encode("ascii"))
        return
    pins = dict(reusable())
    if not pins.keys() <= members.keys():
        raise ValueError("Unexpected ETF members")
    for symbol, days in sorted(members.items()):
        if symbol not in pins:
            pins[symbol] = _write_member(lake, symbol, days, checkpoint, column_layout=supported_target())
    verify_members(data, pins, members, checkpoint, for_publication=True)
    body = {"source": version, "schema": "etf_member_layout_v1", "member_indexes": pins, "commit_required": True}
    raw = canonical_json(body).encode("ascii")
    key = _hash(raw)
    checkpoint()
    _archive(lake, _key("etf_layouts", key), raw)
    checkpoint()
    _archive(lake, _key("etf_layout_links", version) + ".pending", key.encode("ascii"))
    checkpoint()
    _archive(lake, _key("etf_layout_commits", version), key.encode("ascii"))
    _finish_layout(lake, version, key, checkpoint)


def _finish_layout(lake, version, key, checkpoint):
    """Switch one checked version under its exclusive writer lock, with no ambiguous gap."""
    checkpoint()
    if (_layout_id(lake, "etf_layout_commits", version) != key
            or _layout_id(lake, "etf_layout_links", version, suffix=".pending") != key
            or _layout_id(lake, "etf_layout_links", version) is not None):
        raise ValueError("Changed ETF layout commitment")
    target = _key("etf_layout_links", version)
    _object(lake, target + ".pending").rename(_object(lake, target))


def verify_members(data, pins, members, checkpoint=None, *, for_publication=False):
    """Full owner-side check against authenticated ingestion rows, never a Discovery read."""
    lake = market_lake(data)
    if not isinstance(pins, dict) or pins.keys() != members.keys():
        raise ValueError("Conflicting ETF member indexes")
    for symbol, pin in pins.items():
        if checkpoint:
            checkpoint()
        index = json.loads(_checked(lake, "etf_indexes", pin))
        if index["symbol"] != symbol or set(index["locations"]) != members[symbol].keys():
            raise ValueError("Wrong ETF member coverage")
        raw = legacy_v1.checked_bytes(_object(lake, _file(index)), index["file"], "ETF member")
        reader = pq.ParquetFile(pa.BufferReader(raw))
        if reader.num_row_groups != len(members[symbol]):
            raise ValueError("Invalid ETF row groups")
        actual = reader.read(use_threads=False)
        expected = list(_records(symbol, members[symbol]))
        if (actual.to_pylist() != expected
                or for_publication and not actual.equals(pa.Table.from_pylist(expected))
                or _index(symbol, members[symbol], raw, actual.column_names) != index):
            raise ValueError("ETF member differs from retained evidence")
    if checkpoint:
        checkpoint()
