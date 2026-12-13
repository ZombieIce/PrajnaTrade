"""Bounded, private-pipe, operator-side transfer. No SDK imports here."""

import json
import socket
import subprocess
import sys
import sysconfig
import tempfile
import time
from hashlib import sha256
from pathlib import Path

from prajna_core.contracts.schema import canonical_json

_FAILURES = {
    "non_public_resolution",
    "rate_limit",
    "disconnected",
    "source_rejected",
    "isolation_unavailable",
    "invalid_page",
    "response_echo_mismatch",
    "columns_changed",
    "invalid_calendar",
    "no_open_session",
    "worker_failure",
    "sdk_pin_required",
    "response_too_large",
}


def _profile(libraries):
    # Only the installed runtime, OS libraries and the preconnected stream.
    # No market store, strategy paths, child execution or filesystem writes.
    rules = [
        "(version 1)",
        "(deny default)",
        "(deny network*)",
        "(allow system-info)",
        "(allow sysctl-read)",
        '(allow file-read* (literal "/dev/urandom") (literal "/dev/random"))',
    ]
    for path in sorted(libraries):
        rules.append(f"(allow file-read* (subpath {json.dumps(str(path))}))")
    for parent in sorted({p for path in libraries for p in path.parents}):
        rules.append(f"(allow file-read-metadata (literal {json.dumps(str(parent))}))")
    return "".join(rules)


def _launch(request, pass_fds=()):
    worker = Path(__file__).with_name("_baostock_worker.py").resolve(strict=True)
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", str(worker)],
        input=canonical_json(request).encode("ascii"),
        cwd="/",
        close_fds=True,
        pass_fds=pass_fds,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=35,
        check=False,
        env={"TZ": "UTC", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
    )


def _probe(request):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        with socket.create_connection(listener.getsockname(), timeout=2) as stream:
            peer, _ = listener.accept()
            with peer:
                peer.settimeout(2)
                peer.sendall(b"?")
                result = _launch({**request, "probe": stream.fileno()}, (stream.fileno(),))
                if (
                    result.returncode
                    or result.stdout not in {b"pinned_stream", b"not_installed"}
                    or peer.recv(1) != b"!"
                ):
                    raise ValueError("Source isolation unavailable")
    return {
        "sdk_probe": result.stdout.decode("ascii"),
        "scope": "source_isolation",
        "data_kind": "synthetic",
        "status": "completed",
        "requests": 0,
        "isolation": {
            "already_connected_stream": "verified",
            "read_private": "denied",
            "connect": "denied",
            "listen": "denied",
        },
    }


def _attempt(request):
    try:
        result = _launch(request)
    except subprocess.TimeoutExpired:
        return "timeout", None, None
    header, separator, raw = result.stdout.partition(b"\n")
    if result.returncode or not separator or len(header) > 512 or len(raw) > 32 * 1024 * 1024:
        raise ValueError("Acquisition worker did not complete")
    response = json.loads(header)
    if not isinstance(response, dict):
        raise ValueError("Invalid acquisition response")
    count = response.get("requests")
    if type(count) is not int or not 0 <= count <= 33:
        raise ValueError("Invalid source request count")
    if response.get("error") in _FAILURES and not raw:
        return response["error"], None, count
    if not raw or response != {
        "size": len(raw),
        "sha256": sha256(raw).hexdigest(),
        "plan_id": request["plan_id"],
        "requests": count,
    }:
        raise ValueError("Acquisition transfer integrity mismatch")
    return None, raw, count


def collect_sdk(roots, report, *, probe=False):
    libraries = {Path("/System/Library"), Path("/usr/lib")}
    libraries.update(
        Path(sysconfig.get_path(k)).resolve()
        for k in ("stdlib", "platstdlib", "purelib", "platlib")
    )
    for private in (
        roots.data,
        roots.strategies,
        roots.state_path.parent,
        roots.root / "PrajnaUniverse",
    ):
        if any(
            private.resolve().is_relative_to(p) or p.is_relative_to(private.resolve())
            for p in libraries
        ):
            raise ValueError("Interpreter libraries cannot overlap private roots")
    with tempfile.TemporaryDirectory(prefix="daily-source-") as directory:
        canary = Path(directory) / "protected"
        canary.write_text("isolation probe")
        request = {
            "site": str(Path(sysconfig.get_path("purelib")).resolve()),
            "profile": _profile(libraries),
            "canary": str(canary),
            "plan": report["plan"],
            "plan_id": report["plan_id"],
        }
        if probe:
            return _probe(request)
        for attempt in (1, 2):
            report["attempts"] = attempt
            error, raw, count = _attempt(request)
            previous = report["requests"]
            report["requests"] = (
                previous + count if previous is not None and count is not None else None
            )
            if not error:
                return raw
            if error not in {"disconnected", "timeout"} or attempt == 2:
                report.update(status="paused" if error == "rate_limit" else "partial", reason=error)
                return None
            time.sleep(1)
