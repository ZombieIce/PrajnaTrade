"""Pending real-forward Data scope, not a provider or economic reader.

The account is resolved from its actual governed ledger. No current provider
can establish lawful real-time custody; never turn invented clocks, digest
strings or historical permissions into a live grant.
"""

from contextlib import contextmanager
from datetime import UTC, datetime

from prajna_core.contracts.schema import digest, sha256_text, text
from prajna_core.data.etf_real_forward_source import (
    REAL_FORWARD_DATA_PURPOSE,
    REAL_FORWARD_WARMUP_PURPOSE,
    RealForwardSourceUnavailable,
    check_real_forward_data_grant,
    check_real_forward_warmup_grant,
    open_verified_real_forward_source_lease,
    real_forward_data_scope,
)
from prajna_core.market.pit import observed_signal_cutoff, session_cutoff


def _account(roots, release_id, candidate_id, receipt_id, account_id):
    try:
        from prajna_core.shadow.pending_forward_account import verified_pending_forward_account
    except ImportError as exc:
        raise ValueError("Real pending forward account verifier is not installed") from exc
    return verified_pending_forward_account(roots, release_id, candidate_id, receipt_id=receipt_id,
                                            account_id=account_id)


def _current_scope(roots, release_id, candidate_id, receipt_id, account_id):
    identity, approval = _account(roots, release_id, candidate_id, receipt_id, account_id)
    binding = real_forward_data_scope(roots, identity, approval, release_id, candidate_id, receipt_id, account_id)
    return binding, approval


