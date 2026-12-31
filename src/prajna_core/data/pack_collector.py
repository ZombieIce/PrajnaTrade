"""Read only content-pinned snapshots from an explicitly enabled, separate local collector."""

import socket
import time
from contextlib import closing, suppress
from http.client import HTTPConnection, HTTPException, RemoteDisconnected
from threading import Timer

from prajna_core.data.market_versions import PackRejected


def _request(port, timeout, entry):
    with closing(HTTPConnection("127.0.0.1", port, timeout=timeout)) as conn:
        conn.connect()
        sock = conn.sock

        # A socket timeout alone is an idle limit: a slow stream can keep it alive indefinitely.
        def expire():
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

        deadline = Timer(timeout, expire)
        deadline.start()
        try:
            conn.request(
                "GET", f"/{entry['source']}/{entry['sha256']}", headers={"Connection": "close"}
            )
            with conn.getresponse() as response:
                status = response.status
                if status != 200:
                    return status, None
                if (
                    response.getheader("Content-Length") != str(entry["bytes"])
                    or response.getheader("Content-Encoding")
                    or response.getheader("Transfer-Encoding")
                ):
                    raise PackRejected("Unexpected collector framing")
                return status, response.read()
        finally:
            deadline.cancel()


def collect(port, timeout, entry, paused, attempt):
    """No redirects, proxies, authentication, arbitrary host, shell or collector imports."""
    source = entry["source"]
    if not port:
        attempt.update(status="paused", reason="collector_disabled")
        return None
    return bounded_request(lambda: _request(port, timeout, entry), source, timeout, paused, attempt)


def bounded_request(request, source, timeout, paused, attempt):
    """One source per attempt. Explicitly resume after rate limiting."""
    if source in paused:
        attempt.update(status="paused", reason="source_paused")
        return None
    delays = []
    attempt["backoff_seconds"] = delays
    for delay in (0.1, 0.2, None):
        started = time.monotonic()
        try:
            status, raw = request()
            if status == 200:
                return raw
            if status == 429:
                paused.add(source)
                attempt.update(status="paused", reason="rate_limited")
                return None
            if status not in (408, 500, 502, 503, 504):
                raise PackRejected(f"Unexpected collector status {status}")
            failure = f"http_{status}"
        except PermissionError:
            raise
        except (OSError, RemoteDisconnected) as exc:
            elapsed = time.monotonic() - started
            failure = (
                "timeout" if isinstance(exc, TimeoutError) or elapsed >= timeout else "disconnected"
            )
        except HTTPException as error:
            raise PackRejected("Malformed collector response") from error
        if delay is None:
            attempt.update(status="unavailable", reason=failure)
            return None
        delays.append(delay)
        time.sleep(delay)
