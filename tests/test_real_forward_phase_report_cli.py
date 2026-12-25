"""Actual real-shaped report and phase CLI, invented provider/time/worker only."""

import json
from datetime import datetime

import pytest
import test_real_forward_phase_owner as owner_tests
from test_named_personal_tracking_admission import counts
from test_real_forward_phase_owner import admitted, fixture, phase_case, tracking  # noqa: F401

from prajna_core.data import etf_real_forward_source
from prajna_core.shadow import ledger as owner
from prajna_core.shadow import pending_forward_account
from prajna_core.shadow.cli import main


def test_checked_report_supplies_exact_phase_assertions_without_granting_writes(
        phase_case, admitted, monkeypatch, capsys):  # noqa: F811
    ids, named, expiry, days, state, path = phase_case
    roots, release, candidate = ids
    _, store, *_ = admitted
    first, second, _ = days
    args = ["--workspace", str(roots.root), "--release", release, "--candidate", candidate,
            "--receipt", named["receipt_id"], "--account-id", named["account_id"]]
    monkeypatch.setattr(pending_forward_account, "datetime", owner.datetime, raising=False)
    baseline = counts(store)

    def invoke(command, *options, code=0):
        assert main([command, *args, *options]) == code
        response = json.loads(capsys.readouterr().out)
        assert counts(store) == baseline == (1, 1, 1, 1)
        return response

    def report():
        before = path.read_bytes()
        bodies, decisions = list(state["body"]), list(state["engine"])
        with monkeypatch.context() as reader:
            def forbidden(*_a, **_kw):
                pytest.fail("Account report opened a live independent market source")

            reader.setattr(etf_real_forward_source, "_open_provider_source", forbidden)
            result = invoke("forward-account-report")
        assert path.read_bytes() == before
        assert state["body"] == bodies and state["engine"] == decisions and not state["live"]
        return tuple(result[key] for key in ("next_phase", "next_day", "last_complete_digest", "opening_digest"))

    assert report() == (None, None, None, None)
    activation = invoke("activate-forward-account", "--history-authorization-id", "history",
                        "--forward-authorization-id", "forward", "--activation-id", "explicit",
                        "--approved-by", "Invented operator", "--expires-at", expiry, "--confirm")
    assert activation["first_forward_day"] == first
    first_hint = report()
    assert first_hint == ("opening", first, None, None)
    state["clock"] = datetime.fromisoformat(second + "T18:00:00+08:00")
    assert report() == (None, None, None, None)  # no jump over the missed first day
    state["clock"] = datetime.fromisoformat(first + "T18:00:00+08:00")
    opening = invoke("advance-forward-opening", "--expected-day", first_hint[1], "--expect-empty-head")
    closing_hint = report()
    assert closing_hint == ("closing", first, None, opening["opening_record_digest"])
    state["clock"] = datetime.fromisoformat(second + "T18:00:00+08:00")
    assert report() == (None, None, None, opening["opening_record_digest"])  # stale open only audit
    state["clock"] = datetime.fromisoformat(first + "T21:00:00+08:00")
    close = invoke("advance-forward-closing", "--expected-day", closing_hint[1],
                   "--opening-record-digest", closing_hint[3])
    second_hint = report()
    assert second_hint[0:2] == ("opening", second) and second_hint[2] and second_hint[3] is None
    assert close["next_day"] == second
    assert owner_tests._counts(path) == (1, 1, 1, 1)
    before = path.read_bytes()
    state["body"].clear()
    state["clock"] = datetime.fromisoformat(second + "T18:00:00+08:00")
    # Exact old phase can be safely recovered, never reapplied. Old head may
    # not authorize a different day, even though the current day is due.
    assert invoke("advance-forward-opening", "--expected-day", first_hint[1], "--expect-empty-head") == opening
    assert invoke("advance-forward-opening", "--expected-day", second, "--expect-empty-head", code=2)["status"] == "error"
    assert not state["body"] and path.read_bytes() == before
    second_open = invoke("advance-forward-opening", "--expected-day", second_hint[1],
                         "--expected-prior-head", second_hint[2])
    assert report() == ("closing", second, second_hint[2], second_open["opening_record_digest"])
    assert owner_tests._counts(path) == (1, 2, 1, 1)
    state["clock"] = datetime.fromisoformat(expiry)
    expired = report()
    assert expired[:2] == (None, None)
