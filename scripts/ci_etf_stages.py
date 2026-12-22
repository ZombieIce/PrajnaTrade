"""Opt-in synthetic operator timings. No product imports, frames, arguments or return values."""
import mmap
import os
import stat
import struct
import sys
import tempfile
import threading
import time

STAGES = ("projection", "input", "integrity", "history", "decision", "candidate", "monthly", "hold", "seal", "readback")
STAGES += (
    "legacy_projection", "named_projection", "legacy_daily", "named_daily", "daily_unclassified",
    "named_member_file", "named_frozen_columns", "member_unclassified",
    "grant_permission", "grant_record", "grant_owner", "grant_parent", "source_rights",
    "source_origin", "storage_owner", "withdrawals", "expiry", "member_targets",
)
_RECORD = struct.Struct("!B" + "IQ" * len(STAGES))
SIZE = 1 + 2 * _RECORD.size
FLAG = "PRAJNA_TEST_ETF_STAGE_CAPABLE"
_FD = "PRAJNA_TEST_ETF_STAGE_FD"


def channel(kwargs):
    """The parent's private, anonymous handle is never passed to any isolated strategy."""
    env = kwargs.get("env") or {}
    if env.get(FLAG) != "1" or any(k in kwargs for k in ("pass_fds", "close_fds", "shell", "preexec_fn")):
        return None
    stream = tempfile.TemporaryFile()
    try:
        stream.truncate(SIZE)
        fd = stream.fileno()
        return stream, {**kwargs, "env": {**env, _FD: str(fd)}, "pass_fds": (fd,)}
    except Exception:
        stream.close()
        raise


