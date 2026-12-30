"""Rebased income selection does not enter either frozen price-only shortcut."""
from types import SimpleNamespace

import pytest

from prajna_core.data import etf_events, etf_personal_dataset, etf_research, etf_threshold_reports


class ScopeSelected(Exception):
    """Stop at the actual branch, before opening any user workspace."""


@pytest.mark.parametrize("action", ["preview", "run"])
@pytest.mark.parametrize("dividends, income_version, expected", [
    (None, None, "price"), ("research", None, "ordinary"),
    ("research", "a" * 64, "ordinary"), ("reviewed", None, "ordinary"),
])
def test_named_income_uses_ordinary_view(monkeypatch, action, dividends, income_version, expected):
    def selected(name):
        def opened(*args, **kwargs):
            raise ScopeSelected(name)
        return opened

    monkeypatch.setattr(etf_personal_dataset, "open_price_portfolio", selected("price"))
    monkeypatch.setattr(etf_personal_dataset, "open_personal_discovery", selected("ordinary"))
    args = SimpleNamespace(name=None, cycle=None, symbols=None, action=action, dataset="fixed",
                           dataset_version="b" * 64, dividends=dividends, income_version=income_version,
                           discovery_end=None, discovery_percent=None, holdout_years=None)
    with pytest.raises(ScopeSelected, match=expected):
        etf_research._dataset_discovery(None, args)


@pytest.mark.parametrize("income, complete", [(False, False), (True, False), (True, True)])
def test_income_plan_never_uses_price_decision_scope_even_when_coverage_incomplete(monkeypatch, income, complete):
    warmup, dev = ["2025-03-17"], ["2025-03-18"]
    selection = {"symbols": ["511260"]}
    meta = {"warmup": warmup, "dev_calendar": dev, "version_id": "b" * 64,
            "data_kind": "synthetic", "cycle_id": "c" * 64}
    plan = {"warmup": warmup, "development": dev, "version_id": meta["version_id"],
            "symbols": selection["symbols"], "data_kind": "synthetic", "share_events": [],
            "data_layout": "frozen_columns"}
    evidence = {"complete": complete}
    if income:
        plan["dividend_evidence"] = evidence
    args = SimpleNamespace(run="invented", dividends="research" if income else None,
                           template=None)
    package = SimpleNamespace(sources={})

    def checkpoint():
        pass

    def layout_proof():
        if income:
            pytest.fail("Income attempted to use the price-only layout proof")
        return True

    def stop(*args, **kwargs):
        assert ("dividend_evidence" in args[4]) is income
        assert args[5] is (checkpoint if income else decision)
        assert ("decision_scope" in kwargs) is not income
        raise ScopeSelected("attempt")

    def decision():
        pass

    view = SimpleNamespace(portfolio_projection=lambda **kwargs: {}, checkpoint=checkpoint,
                           layout_proof=layout_proof, decision_checkpoint=decision, decision_scope=object())
    monkeypatch.setattr(etf_events, "share_events", lambda *a, **k: [])
    monkeypatch.setattr(etf_research, "_trial_path", lambda *a: None)
    monkeypatch.setattr(etf_threshold_reports, "require_fresh", lambda *a: None)
    monkeypatch.setattr(etf_research, "_portfolio_income", lambda *a, **k: evidence)
    monkeypatch.setattr(etf_research, "_attempt", stop)
    with pytest.raises(ScopeSelected, match="attempt"):
        etf_research._run(None, args, view, meta, selection, {"dataset_id": "invented"}, plan, package)
