"""Saved personal ETF results use their original, currently permitted registration."""
import json
from datetime import UTC, datetime
from hashlib import sha256

import pytest
from cli_helpers import data_report
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform

from prajna_core import discovery
from prajna_core.data import etf_personal_dataset as datasets
from prajna_core.data import etf_portfolio
from prajna_core.data.etf_personal_fixture import FIXTURE_NAME
from prajna_core.workspace.roots import resolve_workspace


@pytest.mark.usefixtures("isolated_market_roots")
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_resume_reads_the_sealed_trial_without_reopening_market_inputs(tmp_path, capsys, platform, monkeypatch):
    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    expiry = datetime(2099, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(datasets, "evidence_deadline", lambda receipts: expiry)
    data_report(ws, capsys, "etf-dataset", "--name", "desk", "--fixture", FIXTURE_NAME)
    cut = ("etf-dataset", "--name", "desk", "--warmup", "4", "--discovery-end", "2024-03-08")
    plan = data_report(ws, capsys, *cut)
    data_report(ws, capsys, *cut, "--confirm", plan["preview_id"])
    cli = ["etf", "--workspace", str(ws)]
    trial = ["--dataset", "desk", "--run", "saved"]

    def fail_strategy(*args, **kwargs):
        raise ValueError("invented strategy failure")

    monkeypatch.setattr(etf_portfolio, "run_portfolio", fail_strategy)
    assert discovery.main([*cli, "run", *trial, "--strategy", "desk", "--template", "fixed"]) == 3
    saved = capsys.readouterr().out
    assert json.loads(saved)["status"] == "failed"
    monkeypatch.setattr(etf_portfolio, "run_portfolio", lambda *a, **k: pytest.fail("reran strategy"))
    folder = ws / "PrajnaData" / "market_data" / "pack_receipts"
    folder.rename(tmp_path / "unavailable_inputs")
    assert discovery.main([*cli, "resume", *trial]) == 3
    assert capsys.readouterr().out == saved

    def blocked(*extra):
        assert discovery.main([*cli, "resume", *trial, *extra]) == 2
        result = json.loads(capsys.readouterr().out)
        assert result["status"] == "blocked" and "research_identity" not in result
        return result["error"]

    blocked("--verify-inputs")
    (tmp_path / "unavailable_inputs").rename(folder)
    assert discovery.main([*cli, "resume", *trial, "--verify-inputs"]) == 3
    assert capsys.readouterr().out == saved
    blocked("--dataset-version", "0" * 64)
    assert discovery.main([*cli, "resume", "--dataset", "desk"]) == 0
    assert json.loads(capsys.readouterr().out)["runs"] == ["saved"]

    with datasets.open_personal_report(resolve_workspace(ws), "desk") as view:
        assert not hasattr(view, "observations")
        assert not hasattr(view, "portfolio_projection")
    with pytest.raises(ValueError):
        view.checkpoint()
    with pytest.raises(ValueError):
        _ = view.metadata

    roots = resolve_workspace(ws)
    owner = datasets.owner_workspace_reference(roots)
    with monkeypatch.context() as changed_owner:
        changed_owner.setattr(datasets, "owner_workspace_reference", lambda roots: "b" * 64)
        changed_owner.setattr(datasets, "previous_overlap_owners", lambda roots: set())
        blocked()
        changed_owner.setattr(datasets, "previous_overlap_owners", lambda roots: {owner})
        assert discovery.main([*cli, "resume", *trial]) == 3
        result = capsys.readouterr()
        assert result.out == saved and "earlier workspace installation" in result.err

    # The registration, not an execution-time calendar scan, provides the expiry.
    check = datasets.require_current_evidence
    with monkeypatch.context() as expired:
        expired.setattr(datasets, "require_current_evidence", lambda deadline: check(deadline, expiry))
        assert "expired" in blocked()

    trial_dir, = (ws / ".prajna/etf-personal-dataset-reports").glob("*/saved")
    report, pin = trial_dir / "comparison.json", trial_dir / "authority.json"
    original, authority = report.read_bytes(), pin.read_bytes()
    report.write_bytes(original + b" ")
    blocked()
    report.write_bytes(original)
    changed = json.loads(authority)
    changed["binding"]["dataset_id"] = "f" * 64
    pin.write_text(json.dumps(changed))
    blocked()
    pin.write_bytes(authority)

    # A matching local checksum cannot move the scoring window into the holdout.
    row = json.loads(original)
    row["development"][-1] = "2024-03-11"
    report.write_text(json.dumps(row))
    changed = json.loads(authority)
    changed["checksum"] = sha256(report.read_bytes()).hexdigest()
    pin.write_text(json.dumps(changed))
    blocked()
    report.write_bytes(original)
    pin.write_bytes(authority)
    assert discovery.main([*cli, "resume", *trial]) == 3
    assert capsys.readouterr().out == saved
    data_report(ws, capsys, "etf-dataset", "--name", "desk", "--withdraw-source")
    blocked()
