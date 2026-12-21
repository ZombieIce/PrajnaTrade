"""Bounded, private-pipe, operator-side transfer. No SDK imports here."""

import json
import re
import socket
import subprocess
import sys
import sysconfig
import tempfile
import time
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path

from prajna_core.contracts.acquisition import AcquisitionIssue, AcquisitionRejected
from prajna_core.contracts.schema import canonical_json

ETF_ATTEMPT_SECONDS = 35
MAIN_BOARD_COMMAND_SECONDS = 180
_RETRY_DELAY_SECONDS = 1
_SHARED_PROTOCOL_INVALID = "source_budget_protocol_invalid"
_SHARED_INVALID_ENVELOPE = {
    AcquisitionIssue.WORKER_INCOMPLETE, AcquisitionIssue.WORKER_ENVELOPE_INVALID,
    AcquisitionIssue.WORKER_COUNT_INVALID, AcquisitionIssue.WORKER_TRANSFER_REJECTED,
}
_BEFORE_DATA_FAILURES = {"non_public_resolution", "isolation_unavailable", "sdk_pin_required"}
_ZERO_COUNT_PHASES = {
    "isolation_unavailable": {None, "resolve_connect"},  # Bootstrap or sandbox setup.
    "non_public_resolution": {"resolve_connect"},
    "sdk_pin_required": {"resolve_connect"},  # SDK pin is checked before login.
    "disconnected": {"resolve_connect", "login"},
    "source_rejected": {"resolve_connect", "login"},
    "socket_timeout": {"resolve_connect", "login"},
    "timeout": {"resolve_connect", "login"},
    "source_query_bound": {"login"},
    "rate_limit": {"login"},
    "source_policy_stop": {"login"},
    "response_too_large": {"login"},
    "worker_failure": {None, "resolve_connect", "login"},
}
_ZERO_COUNT_TERMINAL_ERRORS = {
    "timeout", "socket_timeout", "source_query_bound", "rate_limit", "source_policy_stop",
    "response_too_large", "worker_failure",
}

