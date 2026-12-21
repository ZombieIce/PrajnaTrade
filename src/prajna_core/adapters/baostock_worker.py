"""One anonymous SDK session. Launched directly with -I -S -B, not imported by readers."""

import ctypes
import errno
import ipaddress
import json
import os
import socket
import sys
import time
from datetime import date, timedelta
from functools import partial
from hashlib import sha256
from pathlib import Path

_ENDPOINT = ("public-api.baostock.com", 10030)
_PY_TREE = "0d4165e1bb0234dfba477be925db107186f6620dbf5c2688c5f307b684e5ca08"
_QUERY_PAUSE = 0.2
_POLICY_STOPS = {"rate_limit", "source_policy_stop"}
_TRANSPORT_STOPS = {"socket_timeout", "timeout", "source_query_bound", "response_too_large"}
_BROKEN_STREAM = (BrokenPipeError, ConnectionAbortedError, ConnectionResetError)
_DIAGNOSTIC_SDK_CODES = frozenset({"429", "10001005", "10001011", "10002004", "10002008", "10004001", "10004016"})


class _Progress:
    # The retained stderr descriptor only carries these bounded ASCII
    # frames. Ordinary Python and native SDK output uses /dev/null.
    def __init__(self, stream):
        self.stream = stream
        self.remaining = 4096

    def emit(self, role, page, queries_started):
        frame = f"prajna-acquire-progress-v1 {role} {page} {queries_started}\n".encode("ascii")
        if len(frame) > self.remaining:
            return
        self.remaining -= len(frame)
        try:
            self.stream.write(frame)
        except OSError:
            self.remaining = 0


class _Blocked(Exception):
    def __init__(self, reason, *, broken_stream=False, sdk_role=None, sdk_code=None):
        super().__init__(reason)
        self.broken_stream = broken_stream
        self.sdk_role = sdk_role
        self.sdk_code = sdk_code


def _bootstrap():
    if sys.platform != "darwin":
        raise _Blocked("isolation_unavailable")
    lib = ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
    if lib.sandbox_check(os.getpid(), None, 0) != 0:
        raise _Blocked("isolation_unavailable")
    return lib


def _io_timeout(deadline, *, limit=5):
    if deadline is None:
        return limit
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _Blocked("timeout")
    return min(limit, remaining)


def _open_public(deadline, *, governed=False):
    # Trusted stdlib bootstrap, before any SDK import. No payload until
    # sandbox_init succeeds; no destination, DNS answer or FD from the CLI.
    try:
        _io_timeout(deadline)
        address = ipaddress.IPv4Address(socket.gethostbyname(_ENDPOINT[0]))
        if not address.is_global or address.is_multicast:
            raise _Blocked("non_public_resolution")
        target = str(address), _ENDPOINT[1]
        try:
            stream = socket.create_connection(target, timeout=_io_timeout(deadline))
        except TimeoutError:
            if governed:
                raise _Blocked("socket_timeout") from None
            raise
        if stream.getpeername() != target:
            stream.close()
            raise _Blocked("source_rejected")
        return stream
    except OSError:
        raise _Blocked("disconnected") from None


def _restrict(request, lib):
    profile = request["profile"]
    install = lib.sandbox_init
    install.argtypes = [ctypes.c_char_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_char_p)]
    install.restype = ctypes.c_int
    if install(profile.encode(), 0, ctypes.byref(ctypes.c_char_p())):
        raise _Blocked("isolation_unavailable")
    try:
        Path(request["canary"]).read_bytes()
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EPERM):
            raise _Blocked("isolation_unavailable") from None
    else:
        raise _Blocked("isolation_unavailable")


def _probe(request, lib):
    # Local stream only. Exercise the same SDK socket hook if installed; no login.
    with socket.socket(fileno=request["probe"]) as stream:
        peer = stream.getpeername()
        _restrict(request, lib)
        transport = SingleStream(stream)
        sdk = b"not_installed"
        if (Path(request["site"]) / "baostock").exists():
            _provider(request, transport)
            from baostock.common import context
            from baostock.util import socketutil

            socketutil.SocketUtil().connect("0")
            transport = context.default_socket
            sdk = b"pinned_stream"
        if transport.recv(1) != b"?":
            raise _Blocked("isolation_unavailable")
        transport.send(b"!")
        for operation in ("connect", "listen"):
            try:
                with socket.socket() as other:
                    other.settimeout(1)
                    if operation == "connect":
                        other.connect(peer)
                    else:
                        other.bind(("127.0.0.1", 0))
                        other.listen()
            except PermissionError:
                continue
            raise _Blocked("isolation_unavailable")
        return sdk


