"""Private delayed-daily account record/staging seam, not an activation API.

The strict A grant/source schema does not authorize B. The independent
mode-bound owner creates these tables only for a new B account; existing A
schemas must not be migrated.
The owner holds the original account storage transaction and Data custody,
samples the Shanghai clock itself, and alone commits after a final check.
"""

import json
from copy import deepcopy
from datetime import UTC, datetime, time
from math import fsum
from zoneinfo import ZoneInfo

from prajna_core.contracts.schema import canonical_json, digest, session, sha256_text

_SH = ZoneInfo("Asia/Shanghai")
_ROLES = ("candidate", "benchmark", "buy_hold")


def _initialize_new_b_records(db, binding):
    """New mode-specific schema extension only; no A-mode upgrade or activation."""
    if not db.in_transaction or binding.get("mode") != "daily_delayed":
        raise ValueError("New isolated B schema requires explicit mode and held write lock")
    if set(binding) != {"mode", "identity_digest", "approval_digest", "history_grant_digest",
                       "forward_grant_digest", "source_version", "calendar_digest"}:
        raise ValueError("Missing exact B scope binding")
    for field in set(binding) - {"mode"}:
        sha256_text(binding[field], field)
    if any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in (
            "pending_forward_identity", "pending_forward_approval", "pending_forward_revocation",
            "pending_forward_data_grants", "pending_forward_data_revoked",
            "real_forward_activation", "real_forward_openings", "real_forward_closings", "sessions")):
        raise ValueError("An existing A account, including pending authority, cannot switch mode")
    # The explicit B marker must precede any identity or authority record,
    # in the new account's own atomic initialization. This helper alone
    # cannot prove the caller holds the physical owner lock or current grants.
    _create_delayed_record_schema(db)
    # Even under the B schema, the inherited A paths must never be writable.
    for table in ("real_forward_activation", "real_forward_openings", "real_forward_closings", "sessions"):
        db.execute(f"CREATE TRIGGER no_delayed_{table}_insert BEFORE INSERT ON {table} "
                   "BEGIN SELECT RAISE(ABORT,'Delayed daily account cannot use A timing'); END")
    db.execute("INSERT INTO delayed_forward_binding VALUES (1,?,?)", (digest(binding), canonical_json(binding)))


def _create_delayed_record_schema(db):
    """Canonical B-only record tables, without any A tables or phase triggers."""
    db.execute("CREATE TABLE delayed_forward_binding (singleton INTEGER PRIMARY KEY CHECK(singleton=1), fingerprint TEXT NOT NULL, payload TEXT NOT NULL)")
    db.execute("CREATE TABLE delayed_forward_days (day TEXT PRIMARY KEY NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL)")
    for table in ("delayed_forward_binding", "delayed_forward_days"):
        for action in ("UPDATE", "DELETE"):
            db.execute(f"CREATE TRIGGER no_{table}_{action.lower()} BEFORE {action} ON {table} "
                       "BEGIN SELECT RAISE(ABORT,'Immutable delayed daily account'); END")



def _real_entry_reference(packet, binding, *, history, previous, checked_at):
    """Bind only a real Data-lease checked packet to its immutable provenance.

    This function cannot establish provider permission. The caller holds the
    independent actual source lease and account transaction.
    """
    if packet.get("data_kind") != "real":
        raise ValueError("Real B account requires a real Data packet")
    raw = packet.get("raw_source_version") if history else packet.get("source_version")
    entry = packet.get("published_entry_digest")
    for name, value in (("daily raw source version", raw), ("published daily entry", entry),
                        ("daily packet", packet.get("packet_digest"))):
        sha256_text(value, name)
    proofs = {field: sha256_text(packet.get(field), field) for field in (
        "receipt_digest", "readback_digest", "provenance_digest")}
    if history:
        if packet["source_version"] != binding["history_source_version"]:
            raise ValueError("Real B history differs from sealed manifest version")
    else:
        expected = previous.get("published_entry_digest") if previous is not None and not previous["seed"] else None
        if (packet.get("source_series_id") != binding["source_version"] or "source_previous_entry_digest" not in packet
                or packet["source_previous_entry_digest"] != expected or entry == expected):
            raise ValueError("Real B daily source lineage differs from sealed predecessor")
        if expected is not None:
            sha256_text(expected, "previous published daily entry")
        if raw == binding["source_version"]:
            raise ValueError("Real B daily raw version cannot substitute for authorized source series")
    day = session(packet["previous_day"], "source day")
    _check_reference_time(day, packet["received_at"], packet["read_at"], packet["actual_read_at"], checked_at)
    return {"day": day, "raw_source_version": raw, "published_entry_digest": entry,
            "packet_digest": packet["packet_digest"], "received_at": packet["received_at"],
            "read_at": packet["read_at"], "actual_read_at": packet["actual_read_at"], **proofs}