_FAILURES = {
    "non_public_resolution",
    "rate_limit",
    "source_policy_stop",
    "disconnected",
    "socket_timeout",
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
_ETF_SDK_CATEGORY = {
    "429": "rate_limit", "10001005": "rate_limit", "10004016": "rate_limit",
    "10001011": "source_policy_stop", "10002004": "disconnected", "10002008": "disconnected",
    "10004001": "source_rejected",
}


_PROGRESS_RE = re.compile(
    rb"prajna-acquire-progress-v1 "
    rb"(resolve_connect|login|calendar|security_directory|all_a_date_slice|selected_etf_daily|terminal)"
    rb" (0|[1-9][0-9]?) (0|[1-9][0-9]?)"
)
_MAX_PROGRESS_BYTES = 4096
_PAGE_ISSUES = frozenset(
    {
        "page_identity_unverifiable",
        "page_identity_mismatch",
        "page_index_unverifiable",
        "page_index_mismatch",
        "page_not_advanced",
        "page_capacity_unverifiable",
        "page_capacity_mismatch",
        "page_rows_unverifiable",
        "page_row_count_exceeds_capacity",
        "page_continuation_unavailable",
        "page_limit_reached",
        "page_advance_inconsistent",
    }
)


def _call_paths(plan, reused=()):
    """Bounded possible data-call schedules; telemetry never chooses a query."""
    calendar = [] if "calendar" in reused else [("calendar", 1)]
    start, end = (date.fromisoformat(plan["interval"][edge]) for edge in ("start", "end"))
    # The worker never accepts a weekend as open. Weekdays only bound the
    # possible sessions; this does not assert a holiday calendar.
    possible_sessions = sum(
        (start + timedelta(days=offset)).weekday() < 5 for offset in range((end - start).days + 1)
    )
    if not possible_sessions:
        return [calendar]
    if plan["asset"] == "etf":
        funds = ([] if "directory" in reused else [("security_directory", 1)]) + [("selected_etf_daily", 1)]
        return [calendar + funds * len(plan["codes"])]
    daily = [("all_a_date_slice", 1)] * possible_sessions
    return [
        calendar + [("security_directory", page) for page in range(1, last + 1)] + daily
        for last in range(1, 17)
    ]


def _progress_summary(stderr, plan, query_limit, final_count=None, *, governed=False, reused=()):
    """Summarize progress, attribution and compatible directory depth privately."""
    unavailable = {"last_observation": None}
    rejected = unavailable, False, frozenset()
    if not isinstance(stderr, bytes) or len(stderr) > _MAX_PROGRESS_BYTES:
        return rejected
    if governed and stderr and not stderr.endswith(b"\n"):
        return rejected
    if final_count is not None and final_count > query_limit:
        return rejected
    paths = _call_paths(plan, reused)
    # Early stop is possible at any prefix, but the final SDK count must
    # be representable on at least one path compatible with the markers.
    if final_count is not None:
        paths = [path for path in paths if len(path) >= final_count]
        if not paths:
            return rejected
    summary = unavailable.copy()
    startup = []
    observed = []
    # A timeout may interrupt the final line while the pipe is draining.
    for line in stderr.split(b"\n")[:-1]:
        match = _PROGRESS_RE.fullmatch(line)
        if match is None:
            if governed:
                return rejected
            continue
        name, page, started = match.groups()
        role, page, started = name.decode("ascii"), int(page), int(started)
        if (
            started > query_limit
            or (final_count is not None and started > final_count)
            or "terminal_observation" in summary
        ):
            return rejected
        entry = {"role": role, "page": page, "queries_started": started}
        if role == "terminal":
            if (
                page != 0
                or (observed and started < observed[-1])
                or (final_count is not None and started != final_count)
                or not any(len(path) >= started for path in paths)
                or (governed and startup != ["resolve_connect", "login"])
            ):
                return rejected
            summary["terminal_observation"] = entry
            continue
        if role in {"resolve_connect", "login"}:
            if (
                page != 0
                or started != 0
                or observed
                or role in startup
                or (role == "resolve_connect" and startup)
                or (governed and role == "login" and startup != ["resolve_connect"])
            ):
                return rejected
            startup.append(role)
        else:
            if started < 1 or (observed and started <= observed[-1]):
                return rejected
            paths = [
                path for path in paths if started <= len(path) and path[started - 1] == (role, page)
            ]
            if not paths:
                return rejected
            observed.append(started)
        summary["last_observation"] = entry

    # Fragments may describe a plausible working stage, never a specific
    # failure. Even a terminal marker is not a completed worker result.
    proven = (
        final_count is not None
        and final_count > 0
        and startup == ["resolve_connect", "login"]
        and observed == list(range(1, final_count + 1))
        and "terminal_observation" in summary
    )
    directory_depths = frozenset(
        sum(role == "security_directory" for role, _ in path) for path in paths
    )
    return summary, proven, directory_depths


def _page_issue_matches(issue, last, asset):
    if not isinstance(issue, str) or issue not in _PAGE_ISSUES:
        return False
    paged = asset == "stock" and last["role"] == "security_directory"
    if issue in {"page_not_advanced", "page_advance_inconsistent"}:
        return paged and last["page"] >= 2
    if issue == "page_limit_reached":
        return paged and last["page"] == 16
    if issue == "page_continuation_unavailable":
        return not paged
    return True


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
    worker = Path(__file__).with_name("baostock_worker.py").resolve(strict=True)
    argv = [sys.executable, "-I", "-S", "-B", str(worker)]
    payload = canonical_json(request).encode("ascii")
    options = {
        "cwd": "/",
        "close_fds": True,
        "pass_fds": pass_fds,
        "env": {"TZ": "UTC", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
    }
    deadline = request.get("deadline")
    if deadline is None:
        return subprocess.run(
            argv, input=payload, capture_output=True,
            timeout=ETF_ATTEMPT_SECONDS, check=False, **options,
        )

    # subprocess.run's relative timeout starts *after* process creation.
    # Count startup and every retry against the original monotonic deadline.
    if time.monotonic() >= deadline:
        raise subprocess.TimeoutExpired(argv, MAIN_BOARD_COMMAND_SECONDS)
    with subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **options,
    ) as process:
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, MAIN_BOARD_COMMAND_SECONDS)
            output, progress = process.communicate(input=payload, timeout=remaining)
        except BaseException:
            process.kill()
            process.wait()
            raise
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(argv, MAIN_BOARD_COMMAND_SECONDS, stderr=progress)
        return subprocess.CompletedProcess(argv, process.returncode, output, progress)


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
                    or result.stderr != b"prajna-acquire-progress-v1 terminal 0 0\n"
                ):
                    raise AcquisitionRejected(AcquisitionIssue.ISOLATION_UNAVAILABLE)
    return {
        "sdk_probe": result.stdout.decode("ascii"),
        "progress_channel": "verified",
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


def _governed_error(response, plan, progress):
    error, count = response["error"], response["requests"]
    extra = response.keys() - {"error", "requests"}
    if error == "invalid_page":
        site = progress["last_observation"]
        if extra != {"page_issue"} or not site or not _page_issue_matches(response["page_issue"], site, plan["asset"]):
            raise AcquisitionRejected(AcquisitionIssue.WORKER_TRANSFER_REJECTED)
    elif extra and (
        extra != {"transport_disconnected"} or error != "disconnected" or response["transport_disconnected"] is not True
    ):
        raise AcquisitionRejected(AcquisitionIssue.WORKER_TRANSFER_REJECTED)
    if count == 0:
        marker = progress["last_observation"]
        phase = marker["role"] if marker is not None else None
        ended_collection = "terminal_observation" in progress
        if (
            phase not in _ZERO_COUNT_PHASES.get(error, ())
            or (ended_collection and error not in _ZERO_COUNT_TERMINAL_ERRORS)
            or (extra == {"transport_disconnected"} and phase != "login")
        ):
            raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
    elif error in _BEFORE_DATA_FAILURES:
        raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
    if error in {"invalid_calendar", "no_open_session"} and count != 1:
        raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)