class SingleStream:
    """The SDK transport never creates or reconnects a socket, even on EOF."""

    def __init__(self, stream, deadline=None, *, io_limit=30, governed=False):
        self.stream = stream
        self.deadline = deadline
        self.io_limit = io_limit
        self.remaining = 32 * 1024 * 1024
        self.exchanges = 0
        self.failure = None
        self._governed = governed
        self._send_permitted = False

    def authorize_send(self):
        """Allow at most one wire exchange for the next SDK operation."""
        self._send_permitted = True
        self.failure = None

    def verify_exchange(self, result):
        """Recover hard failures the pinned SDK catches inside send_msg."""
        self._send_permitted = False
        if result is not None and (reason := _status_reason(result)) in _POLICY_STOPS:
            raise _Blocked(reason)
        if self.failure in _TRANSPORT_STOPS:
            raise _Blocked(self.failure)

    def _limit_stop(self, reason):
        if self._governed:
            self.failure = reason
        raise _Blocked(reason)

    def _socket_call(self, operation, argument):
        # A coordinated ETF attempt keeps its native socket limit.
        if self.deadline is not None:
            try:
                self.stream.settimeout(_io_timeout(self.deadline, limit=self.io_limit))
            except _Blocked as error:
                self._limit_stop(str(error))
        try:
            return operation(argument)
        except TimeoutError:
            self.failure = "socket_timeout"
            raise
        except _BROKEN_STREAM:
            self.failure = "disconnected"
            raise

    def send(self, data):
        if self._governed and not self._send_permitted:
            self._limit_stop("source_query_bound")
        self._send_permitted = False
        # One SDK send_msg exchange. A previous exchange's or logout's
        # result must never be used as evidence for a different call.
        self.exchanges += 1
        self.failure = None
        self._socket_call(self.stream.sendall, data)
        return len(data)

    def recv(self, size):
        block = self._socket_call(self.stream.recv, size)
        if not block:
            self.failure = "disconnected"
            raise ConnectionError("early EOF")
        self.remaining -= len(block)
        if self.remaining < 0:
            self._limit_stop("response_too_large")
        return block

    def close(self):
        self.stream.close()


def _provider(request, transport):
    site = Path(request["site"])
    base = site / "baostock"
    identity = sha256()
    for path in sorted(base.rglob("*.py")):
        identity.update(
            str(path.relative_to(base)).encode() + b"\0" + sha256(path.read_bytes()).digest()
        )
    if identity.hexdigest() != _PY_TREE:
        raise _Blocked("sdk_pin_required")
    sys.path.append(str(site))
    import baostock as bs
    from baostock.common import contants as constants

    if (
        bs.__version__ != "00.9.40"
        or Path(bs.__file__) != base / "__init__.py"
        or (constants.BAOSTOCK_SERVER_IP, constants.BAOSTOCK_SERVER_PORT) != _ENDPOINT
    ):
        raise _Blocked("sdk_pin_required")
    from baostock.common import context
    from baostock.util import socketutil

    def attach(_client, api_key):
        if api_key != "0" or hasattr(context, "default_socket"):
            raise _Blocked("source_rejected")
        context.default_socket = transport

    # Public 0.9.4 login still constructs and verifies the anonymous protocol.
    # Its connect hook accepts only our one existing socket, never a URL.
    socketutil.SocketUtil.connect = attach
    return bs


def _status_reason(result):
    code = result.error_code
    if code == "10001011":  # 0.9.4 BSERR_BLACKLIST_USER, even with no message.
        return "source_policy_stop"
    if code in {"10001005", "10004016", "429"} or any(
        token in result.error_msg.lower()
        for token in ("频繁", "限流", "rate limit", "too many", "上限")
    ):
        return "rate_limit"
    if code.startswith("10002"):
        return "disconnected"
    return None if code == "0" else "source_rejected"


def _page_number(value):
    # ResultData exposes decimal page metadata as strings. Treat malformed
    # SDK state as unverifiable rather than echoing it into a diagnosis.
    if isinstance(value, str) and value.isascii() and value.isdigit() and 1 <= len(value) <= 5:
        parsed = int(value)
        if parsed and str(parsed) == value:
            return parsed
    return None


