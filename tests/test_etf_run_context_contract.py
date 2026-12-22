"""Synthetic run-scope contracts. No external data, shared workspace or strategy execution."""

from datetime import UTC, datetime, timedelta

import pytest
from cli_helpers import data_report
from test_v2_etf_evidence_handoff import PURPOSE, SCOPE, acquire, publish_args
from test_v2_etf_field_evidence import claim

from prajna_core.data import etf_evidence_refs as refs
from prajna_core.data.etf_threshold_reports import reopen_trial, seal_trial

_END = datetime(2100, 1, 1, tzinfo=UTC)
_TICK = timedelta(microseconds=1)


@pytest.mark.usefixtures("isolated_market_roots")
@pytest.mark.parametrize("bound", ["expires_at", "revoked_at"])
def test_reopen_field_release_rechecks_the_exact_clock_boundary(tmp_path, capsys, monkeypatch, bound):
    # This field-evidence product admits a finite deadline; the named thirteen fixture does not.
    clock = [_END - _TICK]

    class Clock:
        @staticmethod
        def now(zone):
            return clock[0].astimezone(zone)

    monkeypatch.setattr(refs, "datetime", Clock)
    original = acquire(tmp_path, capsys, [claim(**{bound: _END.isoformat()})])
    publish = publish_args(original)
    plan = data_report(tmp_path, capsys, *publish, "--preview")
    release = data_report(tmp_path, capsys, *publish, "--execute", "--confirm-private-archive", plan["plan_id"])
    read = ("init-packs", "--etf-handoff-version", release["etf_handoff_version"], *SCOPE, *PURPOSE, "--offline")
    assert data_report(tmp_path, capsys, *read) == release

    from prajna_core.data import etf_handoff

    def unexpected_payload(*args, **kwargs):
        pytest.fail("Denied field release opened a native capture")

    monkeypatch.setattr(etf_handoff, "verify_minimal_capture", unexpected_payload)
    for moment in (_END, _END + _TICK):
        clock[0] = moment
        refused = data_report(tmp_path, capsys, *read, code=2)
        assert "permission revoked or expired" in refused["error"]
        assert "etf_handoff_version" not in refused and "shards" not in refused


@pytest.mark.parametrize("lose_permission", [False, True])
def test_trial_publish_checks_after_both_files_are_staged(tmp_path, lose_permission):
    # Storage contract, not a forged scoped run. The deadline clock advances only
    # once both real files are staged; publishing either half must be impossible.
    parent = tmp_path / "runs"
    parent.mkdir(mode=0o700)
    target = parent / "example"
    binding = {"test": "synthetic"}
    report = {"status": "completed", "test": "synthetic"}
    calls = []

    def check():
        staged = tuple(parent.glob(".pending-etf-*"))
        names = frozenset(p.name for d in staged for p in d.iterdir())
        calls.append(names)
        assert not target.exists()
        instant = _END if lose_permission and names == {"comparison.json", "authority.json"} else _END - _TICK
        refs.require_current_evidence(_END, instant=instant)

    if lose_permission:
        with pytest.raises(refs.FieldEvidencePermissionError):
            seal_trial(target, report, binding, check, schema="synthetic-test")
        assert not target.exists()
    else:
        seal_trial(target, report, binding, check, schema="synthetic-test")
        assert reopen_trial(target, binding, lambda: refs.require_current_evidence(_END, _END - _TICK),
                            schema="synthetic-test") == report
    assert not tuple(parent.glob(".pending-etf-*"))
    assert calls[0] == frozenset() and calls[-1] == {"comparison.json", "authority.json"}
