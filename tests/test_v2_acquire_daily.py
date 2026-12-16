"""Public operator acquisition contract. No external network or market data."""

import json
from subprocess import TimeoutExpired
from types import SimpleNamespace

import pytest
from cli_helpers import assert_hex, data_report, module_cli, offline_env

from prajna_core.adapters.baostock_worker import SingleStream, capture_result_set

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
WINDOW = ("--start", "2024-04-29", "--end", "2024-04-30")
ETF = (*WINDOW, "--asset", "etf", "--profile", "minimal", "--symbols", "518880", "513300", "511260")
MAIN = (*WINDOW, "--asset", "stock", "--profile", "standard", "--market", "cn_main_board")


def test_preview_separates_selected_funds_from_all_stock_upstream(tmp_path, capsys):
    result = module_cli(
        "prajna_core.data",
        "acquire-daily",
        "--workspace",
        tmp_path,
        *ETF,
        "--preview",
        cwd=tmp_path,
        env=offline_env(tmp_path),
    )
    assert result.returncode == 0, result.stderr or result.stdout
    funds = json.loads(result.stdout)
    assert funds["status"] == "planned" and funds["retention"] == "none"
    assert funds["requests"] == 0 and funds["estimate"]["queries"] == 7
    assert funds["estimate"]["seconds_per_attempt"] == 35
    assert "command_budget_seconds" not in funds["estimate"]
    assert funds["plan"]["codes"] == ["sh.511260", "sh.513300", "sh.518880"]
    assert funds["plan"]["upstream"] == "exact_etfs"
    assert_hex(funds["plan_id"])
    board = data_report(tmp_path, capsys, "acquire-daily", *MAIN, "--preview")
    assert board["plan"]["codes"] == []
    assert board["plan"]["upstream"] == "all_security_directory_and_daily_all_a"
    assert board["estimate"]["queries"] == 4
    assert board["estimate"]["command_budget_seconds"] == 180
    assert "seconds_per_attempt" not in board["estimate"]
    assert board["plan_id"] != funds["plan_id"]
    assert not (tmp_path / "PrajnaData").exists()


DATES = ["2024-04-29", "2024-04-30"]
FUNDS = ["sh.511260", "sh.513300", "sh.518880"]


def _table(fields, rows):
    return {"fields": fields.split(","), "rows": rows, "error_code": "0"}


def _invented():
    return {
        "calendar": _table("calendar_date,is_trading_day", [[day, "1"] for day in DATES]),
        "directory": {
            code: _table(
                "code,code_name,ipoDate,outDate,type,status",
                [[code, "fund", "2020-01-06", "", "5", "1"]],
            )
            for code in FUNDS
        },
        "bars": {
            code: _table(
                "date,code,open,high,low,close,preclose,volume,amount,adjustflag,tradestatus",
                [[day, code, "10", "11", "8", "9", "9", "100", "950", "3", "1"] for day in DATES],
            )
            for code in FUNDS
        },
    }


def _args(tmp_path, tables, scope=ETF):
    from hashlib import sha256

    packet = tmp_path / "invented"
    packet.write_bytes(json.dumps(tables).encode())
    return (*scope, "--synthetic-sha256", sha256(packet.read_bytes()).hexdigest())


def _run(root, capsys, args, *options, code=0):
    return data_report(root, capsys, "acquire-daily", *args, *options, code=code)


def _worker_output(request, raw, *, requests):
    from hashlib import sha256

    header = {
        "size": len(raw),
        "sha256": sha256(raw).hexdigest(),
        "plan_id": json.loads(request)["plan_id"],
        "requests": requests,
    }
    return json.dumps(header).encode() + b"\n" + raw


def _controlled_worker(monkeypatch, response, *, spawn=None):
    # Model the external worker process, not its parser or the CLI.
    import subprocess

    class Process:
        def __init__(self, argv, **kwargs):
            assert kwargs.pop("stdin") == subprocess.PIPE
            assert kwargs.pop("stdout") == subprocess.PIPE
            assert kwargs.pop("stderr") == subprocess.PIPE
            self.argv, self.kwargs = argv, kwargs
            if spawn is not None:
                spawn()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def communicate(self, *, input, timeout):
            result = response(self.argv, input=input, timeout=timeout, **self.kwargs)
            self.returncode = result.returncode
            return result.stdout, result.stderr

        def kill(self):
            self.returncode = -9

        def wait(self):
            return self.returncode

    monkeypatch.setattr(subprocess, "Popen", Process)
    monkeypatch.setattr(subprocess, "run", response)


@pytest.mark.parametrize(
    ("elapsed", "reason"), [(179, "archive_permission_required"), (180, "timeout")]
)
def test_mainboard_uses_one_deadline_instead_of_the_old_attempt_cutoff(
    tmp_path, capsys, monkeypatch, elapsed, reason
):
    import subprocess
    import time

    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])

    def completed(argv, *, input, timeout, **kwargs):
        assert timeout == 178  # includes two seconds spent starting the process
        now[0] = 100 + elapsed  # several valid serial responses later
        output = _worker_output(input, json.dumps(_board()).encode(), requests=4)
        return subprocess.CompletedProcess(argv, 0, output)

    _controlled_worker(monkeypatch, completed, spawn=lambda: now.__setitem__(0, 102))
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    assert report["attempts"] == 1 and report["reason"] == reason
    if reason == "timeout":
        assert report["requests"] is None and "coverage" not in report
    else:
        assert report["requests"] == 4 and report["coverage"]["counts"]["calendar"] == 2
    assert not {"version_id", "receipt_id", "capture_sha256"} & report.keys()
    assert not (tmp_path / "PrajnaData").exists()


def test_mainboard_disconnect_retry_spends_only_remaining_time(tmp_path, capsys, monkeypatch):
    import subprocess
    import time

    now = [300.0]
    def advance(seconds):
        now[0] += seconds

    starts = []

    def run(argv, *, input, timeout, **kwargs):
        starts.append((now[0], timeout, json.loads(input)["plan_id"]))
        if len(starts) == 1:
            advance(39)
            return subprocess.CompletedProcess(
                argv, 0, b'{"error":"disconnected","requests":4,"transport_disconnected":true}\n'
            )
        advance(timeout)
        raise subprocess.TimeoutExpired(
            argv, timeout, stderr=b"prajna-acquire-progress-v1 calendar 1 1\n"
        )

    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", advance)
    _controlled_worker(monkeypatch, run, spawn=lambda: advance(2))
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    assert starts == [(302.0, 178.0, report["plan_id"]), (344.0, 136.0, report["plan_id"])]
    assert now[0] == 480.0
    assert report["attempts"] == 2 and report["requests"] is None
    assert report["reason"] == "timeout"
    assert [p["outcome"] for p in report["source_progress"]] == ["disconnected", "timeout"]
    assert not {"coverage", "version_id", "receipt_id", "capture_sha256"} & report.keys()
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    ("reason", "evidence", "elapsed", "status"),
    [
        ("disconnected", {"transport_disconnected": True}, 179.5, "partial"),
        ("disconnected", {}, 3, "partial"),
        ("socket_timeout", {}, 5, "partial"),
        ("disconnected", {"transport_disconnected": 1}, 3, "partial"),
        ("disconnected", {"transport_disconnected": "true"}, 3, "partial"),
        ("disconnected", {"transport_disconnected": True, "page_issue": "page_not_advanced"},
         3, "partial"),
        ("invalid_page", {"transport_disconnected": True}, 3, "partial"),
        ("rate_limit", {"transport_disconnected": True}, 3, "paused"),
        ("source_policy_stop", {"transport_disconnected": True}, 3, "paused"),
    ],
)
def test_mainboard_retry_requires_both_time_and_unambiguous_transport_evidence(
    tmp_path, capsys, monkeypatch, reason, evidence, elapsed, status
):
    import subprocess
    import time

    now = [300.0]
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        now[0] += elapsed
        return subprocess.CompletedProcess(
            argv, 0, (json.dumps({"error": reason, "requests": 3, **evidence}) + "\n").encode()
        )

    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda _: pytest.fail("must not back off or retry"))
    _controlled_worker(monkeypatch, run)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    assert len(calls) == report["attempts"] == 1
    assert report["status"] == status and report["reason"] == reason
    assert report["requests"] == 3
    assert "transport_disconnected" not in json.dumps(report)
    assert not {"coverage", "version_id", "receipt_id", "capture_sha256"} & report.keys()
    assert not (tmp_path / "PrajnaData").exists()


def test_mainboard_private_roots_must_be_isolated(tmp_path, capsys, monkeypatch):
    _controlled_worker(monkeypatch, lambda *a, **kw: pytest.fail("must not launch a worker"))
    report = _run(
        tmp_path, capsys, MAIN, "--execute", "--strategies-root", "/usr/lib", code=2,
    )
    assert report["error"] == "isolation_unavailable"
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    "failure", [ValueError("worker_incomplete"), OSError("private marker"), RuntimeError("private marker")]
)
def test_mainboard_unknown_exception_cannot_supply_a_diagnosis(tmp_path, capsys, monkeypatch, failure):
    from prajna_core.data.cli import main

    def fail(*args, **kwargs):
        raise failure

    _controlled_worker(monkeypatch, fail)
    assert main(["acquire-daily", "--workspace", str(tmp_path), *MAIN, "--execute"]) == 2
    output = capsys.readouterr()
    assert not output.err
    assert json.loads(output.out) == {"status": "error", "stage": "acquire-daily", "error": "unknown"}
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    ("returncode", "output", "expected"),
    [
        (1, b"{}\n", "worker_incomplete"),
        (0, b"truncated", "worker_incomplete"),
        (0, b"not-json\n", "worker_envelope_invalid"),
        (0, b"\xff\n", "worker_envelope_invalid"),
        (0, b"[]\n", "worker_envelope_invalid"),
        (0, b'{"requests":true}\n', "worker_count_invalid"),
        (0, b'{"requests":34}\n', "worker_count_invalid"),
        (0, b'{"requests":1}\ninvalid', "worker_transfer_rejected"),
    ],
)
def test_mainboard_worker_rejection_is_a_closed_diagnosis(
    tmp_path, capsys, monkeypatch, returncode, output, expected
):
    import subprocess

    def respond(argv, **kwargs):
        return subprocess.CompletedProcess(argv, returncode, output, stderr=b"private marker")

    _controlled_worker(monkeypatch, respond)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=2)
    assert report == {"status": "error", "stage": "acquire-daily", "error": expected}
    assert not (tmp_path / "PrajnaData").exists()


def test_mainboard_verified_transfer_can_fail_normalization(tmp_path, capsys, monkeypatch):
    import subprocess

    def respond(argv, *, input, **kwargs):
        output = _worker_output(input, b'{"unexpected":"private marker"}', requests=4)
        return subprocess.CompletedProcess(argv, 0, output)

    _controlled_worker(monkeypatch, respond)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=2)
    assert report == {
        "status": "error", "stage": "acquire-daily", "error": "normalization_rejected"
    }
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    ("asset", "failure", "expected"),
    [
        ("stock", KeyError, "unknown"),
        ("stock", TypeError, "unknown"),
        ("stock", RecursionError, "unknown"),
        ("stock", OverflowError, "unknown"),
        ("stock", IndexError, "unknown"),
        ("etf", RecursionError, "normalization_rejected"),
    ],
)
def test_unexpected_capture_decoder_failure_discloses_only_its_category(
    tmp_path, capsys, monkeypatch, asset, failure, expected
):
    from prajna_core.data.cli import main

    packet, scope = _single_day_board() if asset == "stock" else (_invented(), ETF)
    args = _args(tmp_path, packet, scope)
    capture = tmp_path / "invented"
    payload = capture.read_text()
    loads = json.loads

    def decode(data, **kwargs):
        if data == payload:
            raise failure("private marker")
        return loads(data, **kwargs)

    monkeypatch.setattr(json, "loads", decode)
    assert main([
        "acquire-daily", "--workspace", str(tmp_path), *args, "--execute", "--synthetic-sdk", str(capture)
    ]) == 2
    output = capsys.readouterr()
    assert not output.err
    assert loads(output.out) == {"status": "error", "stage": "acquire-daily", "error": expected}
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("queries", [0, 2, 19, 33])
def test_mainboard_success_must_report_the_exact_payload_call_count(
    tmp_path, capsys, monkeypatch, queries
):
    import subprocess

    packet, args = _single_day_board()

    def respond(argv, *, input, **kwargs):
        return subprocess.CompletedProcess(
            argv, 0, _worker_output(input, json.dumps(packet).encode(), requests=queries)
        )

    _controlled_worker(monkeypatch, respond)
    report = _run(tmp_path, capsys, args, "--execute", code=2)
    assert report == {"status": "error", "stage": "acquire-daily", "error": "worker_count_invalid"}
    assert not (tmp_path / "PrajnaData").exists()