def _check_reference_time(day, received, first_read, actual_read, checked_at):
    stamps = [datetime.fromisoformat(value) for value in (received, first_read, actual_read)]
    if (any(item.utcoffset() is None for item in stamps) or checked_at.utcoffset() is None
            or day >= stamps[0].astimezone(_SH).date().isoformat()
            or not stamps[0] <= stamps[1] <= stamps[2] <= checked_at):
        raise ValueError("Real B source receipt/read/processing chronology differs")



def _actual_host_instant(value):
    stamp = datetime.fromisoformat(value) if isinstance(value, str) else value
    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise ValueError("Synthetic raw audit requires a nonempty aware actual host time")
    return stamp


def _synthetic_raw_metadata(value, *, day, packet_digest, host_now):
    """Check raw receipt metadata separately from the invented market clock.

    The Data owner alone reads and verifies raw/normalized bodies. The
    account retains its independently published derived packet reference.
    """
    fields = {"day", "receipt_digest", "capture_digest", "normalized_digest", "received_at",
              "first_verified_readback_at", "packet_digest"}
    if (not isinstance(value, dict) or set(value) != fields or value["day"] != day
            or value["packet_digest"] != packet_digest):
        raise ValueError("Synthetic raw evidence differs from exact B execution day or packet")
    session(day, "synthetic raw execution day")
    for field in ("receipt_digest", "capture_digest", "normalized_digest", "packet_digest"):
        sha256_text(value[field], field)
    received, readback = (_actual_host_instant(value[field]) for field in ("received_at", "first_verified_readback_at"))
    if (not received <= readback <= _actual_host_instant(host_now)
            or day >= received.astimezone(_SH).date().isoformat()):
        raise ValueError("Synthetic raw host receipt/readback chronology differs")
    return deepcopy(value)


def _synthetic_raw_evidence(value, *, day, packet_digest, actual_read_at, host_now):
    evidence = _synthetic_raw_metadata(value, day=day, packet_digest=packet_digest, host_now=host_now)
    readback = _actual_host_instant(evidence["first_verified_readback_at"])
    if not readback <= _actual_host_instant(actual_read_at) <= _actual_host_instant(host_now):
        raise ValueError("Synthetic B actual physical read outside verified raw/host time interval")
    return evidence


def _synthetic_raw_matches(binding, record):
    if "raw_manifest_digest" not in binding:
        return "raw_evidence" not in record
    expected_day = binding["raw_execution_day"]
    if record["seed"] or record["snapshot"]["date"] != expected_day:
        return "raw_evidence" not in record
    try:
        processed = _actual_host_instant(record["owner_processed_at"])
        if processed > datetime.now(UTC):
            return False
        evidence = _synthetic_raw_evidence(record.get("raw_evidence"), day=expected_day,
            packet_digest=record["packet_digest"], actual_read_at=record["source_read_at"], host_now=processed)
        return evidence["packet_digest"] == binding["raw_packet_digest"] and digest(evidence) == binding["raw_manifest_digest"]
    except (TypeError, KeyError, ValueError):
        return False

