"""Exercise the optional pinned SDK's real exception swallowing with no network."""

import io
import json
import socket
import subprocess
import sys
import zlib

import pytest
from test_v2_shared_source_budget import fixture_source, lake_files, scoped_options

from prajna_core.adapters import baostock_collector as collector
from prajna_core.adapters import baostock_worker as worker
from prajna_core.adapters.baostock_daily import COLUMNS
from prajna_core.contracts.acquisition_budget import SharedAcquisitionBudget
from prajna_core.data.acquisition import acquire_daily
from prajna_core.workspace.roots import resolve_workspace


class MockWire:
    """One local in-memory connection; only invented SDK frames are returned."""

    def __init__(self, protocol, headers, context, fault):
        self.protocol, self.headers, self.context = protocol, headers, context
        self.fault = fault
        self.exchanges = []
        self._received = 0
        self._remaining = b""

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def close(self):
        pass

    def settimeout(self, seconds):
        assert seconds > 0

    def sendall(self, payload):
        separator = self.protocol.MESSAGE_SPLIT
        fields = payload.decode("ascii")[self.protocol.MESSAGE_HEADER_LENGTH:].split(separator)
        self.exchanges.append((fields[0], fields[2:-1]))

    def _frame(self, name, *values):
        protocol = self.protocol
        message_type = getattr(protocol, f"MESSAGE_TYPE_{name}_RESPONSE")
        body = protocol.MESSAGE_SPLIT.join(values).encode("ascii")
        if message_type in protocol.COMPRESSED_MESSAGE_TYPE_TUPLE:
            body = zlib.compress(body)
        else:
            body += protocol.MESSAGE_SPLIT.encode()
        header = self.headers.to_message_header(message_type, len(body)).encode("ascii")
        return header + body + b"<![CDATA[]]>\n"

    @staticmethod
    def _rows(*values):
        return json.dumps({"record": values}, separators=(",", ":"))

    def recv(self, size):
        method, args = self.exchanges[-1]
        stage = method
        if method == "query_stock_basic" and args[0] == "2":
            stage = "continuation"
        if stage == self.fault:
            raise TimeoutError("invented local read exceeded its timeout")
        if self.fault == "extra_send" and method == "query_trade_dates":
            self.context.default_socket.send(b"unapproved extra frame")
            raise AssertionError("extra SDK send was not refused")
        standard = ("0", "", method, "anonymous")
        if stage == "logout" and self.fault == "logout_policy":
            return self._frame("LOGOUT", "10001011", "")
        if stage == "login" and self.fault == "login_policy":
            return self._frame("LOGIN", "10001011", "")
        if stage in ("login", "logout"):
            return self._frame(stage.upper(), *standard)
        if stage == "query_trade_dates":
            left, right = args[2:]
            return self._frame("QUERYTRADEDATES", *standard, "1", "2000", self._rows([left, "1"], [right, "1"]),
                               left, right, COLUMNS["calendar"])
        if stage == "query_stock_basic":
            # A full directory page is larger than a socket recv. This
            # fixture emits it in real SDK-sized reads below.
            item = ["sh.600083", "Invented", "2010-01-05", "", "1", "1"]
            length = 2000 if self.fault == "continuation" else 1
            payload = self._frame("QUERYSTOCKBASIC", *standard, "1", "2000", self._rows(*([item] * length)),
                                  "", "", COLUMNS["directory"])
        else:
            assert stage == "query_daily_history_k_AStock"
            row = [args[-1], "sh.600083", "10", "11", "8", "9", "9", "100", "950", "3", "0.25",
                   "1", "", "", "", "", "", "0"]
            payload = self._frame("GETKDaily_D_AStock", *standard, self._rows(row), COLUMNS["stock"])
        if self._received != len(self.exchanges):
            self._remaining = payload
            self._received = len(self.exchanges)
        block, self._remaining = self._remaining[:size], self._remaining[size:]
        return block


