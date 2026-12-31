"""Run a fixed built-in strategy on visible closes in an isolated process."""

import ctypes
import json
import subprocess
import sys
from contextlib import contextmanager
from ctypes.util import find_library

from prajna.factor import STRATEGIES, fixed_scores, rank_returns, select
from prajna.features.comparison import _fixed


def _isolate():
    library = find_library("sandbox") if sys.platform == "darwin" else None
    if not library:
        raise RuntimeError("macOS sandbox unavailable")
    install = ctypes.CDLL(library).sandbox_init
    install.argtypes = [ctypes.c_char_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_char_p)]
    install.restype = ctypes.c_int
    error = ctypes.c_char_p()
    if install(b"(version 1)(deny default)(deny network*)(deny file-read*)(deny file-write*)",
               0, ctypes.byref(error)):
        raise RuntimeError("macOS sandbox refused")


_TIMEOUT = 10


@contextmanager
def session():
    """Keep one sandbox for serial calls. Bound both pipe writes and reads."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Lock

    lock = Lock()
    with ThreadPoolExecutor(max_workers=1) as io, subprocess.Popen(
        [sys.executable, "-I", "-B", "-m", "prajna.worker"],
        cwd="/", env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    ) as child:
        def exchange(payload):
            child.stdin.write(payload)
            child.stdin.flush()
            return child.stdout.readline()

        def request(closes, period=20, strategy="momentum", *, factor=None, sessions=None, panels=None):
            if strategy not in STRATEGIES:
                raise ValueError("Unknown strategy")
            if factor is None:
                if sessions is not None or panels is not None:
                    raise ValueError("Unexpected factor inputs")
                message = [closes, period, strategy]
            else:
                plan = _fixed(factor)
                if (plan.fields != {"close"} or not sessions or not panels or any(
                        p.keys() != {"fields", "available_at"} or any(
                            col.keys() != plan.fields or len(col["close"]) != len(sessions) for col in p.values())
                        for p in panels.values())):
                    raise ValueError("Expected only the authorized stock close prefix")
                message = dict(spec=factor, sessions=sessions, panels=panels)
            payload = json.dumps(message, allow_nan=False).encode() + b"\n"
            with lock:
                if child.poll() is not None:
                    raise RuntimeError("Isolated strategy exited")
                try:
                    reply = io.submit(exchange, payload).result(timeout=_TIMEOUT)
                    if not reply.endswith(b"\n"):
                        raise RuntimeError("Isolated strategy failed")
                    scores, target = json.loads(reply)
                    return scores, target
                except BaseException as exc:
                    child.kill()
                    child.wait()
                    if isinstance(exc, TimeoutError):
                        raise subprocess.TimeoutExpired(child.args, _TIMEOUT) from exc
                    if isinstance(exc, (OSError, ValueError)):
                        raise RuntimeError("Isolated strategy failed") from exc
                    raise

        try:
            yield request
            if child.poll() is None:
                child.stdin.close()
                if child.wait(timeout=_TIMEOUT):
                    raise RuntimeError("Isolated strategy failed")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def decide(
    closes: dict[str, list[float]], period: int = 20, strategy: str = "momentum",
    *, factor=None, sessions=None, panels=None,
) -> tuple[dict[str, float], str]:
    if strategy not in STRATEGIES:
        raise ValueError("Unknown strategy")
    with session() as request:
        return request(closes, period, strategy, factor=factor, sessions=sessions, panels=panels)


if __name__ == "__main__":
    _isolate()
    for line in sys.stdin:
        message = json.loads(line)
        scores = fixed_scores(**message) if isinstance(message, dict) else rank_returns(*message)
        print(json.dumps([scores, select(scores)], allow_nan=False), flush=True)