def test_mainboard_success_cannot_collapse_contradictory_worker_counts(
    tmp_path, capsys, monkeypatch
):
    import subprocess

    def respond(argv, *, input, **kwargs):
        output = _worker_output(input, json.dumps(_board()).encode(), requests=4)
        return subprocess.CompletedProcess(argv, 0, b'{"requests":0,' + output[1:])

    _controlled_worker(monkeypatch, respond)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=2)
    assert report == {"status": "error", "stage": "acquire-daily", "error": "worker_count_invalid"}
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("fault", ["size", "sha256", "plan_id", "float_size"])
def test_success_rejects_ambiguous_transfer_fields(tmp_path, capsys, monkeypatch, fault):
    import subprocess

    def respond(argv, *, input, **kwargs):
        raw = json.dumps(_board()).encode()
        header, _, _ = _worker_output(input, raw, requests=4).partition(b"\n")
        if fault == "float_size":
            header = json.dumps({**json.loads(header), "size": float(len(raw))}).encode()
        else:
            header = json.dumps({fault: 0}).encode()[:-1] + b"," + header[1:]
        return subprocess.CompletedProcess(argv, 0, header + b"\n" + raw)

    _controlled_worker(monkeypatch, respond)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=2)
    assert report == {"status": "error", "stage": "acquire-daily", "error": "worker_transfer_rejected"}
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("window", [1, 2])
def test_success_progress_must_fit_the_verified_capture_not_only_a_possible_prefix(
    tmp_path, capsys, monkeypatch, window
):
    import subprocess

    packet, args = _single_day_board() if window == 1 else (_board(), MAIN)
    frames = (
        "resolve_connect 0 0", "login 0 0", "calendar 1 1", "security_directory 1 2",
        "security_directory 2 3",
        # The last substantive frame agrees at this position even though page two doesn't.
        *("all_a_date_slice 1 4",) * (window - 1),
        f"terminal 0 {2 + window}",
    )

    def respond(argv, *, input, **kwargs):
        return subprocess.CompletedProcess(
            argv, 0, _worker_output(input, json.dumps(packet).encode(), requests=2 + window),
            stderr="".join(f"prajna-acquire-progress-v1 {frame}\n" for frame in frames).encode(),
        )

    _controlled_worker(monkeypatch, respond)
    report = _run(tmp_path, capsys, args, "--execute", code=3)
    assert report["reason"] == "archive_permission_required" and report["requests"] == 2 + window
    assert report["coverage"]["counts"]["daily"] == window
    assert report["source_progress"] == [
        {"attempt": 1, "outcome": "transferred", "last_observation": None}
    ]
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    ("fragment", "role", "page", "terminal"),
    [
        ("security_directory 2 3\n", None, None, False),
        ("security_directory 2 3", "security_directory", 1, False),
        ("all_a_date_slice 1 3\nterminal 0 3\n", "all_a_date_slice", 1, True),
        (None, None, None, False),
    ],
)
def test_success_fragments_hide_only_the_inconsistent_attempt_and_keep_prior_failures(
    tmp_path, capsys, monkeypatch, fragment, role, page, terminal
):
    import subprocess
    import time

    packet, args = _single_day_board()
    first = b"prajna-acquire-progress-v1 calendar 1 1\n"
    fragments = fragment.splitlines(keepends=True) if fragment else []
    head = b"prajna-acquire-progress-v1 calendar 1 1\nprajna-acquire-progress-v1 security_directory 1 2\n"
    wire = head + b"".join(b"prajna-acquire-progress-v1 " + line.encode() for line in fragments)
    responses = iter((1, 2))

    def respond(argv, *, input, **kwargs):
        if next(responses) == 1:
            return subprocess.CompletedProcess(
                argv, 0, b'{"error":"disconnected","requests":1,"transport_disconnected":true}\n',
                stderr=first,
            )
        output = _worker_output(input, json.dumps(packet).encode(), requests=3)
        return subprocess.CompletedProcess(argv, 0, output, stderr=wire if fragment else b"")

    monkeypatch.setattr(time, "sleep", lambda _: None)
    _controlled_worker(monkeypatch, respond)
    report = _run(tmp_path, capsys, args, "--execute", code=3)
    assert report["reason"] == "archive_permission_required" and report["requests"] == 4
    assert report["coverage"]["counts"]["daily"] == 1
    before, success = report["source_progress"]
    assert before == {
        "attempt": 1, "outcome": "disconnected",
        "last_observation": {"role": "calendar", "page": 1, "queries_started": 1},
    }
    assert success["attempt"] == 2 and success["outcome"] == "transferred"
    assert success["last_observation"] == (
        {"role": role, "page": page, "queries_started": 3 if terminal else 2} if role else None
    )
    assert ("terminal_observation" in success) is terminal
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(("window", "known"), [(1, True), (2, False)])
def test_selected_funds_success_progress_keeps_only_the_planned_private_roles(
    tmp_path, capsys, monkeypatch, window, known
):
    import subprocess

    packet = _invented()
    if window == 1:
        packet["calendar"]["rows"] = packet["calendar"]["rows"][:1]
        for table in packet["bars"].values():
            table["rows"] = table["rows"][:1]
    frames = [
        "calendar 1 1", "security_directory 1 2",
        "selected_etf_daily 1 3" if known else "all_a_date_slice 1 3",
        "security_directory 1 4", "selected_etf_daily 1 5",
        "security_directory 1 6", "selected_etf_daily 1 7", "terminal 0 7",
    ]

    def respond(argv, *, input, **kwargs):
        output = _worker_output(input, json.dumps(packet).encode(), requests=7)
        wire = "".join(f"prajna-acquire-progress-v1 {v}\n" for v in frames).encode()
        return subprocess.CompletedProcess(argv, 0, output, stderr=wire)

    _controlled_worker(monkeypatch, respond)
    args = ("--start", DATES[0], "--end", DATES[window - 1], *ETF[4:])
    report = _run(tmp_path, capsys, args, "--execute", code=3)
    assert report["reason"] == "archive_permission_required" and report["requests"] == 7
    assert report["coverage"]["counts"]["daily"] == 3 * window
    (progress,) = report["source_progress"]
    assert progress["outcome"] == "transferred"
    if known:
        assert progress["last_observation"] == {
            "role": "selected_etf_daily", "page": 1, "queries_started": 7,
        }
        assert progress["terminal_observation"] == {
            "role": "terminal", "page": 0, "queries_started": 7,
        }
    else:
        assert progress["last_observation"] is None and "terminal_observation" not in progress
    assert all(code[3:] not in json.dumps(progress) for code in FUNDS)
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    ("rows", "queries", "exit_code"),
    [(1999, 3, 3), (2000, 3, 2), (2000, 4, 3), (2001, 4, 3),
     (31999, 18, 3), (32000, 19, 2)],
)
def test_mainboard_call_count_uses_full_directory_and_verified_open_dates(
    tmp_path, capsys, monkeypatch, rows, queries, exit_code
):
    import subprocess

    packet = _board()
    first, closed = DATES
    packet["calendar"]["rows"] = [[first, "1"], [closed, "0"]]
    packet["bars"] = {first: packet["bars"][first]}
    directory = packet["directory"]["rows"]
    # Non-target rows count toward upstream pages, not the local stock universe.
    directory.extend(
        [f"sh.{700000 + index}", "invented", "2010-01-05", "", "1", "1"]
        for index in range(rows - 3)
    )
    full_page_control = (rows, queries) == (2000, 4)
    wire = (
        b"prajna-acquire-progress-v1 security_directory 2 3\n"
        b"prajna-acquire-progress-v1 all_a_date_slice 1 4"  # Torn frame.
    ) if full_page_control else b""

    def respond(argv, *, input, **kwargs):
        return subprocess.CompletedProcess(
            argv, 0, _worker_output(input, json.dumps(packet).encode(), requests=queries),
            stderr=wire,
        )

    _controlled_worker(monkeypatch, respond)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=exit_code)
    if exit_code == 3:
        assert report["reason"] == "archive_permission_required" and report["requests"] == queries
        assert report["coverage"]["counts"] == {"calendar": 2, "daily": 1, "securities": 2, "status": 1}
        last = {"role": "security_directory", "page": 2, "queries_started": 3} if full_page_control else None
        assert report["source_progress"] == [
            {"attempt": 1, "outcome": "transferred", "last_observation": last}
        ]
    else:
        assert report["error"] == "worker_count_invalid" and "coverage" not in report
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(("successful_calls", "exit_code"), [(3, 3), (1, 2)])
def test_mainboard_must_validate_successful_retry_not_combined_count(
    tmp_path, capsys, monkeypatch, successful_calls, exit_code
):
    import subprocess
    import time

    packet, args = _single_day_board()
    attempts = []

    def respond(argv, *, input, **kwargs):
        attempts.append(argv)
        if len(attempts) == 1:
            return subprocess.CompletedProcess(
                argv, 0, b'{"error":"disconnected","requests":2,"transport_disconnected":true}\n'
            )
        return subprocess.CompletedProcess(
            argv, 0, _worker_output(input, json.dumps(packet).encode(), requests=successful_calls)
        )

    monkeypatch.setattr(time, "sleep", lambda _: None)
    _controlled_worker(monkeypatch, respond)
    report = _run(tmp_path, capsys, args, "--execute", code=exit_code)
    assert len(attempts) == 2
    if exit_code == 3:
        assert report["reason"] == "archive_permission_required" and report["requests"] == 5
        assert report["coverage"]["counts"]["daily"] == 1
    else:  # The combined count would happen to match the expected three.
        assert report["error"] == "worker_count_invalid" and "coverage" not in report
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    ("open_session", "count", "exit_code"),
    [(True, 7, 3), (True, 5, 2), (False, 7, 2), (False, 1, 3)],
)
def test_selected_funds_count_empty_histories_but_do_not_query_on_closed_days(
    tmp_path, capsys, monkeypatch, open_session, count, exit_code
):
    import subprocess
    import time

    packet = _invented()
    if not open_session:
        packet["calendar"]["rows"] = [[day, "0"] for day in DATES]
    for bars in packet["bars"].values():
        bars["rows"] = []
    attempts = []

    def respond(argv, *, input, **kwargs):
        attempts.append(argv)
        if open_session and len(attempts) == 1:
            # Unknown first attempt count must not prevent a complete recovery.
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        if not open_session and count == 1:
            return subprocess.CompletedProcess(argv, 0, b'{"error":"no_open_session","requests":1}\n')
        return subprocess.CompletedProcess(
            argv, 0, _worker_output(input, json.dumps(packet).encode(), requests=count)
        )

    monkeypatch.setattr(time, "sleep", lambda _: None)
    _controlled_worker(monkeypatch, respond)
    report = _run(tmp_path, capsys, ETF, "--execute", code=exit_code)
    assert len(attempts) == (2 if open_session else 1)
    if exit_code == 2:
        assert report["error"] == "worker_count_invalid" and "coverage" not in report
    elif open_session:
        assert report["reason"] == "archive_permission_required" and report["requests"] is None
        assert report["coverage"]["counts"]["daily"] == 0
    else:
        assert report["reason"] == "no_open_session" and report["requests"] == 1
        assert "coverage" not in report
    assert not (tmp_path / "PrajnaData").exists()