def _etf_failure_site(header, stderr, plan, query_limit, response, reused=()):
    """Attribute only a complete matching worker trace, never a fragment."""
    count = response["requests"]
    roles = {"login": "login", "calendar": "calendar",
             "security_directory": "directory", "selected_etf_daily": "quote"}
    unknown = {"stage": "unknown", "sdk_code": None, "count_trusted": False}
    pairs = json.loads(header, object_pairs_hook=list)
    keys = set(response) - {"requests", "error"}
    sdk_role, sdk_code = response.get("sdk_role"), response.get("sdk_code")
    if (len(pairs) != len(response) or keys - {"sdk_role", "sdk_code", "page_issue"}
            or ("page_issue" in keys and (keys != {"page_issue"} or response["error"] != "invalid_page"))
            or ("sdk_role" in keys and (not isinstance(sdk_role, str) or sdk_role not in {*roles, "logout"}
                                        or response["error"] not in {
                                            "source_rejected", "rate_limit", "source_policy_stop", "disconnected",
                                        }))
            or ("sdk_code" in keys and ("sdk_role" not in keys or not isinstance(sdk_code, str)
                                        or sdk_code not in _ETF_SDK_CATEGORY))):
        return unknown
    strict, proven, _ = _progress_summary(stderr, plan, query_limit, count, governed=True, reused=reused)
    last = strict["last_observation"]
    role = last["role"] if last else None
    login = count == 0 and stderr == (
        b"prajna-acquire-progress-v1 resolve_connect 0 0\nprajna-acquire-progress-v1 login 0 0\n"
    )
    in_result = {"invalid_page", "response_echo_mismatch", "columns_changed", "invalid_calendar", "no_open_session"}
    if not (proven or login):
        return unknown
    if response["error"] in {"invalid_calendar", "no_open_session"} and (role, count) != ("calendar", 1):
        return unknown
    if "page_issue" in keys and (not proven or not _page_issue_matches(response["page_issue"], last, plan["asset"])):
        return unknown
    if sdk_role == "logout" and (not proven or response["error"] not in {"rate_limit", "source_policy_stop"}):
        return unknown
    if sdk_role is not None and sdk_role not in {role, "logout"}:
        return unknown
    coarse = {**unknown, "count_trusted": True}
    # A stop returned during logout must not be attributed to the preceding data call.
    if role not in roles or (sdk_role != role and not (sdk_role is None and response["error"] in in_result)):
        return coarse
    code = sdk_code if sdk_role == role and _ETF_SDK_CATEGORY.get(sdk_code) == response["error"] else None
    return {**coarse, "stage": roles[role], "sdk_code": code}


