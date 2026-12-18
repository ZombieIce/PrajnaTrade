"""Installed native ETF Validation using synthetic, audited market partitions only."""

import json
import subprocess
from functools import partial
from time import monotonic

import pytest
from cli_helpers import data_report, offline_env
from test_v2_etf_prepare import PRICES
from test_v2_etf_research_bridge import DENIED_ACCESS_AUDIT
from test_v2_etf_research_bridge import operator as operator
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import FUNDS, SESSIONS, synthetic_release
from test_v2_native_etf_factor import native_cycle
from test_v2_observed_discovery import MACOS
from test_workspace_setup import installed_research_bin as installed_research_bin

from prajna_core.data.market_versions import read_daily_version_header


def _partitions(root, acquisitions, days):
    return {
        part["sha256"] for acquisition in acquisitions
        for part in read_daily_version_header(root / "PrajnaData", acquisition["version_id"])["partitions"]
        if part["table"] in {"daily", "status"} and part["date"] in days
    }


_LEASE_AND_RUNTIME_AUDIT = r"""
from datetime import UTC, datetime
from fcntl import LOCK_EX, LOCK_NB, flock
from io import BytesIO
from prajna_core.data import etf_research_grants
from prajna_core.governance.observed_store import ObservedStore
from prajna_core.governance import cli
from prajna_core.registry import IsolationUnavailable, RestrictedRunner

if os.environ.get("PRAJNA_TEST_UNPROVEN_DISCOVERY_RUNTIME"):
    from prajna_core.workspace import installed_runtime
    def unavailable(*args):
        raise ValueError("no installed source proof")
    installed_runtime.validation_runtime_pin = unavailable

if os.environ.get("PRAJNA_TEST_DENY_ISOLATION"):
    def no_probe(self):
        raise IsolationUnavailable("synthetic probe refusal")
    RestrictedRunner.check_available = no_probe

if os.environ.get("PRAJNA_TEST_DENY_FULL_REPORT"):
    def no_report(self, receipt):
        os._exit(89)
    ObservedStore.report = no_report

if changed := os.environ.get("PRAJNA_TEST_RUNTIME_CHANGE"):
    original_bytes = Path.read_bytes
    def changed_bytes(path):
        original = original_bytes(path)
        if path.as_posix().endswith("/" + changed):
            return original + b"\n# changed runtime module\n"
        return original
    Path.read_bytes = changed_bytes

if os.environ.get("PRAJNA_TEST_CHANGED_DEPENDENCY"):
    original_open = Path.open
    def dependency_bytes(path, *args, **kwargs):
        handle = original_open(path, *args, **kwargs)
        if args == ("rb",) and path.as_posix().endswith("/yaml/__init__.py"):
            with handle:
                return BytesIO(handle.read() + b"\n# changed dependency bytes; same metadata\n")
        return handle
    Path.open = dependency_bytes

class SourceExpired(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2095, 1, 1, tzinfo=UTC).astimezone(tz)

if os.environ.get("PRAJNA_TEST_SOURCE_EXPIRED") == "before":
    etf_research_grants.datetime = SourceExpired

expire_between = os.environ.get("PRAJNA_TEST_SOURCE_EXPIRED") == "between_candidates"
revoke_next = os.environ.get("PRAJNA_TEST_REVOKE_AFTER_FIRST")
if expire_between or revoke_next:
    from contextlib import redirect_stdout
    from io import StringIO
    native_execute = cli.execute_native_etf
    def advance_after_completed_item(*args, **kwargs):
        result = native_execute(*args, **kwargs)
        if result["status"] == "completed" and not advance_after_completed_item.done:
            advance_after_completed_item.done = True
            if expire_between:
                etf_research_grants.datetime = SourceExpired
            if revoke_next:
                with redirect_stdout(StringIO()):
                    if cli.main(["revoke-authorization", "--workspace", os.getcwd(),
                                 "--authorization-id", revoke_next, "--confirm"]):
                        raise AssertionError("Synthetic operator revocation was not recorded")
        return result
    advance_after_completed_item.done = False
    cli.execute_native_etf = advance_after_completed_item

if os.environ.get("PRAJNA_TEST_SOURCE_EXPIRED") == "render":
    before_expiry = cli.daily_report_json
    def expire_after_render(result):
        rendered = before_expiry(result)
        etf_research_grants.datetime = SourceExpired
        return rendered
    cli.daily_report_json = expire_after_render

if lease_workspace := os.environ.get("PRAJNA_TEST_LEASE_WORKSPACE"):
    def revoker_cannot_enter(lock):
        fd = os.open(lock, os.O_RDWR)
        try:
            try:
                flock(fd, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                return
            os._exit(88)
        finally:
            os.close(fd)
    def check_leases():
        revoker_cannot_enter(Path(lease_workspace) / ".prajna/etf-research/.writer.lock")
        revoker_cannot_enter(Path(lease_workspace) / "PrajnaData/trusted_store/.writer.lock")
    publish = ObservedStore.publish
    def checked_publish(self, *args, **kw):
        check_leases()
        return publish(self, *args, **kw)
    ObservedStore.publish = checked_publish
    render = cli.daily_report_json
    def checked_render(result):
        check_leases()
        return render(result)
    cli.daily_report_json = checked_render
"""