def _directory_page_state(result):
    # ResultData.next() replaces the rows and updates these echoes on a reply.
    return (
        result.error_code, result.error_msg, result.method, result.user_id,
        result.cur_page_num, result.per_page_count, result.code, result.code_name,
        tuple(result.fields), getattr(result, "msg_body_length", None),
    )


def capture_result_set(
    result, columns, *, method, filters, daily=False, advance=None, on_page_issue=None,
    transport=None,
):
    """Check supplied SDK state; only advance may fetch, and page diagnostics are closed enums."""

    def reject(issue):
        if on_page_issue is not None:
            on_page_issue(issue)
        return None, "invalid_page"

    if reason := _status_reason(result):
        return None, reason
    if result.fields != columns.split(","):
        return None, "columns_changed"
    # The official public history API can leave the adjustflag header
    # blank. Only an explicit unadjusted daily request may substitute
    # verified per-row flags, after the entire result set is complete.
    row_basis_only = (
        method == "query_history_k_data_plus"
        and filters.get("frequency") == "d"
        and filters.get("adjustflag") == "3"
        and getattr(result, "adjustflag", None) == ""
    )
    fixed_fields = ("code", "frequency", "start_date", "end_date")
    if not row_basis_only:
        fixed_fields += ("adjustflag",)
    # The SDK exposes these from the initial response for the requests
    # that declare them. Daily All-A has no SDK echo of the day; check
    # every row against that date in the operator decoder instead.
    if any(getattr(result, key, None) != filters[key] for key in fixed_fields if key in filters):
        return None, "response_echo_mismatch"
    if method == "query_stock_basic":
        if getattr(result, "code", None) != filters.get("code", "") or getattr(
            result, "code_name", None
        ) != filters.get("code_name", ""):
            return None, "response_echo_mismatch"
    # ResultData.next() only refreshes these page fields; initial code,
    # date range, and column fields are not exposed per later page.
    capacity = 20000 if daily else 2000
    rows = []
    for page in range(1, 17):
        identity = (getattr(result, "method", None), getattr(result, "user_id", None))
        if any(not isinstance(value, str) or not value for value in identity):
            return reject("page_identity_unverifiable")
        if identity != (method, "anonymous"):
            return reject("page_identity_mismatch")
        index = _page_number(getattr(result, "cur_page_num", None))
        if index is None:
            return reject("page_index_unverifiable")
        if index != page:
            return reject("page_index_mismatch")
        limit = _page_number(getattr(result, "per_page_count", None))
        if limit is None:
            return reject("page_capacity_unverifiable")
        if limit != capacity:
            return reject("page_capacity_mismatch")
        values = getattr(result, "data", None)
        if not isinstance(values, list):
            return reject("page_rows_unverifiable")
        if len(values) > capacity:
            return reject("page_row_count_exceeds_capacity")
        rows.extend(values)
        if len(values) < capacity:
            break
        if advance is None:
            return reject("page_continuation_unavailable")
        if page == 16:
            return reject("page_limit_reached")
        if transport is not None:
            previous = transport.exchanges
            state = _directory_page_state(result)
        advanced = advance(result)
        reason = _status_reason(result)
        if reason in _POLICY_STOPS:
            return None, reason
        # In 0.9.4 send_msg swallows socket exceptions. Only a fresh exchange
        # and next() returning False on the unchanged directory page match this case.
        if transport is not None and transport.failure is not None:
            if (
                transport.exchanges != previous + 1
                or advanced is not False
                or result.data is not values
                or len(values) != capacity
                or _directory_page_state(result) != state
            ):
                return reject("page_advance_inconsistent")
            return None, transport.failure
        if reason:
            return None, reason
        next_page = _page_number(getattr(result, "cur_page_num", None))
        if next_page is None:
            return reject("page_index_unverifiable")
        if next_page <= page:
            return reject("page_not_advanced")
        if next_page != page + 1:
            return reject("page_index_mismatch")
        if advanced != bool(getattr(result, "data", None)):
            return reject("page_advance_inconsistent")
    if row_basis_only:
        if not rows or result.fields.count("adjustflag") != 1:
            return None, "response_echo_mismatch"
        basis_index = result.fields.index("adjustflag")
        if any(
            not isinstance(row, list) or len(row) != len(result.fields) or row[basis_index] != "3"
            for row in rows
        ):
            return None, "response_echo_mismatch"
    return {"error_code": "0", "fields": result.fields, "rows": rows}, None