@pytest.mark.parametrize("fault, expected, queries, last", [
    ("login", "socket_timeout", 0, "login"),
    ("query_trade_dates", "socket_timeout", 1, "query_trade_dates"),
    ("query_stock_basic", "socket_timeout", 2, "query_stock_basic"),
    ("continuation", "socket_timeout", 3, "query_stock_basic"),
    ("query_daily_history_k_AStock", "socket_timeout", 3, "query_daily_history_k_AStock"),
    ("logout", "socket_timeout", 4, "logout"),
    ("deadline_at_receive", "timeout", 1, "query_trade_dates"),
    ("extra_send", "source_query_bound", 1, "query_trade_dates"),
    ("login_policy", "source_policy_stop", 0, "login"),
    ("logout_policy", "source_policy_stop", 4, "logout"),
    (None, None, 4, "logout"),
])
def test_pinned_sdk_actual_operations_use_governed_transport_without_network(monkeypatch, tmp_path,
                                                                              fault, expected, queries, last):
    # A separate installed [source] run is mandatory for release evidence;
    # the standard no-SDK test extra exercises the same paths using fixture workers.
    pytest.importorskip("baostock")
    from baostock.common import contants, context
    from baostock.data import messageheader
    from baostock.util import socketutil

    def deny(*_args, **_kwargs):
        raise AssertionError("unexpected local or external socket creation/resolution")

    fixture_source(monkeypatch)
    roots = resolve_workspace(tmp_path)
    stock, etf = scoped_options(roots, "stock"), scoped_options(roots, "etf")
    launches = []
    budget = SharedAcquisitionBudget(31, 18)
    outputs = []

    def launch(request):
        assert not launches, "governed source unexpectedly attempted a retry or sibling"
        wire = MockWire(contants, messageheader, context, fault)
        launches.append(wire)
        output, progress = io.BytesIO(), io.BytesIO()
        check_remaining = worker._io_timeout

        def sdk_receive_deadline(deadline, *, limit=5):
            if fault == "deadline_at_receive" and wire.exchanges and wire.exchanges[-1][0] == "query_trade_dates":
                raise worker._Blocked("timeout")
            return check_remaining(deadline, limit=limit)

        with monkeypatch.context() as bound:
            bound.setattr(worker, "_bootstrap", lambda: None)
            bound.setattr(worker, "_open_public", lambda _deadline, *, governed: wire)
            bound.setattr(worker, "_restrict", lambda *_: None)
            bound.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
            bound.setattr(sys, "path", list(sys.path))
            bound.setattr(context, "default_socket", None, raising=False)
            del context.default_socket
            bound.setattr(context, "user_id", "", raising=False)
            bound.setattr(socketutil.SocketUtil, "connect", socketutil.SocketUtil.connect)
            bound.setattr(worker, "_io_timeout", sdk_receive_deadline)
            worker._main(output, worker._Progress(progress))
        outputs.append(output.getvalue())
        return subprocess.CompletedProcess([], 0, outputs[-1], progress.getvalue())

    for name in ("socket", "create_connection", "gethostbyname", "getaddrinfo"):
        monkeypatch.setattr(socket, name, deny)
    monkeypatch.setattr(collector, "_launch", launch)

    result = acquire_daily(roots, stock, shared_budget=budget)
    assert launches[0].exchanges[-1][0] == last
    assert result["requests"] == queries and result["attempts"] == 1
    header, raw = outputs[0].split(b"\n", 1)
    assert result["data_kind"] == "synthetic"
    assert not result["formal_validation_eligible"]
    if expected is None:
        assert "error" not in json.loads(header) and raw and result["status"] == "recorded"
        assert result["source_assurance"] == "synthetic_capture"
        assert budget.stop_reason is None
        return
    assert json.loads(header) == {"requests": queries, "error": expected} and not raw
    assert result["reason"] == expected and budget.stop_reason == expected
    sibling = acquire_daily(roots, etf, shared_budget=budget)
    assert sibling["reason"] == expected and sibling["attempts"] == sibling["requests"] == 0
    assert budget.reserved_queries == 19 and len(launches) == 1
    assert "version_id" not in result and not lake_files(roots.data)
