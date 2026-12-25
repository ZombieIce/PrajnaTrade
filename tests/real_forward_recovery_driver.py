"""One fresh interpreter; invented lower data, clock and runner, actual managed gates.

Never an operator CLI. Inputs are generated exclusively by the isolated pytest
fixture. The output-loss action exits *after* the actual owner operation returns.
"""
import io
import json
import os
import sys
from contextlib import contextmanager, redirect_stdout
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_personal_dataset, etf_portfolio
from prajna_core.data import etf_real_forward_source as leaf
from prajna_core.governance import named_etf, named_validation
from prajna_core.registry.portfolio_example import decide
from prajna_core.shadow import ledger as owner
from prajna_core.shadow import pending_forward_account
from prajna_core.shadow.pending_forward_authority import FORWARD_DATA_PURPOSE, WARMUP_DATA_PURPOSE
from prajna_core.shadow.pending_forward_data_grants import revoke_pending_forward_data_grant
from prajna_core.workspace import resolve_workspace


def invented_rows(scope, reference, days, fields):
    rows = {}
    for day in days:
        for symbol in scope["symbols"]:
            for field in fields:
                price = field in {"etf_open", "etf_close", "previous_close"}
                unit = "CNY/unit" if price else "share_events" if field == "share_event_coverage" else "flag"
                value = "10" if price else [] if unit == "share_events" else False
                at = f"{day}T{'15:00' if field in ('etf_close', 'closing_suspended') else '09:30'}:00+08:00"
                body = {"value": value, "unit": unit, "price_basis": "unadjusted" if price else None,
                        "source_version": reference["source_version"], "effective_at": at}
                key = f"{day}/{symbol}/{field}"
                rows[key] = {**body, "fact_digest": digest({"session": day, "symbol": symbol, "field": field, **body}),
                             "packet_digest": digest([key, "packet"]), "receipt_digest": digest([key, "receipt"]),
                             "query_digest": digest([key, "query"]), "received_at": at, "queryable_observed_by": at}
    return rows


def _cli_run(config, request):
    """Invoke the actual product parser/dispatch, not the underlying owner directly."""
    from prajna_core.shadow.cli import main

    command = {"activate": "activate-forward-account", "opening": "advance-forward-opening",
               "closing": "advance-forward-closing", "report": "forward-account-report",
               "revoke": "revoke-forward-account-data"}[request["action"]]
    args = [command, "--workspace", config["workspace"], "--release", config["release_id"],
            "--candidate", config["candidate_id"], "--receipt", config["receipt_id"], "--account-id", config["account_id"]]
    if request["action"] == "activate":
        args += ["--history-authorization-id", "history", "--forward-authorization-id", "forward",
                 "--activation-id", "independent", "--approved-by", "Invented", "--expires-at", config["expires_at"], "--confirm"]
    elif request["action"] == "opening":
        args += ["--expected-day", request["day"]]
        args += (["--expect-empty-head"] if request["prior_head"] is None else
                 ["--expected-prior-head", request["prior_head"]])
    elif request["action"] == "closing":
        args += ["--expected-day", request["day"], "--opening-record-digest", request["opening_digest"]]
    elif request["action"] == "revoke":
        args += ["--purpose", "forward", "--data-authorization-id", "forward", "--revoked-by", "Invented", "--confirm"]
    with redirect_stdout(io.StringIO()) as stream:
        status = main(args)
    value = json.loads(stream.getvalue())
    assert status in (0, 2), (status, value)
    if status == 2:
        assert value["status"] == "error" and value["stage"] == command
        return None, value["error"], status
    assert value.get("status") != "error"
    return value, None, status


