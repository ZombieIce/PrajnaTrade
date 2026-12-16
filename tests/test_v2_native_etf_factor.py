"""Same-version native ETF source-to-first-calculation seam; all inputs synthetic."""

import shutil

import pytest
import yaml
from cli_helpers import data_report, repo_root
from test_v2_etf_field_evidence import FUNDS
from test_v2_etf_research_bridge import operator  # noqa: F401 - installed CLI audit fixture
from test_v2_factor_fixed import EXPIRY, OWNER, record_workspace
from test_v2_native_etf_cycle_plan import SESSIONS, synthetic_release
from test_v2_native_etf_cycles import cycle_args, grant_args, registration
from test_v2_observed_discovery import MACOS

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def strategy(root):
    record_workspace(root)
    folder = root / "PrajnaStrategies/demo_template"
    shutil.copytree(repo_root() / "examples/strategies/demo_template", folder)
    manifest = folder / "manifest.yaml"
    body = yaml.safe_load(manifest.read_text())
    body.update(market="cn_etf", benchmark=FUNDS[-1])
    body["data_requirements"][0].update(market="cn_etf", universe=list(FUNDS), history_range="auto")
    manifest.write_text(yaml.safe_dump(body))


def native_cycle(invoke, release, *, name="first", fields=("etf_close", "suspended")):
    research = invoke(*grant_args(release, fields=fields))["grant_id"]
    build = invoke(*registration(research, fields=fields))["build_id"]
    return research, invoke(*cycle_args(build, research, name=name))


def fixed_args(factor, cycle, name="etf_returns"):
    study = factor("start", *OWNER, "--factor", name)
    assert not study["computed"]
    return (*OWNER, "--study", study["study_id"], "--name", cycle["name"], "--cycle", cycle["cycle_id"])


