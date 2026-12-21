"""Offline provider harness for the real history coordinator and worker collection path."""

import json
import os
import subprocess
import time
from contextlib import nullcontext
from datetime import date, timedelta
from io import BytesIO, StringIO
from types import SimpleNamespace

import pytest
from cli_helpers import repo_root
from test_v2_etf_basket_continuity import THIRTEEN
from test_v2_etf_history import history
from test_workspace_setup import initialize, platform  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def provider(monkeypatch, *, stop=None, invalid=None, wrong_count=False):
    from prajna_core.adapters import baostock_collector as transport
    from prajna_core.adapters import baostock_worker as worker

    sample = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
    queries, transfers = [], []
    synthetic_latency = 0.02
    sdk = SimpleNamespace(login=lambda: SimpleNamespace(error_code="0", error_msg=""), logout=lambda: None)

    def calendar(*, start_date, end_date):
        start, end = map(date.fromisoformat, (start_date, end_date))
        days = (start + timedelta(days=i) for i in range((end - start).days + 1))
        return {**sample["calendar"], "rows": [[str(day), str(int(day.weekday() < 5))] for day in days]}

    def directory(*, code):
        return {**sample["directory"]["sh.511260"], "rows": [[code, "invented", "2024-04-29", "", "5", "1"]]}

    def bars(*, code, start_date, end_date, **_opts):
        sessions = [d for d, opened in calendar(start_date=start_date, end_date=end_date)["rows"] if opened == "1"]
        if code[3:] == invalid:
            code = "invented-incorrect-identity"
        return {**sample["bars"]["sh.511260"],
                "rows": [[day, code, "10", "11", "8", "9", "9", "100", "950", "3", "1"] for day in sessions]}

    sdk.query_trade_dates, sdk.query_stock_basic, sdk.query_history_k_data_plus = calendar, directory, bars

    def query(counter, progress, role, call, cols, **filters):
        time.sleep(worker._QUERY_PAUSE + synthetic_latency)
        counter["requests"] += 1
        progress.emit(role, 1, counter["requests"])
        queries.append((role, filters))
        if stop is not None and role == "selected_etf_daily" and filters["code"][3:] == stop:
            raise worker._Blocked("source_rejected", sdk_role=role, sdk_code="10004001")
        return call(**filters)

    def launch(request):
        rsp, journal = BytesIO(), BytesIO()
        transfers.append(request)
        with monkeypatch.context() as firmware:
            firmware.setattr(worker.sys, "stdin", StringIO(json.dumps(request)))
            worker._main(rsp, worker._Progress(journal))
        wire = rsp.getvalue()
        if wrong_count:
            header, _, raw = wire.partition(b"\n")
            envelope = json.loads(header)
            envelope["requests"] -= 1
            wire = json.dumps(envelope).encode("ascii") + b"\n" + raw
        return subprocess.CompletedProcess([], 0, wire, journal.getvalue())

    monkeypatch.setattr(worker, "_bootstrap", lambda: None)
    monkeypatch.setattr(worker, "_open_public", lambda _: nullcontext(None))
    monkeypatch.setattr(worker, "_restrict", lambda *args: None)
    monkeypatch.setattr(worker, "_provider", lambda *args: sdk)
    monkeypatch.setattr(worker, "_query", query)
    monkeypatch.setattr(worker, "_QUERY_PAUSE", 0.005)
    monkeypatch.setattr(transport, "_launch", launch)
    return queries, transfers