def run(config, request):
    # The manifest is a generated test-only artifact; require the exact fixture marker and root.
    assert config["fixture"] == "invented-forward-restart-v1"
    roots = resolve_workspace(Path(config["workspace"]))
    assert roots.root == Path(config["workspace"]) and roots.data == roots.root / "PrajnaData"
    reference = config["reference"]
    runtime = config["runtime"]
    scope = config["scope"]
    sources = config["sources"]
    live, bodies, decisions = [], [], []
    custody = False

    @contextmanager
    def source_views(actual_roots, versions):
        nonlocal custody
        assert actual_roots == roots and versions == {reference["dataset_name"]: reference["dataset_id"]}
        assert not custody
        custody = True
        try:
            def checkpoint():
                assert custody  # actual A capability is installed by _validation_views
            yield {reference["dataset_name"]: SimpleNamespace(checkpoint=checkpoint)}
        finally:
            custody = False

    @contextmanager
    def provider(actual_roots, actual_scope, *, purpose, source_reference_digest):
        assert actual_roots == roots and actual_scope == scope and custody
        assert source_reference_digest == digest(sources[purpose])
        if live:
            assert live == [WARMUP_DATA_PURPOSE] and purpose == FORWARD_DATA_PURPOSE
        live.append(purpose)

        def current():
            assert custody and purpose in live
        try:
            yield sources[purpose], current
        finally:
            assert live.pop() == purpose

    def history_facts(actual_roots, actual_scope, source, days):
        assert actual_roots == roots and actual_scope == scope and source == sources[WARMUP_DATA_PURPOSE]
        assert custody and live == [WARMUP_DATA_PURPOSE, FORWARD_DATA_PURPOSE]
        bodies.append(["history", list(days)])
        return invented_rows(scope, source, days, scope["fields"])

    def phase_facts(actual_roots, actual_scope, source, day, fields):
        assert actual_roots == roots and actual_scope == scope and source == sources[FORWARD_DATA_PURPOSE]
        assert custody and live == [WARMUP_DATA_PURPOSE, FORWARD_DATA_PURPOSE]
        bodies.append(["opening" if "etf_open" in fields else "closing", day])
        return invented_rows(scope, source, (day,), fields)

    class FixtureClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(request["clock"]).astimezone(tz)

    class Runner:
        def check_available(self):
            pass

        @contextmanager
        def replay(self, package, params, **_kwargs):
            def decision(context, state, *, history=None):
                decisions.append(True)
                return decide(context, state, params)
            yield decision

    # Only the lower source view, installed-runtime witness, provider I/O,
    # external time and worker execution are invented. All A/B leases,
    # source fact validation, finalizers, SQLite and economics remain real.
    etf_personal_dataset._personal_views = source_views
    etf_personal_dataset._validation_reference = lambda _view: deepcopy(reference)
    named_etf.personal_validation_runtime = lambda _roots: runtime
    named_validation.personal_validation_runtime = lambda _roots: runtime
    named_validation.RestrictedRunner.check_available = lambda self: None
    etf_portfolio.RestrictedRunner = Runner
    leaf._open_provider_source = provider
    leaf._inspect_provider_market_facts = history_facts
    leaf._inspect_provider_phase_facts = phase_facts
    owner.datetime = FixtureClock
    pending_forward_account.datetime = FixtureClock
    args = (roots, config["release_id"], config["candidate_id"])
    named = {"receipt_id": config["receipt_id"], "account_id": config["account_id"]}
    action = request["action"]
    result = None
    error = None
    cli_status = None
    try:
        if request.get("entry") == "cli":
            result, error, cli_status = _cli_run(config, request)
        elif action == "activate":
            result = owner.activate_real_forward_account(*args, **named, history_authorization_id="history",
                forward_authorization_id="forward", activation_id="independent", approved_by="Invented",
                expires_at=config["expires_at"], confirm=True)
        elif action == "opening":
            result = owner.advance_real_forward_opening(*args, **named, expected_day=request["day"],
                                                        expected_prior_head=request["prior_head"])
        elif action == "closing":
            result = owner.advance_real_forward_closing(*args, **named, expected_day=request["day"],
                                                        opening_record_digest=request["opening_digest"])
        elif action == "revoke":
            result = revoke_pending_forward_data_grant(*args, **named, purpose=FORWARD_DATA_PURPOSE,
                       data_authorization_id="forward", revoked_by="Invented", confirm=True)
        else:
            raise AssertionError(f"Unknown test-only action: {action}")
    except ValueError as exc:
        error = str(exc)
    finally:
        assert not custody and not live
    audit = {"pid": os.getpid(), "body": bodies, "decisions": len(decisions), "error": error, "cli_status": cli_status}
    # Simulate a lost caller response after commit, without recording the return
    # value. The parent's next interpreter can only recover from the account DB.
    if request.get("lose_response"):
        assert error is None and result is not None
        with Path(request["audit_path"]).open("x", encoding="utf-8") as stream:
            json.dump(audit, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os._exit(77)
    return {**audit, "result": result}


if __name__ == "__main__":
    config_path = Path(sys.argv[1]).resolve()
    assert config_path.name == "invented-driver.json"
    config = json.loads(config_path.read_bytes())
    assert config_path.parent == Path(config["workspace"]).resolve() / "driver-artifacts"
    print(json.dumps(run(config, json.loads(sys.argv[2])), sort_keys=True))
