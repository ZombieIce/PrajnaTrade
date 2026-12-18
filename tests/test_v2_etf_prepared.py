"""Installed #430 warm replay. Every market value is invented."""
import json
from hashlib import sha256

import pytest
from cli_helpers import data_report
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_native_threshold import bind
from test_v2_observed_discovery import MACOS

pytestmark = [pytest.mark.usefixtures("isolated_market_roots"), pytest.mark.isolation, MACOS]


def test_prepared_exact_discovery_replays_offline_without_original_market_payload(tmp_path, capsys, operator):  # noqa: F811
    from prajna_core.contracts.schema import canonical_json
    from prajna_core.data.market_versions import read_daily_version_header

    def invoke(*a):
        return data_report(tmp_path, capsys, *a)

    request, cycle, acquired = bind(tmp_path, capsys, invoke)
    days = set(cycle["warmup"] + cycle["development"])
    data = tmp_path / "PrajnaData"
    granted = {
        p["sha256"] for src in acquired
        for p in read_daily_version_header(data, src["version_id"])["partitions"]
        if p["table"] in {"daily", "status"} and p["date"] in days
    }
    symbols = ("--symbols", "511260", "513300", "518880")
    common = ("--strategy", "permanent", "--warmup", "2")

    def cli(verb, *args, allowed=(), code=0, metadata_writes=()):
        return operator("etf", verb, *symbols, *args, program="prajna-discovery", allowed=allowed, code=code,
                        metadata_writes=metadata_writes)

    def run(name, *options, allowed=(), code=0, metadata_writes=()):
        plan = cli("preview", *common, *options)
        return cli("run", *common, *options, "--preview-id", plan["preview_id"], "--run", name,
                   allowed=allowed, code=code, metadata_writes=metadata_writes)

    first = run("cold", "--template", "permanent", allowed=granted)
    assert first["status"] == "completed"
    # Product must verify and open zero market payload even once the original
    # selected bytes have been removed or corrupted. Metadata remains intact.
    payloads = list((data / "market_data/daily_parquet").glob("*/*"))
    selected = [path for path in payloads if path.name in granted and path.is_file()]
    assert len(selected) == len(granted)
    selected[0].unlink()
    selected[-1].write_bytes(b"damaged raw fixture")
    replay = run("exact")
    for key in ("candidate", "benchmark", "buy_hold", "research_identity", "development", "frozen_id",
                "opening_evidence", "options"):
        assert replay[key] == first[key]
    assert cli("resume", "--run", "exact") == replay
    fresh_parameters = run("quarter", "--parameters", '{"frequency":"quarterly"}')
    assert fresh_parameters["research_identity"] != first["research_identity"]
    assert fresh_parameters["cycle_id"] == first["cycle_id"]
    assert fresh_parameters["benchmark"] == first["benchmark"]

    # Mutation at the market lock entry occurs after grant preflight; the
    # current source proof must detect it before any prepared payload/marker.
    version = acquired[0]["version_id"]
    header = data / "market_data" / "daily_versions" / version[:2] / version
    original = header.read_bytes()
    control = tmp_path / "change-source-at-lock"
    signal = tmp_path / "source-was-replaced"
    refuse = tmp_path / "deny-prepared-open"
    with (tmp_path / "sitecustomize.py").open("a") as hook:
        hook.write(f"""
from prajna_core.adapters import legacy_v1
import json, sys
p430_lock = legacy_v1.writer_lock
def p430_replace(path):
    if Path({str(control)!r}).exists() and sys._getframe(1).f_code.co_name == "native_etf_discovery":
        damaged = json.loads(Path({str(header)!r}).read_bytes())
        damaged["license"]["scope"] = "zero_retention"
        Path({str(header)!r}).write_text(json.dumps(damaged))
        Path({str(signal)!r}).touch()
    return p430_lock(path)
legacy_v1.writer_lock = p430_replace
def p430_no_prepared(event, args):
    if event != "open" or not isinstance(args[0], str):
        return
    if (args[0].endswith(".ready") or args[0] == "comparison.json") and Path({str(refuse)!r}).exists():
        sys.stderr.write("unauthorized prepared packet open\\n")
        os._exit(89)
sys.addaudithook(p430_no_prepared)
""")
    # Scoped exception to the test audit for the invented header mutation only.
    control.touch()
    refuse.touch()
    run("changed", code=2, metadata_writes=("daily_versions",))
    assert signal.exists()
    header.write_bytes(original)
    control.unlink()
    refuse.unlink()

    # The storage must never widen the scope or release damaged evidence. The
    # independent source-value pins, not the snapshot's local checksum alone,
    # authenticate these retained values.
    captures = list((tmp_path / ".prajna/etf-prepared").glob("[!.]*/*/comparison.json"))
    assert len(captures) == 1
    artifact = captures[0]
    payload = json.loads(artifact.read_bytes())
    assert set(payload) == {"values"}
    strategy = tmp_path / "PrajnaStrategies/permanent/strategy/decision.py"
    with strategy.open("a") as worker:
        worker.write(f"""
original_decide = decide
def decide(context, state, params):
    for path in ({str(artifact)!r}, {str(selected[1])!r}):
        try:
            with open(path, "rb") as source:
                source.read(1)
        except PermissionError:
            pass
        else:
            raise ValueError("isolated worker read trusted market or prepared bytes")
    view = context.calendar_cursors["observed_inputs"]
    assert all(frame["session"] < context.signal_date for frame in view.get("valuation_history", ()))
    assert {cycle["validation_boundary"]["start"]!r} not in context.history_windows.get("bars", ())
    return original_decide(context, state, params)
""")
    isolated = run("isolated")
    assert isolated["status"] == "completed"
    assert isolated["research_identity"] != first["research_identity"]
    assert isolated["candidate"] == first["candidate"]
    payload["values"][0] = "9999999"

    new_bytes = (canonical_json(payload) + "\n").encode("ascii")
    artifact.write_bytes(new_bytes)
    pin = artifact.with_name("authority.json")
    receipt = json.loads(pin.read_bytes())
    receipt["checksum"] = sha256(new_bytes).hexdigest()
    pin.write_text(canonical_json(receipt))
    marker = artifact.parent.with_suffix(".ready")
    readiness = json.loads(marker.read_bytes())
    readiness["checksum"] = receipt["checksum"]
    marker.write_text(canonical_json(readiness))
    run("forged", code=2)
    artifact.unlink()
    run("missing", code=2)
    assert not {"forged", "missing"} & set(cli("resume")["runs"])
    live_plan = cli("preview", *common)
    operator("revoke-etf-research", "--research-grant", request[-1])
    refuse.touch()
    cli("run", *common, "--preview-id", live_plan["preview_id"], "--run", "revoked", code=2)
    cli("resume", "--run", "cold", code=2)
