"""Named workspace accounts, independent of the in-memory example grants."""
import json
from contextlib import closing

import pytest
from test_rebuild_stock_window import control
from test_rebuild_stock_window import sample as sample

from prajna import app
from rebuild_fixture import STOCK_ACCOUNT


@pytest.mark.isolation
@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_named_validation_sealed_then_explicit_shadow(tmp_path, sample):
    root = tmp_path.parent / (tmp_path.name + "-account")
    study = dict(account=STOCK_ACCOUNT, period=1, pricing="raw", strategy="momentum", mode="validation")
    path = control(tmp_path, study=study, data_kind="synthetic")
    view = dict(mode="validation", workspace=tmp_path)
    with pytest.raises(PermissionError):
        app.execute(root, "three", workspace=tmp_path)
    sealed = app.execute(root, "three", **view)
    assert sealed["complete"] and "final_nav" not in sealed
    with closing(app._open(root)) as db:
        assert db.execute("SELECT status FROM owner.requests").fetchone() == ("completed",)
    shadow = path.with_name("next.json")
    spec = dict(json.loads(path.read_text()), name="next", development=["2025-01-03"],
                study=dict(study, mode="shadow", validation_name="three", shadow_calendar=sample["development"]))
    shadow.write_text(json.dumps(spec))
    shadow.chmod(0o600)
    opts = dict(mode="shadow", workspace=tmp_path)
    with pytest.raises(PermissionError):
        app.execute(root, "next", start_shadow=True, **opts)
    assert app.execute(root, "three", show=True, **view)["final_nav"]
    with pytest.raises(PermissionError):
        app.execute(root, "next", advance=("2025-01-03", "open"), **opts)
    assert app.execute(root, "next", start_shadow=True, **opts)["phases"] == 0
    with closing(app._open(root)) as db:
        assert not db.execute("SELECT 1 FROM owner.usage WHERE mode='shadow'").fetchone()
    for _ in range(2):
        result = app.after_close(root, ["next"], "2025-01-03", workspace=tmp_path)
        assert result["next"]["phases"] == 2
    assert not result["next"]["rows"][-1]["target"]
    assert app.execute(root, "next", audit=True, **opts)["verified_sessions"] == 2
    assert app.execute(root, "next", show=True, **opts)["phases"] == 2
    with pytest.raises(FileNotFoundError):
        app.after_close(root, ["next"], "2025-01-06", workspace=tmp_path)
    later = path.with_name("next-20250106.json")
    spec.update(name=later.stem, warmup=["2025-01-03"], development=["2025-01-06"])
    later.write_text(json.dumps(spec))
    later.chmod(0o600)
    assert app.after_close(root, ["next"], "2025-01-06", workspace=tmp_path)["next"]["phases"] == 4
    assert app.execute(root, "next", audit=True, **opts)["verified_phases"] == 4
    with closing(app._open(root)) as db, db:
        db.execute("UPDATE runs SET checkpoint=NULL WHERE name='next'")
    assert app.after_close(root, ["next"], "2025-01-06", workspace=tmp_path)["next"]["phases"] == 4
    later.write_text(json.dumps(dict(spec, snapshot=999)))
    with pytest.raises(PermissionError):
        app.after_close(root, ["next"], "2025-01-06", workspace=tmp_path)
    control(tmp_path, active=False)
    with pytest.raises(PermissionError):
        app.execute(root, "next", show=True, **opts)


def test_etf_comparison_does_not_require_a_trading_package(tmp_path, monkeypatch):
    from prajna import etf_window
    from test_rebuild_etf_window import typed_window

    days = ["2025-01-08", "2025-01-09", "2025-01-10", "2025-01-13"]
    window = typed_window(tmp_path, days)
    window.path.write_text(json.dumps(dict(window, study=dict(account=STOCK_ACCOUNT, pricing="raw"))))
    root = tmp_path.parent / (tmp_path.name + "-result")
    opts = dict(etf_workspace=tmp_path, compare=True, horizons=[1, 2])
    read = etf_window.read_window

    def interleaved(*args, **kwargs):
        data = read(*args, **kwargs)
        with closing(app._open(root)) as db, db:
            db.execute("INSERT OR IGNORE INTO owner.usage VALUES ('shadow','other','2025-01-02',3)")
        return data

    monkeypatch.setattr(etf_window, "read_window", interleaved)
    report = app.execute(root, "other", **opts)
    assert report == app.execute(root, "other", **opts)
    assert [h["count"] for h in report["reports"][0]["horizons"]] == [0, 0]
    assert report["reports"][0]["definition"]["formula"].startswith("etf_close")


