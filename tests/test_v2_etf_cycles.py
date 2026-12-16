"""#227: a separate synthetic ETF research grant, never a review-handoff upgrade."""

import hashlib
import json
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from cli_helpers import data_report, repo_root

from prajna_core.data.daily_cycles import run_daily_discovery

pytestmark = pytest.mark.usefixtures("isolated_market_roots")

WARMUP = ["2026-11-25", "2026-11-26"]
DEVELOPMENT = ["2026-11-27", "2026-11-30", "2026-12-01", "2026-12-02",
               "2026-12-03", "2026-12-04", "2026-12-07"]
PROTECTED = ["2026-12-08", "2026-12-09", "2026-12-10"]


def synthetic_basket(*, revision=False):
    package = json.loads((repo_root() / "examples/minimal-etf-synthetic.json").read_text())
    package["collected_at"] = "2026-12-10T16:00:00+08:00"
    if revision:
        package["collected_at"] = "2026-12-11T16:00:00+08:00"
        package["securities"]["518880"]["listing"] = "2026-11-24"
    bars = {symbol: next(r for r in package["daily"] if r["symbol"] == symbol) for symbol in package["securities"]}
    package["daily"], package["status"] = [], []
    for i in range(17):
        session = date(2026, 11, 24) + timedelta(days=i)
        day = session.isoformat()
        package["calendar"][day] = ["SSE", "SZSE"] if session.weekday() < 5 else []
        if not package["calendar"][day] or day == "2026-12-03":
            continue
        for ticker, security in package["securities"].items():
            if day < security["listing"]:
                continue
            second = "01" if (day, ticker) == ("2026-12-02", "518880") else "00"
            package["daily"].append({**bars[ticker], "date": day, "available_at": f"{day}T15:31:{second}+08:00"})
            package["status"].append({"date": day, "symbol": ticker, "st": None, "suspended": False,
                                      "available_at": f"{day}T09:00:00+08:00"})
    return package


def _build(tmp_path, capsys, *, revision=False):
    package = synthetic_basket(revision=revision)
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps(package))
    version = data_report(tmp_path, capsys, "import-daily", "--file", path, "--expect-data-kind", "synthetic",
                          "--sha256", hashlib.sha256(path.read_bytes()).hexdigest())
    build = data_report(tmp_path, capsys, "build-daily", "--version", version["version_id"],
                        "--symbols", *package["securities"], "--fields", "etf_close", "etf_volume", "suspended",
                        "--start", "2026-11-24", "--end", "2026-12-10", "--as-of", package["collected_at"])
    return build["build_id"]


def _freeze(build_id, name="basket"):
    return ("cycle-daily", "--build", build_id, "--name", name, "--warmup", "2", "--fields", "etf_close", "suspended")


def _project(cycle):
    return ("project-daily", "--name", cycle["name"], "--cycle", cycle["cycle_id"])


def test_shared_onset_and_fixed_cut_preserve_late_and_missing_sessions(tmp_path, capsys):
    build = _build(tmp_path, capsys)
    first = data_report(tmp_path, capsys, *_freeze(build))
    assert first["warmup"] == WARMUP
    assert first["development"] == DEVELOPMENT and first["validation"] == PROTECTED
    assert first["authorization"]["build_id"] == build and not first["formal_validation_eligible"]
    projection = data_report(tmp_path, capsys, *_project(first))
    assert projection["data_kind"] == "synthetic" and projection["scope"] == "development"
    assert projection["warmup"] == WARMUP and projection["dev_calendar"] == DEVELOPMENT
    assert projection["units"] == {"etf_close": "CNY/unit", "suspended": "flag"}
    for hidden in ("etf_volume", "2026-11-24", *PROTECTED, "validation", build, first["cycle_id"], str(tmp_path)):
        assert hidden not in json.dumps(projection)
    for table, field in (("daily", "etf_close"), ("status", "suspended")):
        assert all(set(row) == {"date", "symbol", "available_at", field} for row in projection["rows"][table])
    expected = {(d, s) for d in WARMUP + DEVELOPMENT if d != "2026-12-03" for s in ("511260", "513300", "518880")}
    assert len(projection["rows"]["daily"]) == 23 and len(projection["rows"]["status"]) == 24
    assert {(r["date"], r["symbol"]) for r in projection["rows"]["status"]} == expected
    assert {(r["date"], r["symbol"]) for r in projection["rows"]["daily"]} == expected - {("2026-12-02", "518880")}

    window = data_report(tmp_path, capsys, *_project(first), "--label-from", "2026-12-02", "--horizon", "1")
    assert window["scope"] == "development_label_window" and window["label_window"] == DEVELOPMENT[3:5]
    assert len(window["rows"]["daily"]) == 2 and not window["warmup"]
    for origin in (WARMUP[-1], DEVELOPMENT[-1], PROTECTED[0]):
        refused = data_report(tmp_path, capsys, *_project(first), "--label-from", origin, "--horizon", "1", code=2)
        assert "rows" not in refused and "label_window" not in refused