def snapshot(board):
    if len(board) != SIZE or board[0] not in (1, 2):
        return None
    active, *pairs = _RECORD.unpack_from(board, 1 + (board[0] - 1) * _RECORD.size)
    return {"active": STAGES[active - 1] if active else None,
            "stages": {name: [n, ns // 1_000_000] for name, n, ns in zip(STAGES, pairs[::2], pairs[1::2], strict=True) if n}}


class Recorder:
    def __init__(self, board):
        self.board = board
        self.stack = []
        self.values = [0] * (2 * len(STAGES))
        self.previous = 0

    def _advance(self, now):
        if self.stack:
            self.values[2 * self.stack[-1] + 1] += now - self.previous
        self.previous = now

    def _publish(self):
        # Publish the other complete slot before flipping one byte. A killed writer
        # leaves its last committed snapshot intact; no exit handler is required.
        slot = int(self.board[0] == 1)
        _RECORD.pack_into(self.board, 1 + slot * _RECORD.size, 1 + self.stack[-1] if self.stack else 0, *self.values)
        self.board[0] = 1 + slot

    def enter(self, name, now):
        self._advance(now)
        i = STAGES.index(name)
        self.stack.append(i)
        self.values[2 * i] += 1
        self._publish()

    def leave(self, now):
        self._advance(now)
        self.stack.pop()
        self._publish()


# Identify only exact code objects belonging to normally imported modules.
_TARGETS = {
    "NativeETFDiscovery.observations": ("data.etf_research_cycles", "legacy_projection"),
    "PersonalDatasetView.observations": ("data.etf_personal_dataset", "projection"),
    "PersonalDatasetView.portfolio_projection": ("data.etf_personal_dataset", "named_projection"),
    "materialize_native_etf_cells": ("data.etf_research_builds", "daily_read"),
    "_read_member": ("data.etf_members", "member_read"),
    "permitted": ("data.etf_research_grants", "grant_permission"),
    "_read": ("data.etf_research_grants", "grant_record"),
    "_workspace": ("data.etf_research_grants", "grant_owner"),
    "_portfolio_owner": ("data.etf_research_grants", "grant_owner"),
    "_live_parent": ("data.etf_research_grants", "grant_parent"),
    "_require_named_source_rights": ("data.etf_personal_dataset", "source_rights"),
    "_check_origin": ("data.etf_personal_dataset", "source_origin"),
    "current_market_owner_and_lake": ("data.market_storage", "storage_owner"),
    "_withdrawals": ("data.etf_personal_dataset", "withdrawals"),
    "require_current_evidence": ("data.etf_evidence_refs", "expiry"),
    "check_member_targets": ("data.etf_members", "member_targets"),
    "_prepare": ("data.etf_portfolio", "input"),
    "NativeETFDiscovery.checkpoint": ("data.etf_research_cycles", "integrity"),
    "ETFResearchAccess.checkpoint": ("data.etf_research_builds", "integrity"),
    "PersonalDatasetView.checkpoint": ("data.etf_personal_dataset", "integrity"),
    "_verify_source": ("data.etf_personal_dataset", "integrity"),
    "PortfolioPanel.decision_inputs": ("data.etf_valuation", "history"),
    "inject_history": ("registry.runner", "history"),
    "ReplayChannel.exchange": ("registry.worker_protocol", "decision"),
    "_ledger": ("data.etf_portfolio", "ledger"),
    "save": ("data.etf_research_reports", "seal"),
    "restore": ("data.etf_research_reports", "readback"),
}


def reader_bucket(stage, parents, hint):
    """Entry into the actual reader, not a prediction from a preview alone."""
    if stage == "daily_read":
        if "legacy_projection" in parents:
            return "legacy_daily"
        return "named_daily" if "named_projection" in parents else "daily_unclassified"
    if "named_projection" in parents:
        if hint == "frozen_columns":
            return "named_frozen_columns"
        if hint == "member_file":
            return "named_member_file"
    return "member_unclassified"


def install():
    raw = os.environ.pop(_FD, None)
    if raw is None or os.environ.pop(FLAG, None) != "1":
        return
    fd = int(raw)
    info = os.fstat(fd)
    if fd < 3 or not stat.S_ISREG(info.st_mode) or info.st_size != SIZE or info.st_nlink != 0 or info.st_uid != os.getuid():
        return
    os.set_inheritable(fd, False)
    try:
        board = mmap.mmap(fd, SIZE)
    finally:
        os.close(fd)
    monitor = sys.monitoring
    tool = 3  # Never displace a registered tool.
    monitor.use_tool_id(tool, "synthetic ETF stage counts")
    hint = os.environ.pop("PRAJNA_TEST_ETF_LAYOUT", None)
    rec = Recorder(board)
    targets = {}
    owner = threading.get_ident()
    ledgers = 0
    good = True

    def start(code, _offset):
        nonlocal ledgers, good
        try:
            if code not in targets:
                key = _TARGETS.get(code.co_qualname)
                if key is None:
                    return monitor.DISABLE
                obj = sys.modules.get("prajna_core." + key[0])
                for part in code.co_qualname.split("."):
                    obj = vars(obj).get(part) if obj is not None else None
                if getattr(obj, "__code__", None) is not code:
                    return monitor.DISABLE
                targets[code] = key[1]
                monitor.set_local_events(tool, code, monitor.events.PY_RETURN)
            if good and threading.get_ident() == owner:
                stage = targets[code]
                if stage in ("member_read", "daily_read"):
                    stage = reader_bucket(stage, tuple(STAGES[i] for i in rec.stack), hint)
                if stage == "ledger":
                    # One ETF run has exactly three sequential ledger invocations.
                    stage = ("candidate", "monthly", "hold")[ledgers]
                    ledgers += 1
                rec.enter(stage, time.monotonic_ns())
        except Exception:
            good = False
            board[0] = 0

    def end(code, _offset, _unused):
        nonlocal good
        if good and code in targets and threading.get_ident() == owner:
            try:
                rec.leave(time.monotonic_ns())
            except Exception:
                good = False
                board[0] = 0

    monitor.register_callback(tool, monitor.events.PY_START, start)
    monitor.register_callback(tool, monitor.events.PY_RETURN, end)
    monitor.register_callback(tool, monitor.events.PY_UNWIND, end)
    monitor.set_events(tool, monitor.events.PY_START | monitor.events.PY_UNWIND)


def public(summary, seconds):
    """Rebuild allowlisted counts and disjoint durations; partial active time is not extrapolated."""
    if type(summary) is not dict or summary.keys() != {"active", "stages"} or type(seconds) is not int:
        return None
    active, rows = summary["active"], summary["stages"]
    if type(rows) is not dict or not rows or not rows.keys() <= set(STAGES):
        return None
    if active is not None and (type(active) is not str or active not in rows):
        return None
    if not all(type(v) is list and len(v) == 2 and all(type(x) is int for x in v)
               and 1 <= v[0] <= 10_000_000 and 0 <= v[1] for v in rows.values()):
        return None
    if sum(v[1] for v in rows.values()) > seconds * 1000 + 500:
        return None
    return {"active": active, "stages": {k: list(rows[k]) for k in STAGES if k in rows}}


COMMANDS = ("etf_run", "etf_resume", "etf_compare")


def accumulate(target, command, calls, wall_ms, rows):
    dest = target.setdefault(command, {"commands": 0, "wall_ms": 0, "stages": {}})
    dest["commands"] += calls
    dest["wall_ms"] += wall_ms
    for stage, (count, ms) in rows.items():
        pair = dest["stages"].setdefault(stage, [0, 0])
        pair[0] += count
        pair[1] += ms


def completed_rows(raw):
    """Validate a single item's aggregates before combining; never pass input JSON through."""
    if type(raw) is not dict or not raw.keys() <= set(COMMANDS):
        return {}
    safe = {}
    for cmd, group in raw.items():
        if type(group) is not dict or group.keys() != {"commands", "wall_ms", "stages"}:
            return {}
        n, ms, rows = group["commands"], group["wall_ms"], group["stages"]
        if (type(n) is not int or not 1 <= n <= 256 or type(ms) is not int or not 0 <= ms <= 1_800_000 * n
                or type(rows) is not dict or not rows or not rows.keys() <= set(STAGES)
                or not all(type(v) is list and len(v) == 2 and all(type(x) is int for x in v)
                           and 1 <= v[0] <= 10_000_000 * n and 0 <= v[1] for v in rows.values())
                or sum(v[1] for v in rows.values()) > ms):
            return {}
        accumulate(safe, cmd, n, ms, rows)
    return safe