@pytest.mark.isolation
def test_installed_named_intake_and_handoff(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    from pathlib import Path

    from prajna.data.daily_lake import file_digest

    monkeypatch.syspath_prepend(str(Path(__file__).parent / "single_data"))
    from test_single_tdx_daily import B, build_tdx_zip, packet

    ws, ledger = tmp_path / "workspace", tmp_path / "ledger"
    inbox = ws / ".prajna" / "intake"
    for directory in (ws, inbox.parent, inbox):
        directory.mkdir(mode=0o700)
    dates = ["2025-01-02", "2025-01-03", "2025-01-06"]
    shipments = []
    for prev, day, close in zip(["2024-12-31", *dates[:-1]], dates, [9, 10, 11], strict=True):
        packet_path = inbox / (day + ".zip")
        packet_path.write_bytes(build_tdx_zip(day, packet(price=close)))
        stamp = day + "T15:01:00+08:00"
        shipments.append(dict(kind="tdx", path=packet_path.name, day=day, previous_session=prev,
                              sha256=file_digest(packet_path), stocks=[B], evidence="e"*64,
                              received=stamp, approved=stamp))

    def issue(name, **extras):
        path = inbox / (name + ".json")
        path.touch(mode=0o600)
        study = dict(account=STOCK_ACCOUNT, period=1, pricing="raw", time_basis="point_in_time", **extras)
        path.write_text(json.dumps(dict(active=True, name=name, etf=False, deliveries=shipments,
                                        admission=dict(symbols=[B], data_kind="synthetic", study=study,
                                                       approved=stamp, warmup=dates[:1], development=dates[1:]))))

    def call(op, name, *opts):
        args = ["--root", str(ledger), op, name, "--stock-workspace", str(ws), *opts]
        if cmd := os.getenv("PRAJNA_BIN"):
            result = subprocess.run([cmd, *args], cwd=tmp_path, env={k: v for k, v in os.environ.items()
                                    if k in ("PRAJNA_DATA_DIR", "PATH", "HOME", "TMPDIR")},
                                    text=True, capture_output=True, timeout=60)
            assert result.returncode == 0, result.stderr
            return json.loads(result.stdout)
        from contextlib import redirect_stdout
        from io import StringIO

        monkeypatch.setattr(sys, "argv", ["prajna-discovery", *args])
        with redirect_stdout(StringIO()) as output:
            app.main()
        return json.loads(output.getvalue())

    issue("named")
    report = call("compare", "named", "--horizons", "1", "2")
    for item in shipments:
        (inbox / item["path"]).unlink()
    assert call("compare", "named", "--horizons", "1", "2") == report
    positive, negative = report["reports"]
    assert positive["horizons"][0]["count"] == 1
    for entry, expected in ((positive, {B: "1"}), (negative, {})):
        args = ("named", "--factor-id", entry["id"])
        run = call("run", *args)
        assert run["rows"][1]["target"] == expected
        assert call("show", *args) == run
    fixed = dict(factor_id=positive["id"], factor=positive["definition"])
    issue("sealed", mode="validation", **fixed)
    assert "final_nav" not in call("run", "sealed", "--mode", "validation")
    assert call("show", "sealed", "--mode", "validation")["kind"] == "revalidation"
    issue("track", mode="shadow", validation_name="sealed", **fixed)
    issue("replay", mode="shadow", validation_name="sealed", reference_of="track", **fixed)
    from prajna.shadow.dashboard import snapshot

    pair = ("track", "--paired-with", "replay")
    call("start-shadow", *pair)
    waiting, = snapshot(ledger, pair[::2], workspace=ws, paired=True)["rows"]
    assert waiting["waiting"] and not waiting["curve"]
    for _ in range(2):
        books = call("after-close", *pair, "--day", dates[1])
        assert [books[k]["phases"] for k in pair[::2]] == [2, 2]
        assert not books["track"]["rows"][-1]["target"]
        assert books["replay"]["rows"][-1]["target"] == {B: "1"}
    assert snapshot(ledger, pair[::2], workspace=ws, paired=True)["rows"][0]["curve"][0]["date"] == dates[1]
