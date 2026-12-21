"""Argument-level separation; no synthetic stand-in for authenticated data access."""

import argparse
import json

import pytest

from prajna_core.data.etf_research import dispatch, register


def _parse(*args):
    parser = argparse.ArgumentParser()
    register(parser.add_subparsers(), "store")
    return parser.parse_args(("etf", *args))


def test_personal_dataset_excludes_legacy_grant_argument():
    with pytest.raises(SystemExit):
        _parse("preview", "--strategy", "example", "--dataset", "personal", "--research-grant", "legacy")


@pytest.mark.parametrize(("action", "options"), [
    ("preview", ("--strategy", "example", "--discovery-end", "2024-04-06")),
    ("preview", ("--strategy", "example", "--warmup", "2")),
    ("resume", ("--symbols", "511260")),
    ("compare", ("--study-run", "old/run")),
])
def test_personal_dataset_rejects_mixed_scope_before_authority_lookup(tmp_path, capsys, action, options):
    from test_v2_factor_fixed import record_workspace

    record_workspace(tmp_path)
    args = _parse("--workspace", str(tmp_path), action, "--dataset", "personal", *options)
    assert dispatch(args) == 2
    response = json.loads(capsys.readouterr().out)
    assert response["status"] == "blocked" and "already fixes" in response["error"]


def test_personal_trial_paths_are_disjoint_from_legacy_and_other_frozen_inputs(tmp_path):
    from test_v2_factor_fixed import record_workspace

    from prajna_core.data.etf_research_reports import personal_trial_path, trial_path
    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    roots = resolve_workspace(tmp_path)
    cycle, run = "1" * 64, "same_name"
    binding = {"dataset_id": "2" * 64, "frozen_id": "3" * 64, "snapshot": "4" * 64}
    personal = personal_trial_path(roots, cycle, run, **binding)
    assert personal == personal_trial_path(roots, cycle, run, **dict(binding))
    legacy = trial_path(roots, cycle, run)
    assert personal.parent != legacy.parent
    for key in binding:
        assert personal != personal_trial_path(roots, cycle, run, **{**binding, key: "5" * 64})
    legacy.mkdir(mode=0o700, parents=True)
    legacy.parent.chmod(0o700)
    legacy.parent.parent.chmod(0o700)
    assert legacy.is_dir() and not personal.exists()
    # Real listing under this collision is asserted by the authorized resume CLI test.


def test_run_guard_accepts_immutable_frozen_calendar(monkeypatch):
    from types import SimpleNamespace

    from prajna_core.data import etf_events, etf_research

    class ReachedPathGuard(Exception):
        pass

    class View:
        @property
        def metadata(self):
            raise AssertionError("run must consume the checked metadata, not fetch it twice")

    def stop(*args):
        raise ReachedPathGuard

    monkeypatch.setattr(etf_research, "_trial_path", stop)
    monkeypatch.setattr(etf_events, "share_events", lambda *args, **kwargs: [])
    meta = {"cycle_id": "1" * 64, "version_id": "v", "data_kind": "synthetic",
            "warmup": ("2024-04-01",), "dev_calendar": ("2024-04-02",)}
    symbols = ["511260"]
    plan = {"warmup": ["2024-04-01"], "development": ["2024-04-02"], "version_id": "v",
            "data_kind": "synthetic", "symbols": symbols, "share_events": []}
    with pytest.raises(ReachedPathGuard):
        etf_research._run(None, SimpleNamespace(run="trial"), View(), meta, {"symbols": symbols}, {}, plan, None)