def test_mainboard_rejects_conflicting_transport_evidence_in_worker_header(
    tmp_path, capsys, monkeypatch
):
    import subprocess
    import time

    def ambiguous(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 0,
            b'{"error":"disconnected","requests":1,'
            b'"transport_disconnected":false,"transport_disconnected":true}\n',
        )

    monkeypatch.setattr(time, "sleep", lambda _: pytest.fail("ambiguous evidence cannot retry"))
    _controlled_worker(monkeypatch, ambiguous)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    assert report["attempts"] == 1 and report["requests"] == 1
    assert report["reason"] == "disconnected"


def test_mainboard_does_not_send_a_request_after_startup_exhausts_budget(
    tmp_path, capsys, monkeypatch
):
    import time

    now = [300.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    _controlled_worker(
        monkeypatch,
        lambda *a, **k: pytest.fail("must not even write to the expired worker's stdin"),
        spawn=lambda: now.__setitem__(0, 480.0),
    )
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    assert report["reason"] == "timeout" and report["attempts"] == 1
    assert report["requests"] is None and "coverage" not in report
    assert not (tmp_path / "PrajnaData").exists()


def test_fixture_has_distinct_origin_pins_and_publication_gate(tmp_path, capsys):
    args = _args(tmp_path, _invented())
    report = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented", code=3
    )
    assert report["data_kind"] == "synthetic" and report["requests"] == 0
    assert report["reason"] == "archive_permission_required"
    assert report["coverage"]["counts"] == {"daily": 6, "status": 6, "securities": 3, "calendar": 2}
    missing = _run(tmp_path, capsys, args, "--execute", code=2)
    assert missing["error"] == "fixture_rejected"
    assert report["coverage"]["first_observation"] == DATES[0]
    assert report["coverage"]["available_through"] == DATES[1]
    assert report["coverage"]["missing_sessions"] == 0
    assert "version_id" not in report and "package_sha256" not in report
    assert not (tmp_path / "PrajnaData").exists()


def _board():
    package = _invented()
    package["directory"] = _table(
        "code,code_name,ipoDate,outDate,type,status",
        [
            ["sh.600083", "Old", "2010-01-05", "2025-06-09", "1", "0"],
            ["sz.000066", "Main", "2010-01-05", "", "1", "1"],
            ["sz.300001", "Other", "2010-01-05", "", "1", "1"],
        ],
    )
    package["bars"] = {
        day: _table(
            "date,code,open,high,low,close,preclose,volume,amount,adjustflag,turn,tradestatus,pctChg,peTTM,pbMRQ,psTTM,pcfNcfTTM,isST",
            [
                [
                    day,
                    code,
                    "10",
                    "11",
                    "8",
                    "9",
                    "9",
                    "100",
                    "950",
                    "3",
                    "0.25",
                    "1",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "0",
                ]
                for code in ["sh.600083", "sz.300001"]
            ],
        )
        for day in DATES
    }
    return package


def _single_day_board():
    packet = _board()
    day = DATES[0]
    packet["calendar"]["rows"] = [[day, "1"]]
    packet["bars"] = {day: packet["bars"][day]}
    return packet, ("--start", day, "--end", day, *MAIN[4:])


@pytest.mark.parametrize(("price", "amount", "flat"), [("9", "", 1), ("", "0.00", 0)])
def test_missing_volume_halt_is_status_only_not_a_zero_or_missing_report(
    tmp_path, capsys, price, amount, flat
):
    from prajna_core.data.market_versions import read_market_version

    packet, scope = _single_day_board()
    bars = packet["bars"][DATES[0]]["rows"]
    halt = bars[0]
    halt[2:12] = [price] * 4 + ["8", "", amount, "3", "", "0"]
    halt[-1] = "1"
    zero = bars[1].copy()
    zero[1], zero[7:11] = "sz.000066", ["0", "0", "3", ""]
    bars.append(zero)
    args = _args(tmp_path, packet, scope)
    report = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
    )
    coverage = report["coverage"]
    assert coverage["counts"] == {"securities": 2, "calendar": 1, "status": 2, "daily": 1}
    assert coverage["missing_volume_halt_rows"] == coverage["suspended_rows"] == 1
    assert coverage["zero_volume_rows"] == coverage["missing_sessions"] == 1
    assert coverage["halt_price_placeholders"] == coverage["unverified_halt_reference_rows"] == flat
    manifest, rows = read_market_version(tmp_path / "PrajnaData", report["version_id"])
    assert [(row["symbol"], row["volume"]) for row in rows["daily"]] == [("000066", 0)]
    assert [r for r in rows["status"] if r["suspended"]] == [
        {"symbol": "600083", "date": DATES[0], "st": True, "suspended": True,
         "available_at": manifest["collected_at"]}
    ]


@pytest.mark.parametrize(
    ("role", "change", "expected"),
    [
        ("directory", "columns", "directory_schema_invalid"),
        ("directory", {"code": "private marker"}, "directory_code_invalid"),
        ("directory", {"code": "sz.600083"}, "directory_code_invalid"),
        ("directory", {"status": "1"}, "directory_status_invalid"),
        ("directory", {"status": "?"}, "directory_status_invalid"),
        ("directory", {"ipoDate": ""}, "listing_date_invalid"),
        ("directory", {"outDate": "private marker"}, "delisting_date_invalid"),
        ("directory", {"outDate": "2010-01-05"}, "listing_interval_invalid"),
        ("directory", "duplicate", "identity_ambiguous"),
        ("directory", {"type": "2"}, "identity_missing"),
        ("daily", "columns", "daily_schema_invalid"),
        ("daily", "empty", "daily_empty"),
        ("daily", "duplicate", "daily_duplicate"),
        ("daily", {"date": DATES[1]}, "daily_date_mismatch"),
        ("daily", {"code": "sh.000001"}, "daily_code_invalid"),
        ("daily", {"adjustflag": "2"}, "daily_basis_invalid"),
        ("daily", {"volume": "10.5"}, "daily_volume_invalid"),
        ("daily", {"tradestatus": "?"}, "daily_flags_invalid"),
        ("daily", {"isST": ""}, "daily_flags_invalid"),
        ("daily", {"tradestatus": "0"}, "suspension_conflict"),
        ("daily", {"turn": "private marker"}, "turnover_invalid"),
        ("directory", {"ipoDate": "2010-01-09"}, "weekend_listing"),
        ("daily", {"volume": "9223372036854775808"}, "daily_volume_invalid"),
        ("daily", {"close": ""}, "price_invalid"),
        ("daily", {"preclose": "0"}, "price_invalid"),
        ("daily", {"high": "9"}, "ohlc_inconsistent"),
        ("daily", {"amount": "private marker"}, "amount_invalid"),
        ("daily", {"amount": "1100.000000000001"}, "amount_volume_inconsistent"),
        ("daily", {"volume": "0", "amount": "0"}, "turnover_invalid"),
    ],
)
def test_mainboard_rejection_identifies_only_the_failed_check(
    tmp_path, capsys, monkeypatch, role, change, expected
):
    import subprocess

    from prajna_core.data.cli import main

    packet, scope = _single_day_board()
    table = packet["directory"] if role == "directory" else packet["bars"][DATES[0]]
    if change == "columns":
        table["fields"].reverse()
    elif change == "empty":
        table["rows"].clear()
    elif change == "duplicate":
        table["rows"].append(table["rows"][0])
    else:
        for field, value in change.items():
            table["rows"][0][table["fields"].index(field)] = value

    def respond(argv, *, input, **kwargs):
        output = _worker_output(input, json.dumps(packet).encode(), requests=3)
        return subprocess.CompletedProcess(argv, 0, output, stderr=b"private marker")

    _controlled_worker(monkeypatch, respond)
    assert main(["acquire-daily", "--workspace", str(tmp_path), *scope, "--execute"]) == 2
    output = capsys.readouterr()
    assert not output.err
    assert json.loads(output.out) == {"status": "error", "stage": "acquire-daily", "error": expected}
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("tradestatus", "1", "daily_volume_invalid"),
        ("isST", "", "daily_flags_invalid"),
        ("adjustflag", "2", "daily_basis_invalid"),
        ("turn", "0", "suspension_conflict"),
        ("amount", "0.000000000001", "suspension_conflict"),
        ("amount", "0e0", "amount_invalid"),
        ("open", "", "price_invalid"),
        ("high", "9.01", "suspension_conflict"),
        ("low", "0", "price_invalid"),
        ("preclose", "0", "price_invalid"),
        ("volume", " ", "daily_volume_invalid"),
        ("volume", "1", "suspension_conflict"),
        ("volume", "0", "amount_invalid"),
        ("code", "sz.000067", "identity_missing"),
        ("date", DATES[1], "daily_date_mismatch"),
    ],
)
def test_empty_halt_rejects_conflicts_instead_of_dropping_evidence(
    tmp_path, capsys, field, value, expected
):
    packet, scope = _single_day_board()
    table = packet["bars"][DATES[0]]
    row = table["rows"][0]
    row[2:12] = ["9"] * 5 + ["", "", "3", "", "0"]
    row[table["fields"].index(field)] = value
    args = _args(tmp_path, packet, scope)
    report = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented", code=2
    )
    assert report == {"status": "error", "stage": "acquire-daily", "error": expected}
    assert not (tmp_path / "PrajnaData").exists()


def test_empty_volume_exception_is_not_available_to_etfs(tmp_path, capsys):
    packet = _invented()
    packet["bars"][FUNDS[0]]["rows"][0][2:] = ["9"] * 5 + ["", "0", "3", "0"]
    report = _run(
        tmp_path, capsys, _args(tmp_path, packet), "--execute", "--synthetic-sdk",
        tmp_path / "invented", code=2,
    )
    assert report["error"] == "normalization_rejected"


@pytest.mark.parametrize("previous", ["traded", "missing"])
def test_empty_halt_checks_only_contiguous_trade_evidence(tmp_path, capsys, previous):
    packet = _board()
    if previous == "missing":
        packet["bars"][DATES[0]]["rows"].pop(0)
    row = packet["bars"][DATES[1]]["rows"][0]
    row[2:12] = ["9", "9.0", "9.00", "9", "8", "", "0", "3", "", "0"]
    args = _args(tmp_path, packet, MAIN)
    report = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented", code=3
    )
    coverage = report["coverage"]
    assert coverage["halt_price_placeholders"] == coverage["missing_volume_halt_rows"] == 1
    assert coverage["unverified_halt_reference_rows"] == int(previous == "missing")
    assert coverage["counts"]["status"] == (1 if previous == "missing" else 2)
    assert coverage["missing_sessions"] == (4 if previous == "missing" else 3)
    if previous == "traded":
        row[2:6] = ["8"] * 4  # Matching preclose is not a match for the last trade.
        report = _run(
            tmp_path, capsys, _args(tmp_path, packet, MAIN), "--execute",
            "--synthetic-sdk", tmp_path / "invented", code=2,
        )
        assert report["error"] == "suspension_conflict"


@pytest.mark.parametrize("expected", ["evidence_outside_listing", "suspension_conflict"])
def test_mainboard_rejects_conflicts_across_days(tmp_path, capsys, expected):
    packet = _board()
    if expected == "evidence_outside_listing":
        packet["directory"]["rows"][0][2] = DATES[1]
    else:
        # The previous actual trade closed at 9. A flat halt at 10 conflicts.
        packet["bars"][DATES[1]]["rows"][0][2:12] = ["10"] * 5 + ["0", "0", "3", "", "0"]
    args = _args(tmp_path, packet, MAIN)
    report = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented",
        *_pin(tmp_path, capsys, args), code=2,
    )
    assert report == {"status": "error", "stage": "acquire-daily", "error": expected}
    assert not (tmp_path / "PrajnaData").exists()


def test_market_width_and_gaps_include_delisted_and_unreported_not_other_board(tmp_path, capsys):
    args = _args(tmp_path, _board(), MAIN)
    report = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented", code=3
    )
    coverage = report["coverage"]
    assert coverage["counts"] == {"daily": 2, "status": 2, "calendar": 2, "securities": 2}
    assert coverage["upstream_daily_rows"] == 4 and coverage["missing_sessions"] == 2
    assert not coverage["historical_membership_verified"]