def _attempt(request, query_limit):
    plan = request["plan"]
    reused = request.get("verified_components", {})
    try:
        result = _launch(request)
    except subprocess.TimeoutExpired as exc:
        progress, _, _ = _progress_summary(exc.stderr, plan, query_limit, reused=reused)
        return "timeout", None, None, progress, False
    header, separator, raw = result.stdout.partition(b"\n")
    if result.returncode or not separator or len(header) > 512 or len(raw) > 32 * 1024 * 1024:
        raise AcquisitionRejected(AcquisitionIssue.WORKER_INCOMPLETE)
    try:
        response = json.loads(header)
    except ValueError:
        raise AcquisitionRejected(AcquisitionIssue.WORKER_ENVELOPE_INVALID) from None
    if not isinstance(response, dict):
        raise AcquisitionRejected(AcquisitionIssue.WORKER_ENVELOPE_INVALID)
    count = response.get("requests")
    if type(count) is not int or not 0 <= count <= 33:
        raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
    if request.get("etf_diagnostics") is True:
        # Do not let JSON's last-key-wins conceal a contradictory protocol
        # decision. Well-formed legacy errors below retain their old policy.
        etf_pairs = json.loads(header, object_pairs_hook=list)
        if sum(key == "requests" for key, _ in etf_pairs) != 1:
            raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
        if sum(key == "error" for key, _ in etf_pairs) > 1:
            raise AcquisitionRejected(AcquisitionIssue.WORKER_TRANSFER_REJECTED)
    governed = "data_query_limit" in request
    if governed:
        pairs = json.loads(header, object_pairs_hook=list)
        if count > query_limit or sum(key == "requests" for key, _ in pairs) != 1:
            raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
        if len(pairs) != len(response):
            raise AcquisitionRejected(AcquisitionIssue.WORKER_TRANSFER_REJECTED)
    progress, proven, directory_depths = _progress_summary(
        result.stderr, plan, query_limit, count, governed=governed, reused=reused,
    )
    if governed and (not directory_depths or (count > 0 and not proven)):
        raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
    error = response.get("error")
    governed_stop = governed and error in ("source_query_bound", "timeout")
    if isinstance(error, str) and (error in _FAILURES or governed_stop) and not raw:
        if governed:
            _governed_error(response, plan, progress)
        issue = response.get("page_issue")
        if error == "invalid_page" and proven:
            last = progress["last_observation"]
            if _page_issue_matches(issue, last, plan["asset"]):
                progress["page_issue"] = issue
                progress["failure_site"] = {k: last[k] for k in ("role", "page")}
        if request.get("etf_diagnostics") is True:
            progress["etf_failure_site"] = _etf_failure_site(header, result.stderr, plan, query_limit, response, reused)
        broken_stream = (
            error == "disconnected"
            and count <= query_limit
            and response.get("transport_disconnected") is True
            and response.keys() == {"error", "requests", "transport_disconnected"}
            # A normal dict silently collapses conflicting JSON fields.
            and len(json.loads(header, object_pairs_hook=list)) == len(response)
        )
        return error, None, count, progress, broken_stream
    if governed and count == 0:
        raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
    if not raw or type(response.get("size")) is not int or response != {
        "size": len(raw),
        "sha256": sha256(raw).hexdigest(),
        "plan_id": request["plan_id"],
        "requests": count,
    }:
        raise AcquisitionRejected(AcquisitionIssue.WORKER_TRANSFER_REJECTED)
    pairs = json.loads(header, object_pairs_hook=list)
    if sum(key == "requests" for key, _ in pairs) != 1:
        raise AcquisitionRejected(AcquisitionIssue.WORKER_COUNT_INVALID)
    if len(pairs) != len(response):
        raise AcquisitionRejected(AcquisitionIssue.WORKER_TRANSFER_REJECTED)
    return None, (raw, count, directory_depths), count, progress, False


