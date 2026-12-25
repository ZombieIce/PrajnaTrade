"""One daily B account owner. No public caller accepts source data or a clock."""

import json
from contextlib import ExitStack
from datetime import UTC, datetime
from threading import get_ident
from zoneinfo import ZoneInfo

from prajna_core.contracts.schema import canonical_json, digest, sha256_text, text
from prajna_core.governance.named_validation import (
    open_personal_synthetic_forward_drill_write_lease,
    restore_named_forward_package,
)

from .delayed_forward import calculate_daily_close
from .delayed_forward_owner import (
    _authenticated,
    _DelayedLedger,
    _drill_mode_lock,
    _synthetic_identity,
)
from .delayed_forward_owner import (
    open_verified_delayed_drill_account as open_verified_delayed_drill_account,
)
from .delayed_forward_records import (
    _delayed_report,
    _read_b_records,
    _stage_b_record,
)
from .forward_drill_state import FORWARD_DRILL_ACCOUNT_PURPOSE
from .forward_release import open_real_forward_economic_release, open_real_forward_release
from .named_account_state import account_expiry
from .named_daily import project_accounts
from .named_release import open_shadow_release_lease, restore_shadow_package
from .pending_forward_authority import (
    check_pending_account_approval,
    check_pending_account_owner,
    pending_account_id,
    pending_account_identity,
    pending_opening_authority,
)

_SH = ZoneInfo("Asia/Shanghai")


def _now():
    return datetime.now(UTC)


def open_delayed_account(roots, release_id, candidate_id, *, receipt_id, account_id, approval_id,
                         approved_by, expires_at, confirm):
    with ExitStack() as staged:
        with pending_opening_authority(roots, release_id, candidate_id, receipt_id=receipt_id, account_id=account_id,
                                       approval_id=approval_id, approved_by=approved_by, expires_at=expires_at,
                                       confirm=confirm, tracking_mode="daily_delayed") as (identity, request):
            approval = _DelayedLedger(roots.data, identity, create=True).stage_open(request, staged)
        return _report(identity, approval, [])


def _report(identity, approval, records):
    rows = [record["snapshot"] for record in records if not record["seed"]]
    accounts, relative = project_accounts(identity, rows)
    if records:
        for role, order in records[-1]["plan"]["orders"].items():
            accounts[role]["pending_orders"] = [order] if order is not None else []
    return {**identity, "account_approval": approval, "status": "delayed_proxy_sealed" if records else "awaiting_data_authorization",
            "sessions": len(rows), "as_of_session": rows[-1]["date"] if rows else None,
            "accounts": accounts, "relative_to": relative, "schedule_enabled": False, "actual_forward": False,
            "daily_report": _delayed_report(records[-1], records[:-1]) if records else None}


def _stored_binding(db):
    sealed = db.execute("SELECT fingerprint,payload FROM delayed_forward_binding").fetchone()
    if sealed is None:
        if db.execute("SELECT 1 FROM delayed_forward_days").fetchone():
            raise ValueError("Delayed daily ledger lacks source binding")
        return None
    binding = json.loads(sealed[1])
    if sealed != (digest(binding), canonical_json(binding)):
        raise ValueError("Delayed source binding changed")
    return binding


