"""Public Validation dispatcher with private synthetic operator records (no market I/O)."""

import io
import json
from contextlib import redirect_stdout
from subprocess import TimeoutExpired

import pytest
from test_v2_factor_fixed import record_workspace

from prajna_core.contracts.schema import digest
from prajna_core.governance import cli, native_etf
from prajna_core.governance.observed_store import ObservedStore

_DAYS = ["2024-04-02", "2024-04-03", "2024-04-04"]


@pytest.fixture
def operator_batch(tmp_path, capsys, monkeypatch):
    record_workspace(tmp_path)
    data = tmp_path / "PrajnaData"
    data.mkdir(mode=0o700)
    store = ObservedStore(data)

    def candidate(name, *, kind="synthetic", approve=True):
        # "real" is a label on an abstract fixture only. The source/worker
        # fences forbid all market operations, regardless of that label.
        frozen = {
            "data_snapshot": {"trading_calendar": _DAYS, "split_descriptor": {"trailing": {"start": _DAYS[1]}}},
            "runtime_identity": {"engine": native_etf.NATIVE_ETF_ENGINE, "data_kind": kind,
                                 "cycle_id": "synthetic-cycle", "environment_lock": None},
            "strategy_code_identity": {"fixture": name}, "split_identity": "fixture-split",
            "execution_rules": {}, "valuation_rules": {}, "cost_rules": {},
        }
        key = digest(frozen)
        store.freeze({"candidate": {**frozen, "identity": key}, "strategy_id": "synthetic",
                      "variant": name, "research_run": name, "parameters": {},
                      "native_split": {}, "comparison_digest": "fixture-discovery"})
        use = f"approval-{name}"
        if approve:
            store.authorize(key, use, confirm=True)
        return key, use

    def forbid(*args, **kwargs):
        pytest.fail("Batch opened protected data, runtime, or an operator report in basic preflight")

    monkeypatch.setattr(native_etf, "_source", forbid)
    monkeypatch.setattr(native_etf, "native_report_lease", forbid)
    monkeypatch.setattr(ObservedStore, "report", forbid)
    monkeypatch.setattr(cli, "execute_native_etf", forbid)

    def run(pairs, code):
        flags = [flag for key, use in pairs for flag in ("--candidate", key, "--authorization-id", use)]
        assert cli.main(["run", "--workspace", str(tmp_path), *flags]) == code
        return json.loads(capsys.readouterr().out)

    return tmp_path, store, candidate, run


@pytest.mark.parametrize("problem", ["mixed", "unapproved", "unknown", "mismatched"])
def test_invalid_batch_refuses_entire_selection_before_any_protected_operation(operator_batch, problem):
    _, store, candidate, run = operator_batch
    first = candidate("first")
    peer = candidate("peer", kind="real" if problem == "mixed" else "synthetic", approve=problem != "unapproved")
    if problem == "unknown":
        peer = ("f" * 64, peer[1])
    if problem == "mismatched":
        peer = (peer[0], candidate("other")[1])
    refused = run([first, peer], 2)
    assert refused["status"] == "error" and refused["stage"] == "run"
    assert refused["data_kind"] == ("mixed" if problem == "mixed" else "unknown" if problem == "unknown" else "synthetic")
    assert refused["candidate_count"] == 2
    assert refused["results"] == [{"outcome": "not_executed"}, {"outcome": "not_executed"}]
    assert refused["error"]
    if problem == "mixed":
        assert "mix real and synthetic" in refused["error"]
    assert store.history(first[0])["use_count"] == 0


def test_batch_continues_after_normal_revocation_private_error_and_overlap(operator_batch, monkeypatch):
    root, store, candidate, run = operator_batch
    first, revoked, failed, overlap, last = [candidate(tag) for tag in ("first", "revoked", "failed", "overlap", "last")]
    dispatched = []
    sentinel = "PRIVATE INTERNAL DATA/DO NOT INCLUDE"

    def execute(roots, authority, key, use, bundle, **options):
        dispatched.append((key, use))
        authority.require_authorization(key, use)
        if (key, use) == first:
            # Revoke through the actual public CLI *after* dispatch began.
            # No cross-batch use lock may block this independent operator action.
            with redirect_stdout(io.StringIO()) as reply:
                assert cli.main(["revoke-authorization", "--workspace", str(root),
                                 "--authorization-id", revoked[1], "--confirm"]) == 0
            assert json.loads(reply.getvalue())["status"] == "revoked"
        if (key, use) == failed:
            raise ValueError(sentinel)
        if (key, use) == overlap:
            return {"status": "warning", "data_kind": "synthetic", "warnings": []}
        return {"status": "completed", "data_kind": "synthetic", "validation_receipt_id": key}

    monkeypatch.setattr(cli, "execute_native_etf", execute)
    result = run([first, revoked, failed, overlap, last], 3)
    assert result["status"] == "partial" and result["data_kind"] == "synthetic"
    assert result["candidate_count"] == 5 and result["counts"] == {"success": 2, "failed": 2, "not_executed": 1}
    rows = result["results"]
    assert dispatched == [first, revoked, failed, overlap, last]
    assert [row["outcome"] for row in rows] == ["success", "failed", "failed", "not_executed", "success"]
    assert [row["validation_receipt_id"] for row in (rows[0], rows[-1])] == [first[0], last[0]]
    assert all("validation_receipt_id" not in row for row in rows[1:-1])
    assert sentinel not in json.dumps(result)
    with pytest.raises(ValueError, match="active operator authorization"):
        store.require_authorization(*revoked)


