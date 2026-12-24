"""Actual isolated synthetic daily check, internal fixture clock only."""
from datetime import datetime, timedelta

import pytest
import test_synthetic_phase_opening_recovery as phase_fixture
from test_personal_named_validation import data_scope, fixture  # noqa: F401
from test_synthetic_phase_opening_recovery import phase_release  # noqa: F401
from test_v2_observed_discovery import MACOS

from prajna_core.contracts.schema import digest
from prajna_core.data import etf_synthetic_phase_source as source
from prajna_core.shadow import ledger as writer
from prajna_core.shadow.synthetic_forward_phase_write import (
    advance_synthetic_phase_closing,
    advance_synthetic_phase_opening,
    check_synthetic_phase_daily,
)
from prajna_core.shadow.synthetic_phase_records import OPENING_PURPOSE


def _clock(day, clock):
    return datetime.fromisoformat(f"{day}T{clock}:00+08:00")


@pytest.mark.parametrize("clock,slot", [("08:29", "not_due"), ("08:30", "recovery_only"), ("17:59", "recovery_only"),
                                        ("18:00", "primary_18"), ("20:59", "primary_18"), ("21:00", "recovery_21"),
                                        ("23:59", "recovery_21"), ("00:00", "not_due")])
def test_internal_shanghai_slots(clock, slot):
    assert writer._daily_slot(_clock("2025-03-21", clock)) == slot


@pytest.mark.isolation
@MACOS
def test_daily_normal_default_off_repeat_weekend_and_morning(phase_release, monkeypatch):  # noqa: F811
    args, ledger, refs = phase_fixture._setup_account(phase_release, "daily-normal")
    current = ledger.synthetic_phase_authority()
    day = current["activation"]["first_forward_day"]
    calendar = refs[OPENING_PURPOSE]["calendar"]
    next_day = calendar[calendar.index(day)+1]
    weekend = (datetime.fromisoformat(day) + timedelta(days=1)).date().isoformat()
    clock = {"now": _clock(day, "17:59")}
    monkeypatch.setattr(writer, "_daily_clock", lambda: clock["now"])
    with monkeypatch.context() as disabled:
        disabled.setattr(source, "read_day_object", lambda *_a, **_kw: pytest.fail("disabled/morning read body"))
        assert check_synthetic_phase_daily(*args, account_id="daily-normal")["status"] == "disabled"
        assert check_synthetic_phase_daily(*args, account_id="daily-normal", enabled=True)["status"] == "recovery_only"
        assert ledger.synthetic_phase_authority() == current
    clock["now"] = _clock(day, "18:00")
    normal = check_synthetic_phase_daily(*args, account_id="daily-normal", enabled=True)
    assert normal["status"] == "completed" and normal["opening_recorded"] and normal["closing_recorded"]
    assert normal["previous_complete_day"] is None and normal["last_complete_day"] == day
    assert normal["data_kind"] == "synthetic" and normal["actual_forward"] is normal["schedule_enabled"] is False
    assert all(row["nav"] == 1_000_000 and not row["recorded_opening_fills"] for row in normal["accounts"].values())
    assert all(order["execution_date"] == next_day for order in normal["pending_orders"].values())
    closed = ledger.synthetic_phase_authority()
    with monkeypatch.context() as read_only:
        read_only.setattr(source, "read_day_object", lambda *_a, **_kw: pytest.fail("read-only daily repeated body"))
        for d, t, status in ((day, "20:59", "completed"), (day, "21:00", "completed"),
                             (day, "08:30", "completed"), (weekend, "21:00", "rest_day"),
                             (next_day, "08:30", "recovery_only")):
            clock["now"] = _clock(d, t)
            actual = check_synthetic_phase_daily(*args, account_id="daily-normal", enabled=True)
            assert actual["status"] == status and actual["last_complete_day"] == day
            if d != day:
                assert all(row["nav"] is None for row in actual["accounts"].values())
                assert all(order["execution_date"] == next_day for order in actual["pending_orders"].values())
            assert ledger.synthetic_phase_authority() == closed


