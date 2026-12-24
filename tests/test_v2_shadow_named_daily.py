"""Pure consumer contract for future governed replay snapshots, not an execution receipt."""
import pytest

ROLES = ("candidate", "benchmark", "buy_hold")
DAYS = ["2030-02-01", "2030-02-04"]
IDENTITY = {"cost_rules": {"initial_cash": 100},
            "account_roles": {role: {"members": ["a", "b"]} for role in ROLES}}


def snapshots():
    rows = []
    for i, day in enumerate(DAYS):
        row = {"date": day, "accounts": {}}
        for role, nav in zip(ROLES, (98, 97, 96) if i else (101, 102, 103), strict=True):
            row["accounts"][role] = {"date": day, "equity": {"date": day, "cash": 9, "nav": nav, "shares": {"a": 2, "b": 0}},
                                    "signal": {"date": day}, "attempt": None,
                                    "fills": [{"date": day, "symbol": "a", "fee": 1}], "strategy_state": None,
                                    "skipped_decisions": []}
        rows.append(row)
    return rows


def test_daily_report_has_independent_curves_fees_and_relative_baselines():
    from prajna_core.shadow.named_daily import project_accounts
    accounts, relative = project_accounts(IDENTITY, snapshots())
    assert accounts["candidate"]["nav"] == 98
    assert accounts["candidate"]["fees"] == 2
    assert accounts["candidate"]["fees_today"] == 1
    assert accounts["candidate"]["drawdown_from_peak"] == pytest.approx(98 / 101 - 1)
    assert accounts["candidate"]["return"] == pytest.approx(-.02)
    assert accounts["benchmark"]["nav"] == 97 and accounts["buy_hold"]["nav"] == 96
    assert relative["benchmark"] == pytest.approx(98 / 97 - 1)
    assert relative["buy_hold"] == pytest.approx(98 / 96 - 1)


def test_replayed_prefix_rejects_missing_role_wrong_date_or_rewritten_prior():
    from prajna_core.shadow.named_daily import next_account_day
    rows = snapshots()
    assert next_account_day(IDENTITY, rows[:1], rows, DAYS) == rows[-1]
    bad = snapshots()
    bad[0]["accounts"]["candidate"]["equity"]["cash"] = 10
    with pytest.raises(ValueError, match="replay diverged"):
        next_account_day(IDENTITY, rows[:1], bad, DAYS)
    bad = snapshots()
    del bad[-1]["accounts"]["buy_hold"]
    with pytest.raises(ValueError, match="three"):
        next_account_day(IDENTITY, rows[:1], bad, DAYS)
    bad = snapshots()
    bad[-1]["accounts"]["benchmark"]["date"] = DAYS[0]
    with pytest.raises(ValueError, match="session"):
        next_account_day(IDENTITY, rows[:1], bad, DAYS)