def _report_current_b(roots, identity, release_check):
    """Require live B source metadata before any sealed economic-body read."""
    ledger = _DelayedLedger(roots.data, identity)
    with ledger._exclusive_account_storage(create=False, label="delayed forward", read_only=True) as (db, current):
        approval = _authenticated(roots, identity, ledger, db)
        binding = _stored_binding(db)
        release_check()
        current()
        if binding is None:
            return _report(identity, approval, [])

    from prajna_core.data.etf_delayed_daily_source import open_verified_delayed_daily_source_lease
    active = None

    def account_checkpoint():
        release_check()
        if active is None:
            with ledger._exclusive_account_storage(create=False, label="delayed forward", read_only=True) as (db, current):
                live = _authenticated(roots, identity, ledger, db)
                same_binding = _stored_binding(db)
                current()
        else:
            db, current = active
            live = _authenticated(roots, identity, ledger, db)
            same_binding = _stored_binding(db)
            current()
        if live != approval or same_binding != binding:
            raise ValueError("Delayed account or binding changed while verifying report")

    with open_verified_delayed_daily_source_lease(roots, identity, approval, account_checkpoint=account_checkpoint) as (
            source, source_check):
        if _binding(identity, approval, source) != binding:
            raise ValueError("Delayed report lacks current exact source/grant binding")
        with ledger._exclusive_account_storage(create=False, label="delayed forward", read_only=True) as (db, current):
            active = (db, current)
            try:
                source_check()
                records = _read_b_records(db, binding)[0]
                source_check()
                current()
                return _report(identity, approval, records)
            finally:
                active = None


def report_delayed_account(roots, release_id, candidate_id, *, receipt_id, account_id):
    with open_real_forward_release(roots, release_id, candidate_id, receipt_id) as (release, bundle, report, check):
        identity = pending_account_identity(roots, release, bundle, report, account_id, tracking_mode="daily_delayed")
        return _report_current_b(roots, identity, check)


def revoke_delayed_account(roots, release_id, candidate_id, *, receipt_id, account_id, revoked_by, confirm):
    if confirm is not True:
        raise ValueError("Explicit delayed account revocation required")
    text(revoked_by, "account revoked by")
    pending_account_id(account_id)
    ledger = _DelayedLedger(roots.data, {"account_id": account_id, "strategy_id": "retirement",
                                        "tracking_mode": "daily_delayed", "mode": "forward"})
    with ledger._exclusive_account_storage(create=False, label="delayed forward", read_only=True) as (db, current):
        row = db.execute("SELECT fingerprint,payload FROM pending_forward_identity").fetchone()
        if row is None:
            raise ValueError("Missing delayed account identity")
        identity = json.loads(row[1])
        if row != (digest(identity), canonical_json(identity)) or (
                identity["account_id"], identity["tracking_mode"], identity["release_id"], identity["candidate_digest"],
                identity["validation_receipt_id"]) != (account_id, "daily_delayed", release_id, candidate_id, receipt_id):
            raise ValueError("Delayed revocation differs from exact account identity")
        ledger.identity = identity
        check_pending_account_owner(roots, identity)
        ledger._pending_authority(db)
        current()
    revoked = ledger.revoke_pending_forward({"revoked_by": revoked_by},
        checkpoint=lambda approval: check_pending_account_approval(roots, identity, approval, active=False))
    return {"status": "revoked", "account_id": account_id, "tracking_mode": "daily_delayed",
            "actual_forward": False, "schedule_enabled": False, "revocation": revoked}


def open_delayed_drill_account(roots, release_id, candidate_id, *, account_id, approval_id,
                               approved_by, expires_at, confirm):
    if confirm is not True:
        raise ValueError("Explicit synthetic delayed account approval required")
    text(approval_id, "drill approval ID")
    text(approved_by, "drill approver")
    request = {"id": approval_id, "approved_by": approved_by, "expires_at": account_expiry(expires_at),
               "purpose": FORWARD_DRILL_ACCOUNT_PURPOSE}
    stage = None
    committed = False

    def finalize():
        nonlocal committed
        if stage is None or committed:
            raise ValueError("No staged synthetic delayed account approval")
        ledger, db, current, identity, approval = stage
        current()
        if _authenticated(roots, identity, ledger, db) != approval:
            raise ValueError("Synthetic delayed approval changed")
        current()
        db.commit()
        committed = True

    with ExitStack() as held:
        with open_personal_synthetic_forward_drill_write_lease(roots, release_id, candidate_id, finalize=finalize) as (
                release, bundle, report, checkpoint):
            identity = _synthetic_identity(roots, release, bundle, report, account_id)
            ledger = _DelayedLedger(roots.data, identity, create=True)
            held.enter_context(_drill_mode_lock(ledger, synthetic_delayed=True))
            approval, db, current = ledger.stage_open(request, held, synthetic=True)
            checkpoint()
            stage = (ledger, db, current, identity, approval)
        if not committed:
            raise ValueError("Synthetic delayed account was not finalized")
        return _report(identity, approval, [])