def _run_validation(root, command, *args, bin_dir, allowed=(), code=0, deny_isolation=False, changed=None, lease=False,
                program="prajna-validation", unproved=False, dependency_changed=False, source_expired=None,
                deny_full_report=False, revoke_after_first=None, runner=None):
    entry = bin_dir / program
    env = offline_env(root)
    # offline_env writes the socket audit first; preserve it when extending
    # the installed subprocess fixture with data and authority checks.
    with (root / "sitecustomize.py").open("a", encoding="utf-8") as hook:
        hook.write(DENIED_ACCESS_AUDIT)
        hook.write(_LEASE_AND_RUNTIME_AUDIT)
    if unproved:
        env["PRAJNA_TEST_UNPROVEN_DISCOVERY_RUNTIME"] = "1"
    if deny_isolation:
        env["PRAJNA_TEST_DENY_ISOLATION"] = "1"
    if deny_full_report:
        env["PRAJNA_TEST_DENY_FULL_REPORT"] = "1"
    if changed:
        env["PRAJNA_TEST_RUNTIME_CHANGE"] = changed
    if dependency_changed:
        env["PRAJNA_TEST_CHANGED_DEPENDENCY"] = "1"
    if source_expired:
        env["PRAJNA_TEST_SOURCE_EXPIRED"] = source_expired
    if revoke_after_first:
        env["PRAJNA_TEST_REVOKE_AFTER_FIRST"] = revoke_after_first
    if lease:
        env["PRAJNA_TEST_LEASE_WORKSPACE"] = str(root)
    env.update(PRAJNA_TEST_DENIAL_LAKE=str(root / "PrajnaData" / "market_data"),
               PRAJNA_TEST_ALLOWED_PARTITIONS=",".join(sorted(allowed)))
    result = (runner or subprocess.run)([entry, command, "--workspace", str(root), *args], env=env,
                                        cwd=root, capture_output=True, text=True, timeout=60)
    assert result.returncode == code, (result.stdout, result.stderr)
    if code == 87:
        assert "Denied request attempted market payload access" in result.stderr
        return None
    return json.loads(result.stdout)



@pytest.fixture
def _validation(installed_research_bin):
    return partial(_run_validation, bin_dir=installed_research_bin)


@pytest.mark.parametrize("revoked", [False, True], ids=["two-fresh-authorities", "revoked-before-payload"])
def test_native_operator_materialization_keeps_both_checks_without_discovery_cache(tmp_path, monkeypatch, revoked):
    from types import SimpleNamespace

    from prajna_core.data import etf_research_builds as builds

    calls = []
    access = builds.ETFResearchAccess(
        roots=SimpleNamespace(data=tmp_path), key="synthetic",
        grant={"data_kind": "synthetic", "purpose": "historical_discovery"},
        stored={}, headers={}, receipts={}, deadline=None, portfolio=True,
    )

    def operator_checkpoint():
        calls.append("operator")
        if revoked and "header" in calls:
            raise ValueError("synthetic operator approval revoked")

    def read(root, objects, checkpoint, kind, *, discovery_cached_header):
        assert root == tmp_path and kind == "synthetic" and not discovery_cached_header
        checkpoint()
        calls.append("header")
        checkpoint()
        calls.append("payload")
        return ["synthetic"]

    monkeypatch.setattr(builds.ETFResearchAccess, "checkpoint", lambda self: calls.append("source"))
    monkeypatch.setattr(builds, "_read_cells", read)
    prefix = ["operator", "source", "operator", "source", "header"]
    if revoked:
        with pytest.raises(ValueError, match="operator approval revoked"):
            access.materialize(object(), operator_checkpoint=operator_checkpoint)
        assert calls == [*prefix, "operator"]
    else:
        assert access.materialize(object(), operator_checkpoint=operator_checkpoint) == ["synthetic"]
        assert calls == [*prefix, "operator", "source", "payload", "operator", "source"]


def test_validation_executor_refuses_reviewed_income_as_a_distinct_model():
    from prajna_core.data.etf_portfolio import run_validation_portfolio

    with pytest.raises(ValueError, match="no reviewed dividend execution model"):
        run_validation_portfolio({"dividend_evidence": {}}, None, None, options=None, include_cash=False,
                                 runner=None, checkpoint=lambda: pytest.fail("unsupported computation began"))