@pytest.mark.isolation
@MACOS
def test_daily_technical_interruption_after_opening_resumes_at_21(phase_release, monkeypatch):  # noqa: F811
    args, ledger, _ = phase_fixture._setup_account(phase_release, "daily-technical")
    day = ledger.synthetic_phase_authority()["activation"]["first_forward_day"]
    clock = {"now": _clock(day, "18:00")}
    monkeypatch.setattr(writer, "_daily_clock", lambda: clock["now"])
    original = source.read_day_object

    def interrupt(*a, **kw):
        packet = original(*a, **kw)
        if packet["scope"] == "synthetic_forward_closing_packet_v1":
            raise OSError("invented transport failure, not a confirmed missing fact")
        return packet

    with monkeypatch.context() as error:
        error.setattr(source, "read_day_object", interrupt)
        hold = check_synthetic_phase_daily(*args, account_id="daily-technical", enabled=True)
    after = ledger.synthetic_phase_authority()
    assert hold["status"] == "technical_hold" and hold["opening_recorded"] and not hold["closing_recorded"]
    assert hold["last_complete_day"] is None and hold["pending_orders"] is None
    assert all(row["nav"] is row["return"] is None for row in hold["accounts"].values())
    assert not after["missed"] and len(after["openings"]) == 1 and not after["attempts"]
    clock["now"] = _clock(day, "21:00")

    def no_opening_packet(*a, **kw):
        packet = original(*a, **kw)
        assert packet["scope"] != "synthetic_forward_opening_packet_v1"
        return packet

    with monkeypatch.context() as resumed:
        resumed.setattr(source, "read_day_object", no_opening_packet)
        final = check_synthetic_phase_daily(*args, account_id="daily-technical", enabled=True)
    assert final["status"] == "completed" and final["last_complete_day"] == day
    latest = ledger.synthetic_phase_authority()
    assert latest["openings"] == after["openings"] and latest["dates"] == (day,) and not latest["missed"]


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("phase,recipe,field", [
    ("opening", "shadow-forward-phase-missing-opening-v1", "missing_fields"),
    ("opening", "shadow-forward-phase-conflicting-opening-v1", "conflict_fields"),
    ("closing", "shadow-forward-phase-late-closing-v1", "late_fields"),
    ("closing", "shadow-forward-phase-conflicting-closing-v1", "conflict_fields"),
])
def test_daily_explicit_cutoff_terminal_no_late_revival(phase_release, monkeypatch, phase, recipe, field):  # noqa: F811
    options = {"opening_recipe" if phase == "opening" else "closing_recipe": recipe}
    args, ledger, _ = phase_fixture._setup_account(phase_release, "daily-terminal", **options)
    current = ledger.synthetic_phase_authority()
    day = current["activation"]["first_forward_day"]
    clock = {"now": _clock(day, "18:00")}
    monkeypatch.setattr(writer, "_daily_clock", lambda: clock["now"])
    result = check_synthetic_phase_daily(*args, account_id="daily-terminal", enabled=True)
    sealed = ledger.synthetic_phase_authority()
    assert result["status"] == "missed" and result["missed_phase"] == phase and result[field]
    assert result["opening_recorded"] is (phase == "closing") and not result["closing_recorded"]
    assert result["last_complete_day"] is None and result["pending_orders"] is None
    assert all(row["nav"] is row["return"] is None for row in result["accounts"].values())
    assert sealed["missed"] and len(sealed["attempts"]) == 1 and not sealed["dates"] and not sealed["closings"]
    terminal = sealed["attempts"][0]
    evidence = terminal["authority"]["miss_evidence"]
    assert terminal["status"] == "missed" and terminal["session"] is None
    assert evidence["terminal"] is True and evidence["phase"] == phase and evidence["day"] == day
    assert terminal["authority"]["miss_evidence_digest"] == digest(evidence)
    assert phase_fixture._count(ledger) == (0, 1, int(phase == "closing"))
    # An invented later source replacement could only be read if a terminal
    # were accidentally resurrected; neither the one-shot nor old phase
    # writer may reach the source now, even under a new request or clock rollback.
    monkeypatch.setattr(source, "read_day_object", lambda *_a, **_kw: pytest.fail("terminal attempted late source body"))
    for t in ("21:00", "18:05", "08:30"):
        clock["now"] = _clock(day, t)
        assert check_synthetic_phase_daily(*args, account_id="daily-terminal", enabled=True)["status"] == "missed"
    with pytest.raises(ValueError, match="authority"):
        advance_synthetic_phase_opening(*args, account_id="daily-terminal", advance_id="new-bypass",
                                         expected_day=day, expected_prior_head=current["head"])
    if phase == "closing":
        with pytest.raises(ValueError, match="authority"):
            advance_synthetic_phase_closing(*args, account_id="daily-terminal", advance_id="old-bypass",
                                             opening_record_digest=digest(sealed["openings"][day]))
    assert ledger.synthetic_phase_authority() == sealed


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize("regress", [False, True])
def test_daily_cross_midnight_finalizer_rolls_back_without_terminal(phase_release, monkeypatch, regress):  # noqa: F811
    args, ledger, _ = phase_fixture._setup_account(phase_release, "daily-midnight")
    before = ledger.synthetic_phase_authority()
    day = before["activation"]["first_forward_day"]
    clock = {"now": _clock(day, "21:05" if regress else "20:59")}
    monkeypatch.setattr(writer, "_daily_clock", lambda: clock["now"])
    from contextlib import contextmanager

    from prajna_core.shadow.ledger import ShadowLedger
    original = ShadowLedger._stage_synthetic_phase_record

    @contextmanager
    def cross_midnight(self, kind, request):
        with original(self, kind, request) as record:
            if kind == "opening":
                clock["now"] = _clock(day, "18:05") if regress else _clock(day, "23:59") + timedelta(minutes=1)
            yield record

    monkeypatch.setattr(ShadowLedger, "_stage_synthetic_phase_record", cross_midnight)
    result = check_synthetic_phase_daily(*args, account_id="daily-midnight", enabled=True)
    assert result["status"] == "technical_hold" and not result["opening_recorded"]
    assert ledger.synthetic_phase_authority() == before