def test_shared_projection_binds_each_grant_and_revision_cannot_move_it(tmp_path, capsys, monkeypatch):
    build = _build(tmp_path, capsys)
    first = data_report(tmp_path, capsys, *_freeze(build))
    second = data_report(tmp_path, capsys, *_freeze(build, "other"))
    assert second["cycle_id"] != first["cycle_id"] and second["dev_snapshot_id"] == first["dev_snapshot_id"]
    assert second["validation_overlap"] == [{"cycle_id": first["cycle_id"], "dates": PROTECTED, "now_in_discovery": []}]
    projection = data_report(tmp_path, capsys, *_project(first))
    opened = []
    original = Path.open

    def observe(path, *args, **kwargs):
        if path.name == first["dev_snapshot_id"]:
            opened.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", observe)
    assert projection == data_report(tmp_path, capsys, *_project(second))
    assert opened
    opened.clear()
    for invalid in (second["cycle_id"], first["dev_snapshot_id"], build):
        assert "rows" not in data_report(tmp_path, capsys, *_project(first)[:-1], invalid, code=2)
        with pytest.raises(ValueError, match="No matching daily research cycle"):
            run_daily_discovery(tmp_path / "PrajnaData", "basket", invalid, "raise AssertionError()")

    data_report(tmp_path, capsys, *_project(first), "--label-from", DEVELOPMENT[-1], "--horizon", "1", code=2)
    assert not opened

    changed = _build(tmp_path, capsys, revision=True)
    assert "frozen" in data_report(tmp_path, capsys, *_freeze(changed), code=2)["error"]
    revised = data_report(tmp_path, capsys, *_freeze(changed, "revised"))
    assert revised["development"] == [WARMUP[-1], *DEVELOPMENT[:-1]]
    assert revised["validation"] == [DEVELOPMENT[-1], *PROTECTED]
    assert data_report(tmp_path, capsys, *_freeze(build)) == first
    assert data_report(tmp_path, capsys, *_project(first)) == projection


@pytest.mark.isolation
@pytest.mark.skipif(sys.platform != "darwin", reason="requires the real macOS Discovery kernel boundary")
def test_only_the_frozen_etf_projection_reaches_isolated_discovery(tmp_path, capsys):
    cycle = data_report(tmp_path, capsys, *_freeze(_build(tmp_path, capsys)))
    projection = data_report(tmp_path, capsys, *_project(cycle))
    lake = tmp_path / "PrajnaData" / "market_data"
    cache, = lake.rglob(cycle["dev_snapshot_id"])
    record, = lake.rglob(f'*{cycle["cycle_id"]}.json')
    private = [tmp_path / "synthetic.json", cache, record]
    assert all(path.is_file() for path in private)
    source = f"""
from pathlib import Path
snapshot = Path(DEV_SNAPSHOT) / "daily.json"
reads = [Path(name).read_bytes for name in {list(map(str, private))!r}]
for operation in [*reads, lambda: snapshot.write_text("changed")]:
    try:
        operation()
    except PermissionError:
        continue
    raise AssertionError("unauthorized access")
print(snapshot.read_text())
"""
    result = run_daily_discovery(tmp_path / "PrajnaData", cycle["name"], cycle["cycle_id"], source)
    assert json.loads(result.stdout) == projection