def test_report_custody_checks_both_inherited_authorities_without_payload(tmp_path, capsys, monkeypatch):
    from dataclasses import replace
    from datetime import UTC, datetime

    from test_v2_etf_builds import no_payload
    from test_v2_native_etf_cycles import grant_args

    from prajna_core.contracts.schema import digest
    from prajna_core.data import etf_research_grants
    from prajna_core.data.etf_research_builds import authorize_research_access
    from prajna_core.data.etf_research_cycles import native_etf_operator_cycle
    from prajna_core.governance.native_etf import native_report_lease
    from prajna_core.workspace import resolve_workspace

    def invoke(*args):
        return data_report(tmp_path, capsys, *args)

    record_workspace(tmp_path)
    publication, _ = synthetic_release(tmp_path, capsys, fields=PRICES)
    grant, cycle = native_cycle(invoke, publication, fields=PRICES)
    inherited = invoke(*grant_args(publication, fields=PRICES, expires="2090-01-01T00:00:00Z"))["grant_id"]
    roots = resolve_workspace(tmp_path)

    class InheritedExpired(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2095, 1, 1, tzinfo=UTC).astimezone(tz)

    with no_payload(monkeypatch):
        with native_etf_operator_cycle(roots, cycle["cycle_id"], grant) as operator:
            upstream = authorize_research_access(roots, inherited)
            # The fixture supports one synthetic basket; supply the second
            # genuinely recorded authority at the same operator seam used
            # when a larger real basket inherits the original boundary.
            authority = replace(operator._access, boundary_authority=upstream)
            custody = replace(operator, _access=authority).report_custody()
        assert [item["grant_id"] for item in custody] == [grant, inherited]
        runtime = {"data_kind": "synthetic", "workspace_ref": custody[0]["workspace_ref"],
                   "source_grant_fingerprint": digest(grant), "source_custody_fingerprint": digest(custody)}
        bundle = {"candidate": {"runtime_identity": runtime}, "source_custody": custody}
        with native_report_lease(roots, bundle) as checkpoint:
            checkpoint()
            with monkeypatch.context() as timing:
                timing.setattr(etf_research_grants, "datetime", InheritedExpired)
                with pytest.raises(ValueError, match="grant expired"):
                    checkpoint()
        invoke("revoke-etf-research", "--research-grant", inherited)
        etf_research_grants.require_saved_report_grant(roots, grant, runtime["workspace_ref"])
        with pytest.raises(ValueError, match="grant expired or revoked"), native_report_lease(roots, bundle):
            pytest.fail("The still-current selected grant cannot replace revoked inherited custody")


def test_installed_dependency_evidence_hashes_actual_recorded_bytes(tmp_path, monkeypatch):
    from base64 import urlsafe_b64encode
    from hashlib import sha256

    from prajna_core.workspace import installed_runtime

    payload = tmp_path / "sample.py"
    initial = b"constant = 1\n"
    payload.write_bytes(initial)
    wheel = tmp_path / "sample-1.0.dist-info"
    wheel.mkdir()
    (wheel / "METADATA").write_text("Name: sample\nVersion: 1.0\n")
    fingerprint = urlsafe_b64encode(sha256(initial).digest()).decode().rstrip("=")
    record = wheel / "RECORD"
    record.write_text(f"sample.py,sha256={fingerprint},{len(initial)}\n")
    monkeypatch.setattr(installed_runtime, "get_path", lambda _: str(tmp_path))
    assert installed_runtime._dependency_evidence(tmp_path)["sample"]["version"] == "1.0"
    payload.write_bytes(b"constant = 2\n")
    with pytest.raises(ValueError, match="payload differs"):
        installed_runtime._dependency_evidence(tmp_path)
    payload.unlink()
    with pytest.raises(ValueError, match="Unverifiable installed dependency"):
        installed_runtime._dependency_evidence(tmp_path)


def _installed_price_trial_setup(tmp_path, capsys):
    def invoke(*args):
        return data_report(tmp_path, capsys, *args)

    record_workspace(tmp_path)
    (tmp_path / "PrajnaStrategies").mkdir()
    claims = {
        (symbol, day, field): {"lower": "09:30:00", "effective_at": day + "T09:30:00+08:00"}
        for symbol in FUNDS for day in SESSIONS for field in ("etf_open", "suspended")
    }
    publication, acquisitions = synthetic_release(tmp_path, capsys, fields=PRICES, invoke=invoke,
                                                   evidence_sessions=len(SESSIONS), claim_overrides=claims,
                                                   source_expiry="2090-01-01T00:00:00Z")
    grant, cycle = native_cycle(invoke, publication, fields=PRICES)
    discovery_only = _partitions(tmp_path, acquisitions, cycle["warmup"] + cycle["development"])
    return grant, cycle, acquisitions, discovery_only