def _pin(root, capsys, args):
    plan = _run(root, capsys, args, "--preview")
    return ("--archive-reference", "fixture-v1", "--confirm-private-archive", plan["plan_id"])


def test_exact_permission_pinned_before_publish_and_cache_replay(tmp_path, capsys):
    args = _args(tmp_path, _invented())
    pins = _pin(tmp_path, capsys, args)
    packet = tmp_path / "invented"
    wrong = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", packet, *pins[:-1], "f" * 64, code=2
    )
    assert wrong["error"] == "permission_rejected" and not (tmp_path / "PrajnaData").exists()
    accepted = _run(tmp_path, capsys, args, "--execute", "--synthetic-sdk", packet, *pins)
    assert accepted["status"] == "recorded" and accepted["data_kind"] == "synthetic"
    assert_hex(accepted["receipt_id"])
    version = data_report(tmp_path, capsys, "version", "--version", accepted["version_id"])
    assert version["acquisition"]["capture_sha256"] == args[-1] != version["package_sha256"]
    assert version["acquisition"]["plan_id"] == pins[-1]
    assert version["source_assurance"] == "synthetic_capture"
    packet.unlink()
    cached = _run(tmp_path, capsys, args, "--offline", *pins)
    assert cached["version_id"] == accepted["version_id"] and cached["reused"]
    assert cached["requests"] == 0 and cached["collected_at"] == accepted["collected_at"]
    assert cached["coverage"] == accepted["coverage"]
    diagnosed = data_report(
        tmp_path,
        capsys,
        "diagnose",
        "--version",
        accepted["version_id"],
        "--symbols",
        "513300",
        "--fields",
        "etf_close",
        "--purpose",
        "decision",
    )
    assert diagnosed["publication"]["source_assurance"] == "synthetic_capture"
    assert diagnosed["publication"]["collected_at"] == cached["collected_at"]
    lake = tmp_path / "PrajnaData" / "market_data"
    (lake / "daily_sources" / args[-1][:2] / args[-1]).write_bytes(b"changed")
    altered = _run(tmp_path, capsys, args, "--offline", *pins, code=2)
    assert altered["error"] == "archive_rejected"
    data_report(tmp_path, capsys, "version", "--version", accepted["version_id"], code=2)


def test_ordinary_worker_failure_and_rate_limit_do_not_create_evidence(
    tmp_path, capsys, monkeypatch
):
    # External process seam. Never import a provider or contact the network.
    import subprocess

    def fail(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 0, b'{"error":"rate_limit","requests":2}\n')

    monkeypatch.setattr(subprocess, "run", fail)
    report = _run(tmp_path, capsys, ETF, "--execute", code=3)
    assert report["status"] == "paused" and report["reason"] == "rate_limit"
    assert report["requests"] == 2 and report["attempts"] == 1
    assert "version_id" not in report and not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("10001011", "source_policy_stop"),
        ("10001005", "rate_limit"),
        ("10002004", "disconnected"),
        ("10002008", "disconnected"),
        ("10004001", "source_rejected"),
    ],
)
def test_sdk_wire_status_does_not_need_or_expose_provider_text(code, expected):
    result = SimpleNamespace(error_code=code, error_msg="")
    capture, reason = capture_result_set(result, "code", method="query_stock_basic", filters={})
    assert capture is None and reason == expected


def test_non_public_resolution_fails_before_provider_requests(tmp_path, capsys, monkeypatch):
    import subprocess

    def refused(*args, **kwargs):
        assert kwargs["close_fds"] and kwargs["cwd"] == "/"
        assert not any("PRAJNA" in key for key in kwargs["env"])
        return subprocess.CompletedProcess(
            args[0], 0, b'{"error":"non_public_resolution","requests":0}\n'
        )

    monkeypatch.setattr(subprocess, "run", refused)
    report = _run(tmp_path, capsys, ETF, "--execute", code=3)
    assert report["reason"] == "non_public_resolution"
    assert report["requests"] == 0 and report["attempts"] == 1


@pytest.mark.isolation
@pytest.mark.parametrize(
    "failure", [TimeoutExpired("private marker", 35), OSError("private marker")]
)
def test_isolation_probe_failure_stops_with_a_closed_diagnosis(
    tmp_path, capsys, monkeypatch, failure
):
    from unittest.mock import Mock

    from prajna_core.data.cli import main

    probe = Mock(side_effect=failure)
    monkeypatch.setattr("subprocess.run", probe)
    assert main(["acquire-daily", "--workspace", str(tmp_path), *ETF, "--check-isolation"]) == 2
    probe.assert_called_once()
    output = capsys.readouterr()
    assert not output.err
    assert json.loads(output.out) == {
        "status": "error", "stage": "acquire-daily", "error": "isolation_unavailable"
    }
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.isolation
def test_installed_source_isolation_denies_new_connections_and_private_reads(tmp_path, capsys):
    report = _run(tmp_path, capsys, ETF, "--check-isolation")
    assert report["data_kind"] == "synthetic" and report["requests"] == 0
    assert report["status"] == "completed"
    import importlib.util

    expected = "pinned_stream" if importlib.util.find_spec("baostock") else "not_installed"
    assert report["sdk_probe"] == expected
    assert report["progress_channel"] == "verified"
    assert report["isolation"] == {
        "already_connected_stream": "verified",
        "read_private": "denied",
        "connect": "denied",
        "listen": "denied",
    }
    assert "version_id" not in report and not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    "fault",
    [
        "columns",
        "volume",
        "code",
        "listing",
        "adjusted",
        "status",
        "duplicate",
        "missing_day",
        "outside_window",
        "nonfinal",
        "forged_origin",
    ],
)
def test_unusable_capture_never_crosses_archive_gate(tmp_path, capsys, fault):
    packet = _invented()
    row = packet["bars"][FUNDS[0]]["rows"][0]
    if fault == "columns":
        packet["bars"][FUNDS[0]]["fields"].reverse()
    elif fault == "volume":
        row[7] = "1"  # lots, incompatible with same-turnover CNY
    elif fault == "code":
        row[1] = "sz.511260"
    elif fault == "listing":
        packet["directory"][FUNDS[0]]["rows"][0][2] = "2024-04-30"
    elif fault == "adjusted":
        row[9] = "1"
    elif fault == "status":
        row[10] = "0"
    elif fault == "duplicate":
        packet["bars"][FUNDS[0]]["rows"].append(row)
    elif fault == "missing_day":
        packet["calendar"]["rows"].pop()
    elif fault == "outside_window":
        row[0] = "2024-05-06"
    elif fault == "nonfinal":
        packet["directory"][FUNDS[0]]["error_code"] = "429"
    else:
        packet["data_kind"] = "real"
    args = _args(tmp_path, packet)
    report = _run(
        tmp_path,
        capsys,
        args,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
        code=2,
    )
    assert report["error"] == "normalization_rejected"
    assert "version_id" not in report
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("fault", ["short", "hash", "other_plan"])
def test_reject_damaged_worker_handoff_without_any_writes(tmp_path, capsys, monkeypatch, fault):
    import subprocess
    from hashlib import sha256

    def malformed(*args, **kwargs):
        plan_id = json.loads(kwargs["input"])["plan_id"]
        raw = b"{}"
        header = {
            "size": 3 if fault == "short" else 2,
            "requests": 7,
            "sha256": "a" * 64 if fault == "hash" else sha256(raw).hexdigest(),
            "plan_id": "b" * 64 if fault == "other_plan" else plan_id,
        }
        return subprocess.CompletedProcess(args[0], 0, json.dumps(header).encode() + b"\n" + raw)

    monkeypatch.setattr(subprocess, "run", malformed)
    report = _run(tmp_path, capsys, ETF, "--execute", code=2)
    assert report["error"] == "worker_transfer_rejected"
    assert not (tmp_path / "PrajnaData").exists()


def test_disconnection_retries_once_and_never_switches_origin(tmp_path, capsys, monkeypatch):
    import subprocess

    scopes = []

    def disconnect(*args, **kwargs):
        scopes.append(json.loads(kwargs["input"])["plan_id"])
        return subprocess.CompletedProcess(
            args[0],
            0,
            b'{"error":"disconnected","requests":1}\n',
            stderr=b"prajna-acquire-progress-v1 calendar 1 1\n",
        )

    monkeypatch.setattr(subprocess, "run", disconnect)
    report = _run(tmp_path, capsys, ETF, "--execute", code=3)
    assert scopes == [report["plan_id"]] * 2
    assert report["requests"] == report["attempts"] == 2
    assert report["source_progress"] == [
        {
            "attempt": n,
            "outcome": "disconnected",
            "last_observation": {"role": "calendar", "page": 1, "queries_started": 1},
        }
        for n in (1, 2)
    ]
    assert "version_id" not in report and not (tmp_path / "PrajnaData").exists()


def test_held_stock_turnover_and_nonretrospective_clock(tmp_path, capsys):
    from prajna_core.data.market_versions import read_market_version

    packet = _board()
    packet["bars"][DATES[-1]]["rows"][0][2:6] = ["9", "9", "9", "9"]
    packet["bars"][DATES[-1]]["rows"][0][7:12] = ["0", "0", "3", "", "0"]
    args = _args(tmp_path, packet, MAIN)
    report = _run(
        tmp_path,
        capsys,
        args,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
    )
    version = report["version_id"]
    manifest, rows = read_market_version(tmp_path / "PrajnaData", version)
    assert rows["daily"][0]["turnover"] == "0.0025"
    assert len(rows["daily"]) == 1
    assert report["coverage"]["halt_price_placeholders"] == 1
    assert rows["status"][1]["suspended"] is True
    assert all(
        r["available_at"] == manifest["collected_at"] for r in rows["daily"] + rows["status"]
    )
    # A failed independent follow-up cannot damage this version.
    packet["bars"][DATES[-1]]["rows"][0][10] = "12"
    other = _args(tmp_path, packet, MAIN)
    _run(
        tmp_path,
        capsys,
        other,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, other),
        code=2,
    )
    assert data_report(tmp_path, capsys, "version", "--version", version)["status"] == "recorded"
    audit = data_report(tmp_path, capsys, "storage", "space")
    assert report["capture_sha256"] in audit["version_inputs"][version]["sources"]


def test_bad_scope_or_ambiguous_permission_stops_before_requests(tmp_path, capsys, monkeypatch):
    import subprocess

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("must not start collector"))
    for invalid in (
        ETF + ("511260",),
        ETF + ("600000",),
        MAIN[0:3] + ("2024-05-08",) + MAIN[4:],
        MAIN[:-4] + ("--profile", "minimal") + MAIN[-2:],
    ):
        failure = _run(tmp_path, capsys, invalid, "--preview", code=2)
        assert failure["error"] == "plan_rejected"
    plan = _run(tmp_path, capsys, ETF, "--preview")
    for license_ref in ("unknown", "fixture-v1", "unverified"):
        failure = _run(
            tmp_path,
            capsys,
            ETF,
            "--execute",
            "--archive-reference",
            license_ref,
            "--confirm-private-archive",
            plan["plan_id"],
            code=2,
        )
        assert failure["error"] == "permission_rejected"
    _run(tmp_path, capsys, ETF, "--execute", "--archive-reference", "reviewed-id", code=2)
    miss = _run(tmp_path, capsys, ETF, "--offline", code=3)
    assert miss["requests"] == 0 and "version_id" not in miss
    assert not (tmp_path / "PrajnaData").exists()


def test_offline_version_cannot_be_reused_for_different_window_or_origin(tmp_path, capsys):
    args = _args(tmp_path, _invented())
    pins = _pin(tmp_path, capsys, args)
    report = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented", *pins
    )
    assert report["status"] == "recorded"
    different = (*args[:3], DATES[0], *args[4:])
    miss = _run(
        tmp_path, capsys, different, "--offline", *_pin(tmp_path, capsys, different), code=3
    )
    assert miss["requests"] == 0 and "version_id" not in miss
    _run(tmp_path, capsys, ETF, "--offline", *pins, code=2)