def test_batch_green_requires_every_candidate_to_complete(operator_batch, monkeypatch):
    _, _, candidate, run = operator_batch
    pairs = [candidate("first"), candidate("second")]

    monkeypatch.setattr(cli, "execute_native_etf", lambda *args, **kwargs: {
        "status": "completed", "data_kind": "synthetic", "validation_receipt_id": args[2]})
    healthy = run(pairs, 0)
    assert healthy["status"] == "completed" and healthy["data_kind"] == "synthetic"
    assert healthy["counts"] == {"success": 2, "failed": 0, "not_executed": 0}

    monkeypatch.setattr(cli, "execute_native_etf", lambda *args, **kwargs: {
        "status": "error", "stage": "strategy_preflight", "error": "Native ETF Validation requires OS strategy isolation"})
    blocked = run(pairs, 3)
    assert blocked["status"] == "blocked" and blocked["data_kind"] == "synthetic"
    assert blocked["counts"] == {"success": 0, "failed": 2, "not_executed": 0}
    assert all(row["stage"] == "strategy_preflight" for row in blocked["results"])


@pytest.mark.parametrize("second_result", [
    {"status": "completed", "data_kind": "real", "validation_receipt_id": "wrong-kind"},
    {"status": "completed", "data_kind": "synthetic"},
    {"status": "pending", "data_kind": "synthetic"},
])
def test_invalid_executor_outcome_never_becomes_full_batch_success(operator_batch, monkeypatch, second_result):
    _, _, candidate, run = operator_batch
    first, second = candidate("first"), candidate("second")

    def execute(roots, store, key, use, bundle, **kwargs):
        if key == first[0]:
            return {"status": "completed", "data_kind": "synthetic", "validation_receipt_id": key}
        return second_result

    monkeypatch.setattr(cli, "execute_native_etf", execute)
    result = run([first, second], 3)
    assert result["status"] == "partial"
    assert result["counts"] == {"success": 1, "failed": 1, "not_executed": 0}
    stopped = result["results"][1]
    assert stopped["stage"] == "candidate_execution"
    assert stopped["data_kind"] == "synthetic" and "validation_receipt_id" not in stopped


def test_same_approval_cannot_be_reused_for_peers(operator_batch):
    _, store, candidate, run = operator_batch
    first, second = candidate("first"), candidate("second")
    refusal = run([first, (second[0], first[1])], 2)
    assert "one distinct authorization ID" in refusal["error"]
    assert store.history(first[0])["use_count"] == 0


def test_batch_child_timeout_is_redacted_and_does_not_stop_later_peers(operator_batch, monkeypatch):
    _, _, candidate, run = operator_batch
    pairs = [candidate(tag) for tag in ("first", "slow", "last")]
    seen = []
    private = "synthetic-private-command-and-stream-marker"

    def execute(roots, store, key, use, bundle, **kwargs):
        seen.append((key, use))
        if (key, use) == pairs[1]:
            raise TimeoutExpired([private], 5, output=private, stderr=private)
        return {"status": "completed", "data_kind": "synthetic", "validation_receipt_id": key}

    monkeypatch.setattr(cli, "execute_native_etf", execute)
    result = run(pairs, 3)
    assert seen == pairs
    assert result["status"] == "partial" and result["data_kind"] == "synthetic"
    assert result["counts"] == {"success": 2, "failed": 1, "not_executed": 0}
    before, timed_out, after = result["results"]
    assert [before["validation_receipt_id"], after["validation_receipt_id"]] == [pairs[0][0], pairs[2][0]]
    assert timed_out["outcome"] == "failed" and timed_out["stage"] == "candidate_execution"
    assert "validation_receipt_id" not in timed_out and private not in json.dumps(result)
    with pytest.raises(TimeoutExpired):
        run([pairs[1]], 2)