@pytest.mark.isolation
@MACOS
def test_daily_unclosed_prior_day_morning_and_revoked_expired_no_body(phase_release, monkeypatch):  # noqa: F811
    from prajna_core.shadow import synthetic_phase_records as records
    from prajna_core.shadow.synthetic_forward_phase_write import revoke_synthetic_phase_data_grant
    from prajna_core.shadow.synthetic_phase_records import CLOSING_PURPOSE

    args, ledger, refs = phase_fixture._setup_account(phase_release, "daily-prior-unclosed")
    current = ledger.synthetic_phase_authority()
    day = current["activation"]["first_forward_day"]
    calendar = refs[OPENING_PURPOSE]["calendar"]
    next_day = calendar[calendar.index(day)+1]
    opening = phase_fixture._first_opening(*args, account_id="daily-prior-unclosed", advance_id="confirmed-opening")
    sealed = ledger.synthetic_phase_authority()
    clock = {"now": _clock(next_day, "08:30")}
    monkeypatch.setattr(writer, "_daily_clock", lambda: clock["now"])
    monkeypatch.setattr(source, "read_day_object", lambda *_a, **_kw: pytest.fail("prior anomaly read body"))
    for t, status in (("08:30", "recovery_only"), ("18:00", "calendar_hold")):
        clock["now"] = _clock(next_day, t)
        report = check_synthetic_phase_daily(*args, account_id="daily-prior-unclosed", enabled=True)
        assert report["status"] == status and report["prior_pending_close_day"] == report["last_opening_day"] == day
        assert report["prior_pending_close_opening_digest"] == digest(opening)
        assert report["opening_recorded"] is report["closing_recorded"] is False
        assert report["prior_pending_opening_accounts"] and report["last_complete_day"] is None
        assert "已记开盘" in report["reason_zh"] and "不补决策或跳日" in report["next_action_zh"]
        assert ledger.synthetic_phase_authority() == sealed
    class ExpiredClock(datetime):
        @classmethod
        def now(cls, tz=None):
            future = datetime.fromisoformat(phase_release[2]) + timedelta(seconds=1)
            return future.astimezone(tz) if tz else future.replace(tzinfo=None)
    with monkeypatch.context() as expired:
        expired.setattr(records, "datetime", ExpiredClock)
        assert check_synthetic_phase_daily(*args, account_id="daily-prior-unclosed", enabled=True)["status"] == "authority_hold"
    assert ledger.synthetic_phase_authority() == sealed
    revoke_synthetic_phase_data_grant(*args, account_id="daily-prior-unclosed", purpose=CLOSING_PURPOSE,
                                     revoked_by="Fixture", confirm=True)
    withdrawn = ledger.synthetic_phase_authority()
    result = check_synthetic_phase_daily(*args, account_id="daily-prior-unclosed", enabled=True)
    assert result["status"] == "authority_hold" and result["prior_pending_close_day"] == day
    assert not withdrawn["missed"] and ledger.synthetic_phase_authority() == withdrawn