def test_receipt_names_bounds_and_separates_reported_zero_from_halt_gap(tmp_path, capsys):
    tables = _invented()
    tables["bars"][FUNDS[0]]["rows"][0][7:9] = ["0", "0"]
    tables["bars"][FUNDS[1]]["rows"][0][2:] = ["", "", "", "", "9", "0", "0", "3", "0"]
    tables["bars"][FUNDS[2]]["rows"].pop()
    args = _args(tmp_path, tables)
    report = _run(
        tmp_path,
        capsys,
        args,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
    )
    assert report["estimate"]["capture_bytes_limit"] == 32 * 1024 * 1024
    assert report["coverage"]["zero_volume_rows"] == 1
    assert report["coverage"]["suspended_rows"] == 1
    assert report["coverage"]["missing_sessions"] == 2
    assert report["coverage"]["upstream_daily_rows"] == 5


def test_documented_synthetic_capture_is_reproducible():
    from hashlib import sha256

    from cli_helpers import repo_root

    raw = (repo_root() / "examples" / "sdk-daily-synthetic.json").read_bytes()
    assert raw == (json.dumps(_invented(), sort_keys=True, separators=(",", ":")) + "\n").encode()
    assert (
        sha256(raw).hexdigest()
        == "08b77a51cf1f23cab5a49cb39b33160a00664087b523837e7c1c7b9fe0954e16"
    )


def test_reuse_does_not_read_unrelated_manifest_and_minimal_keeps_origin(tmp_path, capsys):
    tables = _invented()
    args = _args(tmp_path, tables)
    pins = _pin(tmp_path, capsys, args)
    first = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented", *pins
    )
    tables["bars"][FUNDS[0]]["rows"][0][3] = "12"
    other = _args(tmp_path, tables)
    second = _run(
        tmp_path,
        capsys,
        other,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, other),
    )
    manifest = tmp_path / "PrajnaData" / "market_data" / "daily_versions"
    bad = second["version_id"]
    (manifest / bad[:2] / bad).write_text("invalid")
    cached = _run(tmp_path, capsys, args, "--offline", *pins)
    assert cached["requests"] == 0 and cached["version_id"] == first["version_id"]
    projected = data_report(
        tmp_path, capsys, "minimal-etf", "--symbol", "511260", "--version", cached["version_id"]
    )
    assert projected["source_assurance"] == "synthetic_capture"
    assert list(projected["securities"]) == ["511260"] and "acquisition" not in projected


def test_halt_requires_consistent_zero_and_flat_reference_prices(tmp_path, capsys):
    tables = _invented()
    tables["bars"][FUNDS[0]]["rows"][0][7:11] = ["0", "0", "3", "0"]
    args = _args(tmp_path, tables)
    _run(
        tmp_path,
        capsys,
        args,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
        code=2,
    )
    assert not (tmp_path / "PrajnaData").exists()


def test_halt_reference_must_match_previous_actual_trade_not_exchange_preclose(tmp_path, capsys):
    data = _invented()
    # Placeholders report 9, previous actual close 9; exchange reference at
    # the halt row differs and must not be used instead.
    rows = data["bars"][FUNDS[0]]["rows"]
    rows[1][2:] = ["9", "9.0", "9.00", "9", "8", "0", "0", "3", "0"]
    args = _args(tmp_path, data)
    ready = _run(
        tmp_path,
        capsys,
        args,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
    )
    assert ready["coverage"]["halt_price_placeholders"] == 1
    assert ready["coverage"]["missing_sessions"] == 1
    assert ready["coverage"]["unverified_halt_reference_rows"] == 0
    rows[1][2:6] = ["8", "8", "8", "8"]
    wrong = _args(tmp_path, data)
    _run(
        tmp_path,
        capsys,
        wrong,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, wrong),
        code=2,
    )


def test_worker_rejects_echo_and_page_conflicts_before_capture(tmp_path, capsys, monkeypatch):
    # Exercise the pinned SDK result-state interface without network, then
    # feed the worker's return envelope to the ordinary operator CLI.
    import subprocess

    result = SimpleNamespace(
        fields=["code"],
        error_code="0",
        error_msg="",
        method="query_stock_basic",
        code="sz.511260",
        code_name="",
        user_id="anonymous",
        cur_page_num="1",
        per_page_count="2000",
        data=[["sh.511260"]],
    )

    def relay(*args, **kwargs):
        _, reason = capture_result_set(
            result, "code", method="query_stock_basic", filters={"code": "sh.511260"}
        )
        body = {"requests": 1, "error": reason}
        return subprocess.CompletedProcess(args[0], 0, json.dumps(body).encode() + b"\n")

    monkeypatch.setattr(subprocess, "run", relay)
    report = _run(tmp_path, capsys, ETF, "--execute", code=3)
    assert report["reason"] == "response_echo_mismatch"
    result.code = "sh.511260"
    result.per_page_count = "500"
    assert _run(tmp_path, capsys, ETF, "--execute", code=3)["reason"] == "invalid_page"
    result.per_page_count = "2000"
    result.data = [["sh.511260"]] * 2000
    assert _run(tmp_path, capsys, ETF, "--execute", code=3)["reason"] == "invalid_page"
    assert not (tmp_path / "PrajnaData").exists()


def test_acquisition_link_transfers_with_backup_and_fails_closed_on_repoint(tmp_path, capsys):
    args = _args(tmp_path, _invented())
    pins = _pin(tmp_path, capsys, args)
    prior = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented", *pins
    )
    backup = tmp_path / "backup"
    snapshot = data_report(tmp_path, capsys, "storage", "backup", "--to", backup)
    assert snapshot["acquisition_inputs"] == {prior["request_id"]: prior["version_id"]}
    restored = tmp_path / "restored"
    restored.mkdir()
    data_report(
        restored,
        capsys,
        "storage",
        "restore",
        "--from",
        backup,
        "--sha256",
        snapshot["snapshot_sha256"],
    )
    match = _run(restored, capsys, args, "--offline", *pins)
    assert match["requests"] == 0 and match["version_id"] == prior["version_id"]
    assert (
        match["capture_sha256"] == prior["capture_sha256"]
        and match["collected_at"] == prior["collected_at"]
    )
    request = prior["request_id"]
    link = restored / "PrajnaData" / "market_data" / "daily_acquisitions" / request[:2] / request
    link.write_text("a" * 64)
    _run(restored, capsys, args, "--execute", *pins, code=2)
    # Repointing the request does not modify the original version.
    assert (
        data_report(restored, capsys, "version", "--version", prior["version_id"])["status"]
        == "recorded"
    )


def test_unanchored_halt_placeholder_is_reported_but_not_a_bar(tmp_path, capsys):
    data = _invented()
    data["bars"][FUNDS[0]]["rows"][0][2:] = ["9", "9", "9", "9", "8", "0", "0", "3", "0"]
    args = _args(tmp_path, data)
    report = _run(
        tmp_path,
        capsys,
        args,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
    )
    assert report["coverage"]["unverified_halt_reference_rows"] == 1
    assert report["coverage"]["counts"]["daily"] == 5
    assert report["coverage"]["counts"]["status"] == 6


def test_only_halted_etfs_report_untradable_coverage_without_publishing(tmp_path, capsys):
    tables = _invented()
    for table in tables["bars"].values():
        for row in table["rows"]:
            row[2:] = ["9", "9", "9", "9", "9", "0", "0", "3", "0"]
    args = _args(tmp_path, tables)
    report = _run(
        tmp_path,
        capsys,
        args,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
        code=3,
    )
    assert report["reason"] == "no_publishable_daily_rows"
    assert report["coverage"]["counts"]["daily"] == 0
    assert report["coverage"]["counts"]["status"] == 6
    assert report["coverage"]["available_through"] is None
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("fault", [None, "stationary", "changed_capacity", "wrong_method"])
def test_worker_directory_needs_a_consistent_terminal_page(fault):

    # BaoStock 0.9.4's returned ResultData for an uncoded basic query.
    result = SimpleNamespace(
        code="",
        code_name="",
        fields=["code"],
        error_code="0",
        error_msg="",
        user_id="anonymous",
        method="query_stock_basic",
        data=[["sh.600000"]] * 2000,
        cur_page_num="1",
        per_page_count="2000",
    )

    reads = []

    def advance(result):
        reads.append(result.cur_page_num)
        if fault == "changed_capacity":
            result.per_page_count = "100"
        if fault == "wrong_method":
            result.method = "query_trade_dates"
        if fault != "stationary":
            result.cur_page_num = "2"
        result.data = []
        return False

    capture, reason = capture_result_set(
        result, "code", method="query_stock_basic", filters={}, advance=advance
    )
    if fault is None:
        assert reason is None
        assert capture["error_code"] == "0" and len(capture["rows"]) == 2000
    else:
        assert capture is None and reason == "invalid_page"
    assert reads == ["1"]


@pytest.mark.parametrize("legacy", [False, True])
def test_missing_lookup_still_has_positive_acquisition_evidence(tmp_path, capsys, legacy):
    args = _args(tmp_path, _invented())
    pins = _pin(tmp_path, capsys, args)
    acquired = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented", *pins
    )
    request, version = acquired["request_id"], acquired["version_id"]
    lake = tmp_path / "PrajnaData" / "market_data"
    (lake / "daily_acquisitions" / request[:2] / request).unlink()
    if legacy:
        witness = lake / "daily_acquisition_commits" / request[:2] / request
        if witness.exists():
            witness.unlink()
    else:
        receipt = acquired["receipt_id"]
        (lake / "pack_receipts" / receipt[:2] / receipt).unlink()
    (tmp_path / "invented").unlink()
    replay = _run(tmp_path, capsys, args, "--execute", *pins)
    assert replay["version_id"] == version and replay["requests"] == 0
    assert replay["collected_at"] == acquired["collected_at"]
    snapshot = data_report(tmp_path, capsys, "storage", "backup", "--to", tmp_path / "backup")
    assert snapshot["acquisition_inputs"][request] == version
    restored = tmp_path / "restored"
    restored.mkdir()
    data_report(
        restored,
        capsys,
        "storage",
        "restore",
        "--from",
        tmp_path / "backup",
        "--sha256",
        snapshot["snapshot_sha256"],
    )
    retry = _run(restored, capsys, args, "--offline", *pins)
    assert retry["version_id"] == version and retry["requests"] == 0


def test_normal_zero_volume_session_does_not_erase_previous_actual_trade(tmp_path, capsys):
    tables = _invented()
    dates = ["2024-04-26", "2024-04-29", "2024-04-30"]
    tables["calendar"]["rows"] = [
        ["2024-04-26", "1"],
        ["2024-04-27", "0"],
        ["2024-04-28", "0"],
        ["2024-04-29", "1"],
        ["2024-04-30", "1"],
    ]
    for table in tables["bars"].values():
        old = table["rows"][0].copy()
        old[0] = dates[0]
        table["rows"].insert(0, old)
    target = tables["bars"][FUNDS[0]]["rows"]
    target[1][7:9] = ["0", "0"]
    target[2][2:] = ["8", "8", "8", "8", "8", "0", "0", "3", "0"]
    days = ("--start", dates[0], "--end", dates[-1])
    args = _args(tmp_path, tables, (*days, *ETF[4:]))
    _run(
        tmp_path,
        capsys,
        args,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
        code=2,
    )
    assert not (tmp_path / "PrajnaData").exists()
    target[2][2:6] = ["9", "9", "9", "9"]
    args = _args(tmp_path, tables, (*days, *ETF[4:]))
    verified = _run(
        tmp_path,
        capsys,
        args,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
    )
    assert verified["coverage"]["unverified_halt_reference_rows"] == 0