@pytest.mark.isolation
@MACOS
def test_installed_freeze_native_trial_does_not_open_held_out_rows(
    tmp_path, capsys, operator, installed_research_bin, _validation,
):
    operator = partial(operator, bin_dir=installed_research_bin)
    grant, cycle, acquisitions, discovery_only = _installed_price_trial_setup(tmp_path, capsys)
    common = ("--strategy", "portfolio", "--template", "permanent", "--warmup", "2")
    plan = operator("etf", "preview", *common, program="prajna-discovery", allowed=set())
    trial = operator("etf", "run", *common, "--run", "selection", "--preview-id", plan["preview_id"],
                     program="prajna-discovery", allowed=discovery_only)
    freeze_args = ("--strategy", "portfolio", "--run", "selection", "--etf-cycle", cycle["cycle_id"],
                   "--research-grant", grant)
    assert trial["validation_runtime_sha256"]
    changed = _validation(tmp_path, "freeze", *freeze_args, changed="prajnatrade/lot_execution.py", code=2)
    assert "original discovery installed runtime" in changed["error"].lower()
    run = _validation(tmp_path, "etf", "run", *common[:2], "--warmup", "2", "--run", "no_proof",
                      "--preview-id", operator("etf", "preview", *common[:2], "--warmup", "2",
                                               program="prajna-discovery", allowed=set())["preview_id"],
                      program="prajna-discovery", unproved=True, allowed=discovery_only)
    assert run["status"] == "completed" and "validation_runtime_sha256" not in run
    no_proof = (*freeze_args[:3], "no_proof", *freeze_args[4:])
    assert "not verified" in _validation(tmp_path, "freeze", *no_proof, code=2)["error"]
    frozen = _validation(tmp_path, "freeze", *freeze_args, allowed=discovery_only)
    assert frozen["status"] == "frozen"
    assert frozen["data_kind"] == "synthetic"
    assert frozen["cycle_id"] == trial["cycle_id"]
    assert frozen["scoring_sessions"][0] == cycle["validation_boundary"]["start"]
    assert frozen["scoring_sessions"][-1] == cycle["validation_boundary"]["end"]
    assert frozen["strategy_code_identity"] == trial["package"]
    assert frozen["cost_rules"] == trial["options"]
    assert frozen["execution_rules"]["benchmark_members"] == trial["benchmark_members"]
    assert trial["development"][-1] < frozen["scoring_sessions"][0]
    # Denial must happen before opening market bytes even if the freeze is valid.
    identity = frozen["candidate_digest"]
    inputs = ("--candidate", identity, "--authorization-id", "synthetic-use")
    assert "active operator authorization" in _validation(tmp_path, "run", *inputs, code=2)["error"]
    _validation(tmp_path, "authorize", *inputs, code=2)
    assert _validation(tmp_path, "authorize", *inputs, "--confirm")["status"] == "authorized"

    # A changed implementation cannot borrow the original sealed strategy ID.
    source = tmp_path / "PrajnaStrategies" / "portfolio" / "strategy" / "decision.py"
    source.write_bytes(source.read_bytes() + b"\n# changed bytes\n")
    rejected = _validation(tmp_path, "freeze", *freeze_args, allowed=discovery_only, code=2)
    assert "restore" in rejected["error"].lower()
    # A frozen run instead loads the sealed code, not the edited live package.
    all_scoped = discovery_only | _partitions(tmp_path, acquisitions, frozen["scoring_sessions"])
    # Positive protection control: the process stops as soon as an otherwise
    # authorized request attempts to open a held-out partition. Retrying uses
    # the same reservation and doesn't issue a second authorization.
    _validation(tmp_path, "run", *inputs, allowed=discovery_only, code=87)
    waiting = _validation(tmp_path, "history", "--candidate", identity)
    assert waiting["use_count"] == 1 and waiting["uses"][0]["status"] == "reserved"
    accepted = _validation(tmp_path, "run", *inputs, allowed=all_scoped, lease=True)
    assert accepted["status"] == "completed" and accepted["use_number"] == 1
    receipt = accepted["validation_receipt_id"]
    report = _validation(tmp_path, "report", "--receipt", receipt, lease=True)
    assert report["scope"] == "validation" and report["evidence_grade"] == "L3"
    assert report["return_basis"] == "unadjusted_price_only"
    assert report["actual_source_observations"]
    assert all(row["system"]["received_at"] and row["session"] in frozen["scoring_sessions"]
               for row in report["actual_source_observations"])
    for side in ("candidate", "benchmark"):
        assert report[side]["metrics"]["complete_interval"]
        assert [p["date"] for p in report[side]["equity_curve"]] == frozen["scoring_sessions"]
        assert report[side]["fills"]
    # Saved evidence requires neither an isolation backend nor today's
    # executable code. Cached reads do not open price partitions.
    assert _validation(tmp_path, "run", *inputs, deny_isolation=True,
                       changed="prajnatrade/lot_execution.py") == accepted
    assert _validation(tmp_path, "report", "--receipt", receipt, deny_isolation=True,
                       changed="prajna_core/data/etf_events.py") == report
    assert "fixture evidence permission" in _validation(
        tmp_path, "run", *inputs, source_expired="before", code=2,
    )["error"]
    # The grant remains valid in 2095, but a source expiry crossing serialization
    # must result in one refusal, not full JSON followed by an error.
    expired = _validation(tmp_path, "report", "--receipt", receipt, source_expired="render", code=2)
    assert set(expired) == {"status", "stage", "error"} and "fixture evidence permission" in expired["error"]
    history = _validation(tmp_path, "history", "--candidate", identity)
    assert history["use_count"] == 1 and history["recorded_local_candidate_count"] == 1
    assert len(history["uses"][0]["attempts"]) == 2

    admission = ("--candidate", identity, "--receipt", receipt, "--admission-id", "synthetic-admission",
                 "--approved-by", "synthetic-operator")
    assert "human approval" in _validation(tmp_path, "admit", *admission, code=2)["error"].lower()
    admitted = _validation(tmp_path, "admit", *admission, "--confirm")
    assert admitted["candidate_digest"] == identity and admitted["data_kind"] == "synthetic"
    assert _validation(tmp_path, "release", "--release", admitted["release_id"]) == admitted
    shadow = _validation(tmp_path, "report", "--release", admitted["release_id"], "--mode", "replay",
                         program="prajna-shadow", deny_full_report=True, code=2)
    assert "not supported by Shadow" in shadow["error"]
    assert not (tmp_path / "PrajnaData/shadow_ledgers").exists()

    another = ("--candidate", identity, "--authorization-id", "repeat-use")
    _validation(tmp_path, "authorize", *another, "--confirm")
    changed_dep = _validation(tmp_path, "run", *another, dependency_changed=True, code=2)
    assert "dependency payload differs" in changed_dep["error"]
    for module in ("prajna_core/data/etf_events.py", "prajnatrade/lot_execution.py",
                   "prajna_core/registry/_worker.py"):
        refused = _validation(tmp_path, "run", *another, changed=module, allowed=(), code=2)
        assert "original pinned ETF workspace" in refused["error"]
    isolated = _validation(tmp_path, "run", *another, deny_isolation=True, code=2)
    assert isolated["stage"] == "strategy_preflight"
    assert _validation(tmp_path, "run", *another, code=3)["status"] == "warning"
    assert _validation(tmp_path, "history", "--candidate", identity)["use_count"] == 1

    # The same approved peer stops at its own live boundary, not at batch
    # preflight. The settled receipt survives, and no peer use is reserved.
    for override, stage in (({"source_expired": "between_candidates"}, "candidate_execution"),
                            ({"deny_isolation": True}, "strategy_preflight")):
        partial_result = _validation(tmp_path, "run", *inputs, *another, "--acknowledge-overlap", code=3, **override)
        assert partial_result["status"] == "partial" and partial_result["data_kind"] == "synthetic"
        assert partial_result["counts"] == {"success": 1, "failed": 1, "not_executed": 0}
        settled, stopped = partial_result["results"]
        assert settled["outcome"] == "success" and settled["validation_receipt_id"] == receipt
        assert stopped["outcome"] == "failed" and stopped["stage"] == stage
        assert "validation_receipt_id" not in stopped
    assert _validation(tmp_path, "history", "--candidate", identity)["uses"] == history["uses"]

    # An unapproved batch is rejected before an earlier valid candidate can
    # use protected data or spend an attempt.
    bad_batch = (*another, "--candidate", identity, "--authorization-id", "never-authorized")
    _validation(tmp_path, "run", *bad_batch, "--acknowledge-overlap", code=2)
    assert _validation(tmp_path, "history", "--candidate", identity)["use_count"] == 1

    # The old mode's authorization cannot be borrowed by an exact but
    # separately frozen strict selection. Strict refusal never opens rows.
    source.write_bytes(source.read_bytes().removesuffix(b"\n# changed bytes\n"))
    strict = _validation(tmp_path, "freeze", *freeze_args, "--mode", "strict", allowed=discovery_only)
    assert strict["candidate_digest"] != identity
    wrong = ("--candidate", strict["candidate_digest"], "--authorization-id", "synthetic-use")
    assert "exact ETF candidate" in _validation(tmp_path, "run", *wrong, code=2)["error"]
    strict_use = ("--candidate", strict["candidate_digest"], "--authorization-id", "strict-use")
    _validation(tmp_path, "authorize", *strict_use, "--confirm")
    failure = _validation(tmp_path, "run", *strict_use, "--acknowledge-overlap", code=3)
    assert failure["reason"] == "strict_native_open_and_release_evidence_unavailable"
    assert "validation_receipt_id" not in failure

    revoked = _validation(tmp_path, "revoke-authorization", "--authorization-id", "synthetic-use", "--confirm")
    assert revoked["status"] == "revoked"
    _validation(tmp_path, "run", *inputs, code=2)
    _validation(tmp_path, "report", "--receipt", receipt, code=2)
    _validation(tmp_path, "release", "--release", admitted["release_id"], code=2)
    resumed = operator("etf", "resume", "--run", "selection", program="prajna-discovery", allowed=set())
    assert resumed == trial and receipt not in str(resumed)
    _validation(tmp_path, "report", "--receipt", failure["report_id"])
    operator("revoke-etf-research", "--research-grant", grant, allowed=set())
    _validation(tmp_path, "report", "--receipt", failure["report_id"], code=2)


