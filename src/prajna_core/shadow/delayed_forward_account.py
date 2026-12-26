"""One daily B account owner. No public caller accepts source data or a clock."""

import json
from contextlib import ExitStack, nullcontext
from datetime import UTC, datetime, time
from threading import get_ident
from zoneinfo import ZoneInfo

from prajna_core.contracts.schema import canonical_json, digest, session, sha256_text, text
from prajna_core.governance.named_validation import (
    open_personal_synthetic_forward_drill_write_lease,
    restore_named_forward_package,
)

from .delayed_forward import calculate_daily_close
from .delayed_forward_owner import (
    _authenticated,
    _DelayedLedger,
    _drill_mode_lock,
    _hold_real_delayed_account_checkpoint,
    _synthetic_identity,
)
from .delayed_forward_owner import (
    open_verified_delayed_drill_account as open_verified_delayed_drill_account,
)
from .delayed_forward_records import (
    _delayed_report,
    _read_b_records,
    _real_entry_reference,
    _stage_b_record,
    _synthetic_raw_evidence,
    _synthetic_raw_metadata,
    _verify_real_references,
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
    result = {**identity, "account_approval": approval, "status": "delayed_proxy_sealed" if records else "awaiting_data_authorization",
              "sessions": len(rows), "as_of_session": rows[-1]["date"] if rows else None,
              "accounts": accounts, "relative_to": relative, "schedule_enabled": False, "actual_forward": False,
              "daily_report": _delayed_report(records[-1], records[:-1]) if records else None}
    if records and identity["data_kind"] == "real":
        last = records[-1]
        evidence = {"source_series_id": last["source_series_id"], "source_version": last["source_version"],
                    "packet_digest": last["packet_digest"], "received_at": last["data_received_at"],
                    "read_at": last["data_read_at"], "actual_read_at": last["source_read_at"]}
        if last["seed"]:
            evidence.update(history_entry_count=len(last["history_entries"]), history_entries_digest=digest(last["history_entries"]))
        else:
            evidence.update(published_entry_digest=last["published_entry_digest"],
                            source_previous_entry_digest=last["source_previous_entry_digest"])
        result["source_evidence"] = evidence
    elif records and identity["data_kind"] == "synthetic":
        consumed = next((row for row in reversed(records) if "raw_evidence" in row), None)
        if consumed is not None:
            result["source_evidence"] = {"data_kind": "synthetic", "clock_basis": "invented_fixture",
                "raw_host_clock_basis": "actual_host_verified_whole_transfer", "raw_economic_session": consumed["snapshot"]["date"],
                "raw_evidence": consumed["raw_evidence"], "raw_packet_actual_read_at": consumed["source_read_at"]}
    return result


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

    witness = (_hold_real_delayed_account_checkpoint(roots, identity, approval, account_checkpoint)
               if identity["data_kind"] == "real" else nullcontext())
    with witness, open_verified_delayed_daily_source_lease(roots, identity, approval, account_checkpoint=account_checkpoint) as (
            source, source_check):
        if _binding(identity, approval, source) != binding:
            raise ValueError("Delayed report lacks current exact source/grant binding")
        with ledger._exclusive_account_storage(create=False, label="delayed forward", read_only=True) as (db, current):
            active = (db, current)
            try:
                source_check()
                records = _read_b_records(db, binding)[0]
                if identity["data_kind"] == "real":
                    _verify_real_references(source_check, records)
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
    if "raw_evidence" in source or "raw_manifest_digest" in source:
        if identity["data_kind"] != "synthetic" or source.get("clock_basis") != "invented_fixture":
            raise ValueError("Invented raw B evidence cannot satisfy real or ordinary source authority")
        raw = source.get("raw_evidence")
        packet_digest = raw.get("packet_digest") if isinstance(raw, dict) else None
        evidence = _synthetic_raw_metadata(raw, day=source["first_decision_day"], packet_digest=packet_digest,
                                           host_now=_now())
        if source.get("raw_manifest_digest") != digest(evidence):
            raise ValueError("Synthetic raw evidence manifest differs from authorized source")
        binding.update(raw_manifest_digest=source["raw_manifest_digest"], raw_execution_day=evidence["day"],
                       raw_packet_digest=evidence["packet_digest"])
    if identity["data_kind"] == "real":
        calendar = source["calendar"]
        members = sorted(set().union(*(role["members"] for role in identity["account_roles"].values())) - {"CASH"})
        stamps = [datetime.fromisoformat(value) for value in (
            identity["admitted_at"], approval["approved_at"], source["history_grant_approved_at"], source["daily_grant_approved_at"])]
        if any(stamp.utcoffset() is None for stamp in stamps):
            raise ValueError("Real B first decision requires actual aware approval timestamps")
        validation = identity["validation_scoring_sessions"]
        threshold = max(validation[-1], *(stamp.astimezone(_SH).date().isoformat() for stamp in stamps))
        if (source.get("clock_basis") != "actual_shanghai"
                or source.get("history_count") != identity["warmup_sessions"] + 1
                or type(source["history_count"]) is not int
                or not calendar or calendar != sorted(set(session(day, "real B calendar") for day in calendar))
                or source["first_decision_day"] not in calendar or source["first_decision_day"] <= threshold
                or calendar.index(source["first_decision_day"]) < source["history_count"]
                or source["members"] != members
                or source["history_source_version"] == source["source_version"]
                or source["history_grant_digest"] == source["daily_grant_digest"]):
            raise ValueError("Real B source series, actual clock, calendar or independent history grant differs")
        binding["history_count"] = source["history_count"]
    for key in set(binding) - {"mode", "first_decision_day", "data_kind", "history_count", "raw_execution_day"}:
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
        if identity["data_kind"] == "real":
            _verify_real_references(source_check, _read_b_records(db, binding)[0])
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

            if not synthetic:
                held.enter_context(_hold_real_delayed_account_checkpoint(roots, identity, approval, account_checkpoint))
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
            if not synthetic:
                _verify_real_references(source_check, records)
            release_check()
            source_check()
            current()
            market_clock = source_check.market_now if synthetic else _now
            sampled = market_clock()
            if not isinstance(sampled, datetime) or sampled.utcoffset() is None:
                raise ValueError("Delayed owner supplied a naive clock")
            now = sampled.astimezone(_SH)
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
                    if today != source["first_decision_day"] or (not synthetic and now.time() >= time(9, 10)):
                        raise ValueError("First delayed decision lacks timely independently granted seed; HOLD")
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
                    if synthetic and packet["source_version"] != source["source_version"]:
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
                real_references = []
                synthetic_raw = None
                if synthetic and "raw_manifest_digest" in binding:
                    if any("raw_evidence" in item for item in history):
                        raise ValueError("Independent synthetic seed cannot be described as raw-derived")
                    if records and packet["previous_day"] == binding["raw_execution_day"]:
                        synthetic_raw = _synthetic_raw_evidence(packet.get("raw_evidence"), day=binding["raw_execution_day"],
                            packet_digest=packet["packet_digest"], actual_read_at=packet.get("actual_read_at"), host_now=_now())
                        if (digest(synthetic_raw) != binding["raw_manifest_digest"] or synthetic_raw["packet_digest"] != binding["raw_packet_digest"]):
                            raise ValueError("Synthetic B packet differs from the exact authorized raw receipt manifest")
                    elif "raw_evidence" in packet:
                        raise ValueError("Raw evidence outside the exact synthetic execution day")
                elif synthetic and any("raw_evidence" in item for item in (*history, packet)):
                    raise ValueError("Synthetic raw evidence requires a separate bound Data source")
                if not synthetic:
                    if not records and (checked_at.time() >= time(9, 10) or packet.get("can_lock_today") is not True):
                        raise ValueError("First real delayed decision missed cutoff or complete evidence; HOLD")
                    real_references = [
                        _real_entry_reference(item, binding, history=not records,
                                              previous=records[-1] if records else None, checked_at=checked_at)
                        for item in (*history, packet)
                    ]
                record = calculate_daily_close(identity, package, bundle["parameters"], packet=packet, history=history,
                    previous=records[-1] if records else None, prefix=[item["snapshot"] for item in records],
                    calendar=calendar, checked_at=checked_at, checkpoint=checkpoint)
                record["data_kind"] = identity["data_kind"]
                record["clock_basis"] = "invented_fixture" if synthetic else "actual_shanghai"
                record["owner_processed_at"] = (_now() if synthetic else owner_now()).isoformat()
                if synthetic_raw is not None:
                    record["raw_evidence"] = synthetic_raw
                if not synthetic:
                    record["source_series_id"] = binding["source_version"]
                    if record["seed"]:
                        record["history_entries"] = real_references
                    else:
                        record["published_entry_digest"] = packet["published_entry_digest"]
                        record["source_previous_entry_digest"] = packet["source_previous_entry_digest"]
                        for field in ("receipt_digest", "readback_digest", "provenance_digest"):
                            record[field] = packet[field]
                _, final_check = _stage_b_record(db, binding, record, owner_checkpoint=checkpoint, owner_now=owner_now)
                stage = (ledger, db, current, identity, approval, binding, final_check)
                result = _report(identity, approval, _read_b_records(db, binding)[0])
        if not committed:
            raise ValueError("Delayed update was not finalized")
        return result