def test_directory_code_name_echo_cannot_narrow_requested_population(tmp_path, capsys, monkeypatch):
    import subprocess

    def query_stock_basic():
        return SimpleNamespace(
            code="",
            code_name="an unsolicited name filter",
            fields=["code"],
            error_code="0",
            error_msg="",
            user_id="anonymous",
            method="query_stock_basic",
            data=[["sh.600000"]],
            cur_page_num="1",
            per_page_count="2000",
        )

    def relay(*args, **kwargs):
        _, reason = capture_result_set(
            query_stock_basic(), "code", method="query_stock_basic", filters={}
        )
        body = {"requests": 1, "error": reason}
        return subprocess.CompletedProcess(args[0], 0, json.dumps(body).encode() + b"\n")

    _controlled_worker(monkeypatch, relay)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    assert report["reason"] == "response_echo_mismatch"
    assert not (tmp_path / "PrajnaData").exists()


def test_interrupted_write_after_durable_pin_cannot_refetch_or_publish(
    tmp_path, capsys, monkeypatch
):
    from prajna_core.adapters import legacy_v1

    args = _args(tmp_path, _invented())
    pins = _pin(tmp_path, capsys, args)
    original = legacy_v1.archive_raw

    def stop_before_payload(lake, payload, path):
        if path.startswith("daily_sources/"):
            raise OSError("synthetic interrupted writer")
        return original(lake, payload, path)

    monkeypatch.setattr(legacy_v1, "archive_raw", stop_before_payload)
    interrupted = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented", *pins, code=2
    )
    assert interrupted["error"] == "unknown"
    lake = tmp_path / "PrajnaData" / "market_data"
    assert len(list((lake / "daily_acquisition_commits").glob("*/*"))) == 1
    assert not (lake / "daily_sources").exists() and not (lake / "daily_versions").exists()
    monkeypatch.setattr(legacy_v1, "archive_raw", original)
    again = _run(
        tmp_path, capsys, args, "--execute", "--synthetic-sdk", tmp_path / "invented", *pins, code=2
    )
    assert again == {
        "status": "error", "stage": "acquire-daily", "error": "publication_incomplete"
    }
    data_report(tmp_path, capsys, "storage", "backup", "--to", tmp_path / "backup", code=2)
    assert not (tmp_path / "backup").exists()
    assert not (lake / "daily_sources").exists() and not (lake / "daily_versions").exists()


def test_loss_of_all_binding_copies_cannot_look_like_successful_backup(tmp_path, capsys):
    args = _args(tmp_path, _invented())
    acquired = _run(
        tmp_path,
        capsys,
        args,
        "--execute",
        "--synthetic-sdk",
        tmp_path / "invented",
        *_pin(tmp_path, capsys, args),
    )
    request, receipt_id = acquired["request_id"], acquired["receipt_id"]
    lake = tmp_path / "PrajnaData" / "market_data"
    for group, key in (
        ("daily_acquisition_commits", request),
        ("daily_acquisitions", request),
        ("pack_receipts", receipt_id),
    ):
        (lake / group / key[:2] / key).unlink()
    report = data_report(tmp_path, capsys, "storage", "backup", "--to", tmp_path / "backup", code=2)
    assert "Missing acquisition binding" in report["error"]
    assert not (tmp_path / "backup").exists()
    assert (
        data_report(tmp_path, capsys, "version", "--version", acquired["version_id"])["status"]
        == "recorded"
    )


def test_recovery_from_legacy_receipt_ignores_unrelated_corruption(tmp_path, capsys):
    tables = _invented()
    args = _args(tmp_path, tables)
    pins = _pin(tmp_path, capsys, args)
    path = tmp_path / "invented"
    run = _run(tmp_path, capsys, args, "--execute", "--synthetic-sdk", path, *pins)
    tables["bars"][FUNDS[1]]["rows"][0][3] = "12"
    other = _args(tmp_path, tables)
    other_run = _run(
        tmp_path,
        capsys,
        other,
        "--execute",
        "--synthetic-sdk",
        path,
        *_pin(tmp_path, capsys, other),
    )
    request = run["request_id"]
    lake = tmp_path / "PrajnaData" / "market_data"
    for group in ("daily_acquisitions", "daily_acquisition_commits"):
        (lake / group / request[:2] / request).unlink()
    bad = other_run["version_id"]
    (lake / "daily_versions" / bad[:2] / bad).write_text("broken")
    bad = other_run["receipt_id"]
    (lake / "pack_receipts" / bad[:2] / bad).write_text("broken")
    replay = _run(tmp_path, capsys, args, "--offline", *pins)
    assert replay["version_id"] == run["version_id"] and replay["requests"] == 0


@pytest.mark.parametrize(
    "case, reason",
    [
        ("row_proves_unadjusted", None),
        ("wrong_nonblank_header", "response_echo_mismatch"),
        ("none_header", "response_echo_mismatch"),
        ("mixed_row_basis", "response_echo_mismatch"),
        ("blank_row_basis", "response_echo_mismatch"),
        ("short_row", "response_echo_mismatch"),
        ("missing_column", "response_echo_mismatch"),
        ("empty", "response_echo_mismatch"),
        ("other_basis", "response_echo_mismatch"),
        ("wrong_code", "response_echo_mismatch"),
        ("wrong_start", "response_echo_mismatch"),
        ("wrong_end", "response_echo_mismatch"),
        ("wrong_frequency", "response_echo_mismatch"),
        ("full_page", "invalid_page"),
        ("bad_terminal_page", "invalid_page"),
        ("late_adjusted_row", "response_echo_mismatch"),
    ],
)
def test_etf_daily_blank_adjustment_echo_needs_complete_exact_row_evidence(case, reason):
    filters = {
        "code": "sh.511260",
        "start_date": "2024-04-29",
        "end_date": "2024-04-30",
        "frequency": "d",
        "adjustflag": "3",
    }
    result = SimpleNamespace(
        **{k: v for k, v in filters.items() if k != "adjustflag"},
        adjustflag="",
        fields=["date", "code", "adjustflag"],
        error_code="0",
        error_msg="",
        method="query_history_k_data_plus",
        user_id="anonymous",
        cur_page_num="1",
        per_page_count="2000",
        data=[["2024-04-29", "sh.511260", "3"], ["2024-04-30", "sh.511260", "3"]],
    )
    advance = None
    if case == "wrong_nonblank_header":
        result.adjustflag = "2"
    elif case == "none_header":
        result.adjustflag = None
    elif case == "mixed_row_basis":
        result.data[-1][-1] = "2"
    elif case == "blank_row_basis":
        result.data[-1][-1] = ""
    elif case == "short_row":
        result.data[-1].pop()
    elif case == "missing_column":
        result.fields.pop()
    elif case == "empty":
        result.data.clear()
    elif case == "other_basis":
        filters["adjustflag"] = "2"
        for row in result.data:
            row[-1] = "2"
    elif case == "wrong_code":
        result.code = "sz.511260"
    elif case == "wrong_start":
        result.start_date = "2024-04-28"
    elif case == "wrong_end":
        result.end_date = "2024-05-01"
    elif case == "wrong_frequency":
        result.frequency = "w"
    elif case in ("full_page", "bad_terminal_page", "late_adjusted_row"):
        result.data = result.data[:1] * 2000
        if case != "full_page":

            def advance(result):
                if case == "late_adjusted_row":
                    result.cur_page_num = "2"
                result.data = [["2024-04-30", "sh.511260", "2"]]
                return True

    captured, actual_reason = capture_result_set(
        result,
        ",".join(result.fields),
        method=result.method,
        filters=filters,
        advance=advance,
    )
    assert actual_reason == reason
    if reason:
        assert captured is None
    else:
        assert captured["rows"] == [
            ["2024-04-29", "sh.511260", "3"],
            ["2024-04-30", "sh.511260", "3"],
        ]
        assert result.adjustflag == ""  # Do not rewrite evidence or manufacture an echo.


def test_etf_timeout_reports_last_safe_stage_of_each_of_two_attempts(
    tmp_path, capsys, monkeypatch
):
    import subprocess

    errors = iter(
        [
            b"prajna-acquire-progress-v1 resolve_connect 0 0\n"
            b"prajna-acquire-progress-v1 login 0 0\n"
            b"prajna-acquire-progress-v1 calendar 1 1\n"
            b"prajna-acquire-progress-v1 security_directory 1 2\n"
            b"prajna-acquire-progress-v1 selected_etf_daily 1 3\n"
            b"prajna-acquire-progress-v1 security_directory 1 4",  # torn on kill
            b"prajna-acquire-progress-v1 resolve_connect 0 0\n"
            b"prajna-acquire-progress-v1 login 0 0\n"
            b"prajna-acquire-progress-v1 calendar 1 1\n"
            b"prajna-acquire-progress-v1 security_directory 1 2\n"
            b"prajna-acquire-progress-v1 terminal 0 2",  # torn cleanup marker
        ]
    )

    def wait(*args, **kwargs):
        assert kwargs["timeout"] == 35
        raise subprocess.TimeoutExpired(
            args[0], 35, output=b"unverified partial payload", stderr=next(errors)
        )

    monkeypatch.setattr(subprocess, "run", wait)
    report = _run(tmp_path, capsys, ETF, "--execute", code=3)
    assert report["reason"] == "timeout" and report["attempts"] == 2
    assert report["requests"] is None
    assert report["source_progress"] == [
        {
            "attempt": 1,
            "outcome": "timeout",
            "last_observation": {"role": "selected_etf_daily", "page": 1, "queries_started": 3},
        },
        {
            "attempt": 2,
            "outcome": "timeout",
            "last_observation": {"role": "security_directory", "page": 1, "queries_started": 2},
        },
    ]
    assert not {"coverage", "version_id", "capture_sha256", "receipt_id"} & report.keys()
    assert not (tmp_path / "PrajnaData").exists()


def test_progress_relay_ignores_unapproved_fields_pages_and_trailing_text(
    tmp_path, capsys, monkeypatch
):
    import subprocess

    stderr = (
        b"SDK exception secret IP price checksum and symbol\n"
        b"prajna-acquire-progress-v1 resolve_connect 0 0\n"
        b"prajna-acquire-progress-v1 selected_etf_daily 1 3 511260-data\n"
        b"prajna-acquire-progress-v1 secret-symbol 1 3\n"
        b"prajna-acquire-progress-v1 calendar 1 1\n"
    )

    def pause(*args, **kwargs):
        return subprocess.CompletedProcess(
            args[0], 0, b'{"error":"rate_limit","requests":1}\n', stderr=stderr
        )

    monkeypatch.setattr(subprocess, "run", pause)
    report = _run(tmp_path, capsys, ETF, "--execute", code=3)
    assert report["status"] == "paused" and report["requests"] == 1
    assert report["source_progress"] == [
        {
            "attempt": 1,
            "outcome": "rate_limit",
            "last_observation": {"role": "calendar", "page": 1, "queries_started": 1},
        }
    ]
    displayed = json.dumps(report)
    assert not any(term in displayed for term in ("secret", "checksum", "511260-data"))


def test_positive_captured_output_unchanged_with_sanitized_progress(tmp_path, capsys, monkeypatch):
    import subprocess

    def captured(argv, *, input, **kwargs):
        return subprocess.CompletedProcess(
            argv,
            0,
            _worker_output(input, json.dumps(_invented()).encode(), requests=7),
            stderr=b"prajna-acquire-progress-v1 terminal 0 7\n",
        )

    monkeypatch.setattr(subprocess, "run", captured)
    # Controlled transport fixture only. No archival flags, data file or
    # live network. Progress does not change the CLI's verified verdict.
    report = _run(tmp_path, capsys, ETF, "--execute", code=3)
    assert report["reason"] == "archive_permission_required"
    assert report["coverage"]["counts"]["daily"] == 6 and report["requests"] == 7
    assert report["source_progress"] == [
        {
            "attempt": 1,
            "outcome": "transferred",
            "last_observation": None,
            "terminal_observation": {"role": "terminal", "page": 0, "queries_started": 7},
        }
    ]
    assert not {"version_id", "receipt_id", "capture_sha256"} & report.keys()
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("oversized", [False, True])
def test_terminal_progress_never_substitutes_for_final_result(
    tmp_path, capsys, monkeypatch, oversized
):
    import subprocess

    def wait(*args, **kwargs):
        raise subprocess.TimeoutExpired(
            args[0],
            35,
            output=b"synthetic line should not be echoed",
            stderr=b"prajna-acquire-progress-v1 terminal 0 3\n"
            + (b"x" * 4096 if oversized else b""),
        )

    _controlled_worker(monkeypatch, wait)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    assert report["reason"] == "timeout" and report["requests"] is None
    expected = (
        {}
        if oversized
        else {"terminal_observation": {"role": "terminal", "page": 0, "queries_started": 3}}
    )
    assert report["attempts"] == 1
    assert report["source_progress"] == [
        {"attempt": 1, "outcome": "timeout", "last_observation": None, **expected}
    ]
    assert not {"coverage", "version_id", "receipt_id", "capture_sha256"} & report.keys()
    assert not (tmp_path / "PrajnaData").exists()


