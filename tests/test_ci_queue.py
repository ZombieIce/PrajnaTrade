import pytest


@pytest.mark.parametrize("fault", ["count", "state", "label", "blank", "busy", "clear"])
def test_contention_snapshot_fails_closed(monkeypatch, fault):
    import io
    import json

    from scripts import ci_346_gate as guard

    def response(request, timeout):
        if "/jobs?" in request.full_url:
            job = dict(id=77, status="novel" if fault == "state" else "queued",
                       labels=[{"blank": "  ", "label": None, "busy": "macos-latest"}.get(fault, "ubuntu-latest")])
            data = dict(total_count=2 if fault == "count" else 1, jobs=[job])
        else:
            runs = [dict(id=22)] if "status=queued" in request.full_url else []
            data = dict(total_count=len(runs), workflow_runs=runs)
        return io.BytesIO(json.dumps(data).encode())

    for name, value in {"GITHUB_API_URL": "https://example.invalid", "GH_TOKEN": "dummy",
                        "GITHUB_RUN_ID": "11", "GITHUB_REPOSITORY": "fake/fixture"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(guard.urllib.request, "urlopen", response)
    if fault == "clear":
        monkeypatch.setattr(guard.time, "sleep", lambda _: None)
        guard.check()
    else:
        with pytest.raises(ValueError):
            guard.check()


@pytest.mark.parametrize("kind,expected", [
    ("busy", "competing_mac"), ("http", "http_5xx"), ("auth", "http_4xx"),
    ("timeout", "timeout"), ("network", "network"), ("data", "malformed_json"),
    ("snapshot", "inconsistent_snapshot"), ("other", "inconclusive"),
])
def test_refusal_does_not_echo_metadata(monkeypatch, capsys, kind, expected):
    import json
    import urllib.error

    from scripts import ci_346_gate as guard

    def fail():
        private = "private-fixture"
        raise {
            "busy": guard.Busy(private),
            "http": urllib.error.HTTPError(private, 503, private, {}, None),
            "auth": urllib.error.HTTPError(private, 403, private, {}, None),
            "timeout": TimeoutError(private),
            "network": urllib.error.URLError(private),
            "data": json.JSONDecodeError(private, private, 1),
            "snapshot": guard.SnapshotError(private),
            "other": RuntimeError(private),
        }[kind]

    monkeypatch.setattr(guard, "check", fail)
    with pytest.raises(SystemExit) as stopped:
        guard.main()
    assert stopped.value.code == 1
    out, err = capsys.readouterr()
    assert not out and err == f"stage=mac_admission category={expected}\n"


@pytest.mark.parametrize("fault,expected", [
    ("truncated", "runs_incomplete"), ("dup", "runs_duplicate"), ("size", "runs_size"),
    ("no_jobs", "jobs_empty"), ("count", "jobs_incomplete"),
    ("label", "job_labels_missing"), ("phase", "job_state_unknown"),
])
def test_snapshot_distinguishes_incomplete_evidence(monkeypatch, capsys, fault, expected):
    import io
    import json

    from scripts import ci_346_gate as guard

    def response(request, timeout):
        if "/jobs?" in request.full_url:
            jobs = [dict(id=2, status="private" if fault == "phase" else "queued",
                         labels=[] if fault == "label" else ["ubuntu-latest"])]
            if fault == "no_jobs":
                jobs = []
            body = dict(total_count=2 if fault == "count" else len(jobs), jobs=jobs)
        elif "status=queued" in request.full_url:
            runs = [dict(id=7)] * (2 if fault == "dup" else 1)
            body = dict(total_count={"truncated": 3, "size": False}.get(fault, len(runs)), workflow_runs=runs)
        else:
            body = dict(total_count=0, workflow_runs=[])
        return io.BytesIO(json.dumps(body).encode())

    for name, value in {"GITHUB_API_URL": "https://example.invalid", "GH_TOKEN": "dummy",
                        "GITHUB_RUN_ID": "11", "GITHUB_REPOSITORY": "fake/fixture"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(guard.urllib.request, "urlopen", response)
    with pytest.raises(SystemExit) as stopped:
        guard.main()
    assert stopped.value.code == 1
    assert capsys.readouterr().err == f"stage=mac_admission category={expected}\n"


@pytest.mark.parametrize("counts,expected", [
    ([(1, 0), (1, 1), (1, 1)], True),
    ([(0, 1), (1, 1), (1, 1)], True),
    ([(1, 0)] * 4, False),
    ([(1, 0), (1, 1)] * 2, False),
])
def test_short_snapshot_needs_two_clean_reads(monkeypatch, capsys, counts, expected):
    import io
    import json
    import time

    from scripts import ci_346_gate as guard

    calls = []

    def response(request, timeout):
        total, count = 0, 0
        if "status=in_progress" in request.full_url:
            total, count = counts[len(calls)]
            calls.append((total, count))
        body = dict(total_count=total, workflow_runs=[dict(id=11)] * count)
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(time, "sleep", lambda _: None)
    for key, value in dict(GITHUB_API_URL="https://example.invalid", GH_TOKEN="private-fixture",
                           GITHUB_RUN_ID="11", GITHUB_REPOSITORY="fake/fixture").items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(guard.urllib.request, "urlopen", response)
    if expected:
        guard.main()
        assert calls == counts
    else:
        with pytest.raises(SystemExit) as caught:
            guard.main()
        assert caught.value.code == 1 and 1 <= len(calls) <= 4
    out, err = capsys.readouterr()
    assert ("snapshot clear" in out) == expected
    assert "runs_incomplete" in out + err and "private-fixture" not in out + err


def test_recheck_cannot_erase_a_competing_mac(monkeypatch, capsys):
    import io
    import json
    import time

    from scripts import ci_346_gate as guard

    seen = []

    def response(request, timeout):
        if "/jobs?" in request.full_url:
            seen.append("busy")
            data = dict(total_count=2, jobs=[dict(id=12, status="queued", labels=["macos-latest"])])
        else:
            runs = [dict(id=22)] if "status=queued" in request.full_url and not seen else []
            data = dict(total_count=len(runs), workflow_runs=runs)
        return io.BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(time, "sleep", lambda _: None)
    for key, value in dict(GITHUB_API_URL="https://example.invalid", GH_TOKEN="private-fixture",
                           GITHUB_RUN_ID="11", GITHUB_REPOSITORY="fake/fixture").items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(guard.urllib.request, "urlopen", response)
    with pytest.raises(SystemExit):
        guard.main()
    assert seen == ["busy"] and "category=competing_mac" in capsys.readouterr().err