def test_history_batch_reuses_only_same_calendar_and_source_identity(tmp_path, capsys, monkeypatch):
    from prajna_core.data import etf_history as history_module
    from prajna_core.data import etf_history_components
    from prajna_core.data.etf_history_components import verify_components
    from prajna_core.data.market_versions import archived_pack, read_daily_version_header, read_pack_receipt

    # Two deterministic disjoint windows per symbol without a year of invented bars.
    def parts(first, last, code):
        while first <= last:
            end = min(first + timedelta(days=1), last)
            yield {"start": str(first), "end": str(end), "symbols": [code]}
            first = end + timedelta(days=1)

    monkeypatch.setattr(history_module, "_parts", parts)
    # This verifies the official etf-history parser/dispatch and real market
    # publication with fake wire data; separate packaging smoke checks installed entry.
    def batch_sync(roots, args, before_sync=None):
        # Run under the usual source lock; explicitly inject the named batch
        # selection without needing a user-supplied or legacy Grant.
        args.dataset = "engineering-test"
        return original(roots, args, before_sync=before_sync)

    original = history_module._history
    results, timings = [], []
    for optimized in (False, True):
        workspace = tmp_path / str(optimized)
        with monkeypatch.context() as patch:
            queries, windows = provider(patch)
            if optimized:
                patch.setattr(history_module, "_history", batch_sync)
            start = time.monotonic()
            result = history(workspace, capsys, "--execute", "--personal-research", "--symbols", *THIRTEEN,
                             end="2024-05-02")
            elapsed = time.monotonic() - start
            assert result["status"] == "recorded"
            assert len(windows) == 26
            assert len(queries) == result["requests"] == (41 if optimized else 78)
            assert sum(role == "calendar" for role, _ in queries) == (2 if optimized else 26)
            assert sum(role == "security_directory" for role, _ in queries) == (13 if optimized else 26)
            assert sum(role == "selected_etf_daily" for role, _ in queries) == 26
            before = len(queries)
            assert history(workspace, capsys, "--execute", "--personal-research", "--symbols", *THIRTEEN,
                           end="2024-05-02")["requests"] == 0
            assert len(queries) == before

            root = workspace / "PrajnaData"
            release = read_pack_receipt(root, result["etf_handoff_version"])
            values, counts = [], []
            for shard in release["shards"]:
                header = read_daily_version_header(root, shard["version_id"])
                manifest = header["acquisition"]
                raw = archived_pack(root, manifest["capture_sha256"])
                def deny_other_payload(*_args):
                    pytest.fail("component proof reopened a source version's raw bars")

                with patch.context() as read_scope:
                    read_scope.setattr(etf_history_components, "archived_pack", deny_other_payload)
                    reused = verify_components(root, manifest["plan"], raw)
                table = json.loads(raw)
                if reused:
                    role = next(iter(reused))
                    altered = dict(manifest["plan"])
                    if role == "calendar":
                        altered["interval"] = {"start": "2024-05-08", "end": "2024-05-09"}
                    else:
                        altered["codes"] = ["sh.688001"]
                    with pytest.raises(ValueError, match="scope|native scope"):
                        verify_components(root, altered, raw)
                table.pop("reused_components", None)
                values.append((manifest["plan"]["codes"], manifest["plan"]["interval"], table))
                counts.append(len(reused))
            assert sum(counts) == (37 if optimized else 0)
            results.append((sorted(values, key=lambda p: (p[0], p[1]["start"])), release["exchange_sessions"], result["securities"]))
            timings.append(f"optimization={optimized}: {before} observed calls / {elapsed:.3f}s")
    assert results[0] == results[1]
    with capsys.disabled():
        print("\n".join(timings))


