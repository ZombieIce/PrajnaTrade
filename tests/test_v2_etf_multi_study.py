"""Three ETF windows must match actual decision and exit dates, never compact gaps."""
from datetime import datetime

import pytest

from prajna_core.factor.alignment import Cell
from prajna_core.factor.etf_multi_study import common_windows


def asset(symbol, dates, step, missing=()):
    decisions, cells, status = [], [], []
    for i, day in enumerate(dates):
        clock = day + "T15:31:00+08:00"
        ok = day not in missing
        decisions.append({"session": day, "reason": None if ok else "missing", "value": (1 if i % 2 == 0 else -1) if ok else None})
        cells.append(Cell(asset=symbol, field="etf_close", unit="CNY/unit", basis="raw", economic_at=clock,
                          available_at=clock, usable_at=clock, lag_seconds=None, value=10.0 + step * i,
                          reason=None) if ok else None)
        status.append("observed" if ok else "missing")
    return decisions, cells, status


def test_date_intersection_keeps_each_own_baseline_and_exit():
    dates = ["2025-01-06", "2025-01-07", "2025-01-08", "2025-01-09", "2025-01-10"]
    series = {
        "A": asset("A", dates, 1),
        "B": asset("B", dates, 2, missing=(dates[1],)),
        "C": asset("C", dates[1:], 3),
    }
    result = common_windows(series, fit_at=datetime.fromisoformat(dates[-1]+"T15:31:00+08:00"), lookback=2, diagnostics=None, horizons=(1, 5))
    one, five = result
    assert one["matched"] == 2
    assert one["first_signal"] == dates[2] and one["last_exit"] == dates[4]
    rows = one["assets"]
    assert rows["A"]["matched"] == rows["B"]["matched"] == rows["C"]["matched"] == 2
    assert rows["A"]["losses"]["other_asset_unavailable"] == 2
    assert rows["B"]["losses"] == {"exit:missing": 1, "signal:missing": 1}
    assert rows["A"]["hold_mean"] == pytest.approx((13/12-1 + 14/13-1)/2)
    assert rows["B"]["hold_mean"] == pytest.approx((16/14-1 + 18/16-1)/2)
    assert rows["C"]["hold_mean"] == pytest.approx((16/13-1 + 19/16-1)/2)
    assert five["matched"] == 0 and all(w["hold_mean"] is None for w in five["assets"].values())


def test_equal_signal_date_different_exit_not_a_match():
    a = ["2025-01-06", "2025-01-07", "2025-01-08"]
    b = ["2025-01-06", "2025-01-08"]
    result = common_windows({"A": asset("A", a, 1), "B": asset("B", b, 2)},
                            fit_at=datetime.fromisoformat(a[-1]+"T15:31:00+08:00"),
                            lookback=2, diagnostics=None, horizons=(1,))[0]
    assert result["matched"] == 0
    assert result["assets"]["A"]["losses"]["other_asset_unavailable"] == 2


