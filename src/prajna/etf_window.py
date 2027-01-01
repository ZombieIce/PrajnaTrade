"""Read the original #472 ETF evidence shards for historical Development only."""

import json
import re
from datetime import date, datetime
from decimal import Decimal
from itertools import groupby
from operator import itemgetter

from prajna.contracts.schema import digest
from prajna.data.column_io import PRICE_FIELDS
from prajna.data.daily_lake import PriceLake
from prajna.data.daily_parquet import DUAL, qualified, read_groups
from prajna.data.etf_events import share_events
from prajna.data.price_columns import PRICE_SCHEMA, STATUS, physical
from prajna.market.pit import observed_signal_clock

from .stock_window import (
    _identity,
    _mode,
    _publish,
    _ReadOnlyLake,
    bound_window,
    declaration_dates,
    offline,
    selection,
)
from .stock_window import read_terms as read_terms

_SOURCE = "archive-etf-price"
_TENCENT = "tencent-etf-1d"
_PRICES = ("open_e4", "close_e4")


class _Archive(PriceLake):
    connect = _ReadOnlyLake.connect


def load_window(root, name, *, mode="discovery"):
    """Only an active, already bound Development authorization may be opened."""
    window = bound_window(root, name, "price-windows", (_SOURCE, _TENCENT), PRICE_FIELDS, 1 << 20, mode)
    if mode == "shadow" and window.get("dual") is not True:
        raise PermissionError("Missing dual ETF review")
    if mode != "discovery" and window["source"] != _TENCENT:
        raise PermissionError("Exploration archive only")
    calendar = window["warmup"] + window["development"]
    symbols, objects = window["symbols"], window["objects"]
    if (objects != sorted(objects) or (window["source"] == _SOURCE and len(objects) != len(symbols))
            or not re.fullmatch("[0-9a-f]{64}", window["origin"])
            or window["events"] != share_events(symbols, calendar, data_kind="real")):
        raise ValueError("Invalid ETF calendar, objects or share terms")
    if window["source"] == _TENCENT and (
            objects != sorted(window["receipts"]) or digest(window["receipts"]) != window["origin"]):
        raise ValueError("Changed ETF receipts")
    return window


def reviewed_symbols(root, window):
    """Read only the immutable historical terms index. No disclosure or price bodies."""
    from .data import stock_terms

    if not window.get("stock_terms"):
        return set()
    lake = _Archive(root / "PrajnaData", lambda *_: False)
    with offline(lake, root, window) as check:
        check()
        covered = stock_terms.reviewed_symbols(lake, window)
        check()
        return covered


