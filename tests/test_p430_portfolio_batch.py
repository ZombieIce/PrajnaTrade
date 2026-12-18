"""Prototype tests: a single still-authorized view, never persistent reuse."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from test_v2_etf_external_strategy import FIVE
from test_v2_etf_portfolio import DAYS, ZERO_COST, cell, conversion, halt, projection
from test_v2_observed_discovery import MACOS

from prajna_core.data import etf_portfolio as portfolio
from prajna_core.registry.portfolio import preview_portfolio_package


def inputs():
    data = projection(FIVE)
    split = FIVE[0]
    data["share_events"] = [conversion(split, DAYS, ratio="2")]
    halt(data, split, DAYS[2])
    for day in DAYS[3:]:
        for field in ("etf_close", "etf_open"):
            cell(data, split, day, field)["value"] = "5"
    halt(data, FIVE[-1], DAYS[3])
    a = preview_portfolio_package("first", FIVE, parameters={
        "weights": dict.fromkeys(FIVE, .2), "frequency": "monthly",
    })
    b = preview_portfolio_package("second", FIVE, parameters={
        "weights": dict(zip(FIVE, [.3, .1, .2, .2, .2], strict=True)), "frequency": "quarterly",
    })
    return data, a, b


@pytest.fixture
def no_worker(monkeypatch):
    """For fast cache-contract probes only. A separate native isolation case tests the real engine."""
    monkeypatch.setattr(portfolio.RestrictedRunner, "check_available", lambda self: None)

    @contextmanager
    def replay(self):
        from prajna_core.registry.portfolio_example import decide

        def decision(context, state, *, history):
            return decide(context, state, self._parameters)

        yield decision

    monkeypatch.setattr(portfolio.PackageDecision, "replay", replay)


@pytest.fixture
def counts(monkeypatch):
    calls = []
    actual = portfolio._ledger

    def spy(name, *args, **kwargs):
        calls.append(name)
        return actual(name, *args, **kwargs)

    monkeypatch.setattr(portfolio, "_ledger", spy)
    return calls


def test_batch_reuses_verified_controls_but_not_new_basis(no_worker, counts):
    data, a, b = inputs()
    with portfolio.portfolio_batch(data, checkpoint=lambda: None) as run:
        first = run(a, options=ZERO_COST)
        second = run(b, options=ZERO_COST)
        assert len(counts) == 4
        assert first["benchmark"] == second["benchmark"]
        assert first["research_identity"] != second["research_identity"]
        first["benchmark"]["equity_curve"][0]["cash"] = -123
        assert run(b, options=ZERO_COST) == second
        assert len(counts) == 5
        with pytest.raises(ValueError, match="universe"):
            run(preview_portfolio_package("bad", FIVE[:-1]), options=ZERO_COST)
        assert len(counts) == 5
        for controls in [
            {"options": {**ZERO_COST, "transaction_cost_bps": 4}},
            {"options": ZERO_COST, "include_cash": True},
            {"options": ZERO_COST, "score_start": DAYS[1]},
        ]:
            result = run(a, **controls)
            assert result["research_identity"] != second["research_identity"]
        assert len(counts) == 14
        # A bounded cache does not retain all controls for a heterogeneous matrix.
        assert run(b, options=ZERO_COST) == second
        assert len(counts) == 17
    with pytest.raises(RuntimeError, match="closed"):
        run(a)
    changed = projection(FIVE)
    with portfolio.portfolio_batch(changed, checkpoint=lambda: None) as other:
        assert other(a, options=ZERO_COST)["benchmark"] != second["benchmark"]
    assert len(counts) == 20


def test_batch_does_not_mask_revocation_or_unsettled_baselines(no_worker, counts):
    data, a, b = inputs()
    revoked = False

    def checkpoint():
        if revoked:
            raise RuntimeError("lease revoked")

    with portfolio.portfolio_batch(data, checkpoint=checkpoint) as run:
        run(a)
        revoked = True
        with pytest.raises(RuntimeError, match="lease revoked"):
            run(b)
    assert len(counts) == 3
    rejected = projection(FIVE)
    rejected["observations"] = [row for row in rejected["observations"] if row["field"] != "etf_open"]
    with portfolio.portfolio_batch(rejected, checkpoint=lambda: None) as run:
        first, second = run(a), run(b)
        assert first["status"] == second["status"] == "partial"
        assert not first["benchmark"]["settled"] and not second["buy_hold"]["settled"]
    assert len(counts) == 9


def test_batch_prototype_is_synthetic_and_owner_thread_only(no_worker, counts):
    data, a, _ = inputs()
    with pytest.raises(ValueError, match="synthetic"):
        with portfolio.portfolio_batch({**data, "data_kind": "real"}, checkpoint=lambda: None):
            pytest.fail("Prototype opened outside its synthetic scope")
    with portfolio.portfolio_batch(data, checkpoint=lambda: None) as run:
        # A caller must not share an active view's authority across worker threads.
        with ThreadPoolExecutor(max_workers=1) as pool:
            submitted = pool.submit(run, a)
            with pytest.raises(RuntimeError, match="owning Discovery caller"):
                submitted.result(timeout=5)
        source_before = run(a)
        data["observations"].clear()
        assert run(a) == source_before
    assert len(counts) == 4


@pytest.mark.isolation
@MACOS
def test_batch_exact_full_reports_against_real_mac_isolation(tmp_path, counts):
    from prajna_core.registry import load_package
    from prajna_core.registry.portfolio import create_portfolio_package

    data, a, _ = inputs()
    create_portfolio_package(tmp_path, "outside", FIVE)
    directory = tmp_path / "outside"
    (directory / "strategy/decision.py").write_text("""from prajna_core.contracts import TargetAllocationIntent


def decide(context, state, params):
    if context.last_filled_target is not None:
        return TargetAllocationIntent(), state
    return TargetAllocationIntent(weights={"510360": 0.5, "CASH": 0.5}), state
""")
    b = load_package(directory)
    independent = [portfolio.run_portfolio(data, package, checkpoint=lambda: None) for package in (a, b)]
    assert len(counts) == 6
    with portfolio.portfolio_batch(data, checkpoint=lambda: None) as run:
        batched = [run(package) for package in (a, b)]
    assert len(counts) == 10
    assert batched == independent
    assert all(report["status"] == "completed" for report in batched)
    assert all(report["candidate"]["metrics"]["fees"] > 0 for report in batched)
    assert all(report["benchmark"]["share_changes"] for report in batched)
    assert any(row["reason"] == "confirmed_halt" for row in batched[0]["candidate"]["valuation_issues"])
