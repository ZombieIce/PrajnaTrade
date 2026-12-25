"""Pure shape/current-time checks shared by the synthetic phase reader and ledger."""

import os
from datetime import UTC, datetime

from prajna_core.contracts.schema import digest, sha256_text, text
from prajna_core.market.pit import observed_signal_cutoff, session_cutoff
from prajna_core.workspace.setup import owner_workspace_reference

from .named_daily import project_accounts


def check_phase_account_approval(approval):
    if approval.get("purpose") != "synthetic_forward_drill_account_only":
        raise ValueError("Expected independent synthetic forward drill account approval")
    approved, expiry = datetime.fromisoformat(approval["approved_at"]), datetime.fromisoformat(approval["expires_at"])
    if approved.utcoffset() is None or expiry.utcoffset() is None or not approved <= datetime.now(UTC) < expiry:
        raise ValueError("Synthetic phase account approval expired or invalid")
    text(approval["id"], "synthetic account approval ID")
    text(approval["approved_by"], "synthetic account approver")


OPENING_PURPOSE = "synthetic_forward_opening_only"
HISTORY_PURPOSE = "synthetic_forward_historical_warmup_only"
CLOSING_PURPOSE = "synthetic_forward_closing_only"
PHASE_PURPOSES = (HISTORY_PURPOSE, OPENING_PURPOSE, CLOSING_PURPOSE)
GRANT_SCOPE = "named_synthetic_forward_phase_data_grant_v1"
ACTIVATION_SCOPE = "named_synthetic_forward_drill_activation_v1"
ACTIVATION_PURPOSE = "synthetic_forward_drill_activation_only"


def check_phase_purpose(purpose):
    if purpose not in PHASE_PURPOSES:
        raise ValueError("Expected an independent synthetic phase Data purpose")


def _active_interval(record, approval):
    approved = datetime.fromisoformat(record["approved_at"])
    expiry = datetime.fromisoformat(record["expires_at"])
    account_approved = datetime.fromisoformat(approval["approved_at"])
    account_expiry = datetime.fromisoformat(approval["expires_at"])
    if (any(value.utcoffset() is None for value in (approved, expiry, account_approved, account_expiry))
            or not account_approved <= approved <= datetime.now(UTC) < expiry <= account_expiry):
        raise ValueError("Synthetic phase independent approval is unavailable or expired")
    text(record["approved_by"], "synthetic phase approver")
    return approved, expiry


def check_phase_grant(roots, identity, approval, purpose, record):
    check_phase_purpose(purpose)
    if set(record) != {"grant", "source"}:
        raise ValueError("Expected an immutable independent synthetic source and grant")
    grant, source = record["grant"], record["source"]
    if set(grant) != {"scope", "purpose", "data_kind", "actual_forward", "data_authorization_id", "account_identity_digest",
                      "account_approval_digest", "source_digest", "source_reference_digest", "confirmation_id", "approved_by", "approved_at", "expires_at"}:
        raise ValueError("Unexpected synthetic phase grant fields")
    if grant["actual_forward"] is not False or source.get("actual_forward") is not False:
        raise ValueError("Synthetic grant cannot claim actual forward authority")
    if (grant.get("scope"), grant.get("purpose"), grant.get("data_kind"), grant.get("actual_forward")) != (
            GRANT_SCOPE, purpose, "synthetic", False):
        raise ValueError("Synthetic phase grant purpose differs")
    if (grant.get("account_identity_digest") != digest(identity) or grant.get("account_approval_digest") != digest(approval)
            or grant.get("source_reference_digest") != digest(source) or grant.get("source_digest") != source.get("source_digest")
            or source.get("purpose") != purpose or source.get("data_kind") != "synthetic"):
        raise ValueError("Synthetic phase grant/source binding differs")
    expected_source = {"scope": "named_synthetic_phase_source_reference_v1", "purpose": purpose, "data_kind": "synthetic",
                       "mode": "forward_drill", "actual_forward": False, "account_approval_id": approval["id"],
                       "account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
                       "workspace_ref": owner_workspace_reference(roots), "owner_uid": os.geteuid(),
                       **{k: identity[k] for k in ("account_id", "release_id", "candidate_digest", "validation_receipt_id", "warmup_sessions")}}
    if any(source.get(key) != value for key, value in expected_source.items()):
        raise ValueError("Synthetic phase source owner or release/account binding differs")
    expected_fields = {OPENING_PURPOSE: ["etf_open", "opening_suspended", "share_event_coverage"],
                       HISTORY_PURPOSE: ["etf_close", "etf_open", "suspended"],
                       CLOSING_PURPOSE: ["etf_close", "previous_close", "closing_suspended", "share_event_coverage"]}[purpose]
    calendar = source["calendar"]
    if (source.get("fields") != expected_fields or source.get("symbols") != sorted(identity["account_roles"]["candidate"]["members"])
            or not calendar or calendar != sorted(set(calendar)) or source.get("calendar_digest") != digest(calendar)):
        raise ValueError("Synthetic phase source calendar or field scope differs")
    covered = source.get("covered_dates")
    if not isinstance(covered, list) or covered != sorted(set(covered)) or not set(covered) <= set(calendar):
        raise ValueError("Synthetic phase source covered dates differ")
    text(grant["data_authorization_id"], "synthetic phase Data authorization")
    text(grant["confirmation_id"], "single synthetic phase Data confirmation")
    _active_interval(grant, approval)
    return grant, source