def test_native_single_first_calculation_returns_same_handoff_and_uses_warmup(tmp_path, capsys, factor):
    strategy(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"})
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = fixed_args(factor, cycle)
    decision = factor("authorize-fixed", *req, "--research-grant", research, "--symbol", "513300",
                      "--session", SESSIONS[3], "--expires-at", EXPIRY)
    assert decision["status"] == "authorized" and "value" not in decision
    result = factor("evaluate-fixed", *req, "--grant", decision["grant_id"])
    assert result["status"] == "computed"
    assert result["value"] == pytest.approx(0.1)  # 9.9 / 9.0 − 1, independent of the calculator.
    assert result["sessions"] == SESSIONS[2:4] and result["warmup"] == [SESSIONS[2]]
    assert result["decision_at"] == SESSIONS[3] + "T15:31:00+08:00"
    assert result["version_id"] == release["etf_handoff_version"]
    assert not result["formal_validation_eligible"] and not result["shadow_eligible"]



def test_native_fit_has_independent_grant_and_leaves_missing_execution_evidence(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    fields = ("etf_close", "suspended", "etf_open")
    strategy(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys, fields=fields)

    def data(*cmd):
        return data_report(tmp_path, capsys, *cmd)

    research, cycle = native_cycle(data, release, fields=fields)
    req = fixed_args(factor, cycle)
    issue = ("authorize-fixed", *req, "--research-grant", research, "--symbol", "513300",
             "--session", SESSIONS[3], "--expires-at", EXPIRY)
    with no_payload(monkeypatch):
        decision = factor(*issue)["grant_id"]
        no_fit = factor("fit-fixed", *req, "--grant", decision, code=2)
        assert "rows" not in no_fit
        fit_args = ("authorize-fit", *req, "--grant", decision, "--fit-session", SESSIONS[5],
                    "--horizons", "[1,2,6]", "--benchmark", "518880")
        bogus = factor(*fit_args, "--fixture-version", "0" * 64, code=2)
        assert "fixture" in bogus["error"]
        mocked = factor("register-open-fixture", *req, "--grant", decision, "--fixture", "{}", code=2)
        assert "fixture" in mocked["error"]
        fit = factor(*fit_args, "--native")
        assert fit["grant_id"] != decision and fit["decision_input"] is False and fit["exploration_only"] is True
        result = factor("fit-fixed", *req, "--grant", fit["grant_id"])
        assert result["pending"] == [2] and result["clipped"] == [6]
        row, = result["rows"]
        assert row["entry_session"] == SESSIONS[4] and row["exit_session"] == SESSIONS[5]
        for name in ("raw", "excess"):
            assert row["returns"][name] == {
                "value": None, "reason": "entry:opening_execution_evidence_unavailable", "mature_at": None,
            }
        assert factor("evaluate-fixed", *req, "--grant", fit["grant_id"], code=2)["status"] == "blocked"
        data("revoke-etf-research", "--research-grant", research)
        assert factor("fit-fixed", *req, "--grant", fit["grant_id"], code=2)["status"] == "blocked"


def test_native_basket_history_keeps_l3_and_late_status_as_a_gap(tmp_path, capsys, factor):
    strategy(tmp_path)
    corrections = {(symbol, SESSIONS[3]): price for symbol, price in
                   zip(FUNDS, ("10.8", "9.9", "8.1"), strict=True)}
    release, _ = synthetic_release(tmp_path, capsys, closes=corrections)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = fixed_args(factor, cycle)

    def evaluate(day):
        grant = factor("authorize-fixed", *req, "--research-grant", research, "--basket",
                       "--session", day, "--expires-at", EXPIRY)["grant_id"]
        return factor("evaluate-fixed", *req, "--grant", grant)

    first = evaluate(SESSIONS[3])
    assert {row["symbol"]: row["value"] for row in first["results"]} == pytest.approx(
        dict(zip(FUNDS, (.2, .1, -.1), strict=True))
    )
    assert not first["decision_ready"] and first["exploration_only"]
    assert not first["contains_l3_evidence"]
    assert first["version_id"] == release["etf_handoff_version"]
    exact = [row for row in first["evidence"] if row["symbol"] == "513300"
             and row["session"] == SESSIONS[3] and row["field"] == "etf_close"]
    assert exact[0]["release"]["upper"] == SESSIONS[3] + "T15:31:00+08:00"
    assert exact[0]["system"]["received_at"] != exact[0]["release"]["upper"]

    later = evaluate(SESSIONS[5])
    assert later["exploration_only"] and later["contains_l3_evidence"] and not later["decision_ready"]
    l3, = [row for row in later["evidence"] if row["grade"] == "L3"]
    assert l3["symbol"] == "511260" and l3["restriction"] == "discovery_exploration_only"
    for row in later["results"]:
        if row["symbol"] == "518880":
            assert row["status"] == "missing" and row["value"] is None
        else:
            assert row["status"] == "computed" and row["value"] == 0
    late, = later["gaps"]
    assert late["symbol"] == "518880" and late["field"] == "suspended" and late["reason"] == "known_after_cutoff"


def test_native_correction_never_replaces_old_frozen_evidence(tmp_path, capsys, factor):
    strategy(tmp_path)
    key = ("513300", SESSIONS[4], "etf_close")
    closes = {key[:2]: "9.9"}
    release, acquisitions = synthetic_release(tmp_path, capsys, closes=closes)
    original = next(row for receipt in acquisitions for row in receipt["field_evidence"]["cells"]
                    if (row["symbol"], row["session"], row["field"]) == key)
    revise, _ = synthetic_release(
        tmp_path, capsys, revision_tag="second", closes={key[:2]: "10.8"},
        claim_overrides={key: {"lower": "15:32:00", "state": "corrected", "replaces": original["record_id"]}},
    )

    def data(*cmd):
        return data_report(tmp_path, capsys, *cmd)

    def bind(version, name):
        research, cycle = native_cycle(data, version, name=name)
        req = fixed_args(factor, cycle)
        decision = factor("authorize-fixed", *req, "--research-grant", research, "--symbol", key[0],
                          "--session", key[1], "--expires-at", EXPIRY)["grant_id"]
        return research, ("evaluate-fixed", *req, "--grant", decision)

    old_grant, old = bind(release, "old")
    first = factor(*old)
    _, replacement = bind(revise, "correction")
    newer = factor(*replacement)
    assert newer["version_id"] != first["version_id"] and newer["projection_id"] != first["projection_id"]
    assert first["value"] == pytest.approx(.1) and newer["value"] is None
    assert newer["gaps"][0]["reason"] == "known_after_cutoff"
    assert factor(*old) == first
    data("revoke-etf-research", "--research-grant", old_grant)
    assert factor(*old, code=2)["status"] == "blocked"


def test_installed_native_factor_reads_only_original_approved_physical_shards(tmp_path, capsys, operator):  # noqa: F811
    from prajna_core.data.market_versions import read_daily_version_header

    strategy(tmp_path)
    release, acquisitions = synthetic_release(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"},
                                              invoke=operator)
    market = tmp_path / "PrajnaData"
    dates = set(SESSIONS[2:4])
    approvals = {}
    for symbol, source in zip(FUNDS, acquisitions, strict=True):
        approvals[symbol] = {
            part["sha256"] for part in read_daily_version_header(market, source["version_id"])["partitions"]
            if part["date"] in dates and part["table"] in ("daily", "status")
        }
    assert all(len(pins) == 4 for pins in approvals.values())
    assert len(set.union(*approvals.values())) == 12
    research, cycle = native_cycle(lambda *args: operator(*args, allowed=set(),
                                                         metadata_writes={"daily_builds", "daily_cycles"}), release)

    def factor(*args, **options):
        return operator(*args, program="prajna-factor", **options)

    req = fixed_args(factor, cycle)
    issue = ("authorize-fixed", *req, "--research-grant", research, "--symbol", "513300",
             "--expires-at", EXPIRY, "--session")
    factor(*issue, SESSIONS[10], code=2)
    factor(*issue[:-4], "600000", *issue[-3:], SESSIONS[3], code=2)
    authorized = factor(*issue, SESSIONS[3], allowed=set())
    access = ("evaluate-fixed", *req, "--grant")
    for forbidden in (cycle["dev_snapshot_id"], cycle["build_id"], research):
        factor(*access, forbidden, code=2)
    evaluate = (*access, authorized["grant_id"])
    factor(*evaluate, code=87, blocked_group="daily_parquet")
    result = factor(*evaluate, allowed=approvals["513300"])
    assert result["value"] == pytest.approx(.1) and cycle["validation_boundary"]["start"] not in str(result)
    assert result["version_id"] == release["etf_handoff_version"]
    storage = market / "factor_studies" / "receipts"
    before = {path.name for path in storage.iterdir()}
    operator("revoke-etf-research", "--research-grant", research, allowed=set())
    assert factor(*evaluate, code=2, forbid_cycle_and_result=True)["status"] == "blocked"
    assert {path.name for path in storage.iterdir()} == before


def test_native_rejects_adjusted_and_open_signals_before_payload(tmp_path, capsys, factor, monkeypatch):
    import json

    from test_v2_etf_builds import no_payload

    strategy(tmp_path)
    fields = ("etf_close", "suspended", "etf_open")
    release, _ = synthetic_release(tmp_path, capsys, fields=fields)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release, fields=fields)
    baseline = factor("resolve", "--factor", "etf_returns")["definition"]
    retro = dict(baseline, price_basis="retrospective")
    opening = dict(baseline, formula=baseline["formula"].replace("etf_close", "etf_open"),
                   inputs={"etf_open": baseline["inputs"]["etf_close"]})
    common = ("--research-grant", research, "--symbol", "513300",
              "--session", SESSIONS[3], "--expires-at", EXPIRY)
    with no_payload(monkeypatch):
        for name, body in (("retrospective", retro), ("opensignal", opening)):
            factor("register", "--factor", name, "--definition", json.dumps(body))
            req = fixed_args(factor, cycle, name)
            assert factor("authorize-fixed", *req, *common, code=2)["status"] == "blocked"


@pytest.mark.isolation
@MACOS
def test_native_python_only_gets_minimal_window_and_no_workspace(tmp_path, capsys, factor, monkeypatch):
    from datetime import UTC, datetime

    from test_v2_python_factor import declaration

    from prajna_core.data import etf_research_grants
    from prajna_core.registry.worker_protocol import ReplayChannel

    strategy(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"})
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    probe = tmp_path / "synthetic-scope-canary"
    probe.write_text("outside the worker stage")
    source = f"""
import os

try:
    open({str(probe)!r}, "rb")
except PermissionError:
    pass
else:
    raise AssertionError("read outside stage")

def compute(window, params):
    assert {str(tmp_path)!r} not in str(os.environ)
    assert set(window) == {{"sessions", "fields"}} and set(window["fields"]) == {{"etf_close"}}
    assert window["sessions"] == {SESSIONS[2:4]!r}
    old, new = window["fields"]["etf_close"]
    return new - old
"""
    inputs = factor("resolve", "--factor", "etf_returns")["definition"]["inputs"]
    spec = declaration(factor, source, inputs=inputs, dependencies={"upstream": {}, "compute": {}})
    factor("register", "--factor", "scopedworker", "--definition", spec)
    lock = factor("prepare-python", "--factor", "scopedworker")["environment_lock"]
    req = fixed_args(factor, cycle, "scopedworker")
    key = factor("authorize-fixed", *req, "--research-grant", research, "--symbol", "513300",
                 "--session", SESSIONS[3], "--environment-lock", lock,
                 "--expires-at", "2050-01-01T00:00:00Z")["grant_id"]
    result = factor("evaluate-fixed", *req, "--grant", key)
    assert result["value"] == pytest.approx(.9) and result["environment_lock"] == lock

    class End:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 1, tzinfo=UTC).astimezone(zone)

    exchange = ReplayChannel.exchange
    loaded = []

    def after_load(channel, request, *, day=None):
        if "sessions" in request:
            pytest.fail("Sent a protected sample to the worker after child expiry")
        response = exchange(channel, request, day=day)
        if request == {"operation": "load"}:
            loaded.append(response["status"])
            monkeypatch.setattr(etf_research_grants, "datetime", End)
        return response

    monkeypatch.setattr(ReplayChannel, "exchange", after_load)
    blocked = factor("evaluate-fixed", *req, "--grant", key, code=2)
    assert loaded == ["ok"] and "Expired" in blocked["error"] and "receipt_id" not in blocked


def test_native_result_checks_expiry_after_serializing_and_before_archive(tmp_path, capsys, factor, monkeypatch):
    from datetime import UTC, datetime

    from prajna_core.data import etf_research_grants
    from prajna_core.factor import storage

    strategy(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = fixed_args(factor, cycle)
    grant = factor("authorize-fixed", *req, "--research-grant", research, "--symbol", "513300",
                   "--session", SESSIONS[3], "--expires-at", "2050-01-01T00:00:00Z")["grant_id"]
    watched = tmp_path / "PrajnaData" / "factor_studies" / "receipts"
    write = storage.canonical_json
    saw_receipt = []

    class End:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 1, tzinfo=UTC).astimezone(zone)

    def serializing(value):
        if value.get("schema") == "native-fixed-receipt-v1":
            saw_receipt.append(True)
            monkeypatch.setattr(etf_research_grants, "datetime", End)
        return write(value)

    monkeypatch.setattr(storage, "canonical_json", serializing)
    result = factor("evaluate-fixed", *req, "--grant", grant, code=2)
    assert saw_receipt == [True] and "Expired" in result["error"] and "receipt_id" not in result
    assert not list(watched.glob("[0-9a-f]*"))


@pytest.mark.parametrize("trigger", ["before_cycle_cache", "second_physical_open"])
def test_child_deadline_inside_projection_rejects_before_the_next_open(tmp_path, capsys, factor, monkeypatch, trigger):
    from datetime import UTC, datetime

    from prajna_core.data import etf_research_builds, etf_research_grants

    strategy(tmp_path)
    release, _ = synthetic_release(tmp_path, capsys)
    research, cycle = native_cycle(lambda *cmd: data_report(tmp_path, capsys, *cmd), release)
    req = fixed_args(factor, cycle)
    expire = "2050-01-01T00:00:00Z"
    grant = factor("authorize-fixed", *req, "--research-grant", research, "--symbol", "513300",
                   "--session", SESSIONS[3], "--expires-at", expire)["grant_id"]
    approved = factor("evaluate-fixed", *req, "--grant", grant)
    assert approved["value"] == 0
    seen = []
    opens = []

    class End:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 1, tzinfo=UTC).astimezone(zone)

    real_glob = type(tmp_path).glob
    real_open = type(tmp_path).open
    read = etf_research_builds.read_native_etf_partition

    def glob(path, pattern):
        materialized = list(real_glob(path, pattern))
        if trigger == "before_cycle_cache" and path.parent.name == "daily_cycles" and path.name == "native-etf":
            seen.append(path)
            monkeypatch.setattr(etf_research_grants, "datetime", End)
        return iter(materialized)

    def start_partition(*args):
        if trigger == "second_physical_open":
            seen.append(args[2])
            if len(seen) == 2:
                monkeypatch.setattr(etf_research_grants, "datetime", End)
        return read(*args)

    def guarded(path, *args, **kwargs):
        if path.parent.name == "native-etf":
            if trigger == "before_cycle_cache" and seen:
                pytest.fail("Expired child authority opened a cached cycle reference")
        if path.parent.parent.name == "daily_parquet":
            if trigger == "before_cycle_cache" or len(seen) >= 2:
                pytest.fail("Expired child authority opened a native position shard")
            opens.append(path)
        if path.parent.name == "receipts":
            pytest.fail("Rejected child opened/wrote the result cache")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "glob", glob)
    monkeypatch.setattr(type(tmp_path), "open", guarded)
    monkeypatch.setattr(etf_research_builds, "read_native_etf_partition", start_partition)
    denied = factor("evaluate-fixed", *req, "--grant", grant, code=2)
    assert "Expired" in denied["error"] and "receipt_id" not in denied
    assert len(seen) == (1 if trigger == "before_cycle_cache" else 2)
    assert len(opens) == (0 if trigger == "before_cycle_cache" else 1)
