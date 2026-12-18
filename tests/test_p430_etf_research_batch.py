"""The native ETF batch pilot never opens real or held-out observations."""

import json
import subprocess
import sys
from datetime import date, timedelta
from hashlib import sha256
from pathlib import Path

import pytest
from cli_helpers import data_report
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_native_etf_cycle_plan import SESSIONS, synthetic_release
from test_v2_native_etf_cycles import cycle_args
from test_v2_native_threshold import FIELDS, bind, define
from test_v2_observed_discovery import MACOS

from prajna_core.data.etf_income import reviewed_income
from prajna_core.data.market_versions import read_daily_version_header
from prajna_core.registry.portfolio import create_portfolio_package

FUNDS = ["511260", "513300", "518880"]
pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def _dividend_case(root, capsys, *, incomplete=False):
    define(root)
    start = date(2026, 11, 23) if incomplete else date(2025, 9, 15)
    dates = [start + timedelta(days=i) for i in range(17)]
    days = [d.isoformat() for d in dates if d.weekday() < 5]
    claims = {(s, d, f): {"lower": "09:30:00", "effective_at": d + "T09:30:00+08:00",
                          "kind": "exact", "upper": "09:30:00"}
              for s in FUNDS for d in days[:10] for f in ("etf_open", "suspended")}
    prices = {(s, d): "8.64" if not incomplete and s == "511260" and d >= "2025-09-23" else "10" for s in FUNDS for d in days}
    published, sources = synthetic_release(root, capsys, dates=dates, fields=FIELDS, closes=prices, opens=prices,
                                           claim_overrides=claims)

    def invoke(*args):
        return data_report(root, capsys, *args)

    scope = ("--symbols", *FUNDS, "--fields", *FIELDS, "--start", days[0], "--end", days[-1],
             "--as-of", days[-1] + "T15:31:00+08:00")
    grant = invoke("authorize-etf-research", "--etf-handoff-version", published["etf_handoff_version"],
                   "--research-purpose", "historical_discovery", "--allow-l3", *scope,
                   "--expires-at", "2099-12-31T00:00:00+08:00")["grant_id"]
    build = invoke("build-daily", "--cycle-reference", "--research-grant", grant, *scope)
    return (grant,), invoke(*cycle_args(build["build_id"], grant)), sources


def _case(tmp_path, capsys, invoke_native, *, with_dividend=False, incomplete=False):
    if with_dividend:
        request, cycle, sources = _dividend_case(tmp_path, capsys, incomplete=incomplete)
    else:
        request, cycle, sources = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    create_portfolio_package(tmp_path / "PrajnaStrategies", "alpha", FUNDS)
    granted = {
        p["sha256"] for source in sources
        for p in read_daily_version_header(tmp_path / "PrajnaData", source["version_id"])["partitions"]
        if p["table"] in ("daily", "status") and p["date"] in cycle["warmup"] + cycle["development"]
    }
    matrix = [{"run": "monthly", "strategy": "alpha", "parameters": {"frequency": "monthly"}},
              {"run": "quarterly", "strategy": "alpha", "parameters": {"frequency": "quarterly"}}]
    grant = request[-1]
    def call(*flags, rows=matrix, allowed=(), code=0):
        return invoke_native("etf", "batch", "--name", cycle["name"], "--cycle", cycle["cycle_id"],
                             "--research-grant", grant, "--batch", "sample", "--matrix", json.dumps(rows), *flags,
                             program="prajna-discovery", allowed=set(allowed), code=code)
    return call, matrix, cycle, grant, granted


def test_installed_preview_is_readonly_and_pins_inputs(tmp_path, capsys, operator):  # noqa: F811
    call, rows, _cycle, grant, _granted = _case(tmp_path, capsys, operator)
    def inventory():
        return {p.relative_to(tmp_path) for d in (".prajna", "PrajnaData", "PrajnaStrategies")
                for p in (tmp_path / d).rglob("*")}
    before = inventory()
    preview = call()
    assert preview["status"] == "planned"
    assert len(preview["batch_id"]) == 64
    assert [row["run"] for row in preview["variants"]] == ["monthly", "quarterly"]
    assert preview["scope"] == "development" and preview["data_kind"] == "synthetic"
    assert preview["return_basis"] == "unadjusted_price_only" and "dividend_evidence_id" not in preview
    assert grant not in str(preview) and str(tmp_path) not in str(preview)
    assert call(rows=[{**row, "unexpected": True} for row in rows], code=2)["status"] == "blocked"
    assert call(rows=[rows[0], rows[0]], code=2)["status"] == "blocked"
    assert call("--preview-id", preview["batch_id"], rows=list(reversed(rows)), code=2)["status"] == "blocked"
    assert inventory() == before
    invalid = subprocess.run([Path(sys.executable).with_name("prajna-discovery"), "etf", "batch", "--batch", "sample",
                              "--matrix", json.dumps(rows), "--dividends", "adjusted"], cwd=tmp_path,
                             capture_output=True, check=False, text=True)
    assert invalid.returncode == 2 and "invalid choice" in invalid.stderr and not invalid.stdout
    assert inventory() == before
    expired = {**rows[0], "environment_lock": "a" * 64}
    assert call(rows=[expired, rows[1]], code=2)["status"] == "blocked"
    strategy = tmp_path / "PrajnaStrategies" / "alpha" / "strategy" / "decision.py"
    strategy.write_text(strategy.read_text() + "\n# different package proof\n")
    assert call("--preview-id", preview["batch_id"], code=2)["status"] == "blocked"
    assert inventory() == before