def check_phase_grant_group(roots, identity, approval, records):
    if set(records) != set(PHASE_PURPOSES):
        raise ValueError("All three independent synthetic Data purposes are required")
    checked = {purpose: check_phase_grant(roots, identity, approval, purpose, records[purpose])
               for purpose in PHASE_PURPOSES}
    grants, sources = zip(*checked.values(), strict=True)
    if (len({g["confirmation_id"] for g in grants}) != 1
            or len({g["approved_by"] for g in grants}) != 1 or len({g["approved_at"] for g in grants}) != 1
            or len({g["data_authorization_id"] for g in grants}) != len(PHASE_PURPOSES)
            or len({r["source_digest"] for r in sources}) != len(PHASE_PURPOSES)
            or any(r["calendar"] != sources[0]["calendar"] for r in sources)):
        raise ValueError("Synthetic Data purposes must share one confirmation and calendar but keep distinct sources and IDs")
    return checked


def check_synthetic_phase_state(roots, identity, approval, current, *, allow_missed=False):
    """Validate current committed state, not caller-provided time, orders or facts."""
    check_phase_account_approval(approval)
    if (current["approval"] != approval or current["paused"] or current["revoked"] or (current["missed"] and not allow_missed)
            or current["timing_count"] or (current["grant"] is not None and not current["dates"])):
        raise ValueError("Synthetic phase account authority unavailable")
    if set(current["phase_grants"]) != set(PHASE_PURPOSES) or current["phase_revocations"]:
        raise ValueError("Synthetic phase independent Data grants unavailable")
    grants = check_phase_grant_group(roots, identity, approval, current["phase_grants"])
    terminal = None
    if current["missed"]:
        terminal = current["attempts"][-1]
        current = {**current, "attempts": current["attempts"][:-1]}
    activation = current["activation"]
    if activation is None:
        raise ValueError("Synthetic phase account has not been explicitly activated")
    if activation.get("actual_forward") is not False:
        raise ValueError("Synthetic activation cannot claim actual forward")
    if (activation.get("scope"), activation.get("purpose"), activation.get("data_kind"), activation.get("mode"),
            activation.get("actual_forward")) != (ACTIVATION_SCOPE, ACTIVATION_PURPOSE, "synthetic", "forward_drill", False):
        raise ValueError("Invalid independent synthetic phase activation")
    if (activation.get("account_identity_digest") != digest(identity) or activation.get("account_approval_digest") != digest(approval)
            or activation.get("forward_grant_digest") != digest(grants[OPENING_PURPOSE][0])
            or activation.get("historical_grant_digest") != digest(grants[HISTORY_PURPOSE][0])
            or activation.get("closing_grant_digest") != digest(grants[CLOSING_PURPOSE][0])
            or activation.get("closing_source_reference_digest") != digest(grants[CLOSING_PURPOSE][1])
            or {item[0]["confirmation_id"] for item in grants.values()} != {activation.get("confirmation_id")}
            or activation.get("forward_source_reference_digest") != digest(grants[OPENING_PURPOSE][1])
            or activation.get("historical_source_reference_digest") != digest(grants[HISTORY_PURPOSE][1])):
        raise ValueError("Synthetic activation no longer binds all exact source grants")
    if any(activation.get(k) != identity[k] for k in ("release_id", "candidate_digest", "validation_receipt_id", "account_id")):
        raise ValueError("Synthetic activation release/account binding differs")
    text(activation["activation_id"], "explicit synthetic activation approval ID")
    approved, expiry = _active_interval(activation, approval)
    if (len({item[0]["data_authorization_id"] for item in grants.values()}) != len(PHASE_PURPOSES)
            or any(approved < datetime.fromisoformat(item[0]["approved_at"]) for item in grants.values())):
        raise ValueError("Synthetic activation must follow three distinct purpose approvals")
    if any(expiry > datetime.fromisoformat(item[0]["expires_at"]) for item in grants.values()):
        raise ValueError("Synthetic activation exceeds independent Data approval")
    calendar = grants[OPENING_PURPOSE][1]["calendar"]
    if (activation.get("calendar_digest") != digest(calendar)
            or any(calendar != item[1]["calendar"] for item in grants.values())
            or len({item[1]["source_digest"] for item in grants.values()}) != len(PHASE_PURPOSES)):
        raise ValueError("Synthetic activation calendar or independent source scope differs")
    first = activation["first_forward_day"]
    count = identity["warmup_sessions"]
    index = calendar.index(first)
    if (index < count or activation["initial_warmup"] != calendar[:count]
            or not identity["validation_scoring_sessions"] or identity["validation_scoring_sessions"][-1] >= calendar[0]
            or grants[HISTORY_PURPOSE][1]["covered_dates"] != calendar[:index]
            or not set(calendar[index:]) <= set(grants[OPENING_PURPOSE][1]["covered_dates"])
            or not set(calendar[index:]) <= set(grants[CLOSING_PURPOSE][1]["covered_dates"])):
        raise ValueError("Synthetic activation warmup or initial phase day differs")
    dates = current["dates"]
    if list(dates) != calendar[count:count + len(dates)] or len(dates) < index-count:
        raise ValueError("Synthetic account complete dates differ from the consecutive calendar")
    legacy_count = index - count
    prefix_attempts = current["attempts"][:legacy_count]
    head = digest(identity)
    for row in prefix_attempts:
        head = digest([head, row["session"]])
    if head != activation["prior_head"]:
        raise ValueError("Synthetic activation differs from original complete prefix")
    prior = prefix_attempts[-1]["session"]["snapshot"] if prefix_attempts else None
    orders = {role: account["signal"] for role, account in prior["accounts"].items()} if prior else None
    if (activation.get("prior_orders_digest") != (digest(orders) if prior else None)
            or activation.get("prior_source_digest") != (current["grant"]["source_digest"] if prior else None)):
        raise ValueError("Synthetic activation does not bind the exact prior complete orders and source")
    completed = dates[legacy_count:]
    target_index = count + len(dates)
    if len(completed) > 2:
        raise ValueError("Only two consecutive synthetic phase days are currently authorized")
    target = calendar[target_index] if len(completed) < 2 and target_index < len(calendar) else None
    if (set(current["closings"]) != set(completed)
            or set(current["openings"]) - (set(completed) | ({target} if target else set()))
            or set(completed) - set(current["openings"])):
        raise ValueError("Synthetic phase records do not form consecutive completed days")
    last_closing = last_opening = history_archive = valuation_archive = None
    for offset, day in enumerate(completed):
        opening, closing = current["openings"][day], current["closings"][day]
        attempt = current["attempts"][legacy_count + offset]
        session = attempt["session"]
        complete_head = digest([head, session])
        if (attempt != closing.get("attempt") or attempt.get("date") != day or attempt.get("status") != "committed"
                or session.get("date") != day):
            raise ValueError("Synthetic closing differs from its immutable complete day chain")
        prefix = {**current, "dates": dates[:legacy_count+offset], "head": head,
                  "attempts": current["attempts"][:legacy_count+offset]}
        _check_phase_day(identity, approval, activation, grants, calendar, day, prefix, opening, closing,
                         attempt, session, complete_head, orders, prior, last_closing, history_archive, valuation_archive)
        if history_archive is None:
            history_archive = closing["history_archive"]
            valuation_archive = closing["valuation_archive"]
        last_closing, last_opening, head = closing, opening, complete_head
        prior = session["snapshot"]
        orders = {role: account["signal"] for role, account in prior["accounts"].items()}
    if head != current["head"]:
        raise ValueError("Synthetic complete chain head differs")
    opening = current["openings"].get(target)
    if opening is not None:
        _check_phase_day(identity, approval, activation, grants, calendar, target, current, opening, None,
                         None, None, None, orders, prior, last_closing, history_archive, valuation_archive)
    if terminal is not None:
        _check_phase_terminal(identity, approval, activation, grants, target, head, opening, terminal)
    return activation, {"dates": dates, "head": head, "last_complete_day": dates[-1] if dates else None,
                        "target_day": target, "opening": opening, "closing": None, "last_closing": last_closing,
                        "last_opening": last_opening, "openings": current["openings"], "closings": current["closings"],
                        "history_archive": history_archive, "valuation_archive": valuation_archive, "terminal": terminal}, grants