def test_invalid_page_preserves_substantive_stage_and_separate_cleanup(
    tmp_path, capsys, monkeypatch
):
    import subprocess

    def rejected(*args, **kwargs):
        return subprocess.CompletedProcess(
            args[0],
            0,
            b'{"error":"invalid_page","page_issue":"page_not_advanced","requests":3}\n',
            stderr=(
                b"prajna-acquire-progress-v1 resolve_connect 0 0\n"
                b"prajna-acquire-progress-v1 login 0 0\n"
                b"prajna-acquire-progress-v1 calendar 1 1\n"
                b"prajna-acquire-progress-v1 security_directory 1 2\n"
                b"prajna-acquire-progress-v1 security_directory 2 3\n"
                b"prajna-acquire-progress-v1 terminal 0 3\n"
            ),
        )

    _controlled_worker(monkeypatch, rejected)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    assert report["reason"] == "invalid_page" and report["requests"] == 3
    assert report["source_progress"] == [
        {
            "attempt": 1,
            "outcome": "invalid_page",
            "page_issue": "page_not_advanced",
            "failure_site": {"role": "security_directory", "page": 2},
            "last_observation": {"role": "security_directory", "page": 2, "queries_started": 3},
            "terminal_observation": {"role": "terminal", "page": 0, "queries_started": 3},
        }
    ]
    assert "coverage" not in report and not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    "observed, expected",
    [
        ({"method": None}, "page_identity_unverifiable"),
        ({"user_id": "synthetic-wrong-scope"}, "page_identity_mismatch"),
        ({"cur_page_num": "?"}, "page_index_unverifiable"),
        ({"cur_page_num": "2"}, "page_index_mismatch"),
        ({"per_page_count": ""}, "page_capacity_unverifiable"),
        ({"per_page_count": "100"}, "page_capacity_mismatch"),
        ({"data": {"unexpected": True}}, "page_rows_unverifiable"),
        ({"data": [["x"]] * 2001}, "page_row_count_exceeds_capacity"),
        ({"data": [["x"]] * 2000}, "page_continuation_unavailable"),
    ],
)
def test_sdk_page_refusal_uses_fixed_reason_tokens(observed, expected):
    fields = {
        "fields": ["code"],
        "error_code": "0",
        "error_msg": "",
        "code": "",
        "code_name": "",
        "method": "query_stock_basic",
        "user_id": "anonymous",
        "cur_page_num": "1",
        "per_page_count": "2000",
        "data": [["sh.600000"]],
        **observed,
    }
    reasons = []
    table, reason = capture_result_set(
        SimpleNamespace(**fields),
        "code",
        method="query_stock_basic",
        filters={},
        on_page_issue=reasons.append,
    )
    assert not table and reason == "invalid_page" and reasons == [expected]


def test_mainboard_stream_caps_each_send_and_receive_at_remaining_time(monkeypatch):
    import time

    now = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    limits = []
    stream = SimpleNamespace(
        settimeout=limits.append, sendall=lambda data: None, recv=lambda size: b"ok"
    )
    board = SingleStream(stream, deadline=280.0)
    board.send(b"request")
    board.recv(2)
    now[0] = 258.5
    board.send(b"continuation")
    now[0] = 279.75
    board.recv(2)
    assert limits == [30, 30, 21.5, 0.25]
    # ETF and the isolation probe keep the preconnected socket's own timeout.
    other = SingleStream(stream)
    other.send(b"request")
    other.recv(2)
    assert len(limits) == 4


def _directory_continuation(stream, advance):
    result = SimpleNamespace(
        fields=["code"], error_code="0", error_msg="", code="", code_name="",
        user_id="anonymous", method="query_stock_basic", cur_page_num="1",
        per_page_count="2000", data=[["x"]] * 2000,
    )

    issues = []
    table, reason = capture_result_set(
        result, "code", method="query_stock_basic", filters={},
        advance=advance, transport=stream, on_page_issue=issues.append,
    )
    assert table is None
    return reason, issues


@pytest.mark.parametrize(
    "send_error, recv_error, expected",
    [
        (None, None, "disconnected"),
        (None, ConnectionResetError, "disconnected"),
        (None, TimeoutError, "socket_timeout"),
        (BrokenPipeError, None, "disconnected"),
        (TimeoutError, None, "socket_timeout"),
    ],
)
def test_directory_continuation_socket_failure_is_not_a_page_error(send_error, recv_error, expected):
    def sendall(data):
        if send_error:
            raise send_error

    def receive(size):
        if send_error:
            pytest.fail("unexpected receive after send failure")
        if recv_error:
            raise recv_error
        return b""

    stream = SingleStream(SimpleNamespace(sendall=sendall, recv=receive))

    def advance(current):
        # BaoStock 0.9.4 swallows socket exceptions and leaves the previous page intact.
        try:
            stream.send(b"synthetic")
            stream.recv(8192)
        except OSError:
            return False
        pytest.fail("expected a failed exchange")

    assert _directory_continuation(stream, advance) == (expected, [])


@pytest.mark.parametrize(
    "changed, expected",
    [
        ({"user_id": "other"}, "invalid_page"),
        ({"method": "other"}, "invalid_page"),
        ({"per_page_count": "1"}, "invalid_page"),
        ({"cur_page_num": "2", "data": []}, "invalid_page"),
        ({"error_code": "10002004"}, "invalid_page"),
        ({"error_code": "10001011"}, "source_policy_stop"),
        ({"error_code": "429"}, "rate_limit"),
    ],
)
def test_directory_socket_failure_cannot_override_a_conflicting_reply(changed, expected):
    stream = SingleStream(SimpleNamespace(sendall=lambda data: None, recv=lambda size: b""))

    def advance(current):
        stream.send(b"synthetic")
        with pytest.raises(ConnectionError):
            stream.recv(8192)
        vars(current).update(changed)
        return False

    issues = ["page_advance_inconsistent"] if expected == "invalid_page" else []
    assert _directory_continuation(stream, advance) == (expected, issues)


def test_directory_continuation_decode_error_keeps_the_page_diagnosis():
    stream = SingleStream(SimpleNamespace(sendall=lambda data: None, recv=lambda size: b"\xff"))

    def advance(current):
        stream.send(b"synthetic")
        with pytest.raises(UnicodeDecodeError):
            stream.recv(8192).decode()
        return False

    assert _directory_continuation(stream, advance) == ("invalid_page", ["page_not_advanced"])


def test_directory_continuation_cannot_borrow_an_earlier_eof():
    stream = SingleStream(SimpleNamespace(sendall=lambda data: None, recv=lambda size: b""))
    stream.send(b"earlier")
    with pytest.raises(ConnectionError):
        stream.recv(8192)
    reason, _ = _directory_continuation(stream, lambda current: False)
    assert reason == "invalid_page"


@pytest.mark.parametrize(
    "new_index, advanced, rows, expected",
    [
        ("1", False, [], "page_not_advanced"),
        ("3", True, [["x"]], "page_index_mismatch"),
        ("", False, [], "page_index_unverifiable"),
        ("2", False, [["x"]], "page_advance_inconsistent"),
    ],
)
def test_advanced_page_diagnostics_distinguish_a_stationary_result_from_a_normal_end(
    new_index, advanced, rows, expected
):
    result = SimpleNamespace(
        fields=["code"],
        error_code="0",
        error_msg="",
        code="",
        code_name="",
        user_id="anonymous",
        method="query_stock_basic",
        cur_page_num="1",
        per_page_count="2000",
        data=[["x"]] * 2000,
    )

    def advance(current):
        current.cur_page_num = new_index
        current.data = rows
        return advanced

    reasons = []
    table, reason = capture_result_set(
        result,
        "code",
        method="query_stock_basic",
        filters={},
        advance=advance,
        on_page_issue=reasons.append,
    )
    assert table is None and reason == "invalid_page" and reasons == [expected]


@pytest.mark.parametrize(
    "error, issue",
    [
        ("invalid_page", "vendor phrase with sensitive input"),
        ("invalid_page", {"user": "synthetic fake identity"}),
        ("rate_limit", "page_not_advanced"),
    ],
)
def test_page_issue_is_only_exposed_as_an_allowed_invalid_page_diagnosis(
    tmp_path, capsys, monkeypatch, error, issue
):
    import subprocess

    def rejected(*args, **kwargs):
        body = {"error": error, "page_issue": issue, "requests": 1}
        return subprocess.CompletedProcess(
            args[0],
            0,
            json.dumps(body).encode() + b"\n",
            stderr=b"prajna-acquire-progress-v1 calendar 1 1\n",
        )

    _controlled_worker(monkeypatch, rejected)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    assert report["reason"] == error
    assert report["source_progress"] == [
        {
            "attempt": 1,
            "outcome": error,
            "last_observation": {"role": "calendar", "page": 1, "queries_started": 1},
        }
    ]
    assert not (tmp_path / "PrajnaData").exists()


def test_full_sixteenth_page_still_stops_before_any_seventeenth_page():
    result = SimpleNamespace(
        fields=["code"],
        error_code="0",
        error_msg="",
        code="",
        code_name="",
        user_id="anonymous",
        method="query_stock_basic",
        cur_page_num="1",
        per_page_count="2000",
        data=[["x"]] * 2000,
    )
    advanced_pages = []

    def advance(current):
        index = int(current.cur_page_num) + 1
        advanced_pages.append(index)
        current.cur_page_num = str(index)
        return True

    diagnosis = []
    capture, reason = capture_result_set(
        result,
        "code",
        method="query_stock_basic",
        filters={},
        advance=advance,
        on_page_issue=diagnosis.append,
    )
    assert capture is None and reason == "invalid_page" and diagnosis == ["page_limit_reached"]
    assert advanced_pages == list(range(2, 17))


