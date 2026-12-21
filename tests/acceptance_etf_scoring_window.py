"""Installed operator rehearsal; two invented fixed-price SDK series, no provider connection."""

import json
from datetime import date, timedelta

import pytest
from acceptance_personal_thirteen_installed import installed_console, opening_allowlist
from cli_helpers import data_report
from test_v2_etf_basket_continuity import invented_basket_history
from test_v2_etf_history import history
from test_v2_etf_history import transfers as transfers
from test_v2_observed_discovery import MACOS
from test_workspace_setup import initialize
from test_workspace_setup import platform as platform


def assert_fixed_price_book(report, days, symbols):
    # Independently worked example: buy 500 units of each of two ETFs at
    # 10.002 (2 bp slippage on 10), with a 1 bp fee. All closes are 9.
    opts = {"initial_cash": 10050, "slippage_bps": 2, "transaction_cost_bps": 1}
    assert report["options"] == opts and report["development"] == days
    for book in [report["candidate"], report["benchmark"], report["buy_hold"]]:
        assert [(t["symbol"], t["date"], t["side"], t["quantity"]) for t in book["fills"]] == [
            (s, days[1], "buy", 500) for s in sorted(symbols)
        ]
        assert book["metrics"]["fees"] == pytest.approx(1.0002)
        assert book["metrics"]["slippage"] == pytest.approx(2)
        assert [p["date"] for p in book["equity_curve"]] == days
        for i, row in enumerate(book["equity_curve"]):
            assert row["shares"] == dict.fromkeys(symbols, 500 if i else 0)
            assert row["cash"] == pytest.approx(46.9998 if i else 10050)
            assert row["nav"] == pytest.approx(9046.9998 if i else 10050)


@pytest.mark.isolation
@MACOS
@pytest.mark.usefixtures("isolated_market_roots")
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_installed_120_session_two_subwindows_without_unused_market_payloads(tmp_path, capsys, platform, transfers):
    ws = tmp_path / "synthetic_personal"
    assert initialize(ws, platform).returncode == 0
    (ws / ".prajna/defaults.json").write_text(json.dumps({"initial_cash": 10050}))
    start = date(2024, 1, 1)
    days = [day.isoformat() for n in range(194) if (day := start + timedelta(days=n)).weekday() < 5]
    symbols = ["510360", "518880"]
    invented_basket_history(transfers, listed=days[0])
    intake = history(ws, capsys, "--dataset", "invented", "--execute", "--personal-research", "--symbols", *symbols,
                     start=days[0], end=days[-1])
    assert len(transfers) == 2  # Both provider calls went to the in-memory SDK double.
    cut = ("etf-dataset", "--name", "invented", "--warmup", "120", "--discovery-end", days[131])
    proposed = data_report(ws, capsys, *cut)
    frozen = data_report(ws, capsys, *cut, "--confirm", proposed["preview_id"])
    assert frozen["development"] == {"start": days[120], "end": days[131], "sessions": 12}
    authority = ("--dataset", "invented", "--dataset-version", frozen["dataset_id"])
    invoke = installed_console(ws, tmp_path / "audit")

    def command(*args, **kw):
        return invoke("prajna-discovery", "etf", *args, **kw)

    spec = ("--strategy", "demo", "--template", "fixed")
    parent = command("preview", *authority, *spec, allowed=set())
    assert parent["warmup"] == days[:120] and "scoring_window" not in parent
    # --run names remain local to the same parent but never identify/overwrite its old receipt.
    outputs = []
    for name, first, last in (("parent", 120, 131), ("explicit_full", 120, 131),
                               ("early", 121, 123), ("repeat", 121, 123), ("late", 126, 128)):
        bounds = () if name == "parent" else ("--score-start", days[first], "--score-end", days[last])
        args = (*authority, *spec, *bounds)
        plan = command("preview", *args, allowed=set())
        assert plan["warmup"] == days[first - 120:first] and plan["development"] == days[first:last + 1]
        allowed = opening_allowlist(ws / "PrajnaData", intake["etf_handoff_version"],
                                    visible=days[first - 120:last + 1], reserved=days[last + 1:])
        if name == "late":
            command("run", *args, "--run", name, "--preview-id", outputs[-1]["preview_id"], allowed=set(), expect=2)
        report = command("run", *args, "--run", name, "--preview-id", plan["preview_id"], allowed=allowed)
        assert report["status"] == "completed" and not report["formal_validation_eligible"] and not report["shadow_eligible"]
        assert report["frozen_warmup"] == days[:120] and report["frozen_development"] == days[120:132]
        assert report["dataset_id"] == frozen["dataset_id"]
        assert_fixed_price_book(report, days[first:last + 1], symbols)
        assert command("resume", *authority, "--run", name, allowed=set()) == report
        outputs.append(report)
        spec = ("--strategy", "demo")  # Reuse the same package; no further writes to the user's strategy.
    parent_result, explicit, early, repeat, late = outputs
    assert all(parent_result[key] == explicit[key] for key in ("candidate", "benchmark", "buy_hold"))
    assert len({r["research_identity"] for r in (parent_result, explicit, early, late)}) == 4
    assert early["research_identity"] == repeat["research_identity"]
    assert command("compare", *authority, "--run", "early", "repeat", "--robustness", allowed=set())[
        "parameter_robustness"]["scoring"]["sessions"] == 3
    command("compare", *authority, "--run", "early", "late", allowed=set(), expect=2)
    command("preview", *authority, *spec, "--score-start", days[130], "--score-end", days[132], allowed=set(), expect=2)
    assert command("resume", *authority, "--run", "parent", allowed=set()) == parent_result