def _check_phase_terminal(identity, approval, activation, grants, target, head, opening, terminal):
    """The existing immutable missed attempt is a phase result, not a session."""
    authority = terminal.get("authority", {})
    evidence = authority.get("miss_evidence", {})
    phase = authority.get("phase")
    if phase not in ("opening", "closing") or target is None:
        raise ValueError("Synthetic terminal requires an exact active phase")
    purpose = OPENING_PURPOSE if phase == "opening" else CLOSING_PURPOSE
    grant, source = grants[purpose]
    expected_opening = digest(opening) if opening is not None else None
    if (phase == "opening") != (opening is None):
        raise ValueError("Synthetic terminal conflicts with immutable opening")
    expected = {"scope": "named_synthetic_forward_phase_miss_evidence_v1", "purpose": purpose,
                "data_kind": "synthetic", "actual_forward": False, "terminal": True, "day": target, "phase": phase,
                "account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
                "activation_digest": digest(activation), "prior_head": head, "opening_record_digest": expected_opening,
                "calendar_digest": activation["calendar_digest"], "source_digest": source["source_digest"],
                "source_metadata_digest": source["source_metadata_digest"], "source_reference_digest": digest(source),
                "grant_digest": digest(grant),
                "cutoff": (session_cutoff(target, opening=True) if phase == "opening" else observed_signal_cutoff(target, identity["clock"])).isoformat()}
    if (any(evidence.get(k) != v for k, v in expected.items())
            or not any(evidence.get(key) for key in ("missing_fields", "late_fields", "conflict_fields"))
            or authority.get("scope") != "named_synthetic_phase_terminal_authority_v1"
            or authority.get("historical_source_reference_digest") != activation["historical_source_reference_digest"]
            or authority.get("forward_source_reference_digest") != activation["forward_source_reference_digest"]
            or authority.get("closing_source_reference_digest") != activation["closing_source_reference_digest"]
            or authority.get("miss_evidence_digest") != digest(evidence)
            or authority.get("prior_head") != head or authority.get("opening_record_digest") != expected_opening
            or terminal.get("status") != "missed" or terminal.get("date") != target or terminal.get("session") is not None
            or terminal.get("data_kind") != "synthetic" or terminal.get("actual_forward") is not False):
        raise ValueError("Synthetic terminal evidence differs from its actual same-day phase authority")
    sha256_text(evidence.get("packet_digest"), "checked source terminal packet digest")
    text(evidence.get("reason_zh"), "checked missing/late/conflicting phase reason")
    for key in ("missing_fields", "late_fields", "conflict_fields"):
        if not isinstance(evidence.get(key), list) or any(not isinstance(item, str) for item in evidence[key]):
            raise ValueError("Invalid terminal fact identities")
    text(terminal.get("advance_id"), "terminal phase request ID")


