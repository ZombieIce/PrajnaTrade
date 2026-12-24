"""Invented observations and isolated SQLite ledgers only; no live release or account."""
from datetime import datetime

import pytest

from prajna_core.market.pit import observed_signal_clock
from prajna_core.shadow.ledger import ShadowLedger


def ledger(root, mode="replay"):
    return ShadowLedger.for_rehearsal(root, {"strategy_id": "example", "fixture_key": "invented",
                                           "mode": mode, "data_kind": "synthetic"})


def test_paused_account_refuses_in_flight_commit_and_reopens_flat(tmp_path):
    first = ledger(tmp_path)
    _, head = first.days()
    assert first.is_paused() is False
    assert first.set_paused(True) is True
    other = ledger(tmp_path)
    assert other.is_paused() is True
    with pytest.raises(ValueError, match="paused"):
        other.append(head, {"date": "2030-02-01"})
    assert ledger(tmp_path, "forward").is_paused() is False
    assert other.days() == ([], head)
    assert other.set_paused(False) is False
    first.append(head, {"date": "2030-02-01"})
    with pytest.raises(ValueError, match="retry"):
        other.append(head, {"date": "2030-02-01"})
    assert len(ledger(tmp_path).days()[0]) == 1


def ts(hm):
    return datetime.fromisoformat("2030-02-01T" + hm + ":00+08:00")


@pytest.mark.parametrize(("second", "expected"), [
    (("15:00", "15:31", "15:31"), "timely"),
    (("15:00", "18:00", "18:00"), "received_after_cutoff"),
    (("15:00", "15:30", "18:00"), "queryability_not_proven_by_cutoff"),
    (("15:00", None, "15:31"), "receipt_missing"),
    (("15:00", "15:30", None), "queryability_unproven"),
    (None, "missing"),
])
def test_whole_pool_input_timing_not_the_job_clock(second, expected):
    from prajna_core.shadow.session_timing import classify_decision_inputs
    facts = {"first": (ts("15:00"), ts("15:20"), ts("15:29"))}
    if second:
        facts["second"] = tuple(ts(hm) if hm else None for hm in second)
    result = classify_decision_inputs(("first", "second"), facts, session="2030-02-01",
                                      schedule=observed_signal_clock(), job_at=ts("18:00"))
    assert result["input_status"]["second"] == expected
    assert result["decision_status"] == ("eligible_inputs" if expected == "timely" else "missed")
    assert result["cutoff"] == ts("15:31").isoformat()
    assert result["job_at"] == ts("18:00").isoformat()

def test_existing_account_schema_and_legacy_dual_books_are_not_extended(tmp_path):
    book = ShadowLedger(tmp_path, {"strategy_id": "old", "release_id": "invented_old", "mode": "replay"})
    with pytest.raises(ValueError, match="not installed"):
        book.set_paused(True)
    assert not book.path.exists()
    head = book.days()[1]
    row = {"date": "2030-02-01", "candidate": {}, "benchmark": {}}
    book.append(head, row)
    assert book.days()[0] == [row]
    with book.open() as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='control'").fetchone()


def test_later_day_processing_does_not_reconstruct_a_missed_forward_day():
    from datetime import timedelta

    from prajna_core.shadow.session_timing import classify_decision_inputs
    def evaluate(job, evidence):
        return classify_decision_inputs(("close",), {"close": evidence}, job_at=job,
                                        session="2030-02-01", schedule=observed_signal_clock())
    evidence = (ts("15:00"), ts("15:20"), ts("15:29"))
    assert evaluate(ts("18:00") + timedelta(days=1), evidence)["decision_status"] == "missed"
    with pytest.raises(ValueError, match="sequence"):
        evaluate(ts("18:00"), (ts("15:00"), ts("15:20"), ts("18:01")))
    with pytest.raises(ValueError, match="aware job"):
        evaluate(ts("15:29"), evidence)