def test_daily_report_incomplete_opening_shows_actual_attempt_not_new_order():
    book = {"pending_order": {"date": "2025-03-21", "target_weights": {"511260": 1.0}},
            "attempt": {"date": "2025-03-24", "batch_complete": False, "expired": {"511260": "suspended"},
                        "lot_orders": []}, "retry_state": {"retries": 2, "paused": False}, "fills": []}
    current = {"openings": {"2025-03-24": {"accounts": dict.fromkeys(("candidate", "benchmark", "buy_hold"), book)}},
               "closings": {}, "dates": ("2025-03-21",), "missed": False}
    report = writer._daily_report("2025-03-24", "primary_18", "invented", status="technical_hold",
                                  reason="缺收盘", current=current)
    assert report["pending_orders"] is None and "尚无新收盘待单" in report["pending_orders_status_zh"]
    for role in report["accounts"].values():
        assert role["nav"] is role["return"] is None
        assert role["opening_order"]["attempt"] == book["attempt"]
        assert "未完成" in role["opening_order"]["status_zh"] and "收盘决策" in role["opening_order"]["status_zh"]


def test_daily_terminal_after_complete_day_disables_pending_orders_even_on_clock_rollback():
    roles = ("candidate", "benchmark", "buy_hold")
    day, missed_day = "2025-03-21", "2025-03-24"
    order = {"date": day, "execution_date": missed_day, "target_weights": {"511260": 1.0}}
    book = {"pending_order": None, "attempt": None, "retry_state": {}, "fills": []}
    evidence = {"phase": "opening", "reason_zh": "已核开盘缺证", "missing_fields": ["etf_open"],
                "late_fields": [], "conflict_fields": []}
    current = {"openings": {day: {"accounts": dict.fromkeys(roles, book)}},
               "closings": {day: {"next_day": missed_day, "next_orders": dict.fromkeys(roles, order),
                                  "report": {"previous_complete_day": None,
                                             "accounts": dict.fromkeys(roles, {"nav": 1_000_000, "return": 0.0})}}},
               "dates": (day,), "missed": True,
               "attempts": [{"date": missed_day, "authority": {"miss_evidence": evidence}, "status": "missed"}]}
    for displayed_day in (missed_day, day):
        report = writer._daily_report(displayed_day, "primary_18", "invented", status="missed", reason="已错过", current=current)
        assert report["status"] == "missed" and report["pending_orders"] is None
        assert report["missed_original_orders"] == dict.fromkeys(roles, order)
        assert report["missed_day"] == missed_day and "不得晚补" in report["pending_orders_status_zh"]
        assert report["closing_recorded"] is (displayed_day == day)
        if displayed_day == day:
            assert all("该日决策已错过" not in role["opening_order"]["status_zh"] for role in report["accounts"].values())