def _source_matches(binding, record, previous):
    """Recheck stable source series and each sealed daily version on readback."""
    if "data_kind" in binding and record.get("data_kind") != binding["data_kind"]:
        return False
    if binding.get("data_kind") != "real":
        return record["source_version"] == (
            binding.get("history_source_version", binding["source_version"]) if record["seed"] else binding["source_version"]
        ) and _synthetic_raw_matches(binding, record)
    if record.get("source_series_id") != binding["source_version"]:
        return False
    if record["seed"]:
        entries = record.get("history_entries")
        if (record["source_version"] != binding["history_source_version"] or not isinstance(entries, list)
                or len(entries) != binding["history_count"] or [row["day"] for row in entries] != sorted(
                    set(row["day"] for row in entries)) or entries[-1]["day"] != record["snapshot"]["date"]
                or (entries[-1]["packet_digest"], entries[-1]["received_at"], entries[-1]["read_at"], entries[-1]["actual_read_at"])
                    != (record["packet_digest"], record["data_received_at"], record["data_read_at"], record["source_read_at"])):
            return False
        # History retains the independently sealed aggregate manifest, plus
        # every raw version and receipt rather than only the reference day.
        try:
            for item in entries:
                for field in ("raw_source_version", "published_entry_digest", "packet_digest", "receipt_digest",
                              "readback_digest", "provenance_digest"):
                    sha256_text(item[field], field)
                _check_reference_time(session(item["day"], "history source day"), item["received_at"],
                                      item["read_at"], item["actual_read_at"], datetime.fromisoformat(record["processed_at"]))
        except (KeyError, TypeError, ValueError):
            return False
        return True
    expected = previous.get("published_entry_digest") if previous is not None and not previous["seed"] else None
    if ("source_previous_entry_digest" not in record or record["source_previous_entry_digest"] != expected
            or record["source_version"] == binding["source_version"]
            or record.get("published_entry_digest") == expected):
        return False
    try:
        sha256_text(record["source_version"], "daily raw source version")
        sha256_text(record["published_entry_digest"], "published daily entry")
        for field in ("packet_digest", "receipt_digest", "readback_digest", "provenance_digest"):
            sha256_text(record[field], field)
        _check_reference_time(session(record["snapshot"]["date"], "daily source day"), record["data_received_at"],
                              record["data_read_at"], record["source_read_at"], datetime.fromisoformat(record["processed_at"]))
    except (KeyError, TypeError, ValueError):
        return False
    return True


def _verify_real_references(source_check, records):
    """Current Data metadata-only recheck of every sealed history/daily reference."""
    if records and not records[0]["seed"]:
        raise ValueError("Real delayed B record chain lacks independent seed")
    history = records[0]["history_entries"] if records else []
    daily = []
    for record in records[1:]:
        daily.append({"day": record["snapshot"]["date"], "raw_source_version": record["source_version"],
                      "published_entry_digest": record["published_entry_digest"], "packet_digest": record["packet_digest"],
                      "received_at": record["data_received_at"], "read_at": record["data_read_at"],
                      "actual_read_at": record["source_read_at"], "source_previous_entry_digest": record["source_previous_entry_digest"],
                      **{field: record[field] for field in ("receipt_digest", "readback_digest", "provenance_digest")}})
    source_check.verify_committed_entries(history, daily)


def _read_b_records(db, binding):
    """Recover committed B records without reading market bodies or rerunning economics."""
    sealed = db.execute("SELECT fingerprint,payload FROM delayed_forward_binding").fetchone()
    if sealed != (digest(binding), canonical_json(binding)):
        raise ValueError("Delayed account mode, source or current authority binding differs")
    previous = digest(binding)
    records = []
    for day, fingerprint, payload in db.execute("SELECT day,fingerprint,payload FROM delayed_forward_days ORDER BY day"):
        record = json.loads(payload)
        if (record["plan"]["day"] != day or record["mode"] != "daily_delayed"
                or not _source_matches(binding, record, records[-1] if records else None)
                or fingerprint != digest([previous, record]) or payload != canonical_json(record)):
            raise ValueError("Delayed daily record or immutable chain differs")
        if records and records[-1]["plan"]["day"] != record["snapshot"]["date"]:
            raise ValueError("Delayed daily ledger is not adjacent; HOLD for exact older-day custody")
        records.append(record)
        previous = fingerprint
    return records, previous


