"""Fixture-only SDK result protocol over one inherited local socketpair.

Runs from an installed wheel in the test harness. It never resolves, opens
or connects any network socket, imports the real BaoStock SDK, or replaces
the native worker's collection, deadline/packing or progress logic.
"""

import json
import os
import socket
import sys
import time
from importlib.util import module_from_spec, spec_from_file_location
from types import SimpleNamespace


def main():
    fd, scenario = int(sys.argv[1]), sys.argv[2]
    # Pin the exact native worker used by the parent, whether the parent
    # runs from an installed wheel, an editable install, or a source checkout.
    spec = spec_from_file_location("shared_fixture_native_worker", sys.argv[3])
    worker = module_from_spec(spec)
    spec.loader.exec_module(worker)
    kernel_socket = socket.socket(fileno=fd)
    real_read = kernel_socket.recv

    def denied(*_args, **_kwargs):
        raise AssertionError("test worker must not create, resolve or connect a socket")

    socket.socket = denied
    socket.create_connection = denied
    socket.getaddrinfo = denied
    socket.gethostbyname = denied

    def sender(stream, value):
        stream.send(json.dumps(value, sort_keys=True).encode("ascii") + b"\n")

    def connect(deadline, *, governed=False):
        # This is fixture telemetry only; native progress travels on stderr.
        kernel_socket.sendall(json.dumps({"role": "clock", "deadline": deadline,
                                          "worker_monotonic": time.monotonic()}).encode("ascii") + b"\n")
        return kernel_socket

    class FixtureSDK:
        def __init__(self, request, stream):
            self.stream = stream
            self.deadline = request["deadline"]

        def rpc(self, role, **filters):
            sender(self.stream, {"role": role, **filters})
            def disconnected():
                return SimpleNamespace(error_code="10002004", error_msg="")

            if scenario == "login_broken" and role == "login":
                try:
                    self.stream.recv(1)
                except ConnectionError:
                    return disconnected()
                raise AssertionError("the login peer should close without responding")
            if scenario == "wire_overrun" and role == "query_trade_dates":
                try:
                    sender(self.stream, {"role": "unexpected_extra_query"})
                except Exception:
                    return disconnected()  # The real SDK catches exceptions inside its wire helper.
            if (scenario, role) in {
                ("swallowed_query_timeout", "query_trade_dates"), ("swallowed_logout_timeout", "logout"),
            }:
                def interrupted(_size):
                    raise TimeoutError("fixture socket receive timed out")

                try:
                    self.stream._socket_call(interrupted, 1)
                except TimeoutError:
                    return disconnected()
            if scenario == "timeout" and role == "query_trade_dates":
                # Observe a query start over the inherited socket, but deliberately
                # never provide a final response before the real parent deadline.
                time.sleep(max(.01, self.deadline - time.monotonic() + 2))
                real_read(1)
                raise AssertionError("native parent failed to stop the worker")
            line = bytearray()
            while not line.endswith(b"\n"):
                piece = self.stream.recv(1)
                if not piece:
                    raise AssertionError("fixture driver closed early")
                line.extend(piece)
            reply = json.loads(line)
            return SimpleNamespace(**{"method": role, "user_id": "anonymous", "error_msg": "",
                                   "cur_page_num": "1", **filters, **reply})

        def login(self):
            return self.rpc("login")

        def logout(self):
            return self.rpc("logout")

        def query_trade_dates(self, **filters):
            return self.rpc("query_trade_dates", **filters)

        def query_stock_basic(self, **filters):
            filters.setdefault("code", "")
            filters.setdefault("code_name", "")
            return self.rpc("query_stock_basic", **filters)

        def query_daily_history_k_AStock(self, **filters):
            return self.rpc("query_daily_history_k_AStock", **filters)

        def query_history_k_data_plus(self, **filters):
            return self.rpc("query_history_k_data_plus", **filters)

    worker._bootstrap = lambda: None
    worker._open_public = connect
    worker._restrict = lambda *_: None  # Native OS isolation is not claimed by this fixture.
    worker._provider = FixtureSDK
    with os.fdopen(os.dup(sys.stderr.fileno()), "wb", buffering=0) as progress:
        worker._main(sys.stdout.buffer, worker._Progress(progress))


if __name__ == "__main__":
    main()