@pytest.mark.isolation
@MACOS
def test_installed_batch_revocation_keeps_settled_peers(tmp_path, capsys, operator, installed_research_bin, _validation):
    operator = partial(operator, bin_dir=installed_research_bin)
    grant, cycle, acquisitions, discovery_only = _installed_price_trial_setup(tmp_path, capsys)
    common = ("--strategy", "portfolio", "--template", "permanent", "--warmup", "2")
    plan = operator("etf", "preview", *common, program="prajna-discovery", allowed=set())
    trial = operator("etf", "run", *common, "--run", "selection", "--preview-id", plan["preview_id"],
                     program="prajna-discovery", allowed=discovery_only)
    frozen = _validation(tmp_path, "freeze", "--strategy", "portfolio", "--run", "selection",
                         "--etf-cycle", trial["cycle_id"], "--research-grant", grant, allowed=discovery_only)
    identity = frozen["candidate_digest"]
    # Three independent uses of one frozen identity; each still requires its own approval.
    first, middle, last = pairs = [
        ("--candidate", identity, "--authorization-id", tag) for tag in ("first-use", "middle-use", "last-use")
    ]
    for pair in pairs:
        assert _validation(tmp_path, "authorize", *pair, "--confirm")["status"] == "authorized"
    allowed = discovery_only | _partitions(tmp_path, acquisitions, frozen["scoring_sessions"])
    settled = _validation(tmp_path, "run", *first, *last, "--acknowledge-overlap", allowed=allowed)
    assert settled["status"] == "completed"
    history_before = _validation(tmp_path, "history", "--candidate", identity)
    result = _validation(tmp_path, "run", *first, *middle, *last, code=3, revoke_after_first=middle[-1])
    assert result["status"] == "partial" and result["data_kind"] == "synthetic"
    assert result["counts"] == {"success": 2, "failed": 1, "not_executed": 0}
    before, denied, after = result["results"]
    assert [before, after] == settled["results"]
    assert denied["outcome"] == "failed" and denied["stage"] == "candidate_execution"
    assert "validation_receipt_id" not in denied
    assert "active operator authorization" in _validation(tmp_path, "run", *middle, code=2)["error"]
    assert _validation(tmp_path, "history", "--candidate", identity)["uses"] == history_before["uses"]


