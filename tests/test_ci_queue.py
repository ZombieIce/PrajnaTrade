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