def _delayed_report(record, prior=()):
    """A local Chinese report from a sealed transition; never a delivery receipt."""
    accounts = {}
    seed = prior[0] if prior else record
    for role in _ROLES:
        equity = record["snapshot"]["accounts"][role]["equity"]
        book = record["opening"]["accounts"][role]
        base = seed["snapshot"]["accounts"][role]["equity"]["nav"]
        nav = equity["nav"]
        accounts[role] = {"现金": equity["cash"], "持仓": equity["shares"], "净值": nav,
                          "累计收益率": nav / base - 1 if nav is not None and base else None,
                          "已结算当日手续费": fsum(fill["fee"] for fill in book["fills"]),
                          "已结算当日滑点": fsum(fill["slippage"] for fill in book["fills"]),
                          "累计手续费": fsum(fill["fee"] for day in (*prior, record)
                              for fill in day["opening"]["accounts"][role]["fills"] if not day["seed"]),
                          "估值缺口": equity["valuation_gaps"],
                          "开盘代理成交": book["fills"], "今日待单": record["plan"]["orders"][role]}
    candidate_return = accounts["candidate"]["累计收益率"]
    def relative(role):
        base = accounts[role]["累计收益率"]
        return None if candidate_return is None or base is None else candidate_return - base

    if record["plan"]["status"] == "no_plan":
        signal = "未评估（已错过截止）" if record["plan"]["reason"] == "missed_cutoff" else "未评估（暂停）"
    elif all(order is None for order in record["plan"]["orders"].values()):
        signal = "无新信号"
    else:
        signal = "已有封存待单"

    return {"模式": "日线延迟模拟（未复权开盘代理，非真实开盘时点成交）", "actual_forward": False, "首日指标种子": record["seed"],
            "已结算交易日": None if record["seed"] else record["snapshot"]["date"],
            "今日待单日": record["plan"]["day"], "市场处理时间": record["processed_at"],
            "时钟口径": record.get("clock_basis", "detached_fixture"), "实际处理时间": record.get("owner_processed_at", record["processed_at"]),
            "待单状态": record["plan"]["status"], "异常": record["plan"]["reason"],
            "今日信号": signal,
            "相对月度等权累计收益差": relative("benchmark"), "相对买入持有累计收益差": relative("buy_hold"),
            "候选策略": accounts["candidate"], "月度等权基准": accounts["benchmark"],
            "买入持有基准": accounts["buy_hold"]}


def _stage_b_record(db, binding, record, *, owner_checkpoint, owner_now):
    """Stage one daily result under the owner's already-held account transaction.

    No commit, clock/source authorization, or recovery grant is issued here.
    The owner must recheck the returned finalizer after all Data leases have
    finalized, immediately before its sole actual commit.
    """
    if not db.in_transaction:
        raise ValueError("Delayed daily write requires the existing account write lock")
    owner_checkpoint()
    records, prior = _read_b_records(db, binding)
    day = record["plan"]["day"]
    saved = next((row for row in records if row["plan"]["day"] == day), None)
    if saved is not None:
        if saved != record:
            raise ValueError("Delayed daily attempt differs from committed record")
        return _delayed_report(saved, tuple(row for row in records if row["plan"]["day"] < day)), owner_checkpoint
    if (record["mode"] != "daily_delayed" or not _source_matches(binding, record, records[-1] if records else None)
            or set(record["snapshot"]["accounts"]) != set(_ROLES)
            or bool(record["seed"]) != (not records)
            or (records and records[-1]["plan"]["day"] != record["snapshot"]["date"])):
        raise ValueError("Delayed daily result differs from exact bound account continuation")
    started = datetime.fromisoformat(record["processed_at"])
    if started.utcoffset() is None:
        raise ValueError("Delayed daily calculation requires an aware processing stamp")
    locked = record["plan"]["status"] == "locked"
    last_sample = started

    def final_check():
        nonlocal last_sample
        owner_checkpoint()
        sample = owner_now()
        if not isinstance(sample, datetime) or sample.utcoffset() is None:
            raise ValueError("Delayed daily owner must sample an aware current time")
        now = sample.astimezone(_SH)
        if now < last_sample or now.date().isoformat() != day or (locked and now.time() >= time(9, 10)):
            raise ValueError("Delayed daily final clock crossed cutoff or regressed; no write")
        if not db.in_transaction:
            raise ValueError("Delayed daily owner lost write lock")
        last_sample = now
        return now

    now = final_check()
    record = deepcopy(record)
    if locked:
        record["plan"]["locked_at"] = now.isoformat()
    db.execute("INSERT INTO delayed_forward_days VALUES (?,?,?)",
               (day, digest([prior, record]), canonical_json(record)))
    final_check()
    return _delayed_report(record, records), final_check