_BATCH_TRACE_STAGES = tuple(
    f"{strategy}_{stage}"
    for strategy in ("low_vol", "risk_parity", "external_mix")
    for stage in ("preview", "run", "freeze", "freeze_pinned", "reject_unknown_lock")
) + (
    "authorize_first", "authorize_second", "reject_tampered_lock", "history_before_use",
    "run_batch", "reuse_batch", "history_after_use", "admit", "reject_revoked_report", "reject_shadow",
)


class _BatchCLITrace:
    """Private JUnit evidence. Never record arguments, child streams or exception text."""

    def __init__(self, *, launch=None, clock=monotonic):
        self.rows = []
        self.launch = launch or subprocess.run
        self.clock = clock

    def call(self, stage, invoke, *args, **kwargs):
        index = len(self.rows)
        if index >= len(_BATCH_TRACE_STAGES) or stage != _BATCH_TRACE_STAGES[index]:
            raise ValueError("Unexpected native ETF diagnostic stage")
        expected = kwargs.get("code", 0)
        code = None

        def run(*argv, **options):
            nonlocal code
            result = self.launch(*argv, **options)
            raw = result.returncode
            if type(raw) is not int:
                code = "other"
            else:
                code = raw if raw in (0, 1, 2, 3, 86, 87) else ("signal" if raw < 0 else "other")
            return result

        started = self.clock()
        failure = None
        try:
            result = invoke(*args, **kwargs, runner=run)
        except Exception as error:
            if isinstance(error, subprocess.TimeoutExpired):
                failure = "timeout"
            elif code is not None and code != expected:
                failure = "unexpected_exit"
            elif isinstance(error, OSError):
                failure = "launch_error"
            elif isinstance(error, AssertionError):
                failure = "assertion_error"
            elif isinstance(error, (json.JSONDecodeError, UnicodeError)):
                failure = "invalid_response"
            else:
                failure = "other_error"
            raise
        else:
            if code != expected:
                failure = "unexpected_exit"
            elif expected != 0:
                failure = "expected_refusal"
            return result
        finally:
            elapsed_ms = min(120_000, max(0, round((self.clock() - started) * 1000)))
            self.rows.append({"stage": stage, "elapsed_ms": elapsed_ms, "return_code": code, "failure": failure})

    def mark_postcondition_error(self):
        if self.rows and self.rows[-1]["failure"] in (None, "expected_refusal"):
            self.rows[-1]["failure"] = "postcondition_error"

    def to_json(self):
        return json.dumps(self.rows, separators=(",", ":"))