def _query(counter, progress, role, func, columns, *, daily=False, paged_stream=None, permit=None,
           governed_stream=None, **kwargs):
    def begin(page):
        if permit is not None:
            deadline, queries = permit
            if counter["requests"] >= queries:
                raise _Blocked("source_query_bound")
            _io_timeout(deadline)
        time.sleep(_QUERY_PAUSE)
        if permit is not None:
            _io_timeout(deadline)
        counter["requests"] += 1
        progress.emit(role, page, counter["requests"])
        if governed_stream is not None:
            governed_stream.authorize_send()

    def advance(result):
        result.cur_row_num = len(result.data)
        begin(int(result.cur_page_num) + 1)
        advanced = result.next()
        if governed_stream is not None:
            governed_stream.verify_exchange(result)
        return advanced

    def record_page_issue(issue):
        counter["page_issue"] = issue

    begin(1)
    result = func(**kwargs)
    if governed_stream is not None:
        governed_stream.verify_exchange(result)
    capture, reason = capture_result_set(
        result,
        columns,
        method=func.__name__,
        filters=kwargs,
        daily=daily,
        advance=advance if paged_stream is not None else None,
        transport=paged_stream,
        on_page_issue=record_page_issue,
    )
    if reason:
        if reason in {"rate_limit", "source_policy_stop", "disconnected", "source_rejected"}:
            raise _Blocked(reason, sdk_role=role, sdk_code=result.error_code)
        raise _Blocked(reason)
    return capture


def _collect(bs, plan, counter, progress, transport, *, permit=None, closed_calendar=False, components=None):
    reuse = components or {}
    if reuse and (permit is not None or plan["asset"] != "etf" or len(plan["codes"]) != 1):
        raise _Blocked("worker_failure")
    query = _query if permit is None else partial(_query, permit=permit, governed_stream=transport)
    start, end = plan["interval"]["start"], plan["interval"]["end"]
    columns = plan["columns"]
    def component(role, call, cols, **filters):
        if role in reuse:
            # Preserve the original pacing slots before the next native call.
            time.sleep(_QUERY_PAUSE)
            return reuse[role]["table"]
        return query(counter, progress, "security_directory" if role == "directory" else role,
                     call, cols, **filters)

    calendar = component("calendar", bs.query_trade_dates, columns["calendar"], start_date=start, end_date=end)
    # Validate *before* turning a response into new requests.
    days = []
    cursor = date.fromisoformat(start)
    for day, flag in calendar["rows"]:
        if day != cursor.isoformat() or day > end or flag not in ("0", "1"):
            raise _Blocked("invalid_calendar")
        if flag == "1":
            if cursor.weekday() >= 5:
                raise _Blocked("invalid_calendar")
            days.append(day)
        cursor += timedelta(days=1)
    if cursor != date.fromisoformat(end) + timedelta(days=1):
        raise _Blocked("invalid_calendar")
    if not days:
        if closed_calendar and plan["asset"] == "etf" and permit is None:
            return {"calendar": calendar}
        raise _Blocked("no_open_session")
    directory, bars = {}, {}
    if plan["asset"] == "etf":
        for code in plan["codes"]:
            directory[code] = component("directory", bs.query_stock_basic, columns["directory"], code=code)
            bars[code] = query(
                counter,
                progress,
                "selected_etf_daily",
                bs.query_history_k_data_plus,
                columns["etf"],
                code=code,
                fields=columns["etf"],
                start_date=start,
                end_date=end,
                frequency="d",
                adjustflag="3",
            )
    else:
        directory = query(
            counter,
            progress,
            "security_directory",
            bs.query_stock_basic,
            columns["directory"],
            paged_stream=transport,
        )
        for day in days:
            bars[day] = query(
                counter,
                progress,
                "all_a_date_slice",
                bs.query_daily_history_k_AStock,
                columns["stock"],
                daily=True,
                date=day,
            )
    return {"calendar": calendar, "directory": directory, "bars": bars,
            **({"reused_components": {role: item["ref"] for role, item in reuse.items()}} if reuse else {})}