def test_reused_calendar_does_not_hide_first_provider_failure(tmp_path, capsys, monkeypatch):
    from prajna_core.data import etf_history as history_module

    queries, windows = provider(monkeypatch, stop=sorted(THIRTEEN)[1])
    original = history_module._history

    def named_sync(roots, args, before_sync=None):
        args.dataset = "engineering-test"
        return original(roots, args, before_sync=before_sync)

    monkeypatch.setattr(history_module, "_history", named_sync)
    result = history(tmp_path, capsys, "--execute", "--personal-research", "--symbols", *THIRTEEN, code=3)
    assert result["status"] == "partial" and result["failure"]["stage"] == "quote"
    assert result["requests"] == len(queries) == 5
    assert len(windows) == 2 and len(result["completed_intervals"]) == 1
    assert len(result["missing_intervals"]) == 12
    assert "etf_handoff_version" not in result


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_named_history_on_the_synthetic_wire(tmp_path, platform):
    from inspect import getsource

    ws = tmp_path / "managed"
    bootstrap = initialize(ws, platform)
    assert bootstrap.returncode == 0, bootstrap.stderr
    from cli_helpers import offline_env

    audit = tmp_path / "audit"
    audit.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith("PRAJNA_")}
    env.update(offline_env(audit), UV_OFFLINE="1", UV_NO_INDEX="1")
    with (audit / "sitecustomize.py").open("a") as stream:
        stream.write(f"""
import json, subprocess, time
from contextlib import nullcontext, contextmanager
from datetime import date, timedelta
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace

def repo_root():
    return Path({str(repo_root())!r})

class Patch:
    def __init__(self):
        self.prior = []

    def setattr(self, obj, name, value):
        self.prior.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    @contextmanager
    def context(self):
        branch = Patch()
        try:
            yield branch
        finally:
            for obj, name, value in reversed(branch.prior):
                setattr(obj, name, value)

{getsource(provider)}

provider(Patch())
""")
    # Guard the test's empty synthetic fixture before enabling any invocation.
    assert not (ws / "PrajnaData/market_data/daily_sources").exists()
    args = ["etf-history", "--workspace", ws, "--execute", "--personal-research", "--dataset", "invented",
            "--start", "2024-04-29", "--end", "2024-04-30", "--symbols", *THIRTEEN]
    call = subprocess.run([ws / ".venv/bin/prajna-data", *args], cwd=ws, env=env, text=True, capture_output=True, timeout=180)
    assert call.returncode == 0, call.stdout or call.stderr
    result = json.loads(call.stdout)
    assert result["status"] == "recorded" and result["requests"] == 27
    assert result["dataset_source"]["symbols"] == sorted(THIRTEEN)


@pytest.mark.parametrize("bad", ["archive", "response", "initial_count"])
def test_batch_stops_before_certifying_unverified_window(tmp_path, capsys, monkeypatch, bad):
    from prajna_core.data import etf_history as history_module
    from prajna_core.data import etf_history_components

    invalid = sorted(THIRTEEN)[1] if bad == "response" else None
    queries, windows = provider(monkeypatch, invalid=invalid, wrong_count=bad == "initial_count")
    original = history_module._history

    def named_sync(roots, args, before_sync=None):
        args.dataset = "engineering-test"
        return original(roots, args, before_sync=before_sync)

    monkeypatch.setattr(history_module, "_history", named_sync)
    if bad == "archive":
        def unavailable(*_args):
            raise OSError("synthetic archived receipt readback refused")
        monkeypatch.setattr(etf_history_components, "read_pack_receipt", unavailable)
    result = history(tmp_path, capsys, "--execute", "--personal-research", "--symbols", *THIRTEEN, code=3)
    assert result["status"] == "partial" and "etf_handoff_version" not in result
    if bad == "archive":
        assert result["failure"]["stage"] == "archive"
        assert len(windows) == 1 and result["requests"] == len(queries) == 3
        assert len(result["completed_intervals"]) == 0 and len(result["missing_intervals"]) == 13
    elif bad == "initial_count":
        assert result["failure"]["stage"] == "parse" and result["reason"] == "worker_count_invalid"
        assert len(windows) == 1 and len(queries) == 3
        assert "verified_components" not in windows[0]
        assert result["requests"] is None and result["transfers"][-1]["requests"] is None
        assert len(result["completed_intervals"]) == 0 and len(result["missing_intervals"]) == 13
    else:
        assert result["failure"]["stage"] == "parse"
        assert len(windows) == 2 and len(queries) == 5
        assert result["requests"] is None and result["transfers"][-1]["requests"] is None
        assert len(result["completed_intervals"]) == 1 and len(result["missing_intervals"]) == 12