def report_delayed_drill_account(roots, release_id, candidate_id, *, account_id):
    with open_shadow_release_lease(roots, release_id, candidate_id) as (release, bundle, report, checkpoint):
        identity = _synthetic_identity(roots, release, bundle, report, account_id)
        return _report_current_b(roots, identity, checkpoint)


def _binding(identity, approval, source):
    binding = {"mode": "daily_delayed", "identity_digest": digest(identity), "approval_digest": digest(approval),
               "history_grant_digest": source["history_grant_digest"], "forward_grant_digest": source["daily_grant_digest"],
               "history_source_version": source["history_source_version"], "source_version": source["source_version"],
               "calendar_digest": digest(source["calendar"]), "first_decision_day": source["first_decision_day"]}
    if (source["mode"] != "delayed_daily_open_proxy" or source["data_kind"] != identity["data_kind"]
            or source.get("actual_forward") is not False):
        raise ValueError("Source is not an independent same-kind B grant")
    binding["data_kind"] = identity["data_kind"]
    for key in set(binding) - {"mode", "first_decision_day", "data_kind"}:
        sha256_text(binding[key], key)
    return binding


def advance_delayed_account(roots, release_id, candidate_id, *, receipt_id, account_id, synthetic=False):
    """One previous-session update, derived solely from current owner/source/calendar."""
    from prajna_core.data.etf_delayed_daily_source import open_verified_delayed_daily_source_lease

    stage = None
    committed = False
    owner_thread = get_ident()
    source_check = None

    def commit():
        nonlocal committed
        if stage is None or committed or owner_thread != get_ident():
            raise ValueError("No live delayed account stage")
        ledger, db, current, identity, approval, binding, final_check = stage
        current()
        if _authenticated(roots, identity, ledger, db) != approval or _stored_binding(db) != binding:
            raise ValueError("Delayed account authority changed before commit")
        final_check()
        current()
        db.commit()
        committed = True

    def finalize():
        if source_check is None:
            raise ValueError("Delayed source custody unavailable")
        source_check.finalize()

    with ExitStack() as held:
        release_lease = (open_personal_synthetic_forward_drill_write_lease(roots, release_id, candidate_id, finalize=finalize)
                         if synthetic else open_real_forward_economic_release(roots, release_id, candidate_id, receipt_id, finalize=finalize))
        with release_lease as (release, bundle, report, release_check):
            if release.validation_receipt_id != receipt_id:
                raise ValueError("Delayed release receipt differs")
            identity = (_synthetic_identity(roots, release, bundle, report, account_id) if synthetic else
                        pending_account_identity(roots, release, bundle, report, account_id, tracking_mode="daily_delayed"))
            ledger = _DelayedLedger(roots.data, identity)
            with ledger._exclusive_account_storage(create=False, label="delayed forward", read_only=True) as (db, current):
                approval = _authenticated(roots, identity, ledger, db)
                current()
            account_stage = None

            def account_checkpoint():
                release_check()
                if account_stage is None:
                    with ledger._exclusive_account_storage(create=False, label="delayed forward", read_only=True) as (read_db, read_current):
                        live = _authenticated(roots, identity, ledger, read_db)
                        read_current()
                else:
                    locked_db, locked_current = account_stage
                    live = _authenticated(roots, identity, ledger, locked_db)
                    locked_current()
                if live != approval:
                    raise ValueError("Delayed account approval changed during Data custody")

            source, source_check = held.enter_context(open_verified_delayed_daily_source_lease(
                roots, identity, approval, account_checkpoint=account_checkpoint, finalize=commit))
            binding = _binding(identity, approval, source)
            db, current, _, _ = held.enter_context(ledger._exclusive_account_storage(
                create=False, label="delayed forward", staged=True))
            account_stage = (db, current)
            if _authenticated(roots, identity, ledger, db) != approval:
                raise ValueError("Delayed approval changed acquiring storage")
            stored = _stored_binding(db)
            if stored is not None and stored != binding:
                raise ValueError("Delayed account has a different immutable source/calendar binding")
            records = _read_b_records(db, binding)[0] if stored else []
            release_check()
            source_check()
            current()
            market_clock = source_check.market_now if synthetic else _now
            now = market_clock().astimezone(_SH)
            last_owner_sample = now

            def owner_now():
                nonlocal last_owner_sample
                sample = market_clock()
                if sample.utcoffset() is None:
                    raise ValueError("Delayed owner supplied a naive clock")
                sample = sample.astimezone(_SH)
                if sample < last_owner_sample or sample.date() != now.date():
                    raise ValueError("Delayed owner clock regressed or crossed local date")
                last_owner_sample = sample
                return sample
            today = now.date().isoformat()
            calendar = source["calendar"]
            if today not in calendar or calendar.index(today) == 0 or today < source["first_decision_day"]:
                raise ValueError("Delayed update is outside eligible calendar session")
            if records and records[-1]["plan"]["day"] == today:
                def final_check():
                    source_check()
                    release_check()
                    current()
                    owner_now()
                stage = (ledger, db, current, identity, approval, binding, final_check)
                result = _report(identity, approval, records)
            else:
                if stored is None:
                    db.execute("INSERT INTO delayed_forward_binding VALUES (1,?,?)", (digest(binding), canonical_json(binding)))
                if not records:
                    if today != source["first_decision_day"]:
                        raise ValueError("First delayed decision lacks independently granted seed; HOLD")
                    seeds = source_check.read_seed_history()
                    at = calendar.index(today)
                    seed_count = identity["warmup_sessions"] + 1
                    if (at < seed_count or len(seeds) != seed_count
                            or [seed["previous_day"] for seed in seeds] != calendar[at-seed_count:at]
                            or any(seed["source_version"] != source["history_source_version"] for seed in seeds)):
                        raise ValueError("Delayed genesis lacks independently granted complete N+1-session history")
                    packet, history = seeds[-1], seeds[:-1]
                    history = history[-identity["warmup_sessions"]:] if identity["warmup_sessions"] else []
                else:
                    if records[-1]["plan"]["day"] != calendar[calendar.index(today)-1]:
                        raise ValueError("Delayed daily missing older account day; HOLD, never backfill orders")
                    packet = source_check.read_previous_daily()
                    if packet["source_version"] != source["source_version"]:
                        raise ValueError("Delayed day source differs from exact binding")
                    history = []
                restore = restore_shadow_package if synthetic else restore_named_forward_package
                package, checked = restore(roots, release_id, candidate_id)
                if checked != bundle:
                    raise ValueError("Delayed strategy package differs from admitted version")

                def checkpoint():
                    release_check()
                    source_check()
                    current()
                    owner_now()

                checked_at = owner_now()
                if checked_at < now or checked_at.date().isoformat() != today:
                    raise ValueError("Delayed daily clock changed after source read")
                record = calculate_daily_close(identity, package, bundle["parameters"], packet=packet, history=history,
                    previous=records[-1] if records else None, prefix=[item["snapshot"] for item in records],
                    calendar=calendar, checked_at=checked_at, checkpoint=checkpoint)
                record["data_kind"] = identity["data_kind"]
                record["clock_basis"] = "invented_fixture" if synthetic else "actual_shanghai"
                record["owner_processed_at"] = _now().isoformat()
                _, final_check = _stage_b_record(db, binding, record, owner_checkpoint=checkpoint, owner_now=owner_now)
                stage = (ledger, db, current, identity, approval, binding, final_check)
                result = _report(identity, approval, _read_b_records(db, binding)[0])
        if not committed:
            raise ValueError("Delayed update was not finalized")
        return result