def _main(transfer, progress):
    request = json.load(sys.stdin)
    governed = "data_query_limit" in request
    header = {"requests": 0}
    raw = b""
    try:
        lib = _bootstrap()
        if "probe" in request:
            response = _probe(request, lib)
            # Synthetic native-fd noise must reach neither private pipe.
            os.write(1, b"synthetic ordinary stdout")
            os.write(2, b"synthetic ordinary stderr")
            progress.emit("terminal", 0, 0)
            transfer.write(response)
            return
        deadline = request.get("deadline")
        plan = request["plan"]
        permit = None
        if governed:
            limit = request["data_query_limit"]
            if type(limit) is not int or not 1 <= limit <= 33 or deadline is None:
                raise _Blocked("source_query_bound")
            permit = (deadline, limit)
        progress.emit("resolve_connect", 0, 0)
        connection = _open_public(deadline, governed=True) if governed else _open_public(deadline)
        with connection as stream:
            _restrict(request, lib)
            transport = SingleStream(stream, deadline, io_limit=5 if plan["asset"] == "etf" else 30,
                                     governed=permit is not None)
            bs = _provider(request, transport)
            progress.emit("login", 0, 0)
            if permit is not None:
                transport.authorize_send()
            login = bs.login()
            if permit is not None:
                transport.verify_exchange(login)
            if reason := _status_reason(login):
                raise _Blocked(reason, broken_stream=transport.failure == "disconnected",
                               sdk_role="login", sdk_code=login.error_code)
            stop = False
            try:
                if permit is None and request.get("closed_calendar") is True:
                    capture = _collect(bs, plan, header, progress, transport, closed_calendar=True,
                                       **({"components": request["verified_components"]}
                                          if "verified_components" in request else {}))
                elif permit is None:
                    capture = _collect(bs, plan, header, progress, transport)
                else:
                    capture = _collect(bs, plan, header, progress, transport, permit=permit)
            except _Blocked as error:
                stop = str(error) in _POLICY_STOPS or (governed and str(error) in _TRANSPORT_STOPS)
                error.broken_stream = transport.failure == "disconnected"
                raise
            finally:
                progress.emit("terminal", 0, header["requests"])
                if not stop:
                    if permit is not None:
                        transport.authorize_send()
                    logout = bs.logout()
                    if permit is not None:
                        transport.verify_exchange(logout)
                    # Ordinary logout may itself signal a policy stop. It
                    # outranks both an earlier failure and a completed capture.
                    if logout is not None and (reason := _status_reason(logout)) in _POLICY_STOPS:
                        raise _Blocked(reason, sdk_role="logout", sdk_code=logout.error_code)
        encoded = json.dumps(
            capture, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("ascii")
        if len(encoded) > 32 * 1024 * 1024:
            raise _Blocked("response_too_large")
        raw = encoded
        header.update(size=len(raw), sha256=sha256(raw).hexdigest(), plan_id=request["plan_id"])
    except _Blocked as error:
        header["error"] = str(error)
        if request.get("etf_diagnostics") is True and not governed and error.sdk_role is not None:
            # Do not serialize vendor messages or arbitrary numeric strings.
            header["sdk_role"] = error.sdk_role
            code = error.sdk_code
            if isinstance(code, str) and code in _DIAGNOSTIC_SDK_CODES:
                header["sdk_code"] = code
        # SDK network status alone includes idle timeouts and decoding
        # failures. Only this exchange's socket evidence can allow a retry.
        if request.get("deadline") is not None and str(error) == "disconnected" and error.broken_stream:
            header["transport_disconnected"] = True
    except Exception:
        header["error"] = "worker_failure"
    if governed and header.get("error") != "invalid_page":
        header.pop("page_issue", None)
    transfer.write(json.dumps(header).encode("ascii") + b"\n" + raw)


if __name__ == "__main__":
    # Duplicate the two existing pipes before sandboxing, with no new
    # channel. Redirect *file descriptors*, not just Python print(),
    # so import errors and native SDK diagnostics cannot flood either.
    with (
        os.fdopen(os.dup(1), "wb") as transfer,
        os.fdopen(os.dup(2), "wb", buffering=0) as progress_pipe,
    ):
        sink = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(sink, 1)
            os.dup2(sink, 2)
        finally:
            os.close(sink)
        _main(transfer, _Progress(progress_pipe))
