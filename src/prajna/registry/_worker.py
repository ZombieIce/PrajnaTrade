"""Trusted subprocess bootstrap. No package code runs before sandbox preflight."""

import ctypes
import errno
import importlib
import json
import random
import resource
import socket
import subprocess
import sys


def emit(value):
    sys.stdout.write(json.dumps(value, allow_nan=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def denied(operation):
    try:
        operation()
    except OSError as error:
        return error.errno in (errno.EPERM, errno.EACCES)
    return False


def install_sandbox(request):
    library = ctypes.CDLL(request["sandbox_library"])
    sandbox_init = library.sandbox_init
    sandbox_init.argtypes = [ctypes.c_char_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_char_p)]
    sandbox_init.restype = ctypes.c_int
    error = ctypes.c_char_p()
    if sandbox_init(request["profile"].encode(), 0, ctypes.byref(error)) != 0:
        return False

    def read():
        with open(request["canary"], "rb") as stream:
            stream.read(1)

    def write():
        with open(request["canary"], "wb"):
            pass

    def network():
        with socket.socket() as connection:
            connection.connect(("127.0.0.1", 9))

    def spawn():
        child = subprocess.Popen(["/usr/bin/true"])
        child.wait(timeout=1)

    return all(denied(probe) for probe in (read, write, network, spawn))


def set_limit(kind, value):
    _, hard = resource.getrlimit(kind)
    maximum = value if hard == resource.RLIM_INFINITY else min(value, hard)
    resource.setrlimit(kind, (maximum, maximum))


def main():
    request = json.loads(sys.stdin.buffer.readline())
    sys.dont_write_bytecode = True
    sys.path.insert(0, request["runtime"])
    # Load the platform timezone before denying host file access. No strategy is on sys.path.
    from prajna.contracts import DecisionContext, decide_json
    from prajna.contracts.schema import digest, frozen_object
    from prajna.market import pit  # noqa: F401

    try:
        set_limit(resource.RLIMIT_CPU, request["cpu_seconds"])
        set_limit(resource.RLIMIT_FSIZE, request["output_bytes"])
        set_limit(resource.RLIMIT_CORE, 0)
        set_limit(resource.RLIMIT_NOFILE, 64)
        isolated = install_sandbox(request)
    except (OSError, ValueError, AttributeError):
        isolated = False
    if not isolated:
        emit({"status": "isolation_unavailable"})
        # Keep PID accounting available until the host observes the refusal.
        sys.stdin.buffer.read(1)
        return
    try:
        random.seed(0)
        emit({"status": "ready"})
        if json.loads(sys.stdin.buffer.readline()) != {"operation": "load"}:
            return
        if request["compute"] is not None:
            # A plain library path never evaluates startup hooks.
            sys.path.append(request["compute"])
        sys.path.insert(0, request["bundle"])
        module = importlib.import_module(request["module"])
        canonical = json.dumps(request["parameters"], sort_keys=True, allow_nan=False)
        normalize = getattr(module, "normalize_plugin_parameters", None)
        parameters = json.loads(canonical)
        if normalize is not None:
            parameters = normalize(parameters)
        if digest(frozen_object(parameters, "parameters")) != digest(
            frozen_object(json.loads(canonical), "parameters")
        ):
            emit({"status": "plugin_failed"})
            return
        decide = getattr(module, request["attribute"])
        emit({"status": "ok", "parameters": parameters})
        for frame in sys.stdin.buffer:
            item = json.loads(frame)
            intent, state = decide_json(
                decide, DecisionContext(**item["context"]), item["state"], json.loads(canonical),
            )
            emit({"status": "ok", "intent": intent, "state": state})
    except BaseException:
        # Never transport strategy exceptions or log text across the trust boundary.
        emit({"status": "plugin_failed"})


if __name__ == "__main__":
    main()