def collect_sdk(roots, report, *, probe=False, shared_budget=None, verify_capture=None):
    """Return verified bytes; an optional trusted caller can share one serial source budget."""
    if shared_budget is None:
        if verify_capture is not None:
            raise ValueError("Capture verification inside a source lease requires a shared budget")
        return _collect_sdk(roots, report, probe=probe, shared_budget=None)
    if probe:
        raise ValueError("An isolation probe is not a shared source attempt")
    if verify_capture is None:
        raise ValueError("A shared source lease requires semantic capture verification")
    with shared_budget.source_slot() as acquired:
        if not acquired:
            report.update(status="partial", reason="shared_source_busy", attempts=0, source_progress=[])
            return None
        transfer = _collect_sdk(roots, report, probe=False, shared_budget=shared_budget)
        if transfer is not None:
            try:
                verify_capture(transfer[0], transfer[1])
            except AcquisitionRejected as error:
                if error.issue != AcquisitionIssue.WORKER_COUNT_INVALID:
                    raise
                # Freeze the source stop before releasing the active slot.
                shared_budget.stop(_SHARED_PROTOCOL_INVALID)
                report.update(status="partial", reason=_SHARED_PROTOCOL_INVALID, requests=None)
                report["source_progress"][-1] = {
                    "attempt": report["attempts"], "outcome": _SHARED_PROTOCOL_INVALID, "last_observation": None,
                }
                return None
        return transfer


def _collect_sdk(roots, report, *, probe, shared_budget):
    deadline = (
        time.monotonic() + MAIN_BOARD_COMMAND_SECONDS
        if not probe and report["plan"]["asset"] == "stock"
        else None
    )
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
            raise AcquisitionRejected(AcquisitionIssue.ISOLATION_UNAVAILABLE)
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
        if report.get("closed_calendar") is True and shared_budget is None:
            request["closed_calendar"] = True
            if report["plan"]["asset"] == "etf":
                request["etf_diagnostics"] = True
        if components := report.get("_verified_components"):
            if probe or shared_budget is not None or report["plan"]["asset"] != "etf" or len(report["plan"]["codes"]) != 1:
                raise AcquisitionRejected(AcquisitionIssue.PLAN_REJECTED)
            request["verified_components"] = components
        if probe:
            try:
                return _probe(request)
            except (subprocess.TimeoutExpired, OSError):
                raise AcquisitionRejected(AcquisitionIssue.ISOLATION_UNAVAILABLE) from None
        if deadline is not None:
            request["deadline"] = deadline
        report["source_progress"] = []
        report["attempts"] = 0
        error = "timeout"
        query_limit = report["estimate"]["max_pages_per_attempt"]
        for attempt in (1, 2):
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                if shared_budget is not None:
                    shared_budget.stop("timeout")
                break
            if shared_budget is not None:
                if refusal := shared_budget.reserve(query_limit):
                    # An unaffordable next attempt cannot erase the observed previous failure.
                    if not report["attempts"]:
                        error = refusal
                    break
                native_limit = deadline if deadline is not None else now + ETF_ATTEMPT_SECONDS
                request.update(deadline=min(native_limit, shared_budget.deadline), data_query_limit=query_limit)
            report["attempts"] = attempt
            try:
                error, transfer, count, progress, broken_stream = _attempt(request, query_limit)
            except KeyboardInterrupt:
                if shared_budget is not None:
                    shared_budget.stop("cancelled")
                raise
            except AcquisitionRejected as exc:
                if shared_budget is None or exc.issue not in _SHARED_INVALID_ENVELOPE:
                    raise
                # Do not use or refund an unverified count, even on an error reply.
                error, transfer, count, progress, broken_stream = (
                    _SHARED_PROTOCOL_INVALID, None, None, {"last_observation": None}, False,
                )
            report["source_progress"].append(
                {
                    "attempt": attempt,
                    "outcome": error or "transferred",
                    **progress,
                }
            )
            previous = report["requests"]
            report["requests"] = (
                previous + count if previous is not None and count is not None else None
            )
            if not error:
                return transfer
            if shared_budget is not None and error in {
                "rate_limit", "source_policy_stop", "timeout", "socket_timeout",
                "source_query_bound", _SHARED_PROTOCOL_INVALID,
            }:
                shared_budget.stop(error)
                break
            retry = error in {"disconnected", "timeout"} if deadline is None else broken_stream
            if attempt >= report["estimate"]["attempt_limit"] or not retry:
                break
            if deadline is not None and deadline - time.monotonic() <= _RETRY_DELAY_SECONDS:
                break
            if shared_budget is not None and shared_budget.available(query_limit, delay=_RETRY_DELAY_SECONDS):
                break
            time.sleep(_RETRY_DELAY_SECONDS)
        report.update(
            status="paused" if error in {"rate_limit", "source_policy_stop"} else "partial",
            reason=error,
        )
        return None