def test_native_batch_cli_trace_does_not_serialize_child_or_invocation_data():
    secret = "/private/fixture/raw-receipt-and-token"
    codes = iter((0, 0, 0, 0, 2, 87))

    def launch(argv, **options):
        assert options["timeout"] == 60
        return subprocess.CompletedProcess(argv, next(codes), stdout=secret, stderr=secret)

    def invoke(*, runner, code=0):
        result = runner([secret], env={"TOKEN": secret}, timeout=60)
        assert result.returncode == code, (result.stdout, result.stderr)
        return result

    trace = _BatchCLITrace(launch=launch)
    for stage in _BATCH_TRACE_STAGES[:4]:
        trace.call(stage, invoke)
    trace.call(_BATCH_TRACE_STAGES[4], invoke, code=2)
    with pytest.raises(AssertionError):
        trace.call(_BATCH_TRACE_STAGES[5], invoke)
    with pytest.raises(ValueError, match="Unexpected native ETF diagnostic stage"):
        trace.call(secret, invoke)
    encoded = trace.to_json()
    rows = json.loads(encoded)
    assert secret not in encoded
    assert len(_BATCH_TRACE_STAGES) == len(set(_BATCH_TRACE_STAGES)) == 25
    assert [row["stage"] for row in rows] == list(_BATCH_TRACE_STAGES[:6])
    assert all(set(row) == {"stage", "elapsed_ms", "return_code", "failure"} for row in rows)
    assert [(row["return_code"], row["failure"]) for row in rows] == [
        (0, None), (0, None), (0, None), (0, None), (2, "expected_refusal"), (87, "unexpected_exit"),
    ]


def test_native_batch_cli_trace_bounds_timeout_without_exception_text():
    secret = "/private/fixture/raw-receipt-and-token"
    ticks = iter((0, 123.4))

    def timeout(argv, **options):
        raise subprocess.TimeoutExpired(argv, options["timeout"], output=secret, stderr=secret)

    trace = _BatchCLITrace(launch=timeout, clock=lambda: next(ticks))
    with pytest.raises(subprocess.TimeoutExpired):
        trace.call(_BATCH_TRACE_STAGES[0], lambda runner: runner([secret], timeout=60))
    trace.mark_postcondition_error()
    assert json.loads(trace.to_json()) == [{
        "stage": "low_vol_preview", "elapsed_ms": 120_000, "return_code": None, "failure": "timeout",
    }]
    assert secret not in trace.to_json()


@pytest.mark.isolation
@MACOS
def test_installed_freeze_locked_risk_and_external_etf_and_batch(
    tmp_path, capsys, operator, installed_research_bin, _validation, record_property,
):
    trace = _BatchCLITrace()
    try:
        _verify_locked_native_batch(tmp_path, capsys, operator, installed_research_bin, _validation, trace)
        assert len(trace.rows) == len(_BATCH_TRACE_STAGES)
    except Exception:
        trace.mark_postcondition_error()
        raise
    finally:
        record_property("p424_native_etf_cli_v1", trace.to_json())