@pytest.mark.isolation
@MACOS
def test_installed_batch_missing_only_and_sealed_receipt_integrity(tmp_path, capsys, operator):  # noqa: F811
    call, _rows, cycle, grant, allowed = _case(tmp_path, capsys, operator)
    token = ("--preview-id", call()["batch_id"])
    first = call(*token, "--max-new", "1", allowed=allowed, code=3)
    assert [(r["run"], r["state"]) for r in first["results"]] == [
        ("monthly", "new"), ("quarterly", "queued")]
    assert call(*token, code=2)["status"] == "blocked"
    trials = tmp_path / ".prajna" / "etf-portfolio-reports" / cycle["cycle_id"]
    old = Path(trials, "monthly", "comparison.json")
    checksum = sha256(old.read_bytes()).hexdigest()
    second = call(*token, "--resume", allowed=allowed)
    assert [(r["run"], r["state"]) for r in second["results"]] == [
        ("monthly", "reused"), ("quarterly", "new")]
    assert sha256(old.read_bytes()).hexdigest() == checksum
    hits = call(*token, "--resume")  # no market payload authorized by the test audit
    assert [r["state"] for r in hits["results"]] == ["reused", "reused"]
    original = ("--name", cycle["name"], "--cycle", cycle["cycle_id"], "--research-grant", grant)
    listed = operator("etf", "resume", *original, allowed=set(), program="prajna-discovery")
    assert listed["runs"] == ["monthly", "quarterly"]
    compared = operator("etf", "compare", *original, "--run", "monthly", "quarterly",
                        allowed=set(), program="prajna-discovery")
    assert compared["status"] == "completed"
    after = {p.relative_to(trials) for p in trials.rglob("*")}
    old.write_text("{}")
    assert call(*token, "--resume", code=2)["status"] == "blocked"
    assert {p.relative_to(trials) for p in trials.rglob("*")} == after
    operator("revoke-etf-research", "--research-grant", grant)
    assert call(*token, "--resume", code=2)["status"] == "blocked"


@pytest.mark.isolation
@MACOS
def test_installed_retry_preserves_failed_and_completed_receipts(tmp_path, capsys, operator):  # noqa: F811
    call, rows, cycle, _grant, allowed = _case(tmp_path, capsys, operator)
    create_portfolio_package(tmp_path / "PrajnaStrategies", "broken", FUNDS)
    decision = tmp_path / "PrajnaStrategies" / "broken" / "strategy" / "decision.py"
    decision.write_text("def decide(context, state, params): raise ValueError('private-strategy-marker')\n")
    rows = [rows[0], {**rows[1], "strategy": "broken", "run": "blocked"}]
    token = ("--preview-id", call(rows=rows)["batch_id"])
    first = call(*token, rows=rows, allowed=allowed, code=3)
    assert [(r["trial"], r["state"], r["status"]) for r in first["results"]] == [
        ("monthly", "new", "completed"), ("blocked", "new", "failed")]
    assert "private-strategy-marker" not in str(first)
    result_folder = tmp_path / ".prajna" / "etf-portfolio-reports" / cycle["cycle_id"]
    before = {name: (result_folder / name / "comparison.json").read_bytes() for name in ("monthly", "blocked")}
    second = call(*token, "--resume", rows=rows, allowed=allowed, code=3)
    assert [(r["trial"], r["state"], r["status"]) for r in second["results"]] == [
        ("monthly", "reused", "completed"), ("blocked-retry-1", "new", "failed")]
    assert all((result_folder / name / "comparison.json").read_bytes() == raw for name, raw in before.items())


