"""Real phase CLI routing is a thin owner call, not economic authority."""

import json

import pytest

from prajna_core.contracts.schema import digest
from prajna_core.shadow import cli, ledger

_IDS = ["--workspace", "/invented", "--release", "a" * 64, "--candidate", "b" * 64,
        "--receipt", "c" * 64, "--account-id", "invented-account"]
_ACTIVATION = ["--history-authorization-id", "history", "--forward-authorization-id", "forward",
               "--activation-id", "explicit", "--approved-by", "Invented operator",
               "--expires-at", "2040-01-02T00:00:00+08:00", "--confirm"]
_DAY = "2030-01-02"


@pytest.mark.parametrize(("name", "operation", "options", "expected", "record"), [
    ("activate-forward-account", "activate_real_forward_account", _ACTIVATION,
     {"history_authorization_id": "history", "forward_authorization_id": "forward", "activation_id": "explicit",
      "approved_by": "Invented operator", "expires_at": "2040-01-02T00:00:00+08:00", "confirm": True},
     {"scope": "named_real_forward_activation_v1", "data_kind": "real", "activation_id": "explicit",
      "first_forward_day": _DAY, "expires_at": "2040-01-02T00:00:00+08:00", "calendar": [_DAY]}),
    ("advance-forward-opening", "advance_real_forward_opening", ["--expected-day", _DAY, "--expect-empty-head"],
     {"expected_day": _DAY, "expected_prior_head": None},
     {"scope": "named_real_forward_opening_v1", "data_kind": "real", "day": _DAY,
      "prior_complete_digest": None, "facts": {"private": 1}, "economic": {"private": 2}}),
    ("advance-forward-opening", "advance_real_forward_opening", ["--expected-day", _DAY, "--expected-prior-head", "e" * 64],
     {"expected_day": _DAY, "expected_prior_head": "e" * 64},
     {"scope": "named_real_forward_opening_v1", "data_kind": "real", "day": _DAY,
      "prior_complete_digest": "e" * 64, "facts": {"private": 1}, "economic": {"private": 2}}),
    ("advance-forward-closing", "advance_real_forward_closing", ["--expected-day", _DAY, "--opening-record-digest", "f" * 64],
     {"expected_day": _DAY, "opening_record_digest": "f" * 64},
     {"scope": "named_real_forward_closing_v1", "data_kind": "real", "day": _DAY, "opening_digest": "f" * 64,
      "next_day": "2030-01-03", "facts": {"private": 1}, "snapshot": {"private": 2}}),
])
def test_fixed_real_phase_commands_route_to_actual_named_owner_contract(monkeypatch, capsys, name, operation,
                                                                     options, expected, record):
    roots = object()
    monkeypatch.setattr(cli, "resolve_workspace", lambda path: roots if path == "/invented" else None)
    calls = []

    def owner(*args, **kwargs):
        calls.append((args, kwargs))
        return record

    monkeypatch.setattr(ledger, operation, owner)
    assert cli.main([name, *_IDS, *options]) == 0
    assert calls == [((roots, "a" * 64, "b" * 64), {"receipt_id": "c" * 64, "account_id": "invented-account", **expected})]
    response = json.loads(capsys.readouterr().out)
    assert response["record_digest"] == digest(record) and response["status"] == "recorded_or_verified_replay"
    assert response["schedule_enabled"] is False
    assert not {"facts", "economic", "snapshot", "calendar", "archive", "resume_state"} & response.keys()


@pytest.mark.parametrize(("name", "options"), [
    ("activate-forward-account", _ACTIVATION[:-1]),
    ("advance-forward-opening", ["--expected-day", _DAY]),
    ("advance-forward-opening", ["--expected-day", _DAY, "--expect-empty-head", "--expected-prior-head", "e" * 64]),
    ("advance-forward-opening", ["--expected-day", "2030-1-2", "--expect-empty-head"]),
    ("advance-forward-opening", ["--expected-day", _DAY, "--expected-prior-head", "bad"]),
    ("advance-forward-closing", ["--expected-day", _DAY]),
    ("advance-forward-closing", ["--expected-day", _DAY, "--opening-record-digest", "bad"]),
    ("advance-forward-opening", ["--expected-day", _DAY, "--expect-empty-head", "--price", "10"]),
    ("advance-forward-opening", ["--expected-day", _DAY, "--expect-empty-head", "--now", "9:30"]),
    ("advance-forward-opening", ["--expected-day", _DAY, "--expect-empty-head", "--phase", "closing"]),
    ("advance-forward-opening", ["--expected-day", _DAY, "--expect-empty-head", "--result", "{}"]),
])
def test_real_phase_parser_rejects_incomplete_or_caller_economic_state(monkeypatch, name, options):
    monkeypatch.setattr(cli, "resolve_workspace", lambda _: pytest.fail("Malformed request opened workspace"))
    with pytest.raises(SystemExit) as error:
        cli.main([name, *_IDS, *options])
    assert error.value.code == 2


def test_owner_refusal_is_error_without_record_ack(monkeypatch, capsys):
    monkeypatch.setattr(cli, "resolve_workspace", lambda _: object())

    def refuse(*_args, **_kwargs):
        from prajna_core.data.etf_real_forward_source import RealForwardSourceUnavailable
        raise RealForwardSourceUnavailable("No independently verified lawful real forward provider entitlement")

    monkeypatch.setattr(ledger, "activate_real_forward_account", refuse)
    assert cli.main(["activate-forward-account", *_IDS, *_ACTIVATION]) == 2
    response = json.loads(capsys.readouterr().out)
    assert response["status"] == "error" and response["stage"] == "activate-forward-account"
    assert "record_digest" not in response