def _verify_locked_native_batch(tmp_path, capsys, operator, installed_research_bin, _validation, trace):
    from datetime import date, timedelta

    from test_v2_etf_external_strategy import external, synthetic_prices

    operator = partial(operator, bin_dir=installed_research_bin)
    record_workspace(tmp_path)
    external(tmp_path / "PrajnaStrategies", FUNDS, 6)
    dates = [date(2024, 1, 2) + timedelta(days=i) for i in range(33)]
    days = [d.isoformat() for d in dates if d.weekday() < 5]
    claims = {
        (symbol, day, field): {"kind": "exact", "lower": "09:30:00", "upper": "09:30:00",
                               "effective_at": day + "T09:30:00+08:00"}
        for symbol in FUNDS for day in days for field in ("etf_open", "suspended")
    }
    publication, acquisitions = synthetic_release(
        tmp_path, capsys, dates=dates, fields=PRICES, evidence_sessions=len(days), anchor_delay=0,
        claim_overrides=claims, closes=synthetic_prices(FUNDS, days),
    )
    # This fixture spans a different month than the shared native-cycle helper.
    grant = data_report(
        tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", publication["etf_handoff_version"],
        "--research-purpose", "historical_discovery", "--expires-at", "2099-01-01T00:00:00+08:00",
        "--allow-l3", "--symbols", *FUNDS, "--fields", *PRICES, "--start", days[0], "--end", days[-1],
        "--as-of", f"{days[-1]}T15:31:00+08:00",
    )["grant_id"]
    candidates = []
    for strategy, flags in (
        ("low_vol", ("--template", "inverse_volatility", "--parameters", '{"window":6}')),
        ("risk_parity", ("--template", "erc", "--parameters", '{"window":6}')),
        ("external_mix", ()),
    ):
        arguments = ("--name", "basket", "--research-grant", grant, "--strategy", strategy, "--warmup", "6", *flags)
        plan = trace.call(f"{strategy}_preview", operator, "etf", "preview", *arguments,
                          program="prajna-discovery")
        # The audit allows only the published operator metadata and already
        # authorized Development columns. Not a single trailing Parquet ID.
        allowed = _partitions(tmp_path, acquisitions, plan["warmup"] + plan["development"])
        result = trace.call(f"{strategy}_run", operator, "etf", "run", *arguments, "--run", strategy,
                            "--preview-id", plan["preview_id"], program="prajna-discovery", allowed=allowed,
                            metadata_writes=("daily_builds", "daily_cycles"))
        freeze = ("--strategy", strategy, "--run", strategy, "--etf-cycle", result["cycle_id"], "--research-grant", grant)
        frozen = trace.call(f"{strategy}_freeze", _validation, tmp_path, "freeze", *freeze, allowed=allowed)
        lock = frozen["environment_lock"]
        assert lock and len(lock) == 64
        assert frozen["parameters"]["window"] == 6
        assert frozen["strategy_code_identity"]["dependencies_hash"] != result["package"]["dependencies_hash"]
        assert trace.call(f"{strategy}_freeze_pinned", _validation, tmp_path, "freeze", *freeze,
                          "--compute-lock", lock, allowed=allowed) == frozen
        trace.call(f"{strategy}_reject_unknown_lock", _validation, tmp_path, "freeze", *freeze,
                   "--compute-lock", "e" * 64, allowed=allowed, code=2)
        candidates.append(frozen)

    expected = candidates[0]["scoring_sessions"]
    assert all(item["scoring_sessions"] == expected and item["cycle_id"] == candidates[0]["cycle_id"]
               for item in candidates)
    assert len({item["candidate_digest"] for item in candidates}) == 3
    pairs = []
    for n, candidate in enumerate((candidates[0], candidates[-1]), 1):
        pair = ("--candidate", candidate["candidate_digest"], "--authorization-id", f"selected-{n}")
        pairs.extend(pair)
        trace.call(("authorize_first", "authorize_second")[n - 1], _validation,
                   tmp_path, "authorize", *pair, "--confirm")
    locked = tmp_path / ".prajna/environments" / candidates[0]["environment_lock"] / "lib/numpy/__init__.py"
    original = locked.read_bytes()
    locked.chmod(0o600)
    locked.write_bytes(original + b"\n# changed frozen dependency\n")
    locked.chmod(0o400)
    try:
        # Keep this exact single-candidate refusal in the private 25-stage
        # recorder; native batch failure aggregation has its own tests.
        rejected = trace.call("reject_tampered_lock", _validation, tmp_path, "run", *pairs[:4],
                              "--acknowledge-overlap", code=2)
        assert "Compute environment lock" in rejected["error"]
        assert trace.call("history_before_use", _validation, tmp_path, "history", "--candidate",
                          candidates[0]["candidate_digest"])["use_count"] == 0
    finally:
        locked.chmod(0o600)
        locked.write_bytes(original)
        locked.chmod(0o400)
    result = trace.call("run_batch", _validation, tmp_path, "run", *pairs, "--acknowledge-overlap",
                        allowed=allowed | _partitions(tmp_path, acquisitions, expected))
    assert result["status"] == "completed" and result["candidate_count"] == 2
    assert result["data_kind"] == "synthetic"
    assert result["counts"] == {"success": 2, "failed": 0, "not_executed": 0}
    assert [row["outcome"] for row in result["results"]] == ["success", "success"]
    assert [entry["use_number"] for entry in result["results"]] == [1, 2]
    assert result["results"][1]["warnings"][0]["dates"] == expected
    assert trace.call("reuse_batch", _validation, tmp_path, "run", *pairs) == result
    history = trace.call("history_after_use", _validation, tmp_path, "history", "--candidate",
                         candidates[0]["candidate_digest"])
    assert history["recorded_local_candidate_count"] == history["use_count"] == 2
    selected = result["results"][0]
    admitted = trace.call("admit", _validation, tmp_path, "admit", "--candidate", selected["candidate_digest"],
                          "--receipt", selected["validation_receipt_id"], "--admission-id", "native-release",
                          "--approved-by", "synthetic-operator", "--confirm")
    operator("revoke-etf-research", "--research-grant", grant, allowed=set())
    denied = trace.call("reject_revoked_report", _validation, tmp_path, "report", "--receipt",
                        selected["validation_receipt_id"], code=2)
    assert "grant expired or revoked" in denied["error"]
    shadow = trace.call("reject_shadow", _validation, tmp_path, "report", "--release", admitted["release_id"],
                        "--mode", "replay", program="prajna-shadow", deny_full_report=True, code=2)
    assert "not supported by Shadow" in shadow["error"]
    assert not (tmp_path / "PrajnaData/shadow_ledgers").exists()