@pytest.mark.parametrize(
    "frames",
    [
        [
            "calendar 1 1",
            "security_directory 1 2",
            "security_directory 2 3",
            "all_a_date_slice 1 3",
            "terminal 0 3",
        ],
        ["calendar 1 1", "security_directory 2 2", "terminal 0 3"],
        ["calendar 1 1", "security_directory 1 2", "security_directory 2 3", "terminal 0 4"],
    ],
)
def test_contradictory_source_progress_cannot_supply_a_failure_site(
    tmp_path, capsys, monkeypatch, frames
):
    import subprocess

    def rejected(*args, **kwargs):
        wire = "".join(f"prajna-acquire-progress-v1 {frame}\n" for frame in frames)
        return subprocess.CompletedProcess(
            args[0],
            0,
            b'{"error":"invalid_page","page_issue":"page_not_advanced","requests":3}\n',
            stderr=wire.encode(),
        )

    _controlled_worker(monkeypatch, rejected)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    assert report["reason"] == "invalid_page" and report["requests"] == 3
    assert report["source_progress"] == [
        {
            "attempt": 1,
            "outcome": "invalid_page",
            "last_observation": None,
        }
    ]
    assert "coverage" not in report and not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    "frames, expected_role",
    [
        (["security_directory 2 3", "terminal 0 3"], "security_directory"),
        (
            ["calendar 1 1", "security_directory 1 2", "all_a_date_slice 1 3", "terminal 0 3"],
            "all_a_date_slice",
        ),
        (
            ["calendar 1 1", "security_directory 1 2", "security_directory 2 3"],
            "security_directory",
        ),
    ],
)
def test_missing_prefix_or_nonpaged_reason_never_proves_a_failure_site(
    tmp_path, capsys, monkeypatch, frames, expected_role
):
    import subprocess

    def rejected(*args, **kwargs):
        wire = "".join(f"prajna-acquire-progress-v1 {frame}\n" for frame in frames)
        return subprocess.CompletedProcess(
            args[0],
            0,
            b'{"error":"invalid_page","page_issue":"page_not_advanced","requests":3}\n',
            stderr=wire.encode(),
        )

    _controlled_worker(monkeypatch, rejected)
    report = _run(tmp_path, capsys, MAIN, "--execute", code=3)
    (attempt,) = report["source_progress"]
    assert report["reason"] == "invalid_page" and report["requests"] == 3
    assert attempt["last_observation"]["role"] == expected_role
    assert not {"failure_site", "page_issue"} & attempt.keys()
    assert "coverage" not in report and not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    "last, issue, expected_observation, expected_site",
    [
        (
            "selected_etf_daily 1 5",
            "page_continuation_unavailable",
            "selected_etf_daily",
            {"role": "selected_etf_daily", "page": 1},
        ),
        ("selected_etf_daily 1 5", "page_not_advanced", "selected_etf_daily", None),
        ("security_directory 1 5", "page_continuation_unavailable", None, None),
        ("all_a_date_slice 1 5", "page_index_unverifiable", None, None),
    ],
)
def test_etf_progress_schedule_is_private_and_cannot_claim_stock_pages(
    tmp_path, capsys, monkeypatch, last, issue, expected_observation, expected_site
):
    import subprocess

    def rejected(*args, **kwargs):
        frames = [
            "resolve_connect 0 0",
            "login 0 0",
            "calendar 1 1",
            "security_directory 1 2",
            "selected_etf_daily 1 3",
            "security_directory 1 4",
            last,
            "terminal 0 5",
        ]
        wire = "".join(f"prajna-acquire-progress-v1 {frame}\n" for frame in frames)
        body = {"error": "invalid_page", "page_issue": issue, "requests": 5}
        return subprocess.CompletedProcess(
            args[0],
            0,
            (json.dumps(body) + "\n").encode(),
            stderr=wire.encode(),
        )

    monkeypatch.setattr(subprocess, "run", rejected)
    report = _run(tmp_path, capsys, ETF, "--execute", code=3)
    (attempt,) = report["source_progress"]
    assert report["reason"] == "invalid_page" and report["requests"] == 5
    observed = attempt["last_observation"]
    assert (observed["role"] if observed else None) == expected_observation
    assert attempt.get("failure_site") == expected_site
    assert attempt.get("page_issue") == (issue if expected_site else None)
    assert not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    "scope, start, end, data_frames, final, terminal, observed",
    [
        (
            MAIN,
            "2024-04-27",
            "2024-04-28",
            ["calendar 1 1", "security_directory 1 2", "security_directory 2 3"],
            3,
            True,
            None,
        ),
        (
            ETF,
            "2024-04-27",
            "2024-04-28",
            ["calendar 1 1", "security_directory 1 2", "selected_etf_daily 1 3"],
            3,
            True,
            None,
        ),
        (MAIN, "2024-04-27", "2024-04-28", ["calendar 1 1"], 1, True, "calendar"),
        (ETF, "2024-04-27", "2024-04-28", ["calendar 1 1"], 1, True, "calendar"),
        (
            MAIN,
            "2024-04-26",
            "2024-04-28",
            [
                "calendar 1 1",
                "security_directory 1 2",
                "all_a_date_slice 1 3",
                "all_a_date_slice 1 4",
            ],
            4,
            True,
            None,
        ),
        (
            MAIN,
            "2024-04-26",
            "2024-04-29",
            [
                "calendar 1 1",
                "security_directory 1 2",
                "all_a_date_slice 1 3",
                "all_a_date_slice 1 4",
            ],
            4,
            True,
            "all_a_date_slice",
        ),
        (
            ETF,
            "2024-04-27",
            "2024-04-29",
            ["calendar 1 1", "security_directory 1 2", "selected_etf_daily 1 3"],
            3,
            True,
            "selected_etf_daily",
        ),
        (
            MAIN,
            "2024-04-29",
            "2024-04-29",
            ["calendar 1 1", "security_directory 1 2", "all_a_date_slice 1 3"],
            4,
            True,
            None,
        ),
        (
            MAIN,
            "2024-04-29",
            "2024-04-29",
            ["calendar 1 1", "security_directory 1 2", "all_a_date_slice 1 3"],
            4,
            False,
            None,
        ),
        (
            MAIN,
            "2024-04-29",
            "2024-04-29",
            ["calendar 1 1", "security_directory 1 2", "all_a_date_slice 1 3"],
            3,
            True,
            "all_a_date_slice",
        ),
        (
            MAIN,
            "2024-04-29",
            "2024-04-29",
            ["security_directory 1 2"],
            4,
            True,
            "security_directory",
        ),  # deeper directory still feasible
        (
            MAIN,
            "2024-04-29",
            "2024-04-29",
            ["all_a_date_slice 1 3"],
            4,
            True,
            None,
        ),  # even partial evidence fixes earlier depth
    ],
)
def test_telemetry_requires_a_compatible_path_within_weekdays_and_final_count(
    tmp_path, capsys, monkeypatch, scope, start, end, data_frames, final, terminal, observed
):
    import subprocess

    def rejected(*args, **kwargs):
        frames = data_frames + ([f"terminal 0 {final}"] if terminal else [])
        wire = "".join(f"prajna-acquire-progress-v1 {frame}\n" for frame in frames)
        header = {"error": "invalid_page", "page_issue": "page_index_mismatch", "requests": final}
        return subprocess.CompletedProcess(
            args[0],
            0,
            (json.dumps(header) + "\n").encode(),
            stderr=wire.encode(),
        )

    _controlled_worker(monkeypatch, rejected)
    argv = ("--start", start, "--end", end, *scope[4:])
    report = _run(tmp_path, capsys, argv, "--execute", code=3)
    assert report["reason"] == "invalid_page" and report["requests"] == final
    (attempt,) = report["source_progress"]
    last = attempt["last_observation"]
    assert (last["role"] if last else None) == observed
    if not observed:
        assert "terminal_observation" not in attempt
    assert not {"failure_site", "page_issue"} & attempt.keys()  # startup was not observed
    assert "coverage" not in report and not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize(
    ("frames", "observation"),
    [
        (
            ["calendar 1 1", "security_directory 1 2", "all_a_date_slice 1 3", "terminal 0 4"],
            {"last_observation": None},
        ),
        (
            ["security_directory 2 3", "terminal 0 4"],
            {
            "last_observation": {"role": "security_directory", "page": 2, "queries_started": 3},
            "terminal_observation": {"role": "terminal", "page": 0, "queries_started": 4},
            },
        ),
    ],
)
def test_timeout_cleanup_count_must_fit_a_path_even_without_final_sdk_count(
    tmp_path, capsys, monkeypatch, frames, observation
):
    import subprocess

    def waiting(*args, **kwargs):
        wire = "".join(f"prajna-acquire-progress-v1 {line}\n" for line in frames)
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"], stderr=wire.encode())

    _controlled_worker(monkeypatch, waiting)
    argv = ("--start", "2024-04-29", "--end", "2024-04-29", *MAIN[4:])
    report = _run(tmp_path, capsys, argv, "--execute", code=3)
    assert report["reason"] == "timeout" and report["requests"] is None
    assert report["attempts"] == 1
    assert report["source_progress"] == [{"attempt": 1, "outcome": "timeout", **observation}]
    assert "coverage" not in report and not (tmp_path / "PrajnaData").exists()


def test_init_packs_stops_entire_range_on_first_source_limit(tmp_path, capsys, monkeypatch):
    import subprocess

    seen = []

    def fail(command, *, input, **kwargs):
        seen.append(json.loads(input)["plan"]["interval"])
        return subprocess.CompletedProcess(command, 0, b'{"error":"rate_limit","requests":2}\n')

    _controlled_worker(monkeypatch, fail)
    args = ("init-packs", "--market", "cn_main_board", "--pack", "daily",
            "--source", "baostock-public-daily", "--start", "2024-04-29", "--end", "2024-05-08")
    preview = data_report(tmp_path, capsys, *args, "--preview")
    assert preview["plan"]["upstream"] == "all_security_directory_and_daily_all_a"
    assert "stock" in preview["plan"]["columns"]
    report = data_report(tmp_path, capsys, *args, "--execute", "--archive-reference", "controlled-test",
                         "--confirm-private-archive", preview["plan_id"], code=3)
    assert seen == [{"start": "2024-04-29", "end": "2024-05-03"}]
    assert report["status"] == "paused" and report["reason"] == "rate_limit"
    assert "collection_id" not in report and not (tmp_path / "PrajnaData").exists()


@pytest.mark.parametrize("response", ["observed", "rate_limit", "wrong_units", "extra_identity"])
def test_minimal_by_code_only_uses_selected_etf_worker_and_fails_closed(
    tmp_path, capsys, monkeypatch, response
):
    """Invented worker replies only. No user file, grant, live call or market evidence."""
    import subprocess

    plans = []

    def controlled(argv, *, input, **kwargs):
        plans.append(json.loads(input)["plan"])
        tables = _invented()
        if response == "wrong_units":
            tables["bars"][FUNDS[0]]["rows"][0][7] = "1"  # lots masquerading as units
        if response == "extra_identity":
            tables["directory"]["sh.600000"] = tables["directory"][FUNDS[0]]
        output = (
            b'{"error":"rate_limit","requests":1}\n'
            if response == "rate_limit"
            else _worker_output(input, json.dumps(tables).encode(), requests=7)
        )
        return subprocess.CompletedProcess(argv, 0, output, stderr=b"private worker detail")

    _controlled_worker(monkeypatch, controlled)
    result = data_report(
        tmp_path, capsys, "minimal-etf", "--symbol", "511260", "--symbol", "518880",
        "--symbol", "513300", *WINDOW, "--execute", "--no-retry",
        code=3 if response in ("observed", "rate_limit") else 2,
    )
    assert len(plans) == 1 and plans[0]["codes"] == FUNDS
    assert plans[0]["upstream"] == "exact_etfs" and plans[0]["fixture_sha256"] is None
    if response == "observed":
        assert result["attempts"] == result["estimate"]["attempt_limit"] == 1
        assert result["requests"] == 7 and result["reason"] == "archive_permission_required"
        assert result["securities"]["511260"]["first_quote"] == DATES[0]
    elif response == "rate_limit":
        assert result["status"] == "paused" and result["reason"] == response
        assert "securities" not in result and "coverage" not in result
    else:
        assert result == {"stage": "minimal-etf", "status": "error", "error": "normalization_rejected"}
    assert "private worker detail" not in json.dumps(result)
    assert not (tmp_path / "PrajnaData").exists()


def test_worker_positive_closure_needs_plan_bound_response_and_reuses_it(tmp_path, capsys, monkeypatch):
    import subprocess

    attempts = []

    def respond(argv, *, input, **kwargs):
        request = json.loads(input)
        assert request["closed_calendar"] is True
        attempts.append(request["plan"]["interval"])
        packet = {"calendar": {"error_code": "0", "fields": ["calendar_date", "is_trading_day"],
                               "rows": [[WINDOW[1], "0"], [WINDOW[3], "0"]]}}
        return subprocess.CompletedProcess(argv, 0, _worker_output(input, json.dumps(packet).encode(), requests=1))

    _controlled_worker(monkeypatch, respond)
    for expected in (1, 0):
        result = data_report(tmp_path, capsys, "etf-history", *WINDOW, "--execute", "--personal-research", code=3)
        assert result["reason"] == "no_open_session" and result["requests"] == expected
        assert len(attempts) == 1 and "etf_handoff_version" not in result