def read_window(root, window, *, before_read, symbols=None, days=None, opening=False):
    """The caller registers exposure first. Days include the required warmup."""
    calendar, symbols, days = selection(root, window, "price-windows", symbols, days)
    first = calendar.index(days[0])
    if days != calendar[first:first + len(days)]:
        raise PermissionError("Expected contiguous ETF sessions")
    events = share_events(symbols, days, data_kind="real")
    if any("reason" in event for event in events):
        raise ValueError("Missing prior session for ETF share conversion")
    selected = tuple(map(date.fromisoformat, days))
    plan = {qualified(symbol): selected for symbol in sorted(symbols)}
    if window["source"] == _TENCENT:
        _, records = _paired(root, plan, window["snapshot"], datetime.fromisoformat(window["approved"]),
                             window=window, before_read=before_read, opening=opening)
        return dict(observations=records, gaps=[], share_events=events, clock=observed_signal_clock(),
                    exploration_only=window.mode == "discovery", formal_validation_eligible=window.mode == "validation",
                    shadow_eligible=window.mode == "shadow")
    if opening:
        raise PermissionError("Archive does not provide live openings")
    sessions = set(selected)

    def allowed(source, code, day, fields):
        return source == _SOURCE and code in plan and day in sessions and fields == PRICE_FIELDS

    lake = _Archive(root / "PrajnaData", allowed)
    ceiling = datetime.fromisoformat(window["approved"])
    records, gaps, pins = [], [], {}
    layout = None
    with offline(lake, root, window) as check:
        state, rows = lake.select_coverage(plan, PRICE_FIELDS, ceiling, window["snapshot"])
        # #472 allows a dated publication. The original archive projection
        # stamps all three catalog clocks together; this is not a market release.
        if state.missing or any(
            source != _SOURCE or origin != window["origin"] or (published is not None and not published == received == stamp)
            or received > stamp or stamp != ceiling
            for source, origin, published, received, stamp in state.origins.values()
        ):
            raise ValueError("Incomplete ETF snapshot or mismatched provenance")
        for code, group in groupby(rows, key=itemgetter(8)):
            block = list(group)
            sha, size, length, footer = block[0][2:6]
            if (sha not in window["objects"] or [r[1] for r in block] != list(selected)
                    or any(r[2:6] != block[0][2:6] or r[6] != first + i for i, r in enumerate(block))):
                raise PermissionError("Unexpected ETF shard or row group")
            chunks = {r[6]: json.loads(r[7]) for r in block}
            if layout is None:
                layout = set(chunks[block[0][6]])
                if layout not in (set(PRICE_SCHEMA.names), {"symbol", "session", *PRICE_FIELDS}):
                    raise ValueError("Unsupported ETF layout")
                columns = (tuple(k for k in physical(PRICE_FIELDS) if not k.endswith("_evidence"))
                           if "suspended_source" in layout else PRICE_FIELDS)
            if any(set(c) != layout for c in chunks.values()):
                raise ValueError("Mixed ETF layouts")
            path = lake.object_path(sha)
            pins[path] = _identity(path)
            if before_read(path) is False:
                raise PermissionError("ETF read denied")
            check()
            table = read_groups(path, size, length, footer, chunks, columns)
            for day, row in zip(selected, table.to_pylist(), strict=True):
                for field in PRICE_FIELDS:
                    if columns == PRICE_FIELDS:
                        cell = json.loads(row[field])
                        if (cell["symbol"], cell["session"], cell["field"]) != (code[:6], str(day), field):
                            raise ValueError("ETF index mismatch")
                        visible = datetime.fromisoformat(cell["system"]["queryable_observed_by"]) if "system" in cell else None
                    else:
                        visible = row[field+"_visible"]
                        cell = dict(symbol=code[:6], session=str(day), field=field, source=row[field+"_source"],
                                    reason=row[field+"_reason"])
                        if row[field] is None:
                            cell["presence"] = "missing_row"
                        else:
                            cell["value"] = row[field]
                    if (visible is None and "presence" not in cell) or (visible is not None and visible > ceiling):
                        raise ValueError("ETF evidence not visible at approval")
                    if visible is not None:
                        cell["available_at"] = visible.isoformat()
                    (gaps if "presence" in cell else records).append(cell)
        if len(pins) != len(plan) or any(_identity(path) != pin for path, pin in pins.items()):
            raise PermissionError("Changed ETF evidence")
    return dict(observations=records, gaps=gaps, share_events=events,
                clock=observed_signal_clock(), exploration_only=True,
                formal_validation_eligible=False, shadow_eligible=False)