def _stamp(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("Expected an aware real forward approval time")
    return stamp


def plan_real_forward_window(scope, approval, source, grant, authorization_id, *, activated_at):
    """Pure first-session plan from a future *verified* activation and calendar.

    No caller-selected date or truncated warmup. Detached values cannot
    activate or open an account; the future producer must check actual
    stored permissions and the authoritative calendar before using the plan.
    """
    check_real_forward_data_grant(scope, approval, source, grant, authorization_id)
    activated = _stamp(activated_at)
    if not max(_stamp(scope["admitted_at"]), _stamp(approval["approved_at"]),
               _stamp(grant["approved_at"])) <= activated <= datetime.now(UTC):
        raise ValueError("Expected activation after approvals at its actual time")
    # Convert the actual instants to the same fixed Shanghai calendar.
    shanghai = observed_signal_cutoff(scope["validation_end"], scope["clock"]).tzinfo
    threshold = max(scope["validation_end"], *(
        stamp.astimezone(shanghai).date().isoformat()
        for stamp in (_stamp(scope["admitted_at"]), _stamp(approval["approved_at"]), activated)
    ))
    calendar = source["calendar"]
    eligible = next((i for i, day in enumerate(calendar) if day > threshold), None)
    if eligible is None or eligible < scope["warmup_sessions"]:
        raise ValueError("Authoritative calendar lacks the immediate full warmup and first forward day")
    day = calendar[eligible]
    cutoff = observed_signal_cutoff(day, scope["clock"])
    if not cutoff < _stamp(grant["expires_at"]):
        raise ValueError("First forward decision falls outside the effective Data permission")
    warmup = calendar[eligible - scope["warmup_sessions"]:eligible]
    return {"first_forward_day": day, "warmup": warmup,
            "overlap_with_validation": [day for day in warmup if day in scope["validation_sessions"]],
            "decision_cutoff": cutoff.isoformat()}


def check_real_forward_warmup(scope, approval, source, grant, authorization_id, *, activated_at,
                              requested_day, historical_source, historical_grant, historical_authorization_id,
                              observations, first_use_at, revoked=False):
    """Check detached historical-input evidence for the exact first day.

    The source and grant arguments represent future *trusted* independent
    records, never a caller-created authorization. This checks shape, scope,
    dates and timing; it neither reads any protected store nor creates
    historical signals, positions, orders, fills or a confirmed activation.
    """
    if revoked:
        raise ValueError("Independent historical warmup authorization revoked")
    plan = plan_real_forward_window(scope, approval, source, grant, authorization_id, activated_at=activated_at)
    if requested_day != plan["first_forward_day"]:
        raise ValueError("Expected exact first authorized forward session")
    if not plan["warmup"]:
        return plan
    check_real_forward_warmup_grant(scope, approval, historical_source, historical_grant, historical_authorization_id)
    if (historical_source["calendar_digest"] != source["calendar_digest"]
            or historical_source["sessions"] != plan["warmup"]):
        raise ValueError("Expected independent lawful source for the exact preceding warmup dates")
    used, approved, expires = (_stamp(first_use_at), _stamp(historical_grant["approved_at"]),
                                _stamp(historical_grant["expires_at"]))
    cutoff = _stamp(plan["decision_cutoff"])
    if not (_stamp(approval["approved_at"]) <= approved <= used <= cutoff
            and _stamp(activated_at) <= used <= datetime.now(UTC) < expires
            <= min(_stamp(approval["expires_at"]), _stamp(historical_source["permission_expires_at"]))
            and used < _stamp(grant["expires_at"])):
        raise ValueError("Historical Data approval or actual first-use timing differs")
    # These are evidence bindings, not economic values. The future provider
    # verifies actual packet/receipt/query records and same decoded value.
    required = {f"{day}/{symbol}/{field}" for day in plan["warmup"]
                for symbol in scope["symbols"] for field in scope["fields"]}
    if not isinstance(observations, dict) or set(observations) != required:
        raise ValueError("Incomplete or excessive historical warmup observations")
    for key, row in observations.items():
        if (not isinstance(row, dict) or set(row) != {"source_version", "fact_digest", "receipt_digest", "query_digest",
                                                    "effective_at", "received_at", "queryable_observed_by"}
                or row["source_version"] != historical_source["source_version"]):
            raise ValueError("Historical warmup evidence source or schema differs")
        for field in ("fact_digest", "receipt_digest", "query_digest"):
            sha256_text(row[field], field)
        effective, received, queried = (_stamp(row[field]) for field in (
            "effective_at", "received_at", "queryable_observed_by"))
        day, _, field = key.split("/", 2)
        local_cutoff = observed_signal_cutoff(day, scope["clock"])
        if (field in {"etf_open", "opening_suspended", "etf_close", "closing_suspended"}
                and effective.astimezone(local_cutoff.tzinfo).date().isoformat() != day):
            raise ValueError("Historical warmup fact belongs to another session")
        # A historical session's effective input cannot be from a future
        # session. Actual acquisition/query may be later: no historical
        # decision is run. It must be timely for the first live decision.
        if not (effective <= local_cutoff and effective <= received <= queried <= min(used, cutoff)):
            raise ValueError("Historical warmup receipt/readback missing or late")
    return plan


def inspect_pending_real_forward_data(roots, release_id, candidate_id, *, receipt_id, account_id):
    """Metadata only: show exactly what still needs separately authorized Data."""
    scope, _ = _current_scope(roots, release_id, candidate_id, receipt_id, account_id)
    return {
        "status": "hold", "reason": "lawful_real_forward_source_not_verified",
        "scope": scope, "scope_digest": digest(scope),
        "data_authorized": False, "actual_forward": False, "schedule_enabled": False,
    }


def _recorded_grant_lease(roots, release_id, candidate_id, receipt_id, account_id, authorization_id, purpose):
    try:
        from prajna_core.shadow.pending_forward_data_grants import (
            open_pending_forward_data_grant_lease,
        )
    except ImportError as exc:
        raise ValueError("Real forward Data HOLD: independent stored Data grant reader not installed") from exc
    return open_pending_forward_data_grant_lease(roots, release_id, candidate_id, receipt_id=receipt_id,
                                                 account_id=account_id, data_authorization_id=authorization_id,
                                                 purpose=purpose)


@contextmanager
def _verified_data_reference(roots, release_id, candidate_id, receipt_id, account_id, authorization_id, purpose):
    """R/original Data -> independent source -> account recheck, no recursive R lease."""
    text(authorization_id, "independent Data authorization ID")
    if purpose not in (REAL_FORWARD_DATA_PURPOSE, REAL_FORWARD_WARMUP_PURPOSE):
        raise ValueError("Expected distinct independent Data purpose")
    initial = _current_scope(roots, release_id, candidate_id, receipt_id, account_id)
    with _recorded_grant_lease(roots, release_id, candidate_id, receipt_id, account_id, authorization_id, purpose) as (
            identity, approval, stored_scope, stored_source, grant, account_checkpoint):
        # Initial account snapshot is not held across acquisition of a source
        # lock. A's current R/old Data lease is held; recheck account under it.
        if (stored_scope, approval) != initial:
            raise ValueError("Stored Data grant differs from the current exact real account")
        with open_verified_real_forward_source_lease(roots, identity, approval, purpose=purpose,
                                                     source_reference_digest=grant["source_reference_digest"]) as (
                scope, source, checkpoint):
            verify = (check_real_forward_data_grant if purpose == REAL_FORWARD_DATA_PURPOSE
                      else check_real_forward_warmup_grant)

            def current():
                checkpoint()
                account_checkpoint()
                if (scope, source) != (stored_scope, stored_source):
                    raise ValueError("Current lawful Data source differs from its stored independent grant")
                verify(scope, approval, source, grant, authorization_id)
                checkpoint()

            current()
            yield scope, source, grant, checkpoint
            current()


def read_pending_real_forward_data(roots, release_id, candidate_id, *, receipt_id, account_id, data_authorization_id,
                                  purpose=REAL_FORWARD_DATA_PURPOSE):
    """Read the independently recorded Data reference only, never a market-value payload."""
    with _verified_data_reference(roots, release_id, candidate_id, receipt_id, account_id, data_authorization_id,
                                  purpose) as (scope, source, grant, _):
        return {
            "status": "verified_data_reference", "scope": scope, "scope_digest": digest(scope),
            "source_reference_digest": digest(source), "data_authorization_id": grant["data_authorization_id"],
            "data_authorized": True, "market_payload_read": False, "actual_forward": False, "schedule_enabled": False,
        }


def _required_fields(scope):
    return sorted(f"{symbol}/{field}" for symbol in scope["symbols"] for field in scope["fields"])


def _daily_status(scope, reason, chinese, *, missing_fields, late_fields=(), day=None,
                  last_valid_session=None, authorized=False):
    """Chinese Data readiness only: no account, trade, performance or job writes."""
    return {
        "status": "hold", "reason": reason, "reason_zh": chinese,
        "scope": scope, "scope_digest": digest(scope), "session": day,
        "missing_fields": sorted(missing_fields), "late_fields": sorted(late_fields),
        # A verified data day is not an economic/traded session.
        "last_valid_session": last_valid_session, "last_valid_economic_session": None,
        "data_authorized": authorized, "actual_forward": False, "schedule_enabled": False,
    }


def check_real_forward_day_evidence(scope, source, day, observations, *, checked_at, last_valid_session=None):
    """Pure timing/coverage result for future trusted provider observations.

    All inputs are detached only. Public daily check obtains these from the
    live source lease, never caller evidence or a caller clock. The adapter
    must have verified actual packet/receipt/readback and matching fact value.
    An input result cannot activate or advance any economic account.
    """
    cutoff = observed_signal_cutoff(day, scope["clock"])
    opening = session_cutoff(day, opening=True)
    required = set(_required_fields(scope))
    if not isinstance(checked_at, datetime) or checked_at.utcoffset() is None or day not in source["calendar"]:
        raise ValueError("Daily check must use the exact authorized trading calendar and actual clock")
    now = checked_at.astimezone(cutoff.tzinfo)
    if last_valid_session is not None and (last_valid_session not in source["calendar"] or last_valid_session >= day):
        raise ValueError("Invalid prior verified input-day reference")
    # Previous day may be inspected on recovery, never made into a new decision.
    if now.date() > cutoff.date():
        return _daily_status(scope, "recovery_only", "仅检查前日恢复，不补造前向决策",
                             missing_fields=required, day=day, last_valid_session=last_valid_session, authorized=True)
    if now.date() < cutoff.date():
        return _daily_status(scope, "not_due", "尚未到授权观察日",
                             missing_fields=required, day=day, last_valid_session=last_valid_session, authorized=True)
    if not isinstance(observations, dict) or not set(observations) <= required:
        raise ValueError("Unexpected real forward observation field")
    missing, late = required - set(observations), set()
    for key, row in observations.items():
        if (not isinstance(row, dict) or set(row) != {"source_version", "fact_digest", "receipt_digest", "query_digest",
                                                    "effective_at", "received_at", "queryable_observed_by"}
                or row["source_version"] != source["source_version"]):
            raise ValueError("Real forward observation reference differs from authorized source")
        if any(row[field] is None for field in ("fact_digest", "receipt_digest", "query_digest",
                                                "effective_at", "received_at", "queryable_observed_by")):
            missing.add(key)
            continue
        for field in ("fact_digest", "receipt_digest", "query_digest"):
            sha256_text(row[field], field)
        effective, received, queried = (_stamp(row[field]) for field in (
            "effective_at", "received_at", "queryable_observed_by"))
        field = key.split("/", 1)[1]
        deadline = opening if field in {"etf_open", "opening_suspended"} else cutoff
        if (field in {"etf_open", "opening_suspended", "etf_close", "closing_suspended"}
                and effective.astimezone(cutoff.tzinfo).date() != cutoff.date()):
            raise ValueError("Real forward observation belongs to another session")
        if (field in {"etf_close", "closing_suspended"}
                and effective < cutoff.replace(hour=15, minute=0, second=0, microsecond=0)):
            raise ValueError("Real forward final close/status cannot be an earlier intraday observation")
        if not effective <= received <= queried <= now:
            raise ValueError("Real forward actual receipt/readback chronology differs")
        if queried > deadline:
            late.add(key)
    pending = missing | late
    if pending:
        opening_missing = any(key.split("/", 1)[1] in {"etf_open", "opening_suspended"} for key in pending)
        if opening_missing:
            reason, chinese = ("opening_cutoff_missed", "开盘09:30收到或可查证据缺失/迟到，不补造开盘成交"
                               ) if now >= opening else ("awaiting_opening", "等待开盘09:30证据")
        else:
            reason, chinese = ("decision_cutoff_missed", "收盘15:31收到或可查证据缺失/迟到，不补造决策"
                               ) if now >= cutoff else ("awaiting_decision", "等待15:31完整决策证据")
        return _daily_status(scope, reason, chinese, missing_fields=missing, late_fields=late, day=day,
                             last_valid_session=last_valid_session, authorized=True)
    if now < cutoff:
        return _daily_status(scope, "awaiting_decision", "等待15:31独立决策截止核验", missing_fields=(), day=day,
                             last_valid_session=last_valid_session, authorized=True)
    return _daily_status(scope, "timing_ready_not_activated", "本日输入证据齐备，账户仍未启用",
                         missing_fields=(), day=day, last_valid_session=day, authorized=True)


def check_pending_real_forward_data(roots, release_id, candidate_id, *, receipt_id, account_id, data_authorization_id=None):
    """Independent daily check with no scheduling, invented source or economic state."""
    scope, _ = _current_scope(roots, release_id, candidate_id, receipt_id, account_id)
    required = _required_fields(scope)
    if data_authorization_id is None:
        return _daily_status(scope, "independent_data_grant_missing", "等待独立前向数据授权",
                             missing_fields=required)
    try:
        with _verified_data_reference(roots, release_id, candidate_id, receipt_id, account_id,
                                      data_authorization_id, REAL_FORWARD_DATA_PURPOSE) as (
                checked, source, _, checkpoint):
            if checked != scope:
                raise ValueError("Real forward check account scope changed")
            now = datetime.now(UTC)
            day = now.astimezone(observed_signal_cutoff(scope["validation_end"], scope["clock"]).tzinfo).date().isoformat()
            if day not in source["calendar"]:
                return _daily_status(scope, "not_due", "今日不在获准观察日历内", missing_fields=required, day=day,
                                     authorized=True)
            # Actual source reader is not implemented. A future trusted
            # adapter supplies immutable source observation evidence under
            # this same lease, never caller field/timestamp parameters.
            try:
                observations, last_valid = checkpoint.day_observations(day)
            except RealForwardSourceUnavailable:
                return _daily_status(scope, "observations_unverified", "无已核验的真实收件及本机可查证据",
                                     missing_fields=required, day=day, authorized=True)
            return check_real_forward_day_evidence(scope, source, day, observations, checked_at=datetime.now(UTC),
                                                   last_valid_session=last_valid)
    except RealForwardSourceUnavailable:
        return _daily_status(scope, "lawful_source_unverified", "等待合法且可核验的真实数据来源",
                             missing_fields=required)
    except ValueError:
        return _daily_status(scope, "data_grant_unavailable", "数据授权缺失、撤销、过期或账户/来源不匹配",
                             missing_fields=required)


def read_pending_real_forward_day(roots, release_id, candidate_id, *, receipt_id, account_id,
                                  data_authorization_id, historical_authorization_id, day):
    """Read one day and its independent immediate warmup; never activate or commit.

    Both references are checked before reading either payload. Each source is
    read under its original A/Data/account custody, then both references are
    checked again before delivery. Sequential read snapshots are not atomic
    authority for future trading or account persistence.
    """
    from prajna_core.contracts.schema import session
    from prajna_core.data.etf_forward_day_availability import ForwardDayAvailability, checked_facts

    session(day, "forward availability day")

    def hold(reason, chinese, **details):
        return ForwardDayAvailability(day, "hold", reason, chinese, **details)

    if data_authorization_id is None or historical_authorization_id is None:
        return hold("independent_data_grant_missing", "等待独立前向和历史预热数据授权")

    @contextmanager
    def reference(purpose, identifier):
        with _verified_data_reference(roots, release_id, candidate_id, receipt_id, account_id, identifier,
                                      purpose) as (scope, source, grant, checkpoint):
            yield scope, source, grant, checkpoint

    def snapshot(purpose, identifier):
        with reference(purpose, identifier) as (scope, source, grant, _):
            return scope, source, grant

    stage = "authorization"
    try:
        forward = snapshot(REAL_FORWARD_DATA_PURPOSE, data_authorization_id)
        history = snapshot(REAL_FORWARD_WARMUP_PURPOSE, historical_authorization_id)
        stage = "calendar"
        scope, source, grant = forward
        calendar = tuple(source["calendar"])
        if (history[0] != scope or history[1]["calendar_digest"] != source["calendar_digest"]
                or day not in calendar or day <= scope["validation_end"]):
            raise ValueError("Day or historical source differs from the authorized account calendar")
        index = calendar.index(day)
        count = scope["warmup_sessions"]
        if index < count or tuple(history[1]["sessions"]) != calendar[index-count:index]:
            raise ValueError("Independent warmup does not cover the exact immediate preceding dates")
        warmup_days = calendar[index-count:index]
        cutoff = observed_signal_cutoff(day, scope["clock"])
        now = datetime.now(UTC)
        local_day = now.astimezone(cutoff.tzinfo).date().isoformat()
        details = dict(scope_digest=digest(scope), calendar_digest=source["calendar_digest"], calendar=calendar,
                       data_authorization_id=grant["data_authorization_id"],
                       historical_authorization_id=history[2]["data_authorization_id"],
                       source_version=source["source_version"], historical_source_version=history[1]["source_version"])
        if local_day != day:
            return hold("recovery_only" if local_day > day else "not_due", "非当日观察，不追补或提前决策", **details)
        stage = "historical"
        with reference(REAL_FORWARD_WARMUP_PURPOSE, historical_authorization_id) as (s, src, g, checkpoint):
            if (s, src, g) != history:
                raise ValueError("Historical Data grant changed before payload")
            raw_history = checkpoint.market_facts(warmup_days) if warmup_days else {}
            historical, missing_history, late_history = checked_facts(
                s, src, warmup_days, raw_history, calendar=calendar, checked_at=datetime.now(UTC),
                historical=True, use_day=day)
        stage = "forward"
        with reference(REAL_FORWARD_DATA_PURPOSE, data_authorization_id) as (s, src, g, checkpoint):
            if (s, src, g) != forward:
                raise ValueError("Forward Data grant changed before payload")
            raw_today = checkpoint.market_facts((day,))
            today, missing, late = checked_facts(s, src, (day,), raw_today, calendar=calendar,
                                                  checked_at=datetime.now(UTC), use_day=day)
        stage = "authorization"
        if (snapshot(REAL_FORWARD_WARMUP_PURPOSE, historical_authorization_id) != history
                or snapshot(REAL_FORWARD_DATA_PURPOSE, data_authorization_id) != forward):
            raise ValueError("Independent Data grant changed during day read")
        if datetime.now(UTC).astimezone(cutoff.tzinfo).date().isoformat() != day:
            return hold("recovery_only", "观察已跨日，只可恢复检查，不追补决策", **details)
        missing |= missing_history
        late |= late_history
        ready_history = not (missing_history or late_history)
        opening_fields = {"etf_open", "opening_suspended", "share_event_coverage"}
        opening_ready = ready_history and not any(key.startswith(day + "/") and key.split("/")[-1] in opening_fields
                                                  for key in missing | late)
        decision_ready = ready_history and not (missing or late) and datetime.now(UTC) >= cutoff
        # Opening facts are independently timely. A late/missing close may
        # never create a decision, but does not rewrite opening evidence.
        reason = "timing_ready_not_activated" if decision_ready else (
            "required_input_late" if late else "required_input_missing" if missing else "awaiting_decision")
        chinese = "本日输入齐备，账户仍未启用" if decision_ready else "必需输入缺失、迟到或等待15:31，不补造决策"
        return ForwardDayAvailability(
            day, "ready" if decision_ready else "hold", reason, chinese, **details,
            missing_fields=tuple(sorted(missing)), late_fields=tuple(sorted(late)),
            opening=tuple(f for k, f in sorted(today.items()) if f.field in opening_fields) if opening_ready else (),
            closing=tuple(f for k, f in sorted(today.items()) if f.field not in {"etf_open", "opening_suspended"}) if decision_ready else (),
            warmup=tuple(f for _, f in sorted(historical.items())) if ready_history else (),
            opening_ready=opening_ready, decision_ready=decision_ready,
        )
    except RealForwardSourceUnavailable:
        return hold("lawful_source_unverified", "等待合法来源与实际收件、本机可查证据")
    except (ValueError, TypeError, KeyError, OSError):
        reasons = {
            "authorization": ("data_grant_unavailable", "数据授权缺失、撤销、过期或账户/来源不匹配"),
            "calendar": ("calendar_or_warmup_mismatch", "日期或独立预热交易日历范围不匹配"),
            "historical": ("historical_fact_or_source_conflict", "历史预热事实矛盾或来源失效"),
            "forward": ("forward_fact_or_source_conflict", "当日事实矛盾或来源失效"),
        }
        return hold(*reasons[stage])


def _verified_phase_account_state(roots, scope, source, grant, phase):
    """Read only the actual current B1 state under existing A/source custody."""
    from prajna_core.shadow.real_forward_phase import verified_real_phase_state_in_custody

    return verified_real_phase_state_in_custody(roots, scope, source, grant, phase)


def read_pending_real_forward_phase(roots, release_id, candidate_id, *, receipt_id, account_id,
                                    data_authorization_id, day, phase, historical_authorization_id=None):
    """A current stored account phase determines the day; caller day only asserts it.

    Opening reads no warmup/closing body. Closing requires the immutable same-day
    opening and fixed activation history grant. Rolling inputs use only the
    original historical tail and already committed immutable forward facts.
    Neither sequential read snapshots nor typed output grant economic commit.
    """
    from copy import deepcopy

    from prajna_core.contracts.schema import session
    from prajna_core.data.etf_forward_day_availability import (
        ForwardPhaseAvailability,
        checked_facts,
        phase_fields,
    )
    from prajna_core.data.etf_forward_phase_state import (
        ForwardArchiveUnavailable,
        ForwardPhaseStateUnavailable,
        checked_phase_state,
    )
    from prajna_core.shadow.real_forward_phase import verified_real_committed_facts_in_custody

    session(day, "asserted forward phase day")
    fields = phase_fields(phase)
    closing = phase == "closing"

    def hold(reason, chinese, **details):
        return ForwardPhaseAvailability(day, phase, "hold", reason, chinese, **details)

    if data_authorization_id is None or closing and historical_authorization_id is None:
        return hold("independent_data_grant_missing", "等待该阶段独立数据授权")
    if not closing and historical_authorization_id is not None:
        raise ValueError("Opening availability does not consume historical warmup authorization")

    @contextmanager
    def reference(purpose, identifier):
        with _verified_data_reference(roots, release_id, candidate_id, receipt_id, account_id, identifier,
                                      purpose) as verified:
            yield verified

    stage = "authorization"
    try:
        initial_scope, approval = _current_scope(roots, release_id, candidate_id, receipt_id, account_id)
        with reference(REAL_FORWARD_DATA_PURPOSE, data_authorization_id) as (scope, source, grant, _):
            if scope != initial_scope:
                raise ValueError("Current exact account changed before phase check")
            forward = (scope, source, grant)
            stage = "state"
            state = deepcopy(_verified_phase_account_state(roots, scope, source, grant, phase))
            target, history_tail, committed = checked_phase_state(state, scope, approval, source, grant, phase,
                                                                  now=datetime.now(UTC))
            if day != target:
                raise ValueError("Asserted day differs from next exact committed account session")
        calendar = tuple(source["calendar"])
        if not set(fields) <= set(scope["fields"]):
            raise ValueError("Phase fields outside exact authorized scope")
        details = dict(scope_digest=digest(scope), calendar_digest=source["calendar_digest"], calendar=calendar,
                       data_authorization_id=grant["data_authorization_id"], source_version=source["source_version"],
                       activation_digest=state["activation_digest"], last_complete_digest=state["last_complete_digest"],
                       opening_digest=state["opening"]["digest"] if state["opening"] else None)

        def current_state(s, src, g):
            if s != scope or _verified_phase_account_state(roots, s, src, g, phase) != state:
                raise ValueError("Current immutable account activation/phase head changed")
            if checked_phase_state(state, scope, approval, source, grant, phase, now=datetime.now(UTC))[0] != day:
                raise ValueError("Current authorized account day changed")

        cutoff = observed_signal_cutoff(day, scope["clock"]) if closing else session_cutoff(day, opening=True)
        now = datetime.now(UTC)
        local_day = now.astimezone(cutoff.tzinfo).date().isoformat()
        if local_day != day:
            return hold("recovery_only" if local_day > day else "not_due", "非当日观察，不追补或提前决策", **details)
        if now < cutoff:
            return hold("awaiting_decision" if closing else "awaiting_opening", "等待该阶段原有截止时点", **details)
        historical, missing, late = {}, set(), set()
        if closing:
            stage = "historical_authorization"
            if historical_authorization_id != state["history_authorization_id"]:
                raise ValueError("Closing may not move or replace the activation's original historical grant")
            with reference(REAL_FORWARD_WARMUP_PURPOSE, historical_authorization_id) as (s, src, g, checkpoint):
                if (src["calendar_digest"] != source["calendar_digest"] or digest(src) != state["history_source_digest"]
                        or digest(g) != state["history_grant_digest"] or src["sessions"] != state["initial_warmup"]
                        or _stamp(g["approved_at"]) > _stamp(state["activated_at"])):
                    raise ValueError("Historical authority differs from fixed activation reference")
                history = (s, src, g)
                details.update(historical_authorization_id=g["data_authorization_id"],
                               historical_source_version=src["source_version"])
                stage = "state"
                current_state(s, src, g)
                stage = "historical_source"
                raw_history = checkpoint.warmup_tail_facts(history_tail) if history_tail else {}
                stage = "historical_facts"
                historical, missing, late = checked_facts(s, src, history_tail, raw_history, calendar=calendar,
                                                          checked_at=datetime.now(UTC), historical=True, use_day=day)
                stage = "state"
                current_state(s, src, g)
                stage = "historical_source"
        stage = "forward_source"
        with reference(REAL_FORWARD_DATA_PURPOSE, data_authorization_id) as (s, src, g, checkpoint):
            if (s, src, g) != forward:
                raise ValueError("Forward Data grant changed before phase payload")
            stage = "state"
            current_state(s, src, g)
            if closing:
                for archived in committed:
                    stage = "committed_archive"
                    checkpoint()
                    raw_past = verified_real_committed_facts_in_custody(
                        roots, s, src, g, archived["day"], archived["facts_digest"])
                    if digest(raw_past) != archived["facts_digest"]:
                        raise ForwardArchiveUnavailable("Committed B1 archive differs from its exact head")
                    checkpoint()
                    past, absent, delayed = checked_facts(s, src, (archived["day"],), raw_past, calendar=calendar,
                                                            checked_at=datetime.now(UTC), use_day=day)
                    if set(historical).intersection(past):
                        raise ValueError("Historical source cannot overwrite previously committed forward facts")
                    historical.update(past)
                    missing |= absent
                    late |= delayed
                    stage = "state"
                    current_state(s, src, g)
            stage = "forward_source"
            raw = checkpoint.phase_facts(day, phase)
            stage = "phase_facts"
            facts, absent, delayed = checked_facts(s, src, (day,), raw, calendar=calendar, checked_at=datetime.now(UTC),
                                                     use_day=day, phase=phase)
            stage = "state"
            current_state(s, src, g)
            stage = "forward_source"
        if closing:
            stage = "historical_authorization"
            with reference(REAL_FORWARD_WARMUP_PURPOSE, historical_authorization_id) as (s, src, g, _):
                if (s, src, g) != history:
                    raise ValueError("Historical grant changed during phase read")
                stage = "state"
                current_state(s, src, g)
        stage = "authorization"
        with reference(REAL_FORWARD_DATA_PURPOSE, data_authorization_id) as (s, src, g, _):
            if (s, src, g) != forward:
                raise ValueError("Forward grant changed during phase read")
            stage = "state"
            current_state(s, src, g)
        if datetime.now(UTC).astimezone(cutoff.tzinfo).date().isoformat() != day:
            return hold("recovery_only", "观察已跨日，只可恢复检查，不追补决策", **details)
        missing |= absent
        late |= delayed
        if missing or late:
            return hold("required_input_late" if late else "required_input_missing", "该阶段缺证或迟到，不补造经济记录",
                        missing_fields=tuple(sorted(missing)), late_fields=tuple(sorted(late)), **details)
        return ForwardPhaseAvailability(day, phase, "ready", "verified_phase_inputs", "该阶段输入齐备，不授予经济提交权",
                                        **details, ready=True, facts=tuple(f for _, f in sorted(facts.items())),
                                        warmup=tuple(f for _, f in sorted(historical.items())))
    except ForwardPhaseStateUnavailable:
        return hold("activation_or_phase_state_unavailable", "等待已核验的激活与经济阶段状态")
    except ForwardArchiveUnavailable:
        return hold("committed_forward_archive_unavailable", "缺少已提交且获权的前向历史档案引用")
    except RealForwardSourceUnavailable:
        return hold("committed_forward_archive_unavailable" if stage == "committed_archive" else "lawful_source_unverified",
                    "等待已提交前向历史档案" if stage == "committed_archive" else "等待合法来源与实际收件、本机可查证据")
    except (ValueError, TypeError, KeyError, OSError, ArithmeticError):
        reasons = {
            "authorization": ("data_grant_unavailable", "数据授权缺失、撤销、过期或账户/来源不匹配"),
            "state": ("phase_state_mismatch", "账户激活、目标日期、阶段或前态不匹配/已变化"),
            "historical_authorization": ("historical_grant_mismatch", "历史预热授权缺失或不符原激活绑定"),
            "historical_source": ("historical_source_unavailable", "历史预热来源失效"),
            "historical_facts": ("historical_fact_conflict", "历史预热输入矛盾或无效"),
            "committed_archive": ("committed_forward_archive_unavailable", "已提交前向档案缺失或不匹配"),
            "forward_source": ("forward_source_unavailable", "当日来源或当前授权失效"),
            "phase_facts": ("phase_fact_conflict", "该阶段事实矛盾或无效"),
        }
        return hold(*reasons[stage])