@pytest.mark.isolation
@MACOS
def test_installed_reviewed_dividend_batch_uses_exact_gross_basis(tmp_path, capsys, operator):  # noqa: F811
    call, _rows, cycle, grant, allowed = _case(tmp_path, capsys, operator, with_dividend=True)
    flags = ("--dividends", "reviewed")
    evidence = reviewed_income(FUNDS, cycle["warmup"] + cycle["development"])
    assert evidence["complete"] and evidence["notices"]
    reviewed = call(*flags)
    price = call()
    assert reviewed["batch_id"] != price["batch_id"]
    assert reviewed["return_basis"] == "gross_cash_distribution_total_return"
    assert reviewed["dividend_evidence_id"] == evidence["evidence_id"]
    token = ("--preview-id", reviewed["batch_id"])
    assert call(*token, code=2)["status"] == "blocked"  # gross plan cannot silently run price-only.
    fresh = call(*flags, *token, allowed=allowed)
    assert [r["state"] for r in fresh["results"]] == ["new", "new"]
    assert call(*flags, *token, "--resume")["status"] == "completed"  # no payload authorized.
    original = ("--name", cycle["name"], "--cycle", cycle["cycle_id"], "--research-grant", grant)
    saved = [operator("etf", "resume", *original, "--run", name, allowed=set(), program="prajna-discovery")
             for name in ("monthly", "quarterly")]
    for report in saved:
        assert report["dividend_evidence"] == evidence
        assert report["execution_policy"]["dividend_evidence_id"] == evidence["evidence_id"]
        assert report["execution_policy"]["return_basis"] == reviewed["return_basis"]
        for key in ("candidate", "benchmark", "buy_hold"):
            account = report[key]
            assert account["metrics"]["total_return"] > account["metrics"]["raw_price_return"]
            assert any(o["dividends"]["receivable"] for o in account["equity_curve"])
    assert saved[0]["benchmark"] == saved[1]["benchmark"] and saved[0]["buy_hold"] == saved[1]["buy_hold"]


def test_batch_receipt_rejects_wrong_evidence_or_return_basis():
    from prajna_core.data import etf_research_batch as batch

    evidence = reviewed_income(FUNDS, ["2022-05-19", "2022-05-20"])
    assert not evidence["complete"]
    support = {"return_basis": "unadjusted_price_only", "dividend_evidence": evidence}
    report = {"status": "completed", "execution_policy": {
        "return_basis": support["return_basis"], "dividend_evidence_id": evidence["evidence_id"],
    }}
    batch._verified_return_basis(report, support)
    for wrong in ({"dividend_evidence_id": "0" * 64}, {"return_basis": "gross_cash_distribution_total_return"}):
        with pytest.raises(batch.BatchError, match="exact planned return basis"):
            batch._verified_return_basis({**report, "execution_policy": {**report["execution_policy"], **wrong}}, support)


@pytest.mark.isolation
@MACOS
def test_incomplete_reviewed_batch_compares_with_native_singles_but_not_price_only(tmp_path, capsys, operator):  # noqa: F811
    call, rows, cycle, grant, allowed = _case(tmp_path, capsys, operator, with_dividend=True, incomplete=True)
    dividend = ("--dividends", "reviewed")
    reviewed = call(*dividend, rows=rows[:1])
    assert reviewed["return_basis"] == "unadjusted_price_only" and reviewed["dividend_evidence_id"]
    call(*dividend, "--preview-id", reviewed["batch_id"], rows=rows[:1], allowed=allowed)
    anchor = ("--name", cycle["name"], "--research-grant", grant)
    single = ("--strategy", "alpha", "--warmup", str(len(cycle["warmup"])))

    def etf(verb, *args, opens=(), code=0):
        return operator("etf", verb, *anchor, *args, allowed=set(opens), code=code, program="prajna-discovery")

    for name, flags in (("single-incomplete", dividend), ("single-price", ())):
        plan = etf("preview", *single, *flags)
        actual = etf("run", *single, *flags, "--preview-id", plan["preview_id"], "--run", name, opens=allowed)
        assert actual["execution_policy"]["return_basis"] == "unadjusted_price_only"
    frozen = ("--cycle", cycle["cycle_id"], "--run", "monthly")
    matching = etf("compare", *frozen, "single-incomplete")
    assert matching["status"] == "completed"
    assert all(t[key]["metrics"]["total_return"] is None for t in matching["trials"]
               for key in ("candidate", "benchmark", "buy_hold"))
    assert etf("compare", *frozen, "single-price", code=2)["status"] == "blocked"