def test_narrow_current_grant_reuses_immutable_dev_cycle_only(tmp_path, capsys, monkeypatch, factor):
    from cli_helpers import data_report
    from test_v2_etf_builds import no_payload
    from test_v2_etf_field_evidence import FUNDS
    from test_v2_factor_fixed import record_workspace
    from test_v2_native_etf_cycle_plan import END, synthetic_release
    from test_v2_native_etf_factor import native_cycle

    from prajna_core.data.etf_research_cycles import narrow_native_etf_discovery
    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys, fields=("etf_close", "etf_open", "suspended"))
    def invoke(*cmd):
        return data_report(tmp_path, capsys, *cmd)
    old, cycle = native_cycle(invoke, release, fields=("etf_close", "etf_open", "suspended"))
    days = cycle["warmup"] + cycle["development"]
    def grant(start, end):
        return invoke("authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
                      "--research-purpose", "historical_discovery", "--allow-l3",
                      "--symbols", *FUNDS, "--fields", "etf_close", "suspended",
                      "--start", start, "--end", end, "--as-of", END+"T15:31:00+08:00",
                      "--expires-at", "2099-12-31T00:00:00+08:00")["grant_id"]
    current = grant(days[0], days[-1])
    too_short = grant(days[1], days[-1])
    roots = resolve_workspace(tmp_path)
    def view(key):
        return narrow_native_etf_discovery(roots, cycle["name"], cycle["cycle_id"], key)
    with no_payload(monkeypatch):
        with pytest.raises(ValueError):
            with view(too_short):
                pass
        with view(current) as reader:
            assert reader.metadata["frozen_id"] == cycle["frozen_id"]
            assert reader.evidence()["exploration_only"] in (True, False)
            with pytest.raises(ValueError):
                reader.evidence(end=cycle["validation_boundary"]["start"])
            with pytest.raises(ValueError):
                reader.evidence(fields=["etf_open"])
    with view(current) as reader:
        projected = reader.observations()
        assert projected["warmup"] + projected["dev_calendar"] == days
        assert {r["field"] for r in projected["observations"]} == {"etf_close", "suspended"}
        assert {r["symbol"] for r in projected["observations"]} == set(FUNDS)
    start = factor("start", "--scope", "builtin", "--factor", "etf_momentum", "--parameters", '{"days":2}')
    req = ("--study", start["study_id"], "--name", cycle["name"], "--cycle", cycle["cycle_id"])
    with no_payload(monkeypatch):
        fit = factor("authorize-etf-multi-fit", *req, "--research-grant", current,
                     "--expires-at", "2099-12-31T00:00:00+08:00")
    report = factor("study-etf-multi", *req, "--grant", fit["grant_id"])
    assert report["frozen_id"] == cycle["frozen_id"]
    assert report["horizons"][0]["matched"] > 0
    assert report["formal_validation_eligible"] is report["shadow_eligible"] is False
    with no_payload(monkeypatch):
        assert factor("read-etf-multi", "--receipt", report["receipt_id"]) == report
    fits = []
    with no_payload(monkeypatch):
        for family, opt in (("etf_trend", ()), ("etf_breakout", ("--event-spacing", "5")),
                            ("etf_volatility", ("--split-threshold", "0.005"))):
            pin = factor("start", "--scope", "builtin", "--factor", family, "--parameters", '{"days":2}')
            fits.append(factor("authorize-etf-multi-fit", "--study", pin["study_id"],
                               "--name", cycle["name"], "--cycle", cycle["cycle_id"],
                               "--research-grant", current, "--expires-at", "2099-12-31T00:00:00+08:00", *opt))
    from prajna_core.data import etf_research_builds as db
    real_read = db.read_native_etf_partition
    reads = set()
    def counted(data_root, version, day, table, *args, **kwargs):
        key = (version, day, table)
        assert key not in reads
        reads.add(key)
        return real_read(data_root, version, day, table, *args, **kwargs)
    monkeypatch.setattr(db, "read_native_etf_partition", counted)
    batch = factor("study-etf-multi-batch", "--name", cycle["name"], "--cycle", cycle["cycle_id"],
                   "--grants", *(f["grant_id"] for f in fits))
    assert reads and len(batch["reports"]) == 3
    assert batch["reports"][1]["event_policy"]["min_spacing_sessions"] == 5
    assert batch["reports"][2]["signal_rule"]["threshold"] == 0.005
    with no_payload(monkeypatch):
        for row in batch["reports"]:
            assert factor("read-etf-multi", "--receipt", row["receipt_id"]) == row
    with no_payload(monkeypatch):
        def collection(action, *opts):
            return factor("etf-multi-collection", "--collection-action", action, *opts)
        selected = ("--receipt", report["receipt_id"])
        assert collection("save", *selected)["entry"]["favorite"]
        assert collection("rate", *selected, "--evaluation", "observing", "--reason", "Manual review")["entry"]["favorite"]
        assert collection("list")["entries"][0]["evaluation"] == "observing"
        assert not collection("remove", *selected)["entry"]["favorite"]
        assert collection("list")["entries"][0]["evaluation"] == "observing"
        assert factor("read-etf-multi", "--receipt", report["receipt_id"]) == report
    invoke("revoke-etf-research", "--research-grant", old)
    with no_payload(monkeypatch), pytest.raises(ValueError):
        with view(current):
            pass
