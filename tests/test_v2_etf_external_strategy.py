"""External Python emits targets; isolation, accounting and reporting belong to Discovery."""

import json
import random
import runpy
import shutil
import sys
from datetime import date, timedelta
from types import ModuleType

import pytest
import yaml
from cli_helpers import repo_root

from prajna_core.registry import load_package
from prajna_core.registry.portfolio import create_portfolio_package

THREE = ("511260", "513300", "518880")
FIVE = tuple(sorted((*THREE, "510360", "512100")))
EXAMPLE = repo_root() / "examples/strategies/external_etf_blend/decision.py"


def external(root, symbols, window):
    root.mkdir(parents=True, exist_ok=True)
    name = "external_mix"
    package = create_portfolio_package(root, name, symbols, template="erc", parameters={"window": window})
    entry = root / name / "strategy/decision.py"
    entry.rename(entry.with_name("risk_base.py"))
    shutil.copyfile(EXAMPLE, entry)
    # Seal our own parameter contract as well as our Python; the receipt
    # must not label this decision "erc" merely because we reuse its solver.
    directory = entry.parents[1]
    manifest = yaml.safe_load((directory / "manifest.yaml").read_text())
    schema = manifest["parameter_schema"]
    del schema["properties"]["template"], schema["properties"]["cash_weight"]
    schema["properties"]["frequency"]["enum"] = ["monthly", "quarterly"]
    schema["required"] = ["window", "frequency"]
    (directory / "manifest.yaml").write_text(yaml.safe_dump(manifest))
    (directory / "config/parameters.json").write_text(json.dumps({"frequency": "monthly", "window": window}))
    edited = load_package(directory)
    assert package.identity() != edited.identity()
    return edited


def example_module(root, monkeypatch, window):
    """Unit-test trusted example source without leaving a plugin import behind."""
    external(root, FIVE, window)
    package_dir = root / "external_mix/strategy"
    namespace = ModuleType("strategy")
    namespace.__path__ = [str(package_dir)]
    helper = ModuleType("strategy.risk_base")
    helper.__dict__.update(runpy.run_path(str(package_dir / "risk_base.py")))
    monkeypatch.setitem(sys.modules, "strategy", namespace)
    monkeypatch.setitem(sys.modules, "strategy.risk_base", helper)
    return runpy.run_path(str(package_dir / "decision.py"))


def test_proportional_cap_and_infeasible_inputs(tmp_path, monkeypatch):
    capped = example_module(tmp_path, monkeypatch, 20)["capped"]
    for raw, expected in [
        ([.2] * 5, [.2] * 5),
        ([.5, .3, .2, 0, 0], [.4, .36, .24, 0, 0]),
        ([.8, .1, .05, .03, .02], [.4, .3, .15, .09, .06]),
        ([.7, .25, .03, .01, .01], [.4, .4, .12, .04, .04]),
    ]:
        assert capped(raw, .4) == pytest.approx(expected)
        assert sum(capped(raw, .4)) == pytest.approx(1)
    for raw in ([.5, .5], [.6, .4, 0, 0, 0], [float("nan"), .3, .3, .4], [.4, .4, .4]):
        with pytest.raises(ValueError, match="infeasible"):
            capped(raw, .4)


def test_derived_sharpe_is_not_a_reported_field_or_a_missing_value_imputation():
    sharpe = runpy.run_path(str(EXAMPLE.with_name("scoring.py")))["derived_sharpe"]

    def ledger(values, *, settled=True):
        return {"settled": settled, "equity_curve": [{"nav": v} for v in values]}

    # Independent gold: returns 10%, 20%, mean .15, sample SD sqrt(.005).
    assert sharpe(ledger([100, 110, 132])) == pytest.approx(.15 / .005**.5 * 252**.5)
    for values in ([100, 100, 100], [100, 111], [100, None, 132]):
        assert sharpe(ledger(values)) is None
    assert sharpe(ledger([100, 110, 132], settled=False)) is None


def sessions(count):
    day = date(2024, 1, 11)
    result = []
    while len(result) < count:
        if day.weekday() < 5:
            result.append(day.isoformat())
        day += timedelta(days=1)
    return result


def synthetic_prices(symbols, days):
    randomizer = random.Random(415)
    levels = dict.fromkeys(symbols, 10.0)
    result = {}
    for day in days:
        common = randomizer.gauss(0, .001)
        for i, symbol in enumerate(symbols):
            shock = (.2 * common + randomizer.gauss(0, .001)) * (0.1 if i == 0 else i)
            levels[symbol] *= 1 + shock
            result[symbol, day] = format(levels[symbol], ".6f")
    return result


def assert_mix(report, window):
    ledger = report["candidate"]
    assert report["status"] == "completed", report.get("reason", ledger["metrics"])
    assert ledger["metrics"]["fees"] > 0 and ledger["fills"]
    signal = ledger["signals"][0]
    note = signal["strategy_note"]
    assert note["method"] == "external_half_iv_half_erc" and note["window"] == window
    assert note["before_cap"] == pytest.approx([
        (x + y) / 2 for x, y in zip(note["erc"], note["inverse_volatility"], strict=True)
    ])
    assert note["erc"] != pytest.approx(note["inverse_volatility"])
    assert set(note["observed_closes"].values()) == {window + 1}
    assert set(note["halt_marks"].values()) == {0}
    weights = signal["weights"]
    assert max(weights.values()) == pytest.approx(.4)
    assert sum(weights.values()) == pytest.approx(1)
    assert ledger["fills"][0]["date"] > signal["date"]


@pytest.mark.parametrize("window", [20, 60, 120])
def test_external_decision_on_independent_orthogonal_gold(tmp_path, monkeypatch, window):
    from dataclasses import replace
    from math import cos, pi

    from test_v2_etf_portfolio import context

    # Five orthogonal, zero-mean cosine return streams. In each full period
    # both inverse volatility and ERC equal the supplied inverse amplitudes.
    expected_raw = [.60, .28, .06, .04, .02]
    decide = example_module(tmp_path, monkeypatch, 120)["decide"]
    prices = dict.fromkeys(FIVE, 10.0)
    histories = []
    for j in range(121):
        if j:
            for k, symbol in enumerate(FIVE):
                ret = .0002 / expected_raw[k] * cos(2 * pi * (k + 1) * j / 20)
                prices[symbol] *= 1 + ret
        histories.append({s: {"price": p, "basis": "observed_close"} for s, p in prices.items()})
    obs = {"valuation_history": [{"marks": row} for row in histories[:-1]],
           "same_session_valuations": histories[-1]}
    ctx = replace(context(), shares=dict.fromkeys(FIVE, 0), calendar_cursors={"observed_inputs": obs})
    target, state = decide(ctx, None, {"window": window, "frequency": "monthly"})
    assert state["note"]["inverse_volatility"] == pytest.approx(expected_raw)
    assert state["note"]["erc"] == pytest.approx(expected_raw)
    assert target.weights == pytest.approx(dict(zip(FIVE, [.4, .4, .1, 1/15, 1/30], strict=True)))
    assert set(state["note"]["observed_closes"].values()) == {window + 1}