def test_batch_blocks_real_grant_before_source_headers_and_parses_matrix_first(tmp_path, capsys, monkeypatch):
    from prajna_core.data import etf_research_builds
    from prajna_core.discovery import main

    request, cycle, _ = bind(tmp_path, capsys, lambda *a: data_report(tmp_path, capsys, *a))
    calls = []

    def pretend_real(*args, **kwargs):
        calls.append("authenticated_owner_grant")
        return {"data_kind": "real", "version_id": "0" * 64}  # All on-disk fixtures remain synthetic. Do not link to real source evidence.

    def no_source(*args, **kwargs):
        pytest.fail("Batch tried to open source headers with a non-synthetic grant")

    monkeypatch.setattr(etf_research_builds, "permitted", pretend_real)
    monkeypatch.setattr(etf_research_builds, "read_field_handoff_headers", no_source)
    route = ["etf", "--workspace", str(tmp_path), "batch", "--batch", "source-check", "--matrix"]
    assert main([*route, "[{}]"]) == 2
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"
    assert not calls
    rows = json.dumps([{"run": "ok", "strategy": "alpha", "parameters": {}}])
    assert main([*route, rows, "--name", cycle["name"], "--cycle", cycle["cycle_id"],
                 "--research-grant", request[-1]]) == 2
    assert main([*route, rows]) == 2
    assert len(calls) == 2
    assert all("status" in json.loads(line) and SESSIONS[-1] not in line
               for line in capsys.readouterr().out.splitlines())


def test_inherited_boundary_grant_kind_is_verified_before_opening_parent_source(monkeypatch):
    from types import SimpleNamespace

    from prajna_core.data import etf_research_builds, etf_research_cycles
    from prajna_core.data.etf_research_grants import ResearchBuildError

    calls = []

    def authenticate(roots, key, **kwargs):
        calls.append((key, kwargs["portfolio"]))
        return {"data_kind": "real", "version_id": "0" * 64}  # Fixture double; no real file is accessed.

    def forbidden(*args, **kwargs):
        pytest.fail("Expanded synthetic basket opened headers from a differently authorized source")

    monkeypatch.setattr(etf_research_builds, "permitted", authenticate)
    monkeypatch.setattr(etf_research_builds, "read_field_handoff_headers", forbidden)
    access = SimpleNamespace(roots=object(), portfolio=True, grant={"data_kind": "synthetic"})
    common = {"workspace_ref": "fixture", "purpose": "historical_discovery", "calendar_sha256": "0" * 64}
    prior = {**common, "grant_id": "fixture-prior", "selection": {"symbols": FUNDS[:2], "end": "2024-04-17"}}
    parent = {"scope": etf_research_cycles.NATIVE_CYCLE, "data_kind": "synthetic", "cycle_id": "parent",
              "authorization": prior, "warmup": []}
    current = {**common, "inherit_cycle": "parent", "grant_id": "fixture-current", "warmup_sessions": 1,
               "selection": {"symbols": FUNDS, "end": "2024-04-17"}}
    with pytest.raises(ResearchBuildError, match="authorized data kind"):
        etf_research_cycles._boundary(access, current, [parent], [])
    assert calls == [("fixture-prior", True)]


@pytest.mark.isolation
@MACOS
def test_installed_batch_executes_external_python_with_exact_prepared_lock(tmp_path, capsys, operator):  # noqa: F811
    from prajna_core.registry.compute import prepare_environment
    from prajna_core.registry.packages import load_package

    call, _rows, cycle, grant, allowed = _case(tmp_path, capsys, operator)
    create_portfolio_package(tmp_path / "PrajnaStrategies", "locked_external", FUNDS)
    folder = tmp_path / "PrajnaStrategies" / "locked_external"
    (folder / "requirements.txt").write_text("numpy>=2.0\n")
    (folder / "strategy" / "decision.py").write_text("""from prajna_core.contracts import TargetAllocationIntent


def decide(context, state, params):
    import numpy

    if state:
        return TargetAllocationIntent(), state
    legs = numpy.array([1, 1, 2], dtype='float64')
    a, b, cash = (float(value / legs.sum()) for value in legs)
    return TargetAllocationIntent(weights={'511260': a, '513300': b, 'CASH': cash}), {'locked_numpy_sum': int(legs.sum())}
""")
    package, environment = prepare_environment(tmp_path, load_package(folder))
    lock = environment["environment_lock"]
    unlabeled = {"run": "locked", "strategy": "locked_external", "parameters": {"frequency": "monthly"}}
    assert call(rows=[unlabeled], code=2)["status"] == "blocked"
    rows = [{**unlabeled, "environment_lock": lock}]
    plan = call(rows=rows)
    assert plan["variants"][0]["environment_lock"] == lock
    assert plan["variants"][0]["package"] == package.identity(unlabeled["parameters"]).to_json()
    token = ("--preview-id", plan["batch_id"])
    assert call(*token, rows=rows, allowed=allowed)["status"] == "completed"
    reopened = operator("etf", "resume", "--name", cycle["name"], "--cycle", cycle["cycle_id"],
                        "--research-grant", grant, "--run", "locked", allowed=set(), program="prajna-discovery")
    assert reopened["candidate"]["fills"]
    assert reopened["candidate"]["strategy_state"] == {"locked_numpy_sum": 4}
    assert call(*token, "--resume", rows=rows)["results"][0]["state"] == "reused"