def _paired(root, plan, snapshot, approved, *, permit=None, window=None, before_read=None, opening=False, mode="discovery", dual_days=()):
    """One catalog snapshot. Check independent status before accessing any Tencent price."""
    receipts, records = {}, []
    discovery = (window.mode if window is not None else mode) == "discovery"
    if window is not None and window.get("dual"):
        dual_days = set(map(date.fromisoformat, window["development"]))
    rights = []
    halted = set()
    folder = root / "PrajnaData"
    metadata = _ReadOnlyLake(folder, lambda *_: False)
    with offline(metadata, root, window) as check, metadata.connect() as catalog:
        for cls, source, fields in ((_Archive, STATUS, ("suspended",)), (_ReadOnlyLake, _TENCENT, _PRICES)):
            def allowed(src, code, day, requested, source=source, fields=fields):
                if source == _TENCENT and day in dual_days and src != DUAL:
                    raise PermissionError("Missing dual ETF price confirmation")
                return ((src == source or discovery and source == STATUS and src == _SOURCE
                         or source == _TENCENT and src == DUAL)
                        and requested == fields and code in plan and day in plan[code]
                        and (permit is None or permit(src, code, day, requested) is True))

            lake = cls(folder, allowed)
            lake.catalog = metadata.catalog
            state, rows = lake.select_coverage(plan, fields, approved, snapshot, connection=catalog)
            absent = {(s, d) for s, days in state.missing.items() for d in days}
            if source == STATUS and absent:
                raise ValueError("Missing ETF status")
            if source == _TENCENT and absent != halted:
                raise ValueError("Missing prices or conflicting ETF status")
            rights.extend((r[0], r[8], r[1], fields) for r in rows)
            def split(row, source=source):
                return row[2], opening and source == _TENCENT and row[1] == plan[row[8]][-1]

            for (sha, open_only), group in groupby(rows, key=split):
                block = list(group)
                _, _, _, size, n, footer, _, _, code, origin, _, received, stamp = block[0]
                receipt = [block[0][0], code, origin, received.isoformat(), stamp.isoformat()]
                if (received > stamp or any(r[2:6] != block[0][2:6] or r[8:] != block[0][8:] for r in block)
                        or receipts.setdefault(sha, receipt) != receipt):
                    raise ValueError("Ambiguous ETF receipt")
                if window is not None and window["receipts"].get(sha) != receipt:
                    raise PermissionError("Changed ETF receipt")
                if source == _TENCENT and window is None:
                    continue
                path = lake.object_path(sha)
                if before_read is not None and before_read(path) is False:
                    raise PermissionError("ETF read denied")
                check()
                groups = {r[6]: json.loads(r[7]) for r in block}
                columns = _PRICES if source == _TENCENT else ("suspended", "suspended_source", "suspended_visible")
                if open_only:
                    columns = columns[:1]
                data = read_groups(path, size, n, footer, groups, columns)
                for meta, row in zip(block, data.to_pylist(), strict=True):
                    day = str(meta[1])
                    if source == STATUS:
                        visible = row["suspended_visible"]
                        if type(row["suspended"]) is not bool or visible is None or visible > approved:
                            raise ValueError("Missing or conflicting ETF status")
                        if row["suspended"]:
                            halted.add((code, meta[1]))
                        records.append(dict(symbol=code[:6], session=day, field="suspended", value=row["suspended"],
                                            source=row["suspended_source"], available_at=visible.isoformat()))
                    else:
                        for field, column in zip(PRICE_FIELDS[:len(columns)], columns, strict=True):
                            records.append(dict(symbol=code[:6], session=day, field=field, source=meta[0],
                                                value=Decimal(row[column]) / 10000, available_at=stamp.isoformat()))
        if permit is not None and not all(permit(*key) is True for key in rights):
            raise PermissionError("ETF rights changed")
    return receipts, records


def publish(root, name, *, symbols, warmup, development, snapshot, approved, permit,
            expires=None, stock_terms=None, evidence=None, data_kind="real", study=None, reuse=False, intake=None):
    """Trusted receipt operator only. A priced daily packet does not prove trading status."""
    dates = declaration_dates(name, symbols, warmup, development, snapshot, approved, expires, data_kind, study)
    plan = {qualified(s): dates for s in sorted(symbols)}
    if not callable(permit):
        raise PermissionError("Missing ETF authority")
    mode = _mode({"study": study or {}})
    dual = mode == "shadow" or intake is not None and intake.get("dual") is True
    receipts, _ = _paired(root, plan, snapshot, approved, permit=permit, mode=mode,
                          dual_days=set(dates[len(warmup):]) if dual else ())
    events = share_events(symbols, list(warmup)+list(development), data_kind="real")
    return _publish(root, "price-windows", dict(
        name=name, source=_TENCENT, fields=list(PRICE_FIELDS), symbols=sorted(symbols), events=events,
        warmup=list(warmup), development=list(development), snapshot=snapshot, receipts=receipts,
        objects=sorted(receipts), origin=digest(receipts), active=True, scope="development", data_kind=data_kind,
        approved=approved.isoformat(), expires=expires.isoformat() if expires else None,
        **({"dual": True} if dual else {}),
        **({"stock_terms": stock_terms, "evidence": evidence} if stock_terms else {}),
        **({"study": study} if study is not None else {})), load=load_window, reuse=reuse, intake=intake)