def _check_phase_day(identity, approval, activation, grants, calendar, first, current, opening, closing,
                     attempt, session, complete_head, orders, prior, last_closing, history_archive, valuation_archive):
    if opening is not None:
        evidence = opening.get("opening_evidence", {})
        if (opening.get("actual_forward") is not False or evidence.get("actual_forward") is not False
                or evidence.get("scope") != "named_synthetic_forward_opening_evidence_v1" or evidence.get("purpose") != OPENING_PURPOSE
                or evidence.get("data_kind") != "synthetic" or digest(evidence.get("facts")) != evidence.get("facts_digest")):
            raise ValueError("Synthetic opening does not contain original checked evidence")
        expected = {"scope": "named_synthetic_forward_opening_record_v1", "purpose": OPENING_PURPOSE,
                    "data_kind": "synthetic", "actual_forward": False, "day": first, "phase": "opening",
                    "account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
                    "activation_digest": digest(activation), "prior_head": current["head"],
                    "calendar_digest": activation["calendar_digest"], "source_digest": grants[OPENING_PURPOSE][1]["source_digest"],
                    "source_reference_digest": activation["forward_source_reference_digest"],
                    "forward_source_reference_digest": activation["forward_source_reference_digest"],
                    "historical_source_reference_digest": activation["historical_source_reference_digest"],
                    "grant_digest": activation["forward_grant_digest"], "opening_evidence_digest": digest(evidence),
                    "facts_digest": evidence.get("facts_digest")}
        if (any(opening.get(k) != v for k, v in expected.items())
                or any(evidence.get(k) != opening.get(k) for k in (
                    "day", "account_identity_digest", "account_approval_digest", "activation_digest", "prior_head",
                    "calendar_digest", "source_digest", "source_reference_digest", "grant_digest", "facts_digest"))
                or set(opening.get("accounts", {})) != set(identity["account_roles"])):
            raise ValueError("Synthetic opening record differs from exact activated scope or evidence")
        sha256_text(opening.get("history_projection_digest"), "exact checked synthetic historical projection")
        if (opening.get("closing_source_reference_digest") != activation["closing_source_reference_digest"]
                or opening.get("resume_parent_digest") != (digest(last_closing) if last_closing else None)):
            raise ValueError("Opening record lacks the approved independent closing scope or sealed prior continuation")
        for role, account in opening["accounts"].items():
            if (account.get("date") != first or set(account.get("shares", {})) != set(identity["account_roles"]["candidate"]["members"])
                    or any(k in account for k in ("nav", "equity", "signal"))):
                raise ValueError(f"Incomplete or closing-day fields in opening record: {role}")
            if (set(account.get("starting", {})) != set(account["shares"])
                    or set(account.get("valuation_opening_state", {})) != {"references", "unresolved"}):
                raise ValueError("Synthetic opening record lacks exact restorable state")
            if account.get("pending_order") != (orders[role] if orders else None):
                raise ValueError("Synthetic opening order differs from the actual last complete account")
            if prior is None and (account.get("fills") or account.get("attempt") is not None
                                  or account.get("cash") != identity["cost_rules"]["initial_cash"]
                                  or any(account["shares"].values())):
                raise ValueError("First activated synthetic day cannot invent a pending order or fill")
    if closing is not None:
        evidence = closing["closing_evidence"]
        if (closing.get("history_archive") is None) != (last_closing is not None):
            raise ValueError("Synthetic history archive must be sealed once, only at first close")
        archive = closing["history_archive"] if last_closing is None else history_archive
        if (archive is None or closing.get("initial_history_archive_digest") != digest(archive)
                or (last_closing is None and digest(archive) != opening["history_projection_digest"])):
            raise ValueError("Synthetic closing lacks the original immutable historical archive")
        if (closing.get("valuation_archive") is None) != (last_closing is not None):
            raise ValueError("Market valuation archive must be sealed only at the first close")
        valuation = closing["valuation_archive"] if last_closing is None else valuation_archive
        required_days = set(archive["warmup"] + archive["dev_calendar"] + [activation["first_forward_day"]])
        symbols = set(identity["account_roles"]["candidate"]["members"])
        if (not isinstance(valuation, dict) or set(valuation) != required_days
                or closing.get("valuation_archive_digest") != digest(valuation)
                or any(set(items) != symbols or any(set(row) != {"mark", "factor", "flag"} for row in items.values())
                       for items in valuation.values())):
            raise ValueError("Missing exact initial market valuation archive")
        resume = closing.get("resume_state")
        if not isinstance(resume, dict) or set(resume) != set(identity["account_roles"]) or closing.get("resume_state_digest") != digest(resume):
            raise ValueError("Synthetic closing lacks exact native continuation state")
        grant, source = grants[CLOSING_PURPOSE]
        expected = {"scope": "named_synthetic_forward_closing_record_v1", "purpose": CLOSING_PURPOSE,
                    "data_kind": "synthetic", "actual_forward": False, "day": first, "phase": "closing",
                    "account_identity_digest": digest(identity), "account_approval_digest": digest(approval),
                    "activation_digest": digest(activation), "prior_head": current["head"], "complete_head": complete_head,
                    "calendar_digest": activation["calendar_digest"], "opening_record_digest": digest(opening),
                    "opening_evidence_digest": opening["opening_evidence_digest"], "closing_evidence_digest": digest(evidence),
                    "facts_digest": digest(evidence["facts"]), "grant_digest": digest(grant),
                    "historical_source_reference_digest": activation["historical_source_reference_digest"],
                    "forward_source_reference_digest": activation["forward_source_reference_digest"],
                    "closing_source_reference_digest": activation["closing_source_reference_digest"],
                    "history_projection_digest": opening["history_projection_digest"]}
        evidence_expected = {**{k: expected[k] for k in (
            "purpose", "data_kind", "actual_forward", "day", "account_identity_digest", "account_approval_digest",
            "activation_digest", "prior_head", "calendar_digest", "opening_record_digest", "opening_evidence_digest",
            "facts_digest", "grant_digest")}, "scope": "named_synthetic_forward_closing_evidence_v1",
            "source_digest": source["source_digest"], "source_reference_digest": digest(source),
            "source_metadata_digest": source["source_metadata_digest"]}
        if (any(closing.get(k) != v for k, v in expected.items()) or any(evidence.get(k) != v for k, v in evidence_expected.items())
                or closing["advance_id"] != attempt["advance_id"] or session["advance_id"] != attempt["advance_id"]
                or session["authority"] != attempt["authority"] or attempt.get("actual_forward") is not False
                or attempt.get("data_kind") != "synthetic"):
            raise ValueError("Synthetic closing record differs from its exact source, opening or account")
        authority = session["authority"]
        if any(authority.get(k) != v for k, v in {
                "purpose": CLOSING_PURPOSE, "prior_head": current["head"], "opening_record_digest": digest(opening),
                "closing_evidence_digest": digest(evidence), "source_digest": source["source_digest"],
                "data_authorization_id": grant["data_authorization_id"], "history_projection_digest": opening["history_projection_digest"]}.items()):
            raise ValueError("Closing economic attempt authority differs")
        sha256_text(authority.get("projection_digest"), "actual checked synthetic closing projection")
        result = session["snapshot"]
        if result["date"] != first or set(result["accounts"]) != set(identity["account_roles"]):
            raise ValueError("Synthetic closing requires the three exact accounts")
        for role, account in result["accounts"].items():
            opened, equity = opening["accounts"][role], account["equity"]
            if (account["date"] != first or account["attempt"] != opened["attempt"] or account["fills"] != opened["fills"]
                    or equity["cash"] != opened["cash"] or equity["shares"] != opened["shares"]
                    or equity["nav"] is None or equity["valuation_gaps"]):
                raise ValueError("Synthetic closing must preserve the opening and publish complete valuation")
        for role, state in resume.items():
            if (set(state) != {"day", "cash", "shares", "lots", "transition", "strategy_state", "pending", "months",
                               "monthly_failures", "construction_month", "evaluated", "retrospective", "group", "panel"}
                    or set(state["retrospective"]) != {"units", "cash_bridge", "trade_gaps"}
                    or set(state["group"]) != {"retries", "paused", "intent", "windows", "reason", "band_cash"}
                    or set(state["panel"]) != {"day", "marks", "flags", "unresolved", "carried", "changes"}
                    or (state["pending"] is not None and set(state["pending"]) != {"signal", "intent", "gaps", "targets"})):
                raise ValueError("Native continuation lacks required exact state fields")
            account = result["accounts"][role]
            opened = opening["accounts"][role]
            if (state.get("day") != first or state.get("cash") != account["equity"]["cash"]
                    or state.get("shares") != account["equity"]["shares"] or state.get("lots") != opened["lots"]
                    or state.get("transition") != opened["transition"]
                    or state.get("strategy_state") != account["strategy_state"]
                    or (state.get("pending") or {}).get("signal") != account["signal"]):
                raise ValueError("Native continuation state differs from the immutable account")
        after = calendar.index(first) + 1
        next_day = calendar[after] if after < len(calendar) else None
        next_orders = {role: ({**account["signal"], "execution_date": next_day} if account["signal"] is not None else None)
                       for role, account in result["accounts"].items()}
        if ((next_day is None and any(next_orders.values())) or closing["next_day"] != next_day
                or closing["next_orders"] != next_orders):
            raise ValueError("Synthetic closing may only submit a next authorized day order")
        accounts, relative = project_accounts(identity, [*[row["session"]["snapshot"] for row in current["attempts"]], result])
        if closing["report"] != {"status_zh": "合成收盘已记，完整日三账已提交；收盘零成交",
                                 "last_complete_day": first, "previous_complete_day": current["dates"][-1] if current["dates"] else None,
                                 "accounts": accounts, "relative_to": relative,
                                 "closing_fills": 0, "next_orders": next_orders, "actual_forward": False, "schedule_enabled": False}:
            raise ValueError("Synthetic closing report differs from the immutable native books")
