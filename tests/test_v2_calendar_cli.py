"""#219: operator-only calendar preview from a synthetic local sample."""

import json

import pytest
from cli_helpers import module_cli, repo_root

SAMPLE = repo_root() / "examples/calendar-synthetic.json"
WEEKEND = "2026-11-29T18:00:00+08:00"


def test_calendar_does_not_lose_whole_pool_omissions_or_infer_halts(tmp_path):
    # A network attempt fails the process even if the CLI would catch the error.
    (tmp_path / "sitecustomize.py").write_text(
        "import os, sys\n"
        "sys.addaudithook(lambda event, args: os._exit(86) if event.startswith('socket.') else None)\n"
    )
    run = module_cli(
        "prajna_core.data", "calendar", "--sample", SAMPLE, "--as-of", WEEKEND,
        cwd=tmp_path, env={"PYTHONPATH": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"},
    )
    assert run.returncode == 0, run.stderr or run.stdout
    assert [path.name for path in tmp_path.iterdir()] == ["sitecustomize.py"]
    report = json.loads(run.stdout)
    assert (report["scope"], report["data_kind"]) == ("calendar_preview", "synthetic")
    assert report["latest_settled_session"] == "2026-11-27"
    assert report["query_interval"] == {"start": "2026-11-25", "end": "2026-11-30"}
    wed, thu, fri, sat, sun, mon = report["days"]
    assert wed["symbols"] == {"511260": "reported", "002001": "not_listed"}
    assert thu["symbols"] == {"511260": "suspended", "002001": "zero_volume"}
    assert fri["date"] == "2026-11-27"
    assert fri["open_exchanges"] == ["SSE", "SZSE"]
    assert fri["symbols"] == {"511260": "missing", "002001": "missing"}
    assert sat["open_exchanges"] == sun["open_exchanges"] == []
    assert sat["symbols"] == sun["symbols"] == {"511260": "closed", "002001": "closed"}
    assert mon["symbols"] == {"511260": "unsettled", "002001": "unsettled"}


def test_settlement_uses_shanghai_clock_and_each_exchange_calendar(tmp_path):
    data = json.loads(SAMPLE.read_text())
    # A synthetic weekday closure for Shenzhen only.
    data["calendar"]["2026-11-30"] = ["SSE"]
    del data["securities"]["002001"]["volume"]["2026-11-30"]
    sample = tmp_path / "calendar.json"
    sample.write_text(json.dumps(data))
    for stamp, shanghai, shenzhen, state in (
        ("2026-11-25T07:30:59Z", None, None, "unsettled"),
        ("2026-11-30T07:30:59Z", "2026-11-27", "2026-11-27", "unsettled"),
        ("2026-11-30T07:31:00Z", "2026-11-30", "2026-11-27", "reported"),
    ):
        run = module_cli("prajna_core.data", "calendar", "--sample", sample, "--as-of", stamp, cwd=tmp_path)
        assert run.returncode == 0, run.stderr or run.stdout
        report = json.loads(run.stdout)
        assert report["latest_settled_by_exchange"] == {"SSE": shanghai, "SZSE": shenzhen}
        assert report["latest_settled_session"] == shanghai
        assert report["days"][-1]["symbols"] == {"511260": state, "002001": "closed"}


@pytest.mark.parametrize(("change", "reason"), [
    (lambda data: data.update(data_kind="real"), "synthetic"),
    (lambda data: data["calendar"].pop("2026-11-27"), "contiguous"),
    (lambda data: data["calendar"].update({"2026-11-28": ["SSE"]}), "weekend"),
    (lambda data: data["securities"]["511260"].update(exchange="SZSE"), "511260"),
    (lambda data: data["securities"]["511260"]["volume"].update({"2026-11-26": 100}), "halt"),
    (lambda data: data["securities"]["002001"]["volume"].update({"2026-11-25": 100}), "listing"),
    (lambda data: data["securities"]["002001"]["volume"].update({"2026-11-29": 100}), "closed"),
    (lambda data: data["securities"]["002001"]["volume"].update({"2026-11-26": None}), "volume"),
])
def test_invalid_calendar_evidence_never_becomes_a_preview(tmp_path, change, reason):
    data = json.loads(SAMPLE.read_text())
    change(data)
    sample = tmp_path / "invalid.json"
    sample.write_text(json.dumps(data))
    run = module_cli("prajna_core.data", "calendar", "--sample", sample, "--as-of", WEEKEND, cwd=tmp_path)
    assert run.returncode == 2
    report = json.loads(run.stdout)
    assert report["status"] == "error" and report["stage"] == "calendar"
    assert reason in report["error"]
    assert "days" not in report


@pytest.mark.parametrize("stamp", ["2026-11-29T18:00:00", "0001-01-01T00:00:00Z"])
def test_calendar_rejects_naive_or_unrepresentable_settlement_bound(tmp_path, stamp):
    run = module_cli("prajna_core.data", "calendar", "--sample", SAMPLE, "--as-of", stamp, cwd=tmp_path)
    assert run.returncode == 2
    assert "as_of" in json.loads(run.stdout)["error"]
