from contextlib import nullcontext
from datetime import datetime

import pytest
from test_rebuild_stock_window import control
from test_rebuild_stock_window import sample as sample

from prajna import app, stock_window
from rebuild_fixture import STOCK_ACCOUNT

S = "000001.XSHE"
DATE = "2025-01-06"


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_regular_stock_requires_evidence_and_excludes_daily_volume(tmp_path, sample, monkeypatch):
    account = dict(STOCK_ACCOUNT, min_commission="5", sell_tax_rate="0.001")
    study = dict(account=account, period=1, pricing="standard", time_basis="historical_replay")
    control(tmp_path, data_kind="synthetic", study=study)
    root = tmp_path.parent / (tmp_path.name + "-account")
    with pytest.raises(PermissionError):
        app.execute(root, "three", workspace=tmp_path, period=1)
    control(tmp_path, stock_terms="a"*64, evidence="b"*64)

    def terms(root, window, symbols, days, **kw):
        assert kw["check"]()
        return {(S, d): dict(lower=9, upper=10 if d == DATE else 11, evidence="proof") for d in days}, []

    monkeypatch.setattr(stock_window, "historical_terms", lambda *_: nullcontext(terms))
    report = app.execute(root, "three", workspace=tmp_path)
    assert report["pricing"] == "standard"
    assert report["rows"][1]["target"] == {S: "1"}
    assert not report["rows"][2]["state"]["fills"]
    control(tmp_path, study=dict(study, opening_capacity={DATE: {S: dict(shares=100, evidence="opening",
                         visible=DATE+"T15:01:00+08:00")}}))
    with pytest.raises(PermissionError):
        app.execute(root, "three", workspace=tmp_path)


def test_cash_correction_and_opening_capacity():
    study = dict(opening_capacity={DATE: {S: dict(shares=100, evidence="auction",
                 visible=DATE+"T09:25:00+08:00")}})
    assert app.opening_capacity(study, DATE, [S]) == {S: 100}
    assert app.opening_capacity({}, DATE, [S]) is None
    fact = dict(symbol=S, record_date=DATE, ex_date="2025-01-07", pay_date="2025-01-09",
                amount_unit="per_10_shares", amount=2, stage="implementation", event_id="x",
                available_at=DATE+"T09:30:00+08:00")
    update = dict(fact, stage="correction", amount=3, available_at=DATE+"T13:00:00+08:00")
    cutoff = datetime.fromisoformat(DATE+"T15:31:00+08:00")
    assert app.entitlements([update, fact], cutoff)["dividends"][S] == ("2025-01-07", "2025-01-09", "0.3", "close", "x")
    next_close = datetime.fromisoformat("2025-01-07T15:31:00+08:00")
    late = dict(update, available_at="2025-01-07T10:00:00+08:00")
    assert app.entitlements([fact, late], next_close, cutoff)["corrections"] == [
        (S, "2025-01-07", "2025-01-09", "0.3", "close", "x")]
    with pytest.raises(ValueError):
        app.entitlements([fact, late], cutoff)


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_trusted_study_selects_strategy_and_normalizes_costs(tmp_path, sample):
    control(tmp_path, data_kind="synthetic", study=dict(strategy="reversal", pricing="raw",
            period=1, account=dict(lot=100, cash="10000", min_commission="5", fee_rate="0.001",
                                   sell_tax_rate="0.001")))
    root = tmp_path.parent / (tmp_path.name + "-account")
    result = app.execute(root, "three", workspace=tmp_path)
    assert result["strategy"] == "reversal"
    assert result["rows"][1]["target"] == {}
    assert result["account"]["min_commission"] == "5.00"
    assert result["account"]["units"] == 100


@pytest.mark.parametrize("sample", ["decision"], indirect=True)
def test_regular_study_never_borrows_later_approval(tmp_path, sample):
    control(tmp_path, data_kind="synthetic", stock_terms="a"*64, evidence="b"*64,
            study=dict(account=STOCK_ACCOUNT, period=1, pricing="standard"))
    root = tmp_path.parent / (tmp_path.name + "-account")
    with pytest.raises(PermissionError, match="not visible"):
        app.execute(root, "three", workspace=tmp_path)


@pytest.mark.parametrize("sample", ["income"], indirect=True)
def test_payment_then_correction_reprices_original_quantity(tmp_path, sample, monkeypatch):
    from datetime import date

    from single_data.test_single_stock_cash import FACT

    from prajna.data.daily_lake import DailyLake
    from prajna.data.stock_terms import publish

    days = sample["warmup"] + sample["development"]
    dates = list(map(date.fromisoformat, days))
    lake = DailyLake(tmp_path / "PrajnaData", lambda *_: True)
    fact = dict(FACT, symbol=S, date=days[2], available_at=days[2]+"T12:00:00+08:00",
                record_date=days[2], ex_date=days[3], pay_date=days[4], payment_phase="open",
                collected_at=sample["approved"])
    correction = dict(fact, stage="correction", date=days[5], available_at=days[5]+"T12:00:00+08:00",
                      amount=3, availability_evidence="f"*64)
    with lake.writer():
        terms = publish(lake, [S], dates, {S: "b"*64}, [fact, correction], lake.scope,
                        limits={(S, d): (9, 11) for d in dates}, evidence="e"*64)
    control(tmp_path, data_kind="synthetic", stock_terms=terms["id"], evidence="e"*64,
            snapshot=terms["snapshot"], study=dict(period=1, pricing="standard", time_basis="historical_replay",
            account=dict(lot=100, cash="10000", min_commission="0", fee_rate="0", sell_tax_rate="0")))
    from unittest.mock import Mock

    from prajna.data import stock_terms

    checked = Mock(wraps=stock_terms.checked_index)
    monkeypatch.setattr(stock_terms, "checked_index", checked)
    root = tmp_path.parent / (tmp_path.name + "-cash")
    result = app.execute(root, "three", workspace=tmp_path)
    assert checked.call_count == 1
    rows = result["rows"]
    assert rows[3]["state"]["positions"] == {S: 1000}
    assert [float(row["state"]["paid"]) for row in rows[6:10]] == [0, 200, 0, 100]
    assert app.execute(root, "three", workspace=tmp_path) == result
    assert checked.call_count == 1
    assert app.execute(root, "three", workspace=tmp_path, audit=True)["verified_sessions"] == 6
    assert checked.call_count == 2

    frozen = stock_window.load_window(tmp_path, "three")
    kwargs = dict(as_of=datetime.fromisoformat(days[4] + "T15:31:00+08:00"), notices=False)
    with stock_window.historical_terms(tmp_path, frozen) as read:
        args = (tmp_path, frozen, [S], [days[4]])
        assert read(*args, check=lambda: True, **kwargs)[0][S, days[4]]["lower"] == 9
        with pytest.raises(PermissionError):
            read(*args, check=lambda: False, **kwargs)
        with pytest.raises(PermissionError):
            read(*args, check=lambda: True, forward=True, **kwargs)
        assert checked.call_count == 3
        band, = (lake.data / "main/stock_terms_objects").glob("*.parquet")
        band.rename(band.with_suffix(".unavailable"))
        with pytest.raises(FileNotFoundError):
            read(*args, check=lambda: True, **kwargs)
    with pytest.raises(PermissionError):
        read(*args, check=lambda: True, **kwargs)
