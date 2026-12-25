"""Source-level real-shaped CLI refusal; no actual market source or account."""

import json

import pytest
import test_real_forward_phase_owner as owner_tests
from test_named_personal_tracking_admission import counts
from test_real_forward_phase_owner import admitted, fixture, phase_case, tracking  # noqa: F401

from prajna_core.data import etf_real_forward_source, etf_real_forward_store
from prajna_core.shadow.cli import main

_INSTALLED_PROVIDER_OPEN = etf_real_forward_source._open_provider_source


def test_actual_cli_activation_default_provider_holds_without_account_or_validation_mutation(
        phase_case, admitted, monkeypatch, capsys):  # noqa: F811
    ids, named, expiry, _, state, path = phase_case
    roots, release, candidate = ids
    _, store, *_ = admitted
    # Preparation used invented private provider data to create the two
    # separately approved grants. Restore the actual installed no-provider
    # function before the real CLI/owner activation runs; do not replace the
    # activation, governance lease, B1 storage or transaction.
    monkeypatch.setattr(etf_real_forward_source, "_open_provider_source", _INSTALLED_PROVIDER_OPEN)

    def forbidden(*_args, **_kwargs):
        pytest.fail("Default no-entitlement activation opened the independent observation namespace")

    monkeypatch.setattr(etf_real_forward_store, "observation_namespace", forbidden)
    before = path.read_bytes()
    before_validation = counts(store)
    assert before_validation == (1, 1, 1, 1)
    argv = ["activate-forward-account", "--workspace", str(roots.root), "--release", release,
            "--candidate", candidate, "--receipt", named["receipt_id"], "--account-id", named["account_id"],
            "--history-authorization-id", "history", "--forward-authorization-id", "forward",
            "--activation-id", "explicit", "--approved-by", "Invented operator",
            "--expires-at", expiry, "--confirm"]
    assert main(argv) == 2
    response = json.loads(capsys.readouterr().out)
    assert response["status"] == "error" and response["stage"] == "activate-forward-account"
    assert "lawful real forward provider entitlement" in response["error"]
    assert "record_digest" not in response
    assert path.read_bytes() == before and owner_tests._counts(path) == (0, 0, 0, 0)
    assert counts(store) == before_validation
    assert not state["body"] and not state["engine"] and not state["live"]
