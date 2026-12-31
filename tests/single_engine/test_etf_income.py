"""Synthetic issuer cash terms across the three existing ETF ledgers."""
import json
from decimal import Decimal

import pytest

from prajna.clock import cutoff
from prajna.engine import books, entitlements, initial

DAYS = [f"2026-01-{i:02d}" for i in (5, 6, 7, 8, 9, 12)]
S = "510300"
FACT = dict(symbol=S, record_date=DAYS[2], ex_date=DAYS[3], pay_date=DAYS[4],
            source_role="issuer_announcement", stage="implementation", event_id="cash",
            amount_unit="per_10_shares", amount=2, available_at=DAYS[2]+"T12:00:00+08:00")
CHANGE = dict(FACT, stage="correction", amount=3, available_at=DAYS[5]+"T12:00:00+08:00")


def test_etf_limit_retry_sale_and_cash_revision():
    opening = initial("1200", lot=100, fee_rate=".001", min_commission="2")
    prior = {}
    for seq in range(12):
        i, phase = seq // 2, ("open", "close")[seq % 2]
        day = DAYS[i]
        target = {S: "1"} if seq == 1 else {} if seq == 5 else None
        if phase == "open":
            terms = dict(price_limits={S: dict(lower=9, upper=10 if i == 1 else 11, evidence="band")})
        else:
            facts = [] if i < 2 else [FACT] if i < 5 else [CHANGE, FACT]
            terms = entitlements(facts, cutoff(day, phase), cutoff(DAYS[i - 1], phase) if i else None)
        prior = books(json.loads(json.dumps(prior)), opening, day, phase, {S: 10}, {}, target,
                      stock=False, portfolio=True, eligible=True, ready=phase == "close",
                      symbols=[S], previous_day=DAYS[i-1] if i else None, seq=seq, total=12, **terms)
        for role, account in prior.items():
            if seq == 2:
                assert account["orders"][S]["reason"] == "limit_up" and not account["fills"]
            if seq == 4:
                assert account["positions"] == {S: 100} and account["fills"][0]["fee"] == "2.00"
            if seq >= 6:
                assert account["positions"] == ({} if role == "state" else {S: 100})
                assert Decimal(account["paid"]) == {9: 20, 11: 10}.get(seq, 0)
                if seq == 11:
                    assert Decimal(account["nav"]) == (1226 if role == "state" else 1228)


@pytest.mark.parametrize("invalid", [dict(amount_unit="unknown"), dict(stage="cancellation"),
                                      dict(source_role="vendor"), dict(available_at=CHANGE["available_at"])])
def test_cash_only_uses_verified_issuer_terms(invalid):
    with pytest.raises(ValueError):
        entitlements([dict(FACT, **invalid)], cutoff(DAYS[2], "close"))


def test_claim_already_counts_towards_fee_inclusive_weight():
    from prajna.engine import step

    state = initial("2482", lot=100, fee_rate=0, min_commission="2", budget="notional")
    state = step(state, DAYS[1], "close", {S: 10}, {S: ".5"})
    state = step(state, DAYS[2], "open", {S: 10})
    terms = entitlements([FACT], cutoff(DAYS[2], "close"))
    state = step(state, DAYS[2], "close", {S: 10}, {S: ".808"}, **terms)
    # 2,500 x .808 = 2,020. Held shares and income already use 1,020.
    opening = step(state, DAYS[3], "open", {S: 10})
    assert opening["nav"] == "2500.00"
    assert opening["orders"][S]["reason"] == "lot_rounding_residual"
    assert not opening["fills"] and opening["cash"] == "1480.00"
