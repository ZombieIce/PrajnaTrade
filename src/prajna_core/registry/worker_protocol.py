"""Bounded, synchronous JSON frames between the orchestrator and one isolated replay."""

import ctypes
import json
import os
import selectors
from dataclasses import asdict
from time import monotonic


class PluginExecutionError(ValueError):
    """A fixed-code failure without plugin logs or private exception details."""


class WorkerLimitExceeded(PluginExecutionError):
    """Only an orchestrator measurement, never a plugin supplied diagnostic."""

    def __init__(self, stage, resource, limit, used):
        self.detail = {"stage": stage, "resource": resource, "limit": limit, "used": used}
        super().__init__(f"worker_limit: {stage} {resource} limit={limit} used={used}; "
                         "reduce workload or revise the operator budget and replay from the start")


class _ProcessUsage:
    """Darwin PROC_PIDTASKINFO, sampled by the trusted host, not by plugin code."""

    def __init__(self, pid):
        self.pid = pid
        # <sys/proc_info.h>: six uint64_t fields then twelve int32_t fields.
        self.info = (ctypes.c_uint64 * 12)()
        self.lib = ctypes.CDLL("/usr/lib/libproc.dylib")
        ratio = (ctypes.c_uint32 * 2)()
        if ctypes.CDLL(None).mach_timebase_info(ratio) or not ratio[1]:
            raise PluginExecutionError("worker_accounting_unavailable")
        self.seconds_per_tick = ratio[0] / ratio[1] / 1e9

    def sample(self):
        size = ctypes.sizeof(self.info)
        if self.lib.proc_pidinfo(self.pid, 4, 0, self.info, size) != size:
            raise PluginExecutionError("worker_accounting_unavailable")
        _, resident, user_ticks, system_ticks = self.info[:4]
        return resident, (user_ticks + system_ticks) * self.seconds_per_tick


class ReplayChannel:
    """No queued dates: read a complete result before accepting the next session."""

    def __init__(self, process, limits, started):
        self.process = process
        self.limits = limits
        self.started = started
        self.stats = {"limits": asdict(limits), "starts": 1, "decisions": 0, "init_seconds": 0.0,
                      "decision_seconds": 0.0, "max_day_seconds": 0.0}
        self.usage = _ProcessUsage(process.pid)
        self.stats.update(peak_sampled_rss_bytes=0, cpu_seconds=0.0)
        self.group_sizes = {}
        self.cpu_start = 0.0
        self.day = None
        self.day_seconds = 0.0
        os.set_blocking(process.stdin.fileno(), False)
        os.set_blocking(process.stdout.fileno(), False)

    def check_total(self):
        used = monotonic() - self.started
        if used >= self.limits.total_seconds:
            raise WorkerLimitExceeded("replay", "total_seconds", self.limits.total_seconds, used)

    @property
    def stage(self):
        return "initialization" if self.day is None else "decision"

    def check_usage(self):
        self.check_total()
        rss, cpu = self.usage.sample()
        self.stats["peak_sampled_rss_bytes"] = max(rss, self.stats["peak_sampled_rss_bytes"])
        self.stats["cpu_seconds"] = cpu
        if rss > self.limits.memory_bytes:
            raise WorkerLimitExceeded(self.stage, "memory_bytes", self.limits.memory_bytes, rss)
        field = "init_cpu_seconds" if self.day is None else "cpu_seconds"
        limit = getattr(self.limits, field)
        if cpu - self.cpu_start > limit:
            raise WorkerLimitExceeded(self.stage, field, limit, cpu - self.cpu_start)

    def check_state(self, state, *, group=None):
        size = len(json.dumps(state, allow_nan=False, separators=(",", ":")).encode())
        if group is not None:
            # Keep just serialized sizes (including key and colon); a skipped
            # group retains its previous state, never another group's inputs.
            self.group_sizes[group] = len(json.dumps(group).encode()) + 1 + size
            size = 2 + sum(self.group_sizes.values()) + len(self.group_sizes) - 1
        if size > self.limits.state_bytes:
            raise WorkerLimitExceeded("decision", "state_bytes", self.limits.state_bytes, size)

    def _remaining(self, deadline):
        self.check_usage()
        remaining = deadline - monotonic()
        if remaining <= 0:
            stage, field = ("initialization", "init_seconds") if self.day is None else ("decision", "wall_seconds")
            limit = getattr(self.limits, field)
            raise WorkerLimitExceeded(stage, field, limit, limit - remaining)
        return min(remaining, self.started + self.limits.total_seconds - monotonic())

    def exchange(self, request, *, day=None):
        start = monotonic()
        if day != self.day:
            self.check_usage()
            self.cpu_start = self.stats["cpu_seconds"]
            self.day, self.day_seconds = day, 0.0
        deadline = (self.started + self.limits.init_seconds if day is None else
                    start + self.limits.wall_seconds - self.day_seconds)
        wire = json.dumps(request, separators=(",", ":"), allow_nan=False).encode()
        if len(wire) > self.limits.input_bytes:
            raise WorkerLimitExceeded("initialization" if day is None else "decision", "input_bytes",
                                      self.limits.input_bytes, len(wire))
        try:
            raw = self._transfer(memoryview(wire + b"\n"), deadline)
            result = json.loads(raw)
        except (ValueError, RecursionError, OSError) as exc:
            if isinstance(exc, PluginExecutionError):
                raise
            raise PluginExecutionError("invalid_worker_response") from None
        if not isinstance(result, dict):
            raise PluginExecutionError("invalid_worker_response")
        # A failing bootstrap exits immediately; it may be gone by the time
        # the parent reads its final status. Only successful frames advance.
        if result.get("status") not in ("ready", "ok"):
            return result
        self._remaining(deadline)
        if day is None:
            self.stats["init_seconds"] = monotonic() - self.started
        else:
            elapsed = monotonic() - start
            self.day_seconds += elapsed
            self.stats["decisions"] += 1
            self.stats["decision_seconds"] += elapsed
            self.stats["max_day_seconds"] = max(self.day_seconds, self.stats["max_day_seconds"])
        return result

    def _transfer(self, pending, deadline):
        raw = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            selector.register(self.process.stdin, selectors.EVENT_WRITE)
            while True:
                remaining = self._remaining(deadline)
                for key, mask in selector.select(min(remaining, .02)):
                    if mask == selectors.EVENT_WRITE:
                        pending = pending[os.write(key.fd, pending):]
                        if not pending:
                            selector.unregister(key.fd)
                        continue
                    chunk = os.read(key.fd, 65536)
                    if not chunk or pending:
                        raise PluginExecutionError("plugin_worker_failed")
                    raw.extend(chunk)
                    if len(raw) > self.limits.output_bytes + 1:
                        raise WorkerLimitExceeded("initialization" if self.day is None else "decision",
                                                  "output_bytes", self.limits.output_bytes, len(raw) - 1)
                    if b"\n" in chunk:
                        if not raw.endswith(b"\n"):
                            raise PluginExecutionError("invalid_worker_response")
                        return raw
