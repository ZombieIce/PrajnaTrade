"""An explicit interval restricts a named Development dataset, never a new split."""

import json

import pytest
from test_personal_etf_cross_basket_report import operator as operator
from test_workspace_setup import platform as platform

from prajna_core import discovery


@pytest.mark.parametrize("selection", [
    ["--symbols", "511260"],
    ["--research-grant", "study"],
    ["--dataset", "basket", "--dividends", "reviewed"],
    ["--dataset", "basket", "--dividends", "research", "--income-version", "version"],
    ["--dataset", "basket", "--validation-evidence"],
    ["--dataset", "basket", "--validation-original-run", "old"],
])
def test_other_etf_runs_require_preview_before_workspace_access(selection, capsys):
    with pytest.raises(SystemExit) as error:
        discovery.main(["etf", "run", *selection, "--strategy", "demo", "--run", "sample"])
    assert error.value.code == 2
    assert "--preview-id" in capsys.readouterr().err


def test_explicit_scoring_requires_both_endpoints_and_a_named_dataset(tmp_path, capsys):
    from test_v2_factor_fixed import record_workspace

    record_workspace(tmp_path)
    common = ("--workspace", str(tmp_path), "preview", "--strategy", "demo")
    for args in [
        ("--score-start", "2025-01-03", "--dataset", "basket"),
        ("--score-end", "2025-01-06", "--dataset", "basket"),
        ("--score-start", "2025-01-03", "--score-end", "2025-01-06", "--symbols", "511260"),
    ]:
        assert discovery.main(["etf", *common, *args]) == 2
        assert "require" in json.loads(capsys.readouterr().out)["error"]


def test_window_uses_frozen_trading_sessions_and_exact_warmup():
    from prajna_core.data.etf_scoring_window import scoring_sessions

    warm, dev = ["2024-03-07", "2024-03-08"], ["2024-03-11", "2024-03-12", "2024-03-13", "2024-03-14"]
    assert scoring_sessions(warm, dev, dev[1], dev[2]) == ([warm[-1], dev[0]], dev[1:3])
    assert scoring_sessions([], dev, dev[1], dev[2]) == ([], dev[1:3])
    for start, end in [(warm[-1], dev[1]), ("2024-03-10", dev[2]), (dev[2], dev[1]),
                       (dev[0], dev[0]), (dev[0], "2024-03-15")]:
        with pytest.raises(ValueError):
            scoring_sessions(warm, dev, start, end)


@pytest.mark.usefixtures("isolated_market_roots")
@pytest.mark.parametrize("platform", [True], indirect=True)
def test_explicit_window_selects_only_its_frozen_dates_and_preserves_default_preview(
    tmp_path, capsys, monkeypatch, platform,
):
    from cli_helpers import data_report
    from test_v2_etf_builds import no_payload
    from test_workspace_setup import initialize

    from prajna_core.data.etf_personal_fixture import FIXTURE_NAME

    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    data_report(ws, capsys, "etf-dataset", "--name", "example", "--fixture", FIXTURE_NAME)
    cut = ("etf-dataset", "--name", "example", "--warmup", "4", "--discovery-end", "2024-03-08")
    with no_payload(monkeypatch):
        planned = data_report(ws, capsys, *cut)
        data_report(ws, capsys, *cut, "--confirm", planned["preview_id"])
        base = ("--workspace", str(ws), "preview", "--dataset", "example", "--strategy", "demo", "--template", "fixed")

        def preview(*args, code=0):
            assert discovery.main(["etf", *base, *args]) == code
            return json.loads(capsys.readouterr().out)

        full = preview()
        span = ("--score-start", "2024-02-26", "--score-end", "2024-03-01")
        subset = preview(*span)
        assert subset["warmup"] == ["2024-02-20", "2024-02-21", "2024-02-22", "2024-02-23"]
        assert subset["development"] == ["2024-02-26", "2024-02-27", "2024-02-28", "2024-02-29", "2024-03-01"]
        assert all(row["sessions"] == 9 for row in subset["coverage"].values())
        assert subset["dataset_id"] == full["dataset_id"] and subset["preview_id"] != full["preview_id"]
        assert preview() == full
        run = ["etf", "--workspace", str(ws), "run", "--dataset", "example", "--strategy", "demo",
               "--template", "fixed", "--run", "refused"]
        for wrong in ("", "wrong", full["preview_id"]):
            assert discovery.main([*run, *span, "--preview-id", wrong]) == 2
            assert "Preview" in json.loads(capsys.readouterr().out)["error"]
        assert not (ws / "PrajnaStrategies" / "demo").exists()
        risk = ["etf", "--workspace", str(ws), "preview", "--dataset", "example", "--strategy", "risk",
                         "--template", "inverse_volatility", "--parameters", '{"window":120}', *span]
        assert discovery.main(risk) == 2
        assert "Insufficient fixed warmup" in json.loads(capsys.readouterr().out)["error"]
        checked = preview(*span, "--dividends", "reviewed")
        assert not checked["dividend_evidence"]["complete"]
        assert "price_return_only" in checked["limitations"]
        for bad in (("2024-02-25", "2024-03-01"), ("2024-03-08", "2024-03-11"),
                    ("2024-02-13", "2024-03-01")):
            assert preview("--score-start", bad[0], "--score-end", bad[1], code=2)["status"] == "blocked"
            assert discovery.main([*run, "--score-start", bad[0], "--score-end", bad[1]]) == 2
            assert json.loads(capsys.readouterr().out)["status"] == "blocked"


def test_cross_basket_restore_uses_scored_window_of_each_signed_receipt(operator, capsys):
    from test_personal_etf_cross_basket_report import DAYS, arguments

    from prajna_core.data import etf_research

    _, rows, _ = operator
    row = rows["twelve"]
    row.update(scoring_window={"start": DAYS[1], "end": DAYS[-1], "initial_state": "initial_cash_no_positions"},
               warmup=DAYS[:1], score_start=DAYS[1], development=DAYS[1:], dev_calendar=DAYS[1:])
    for key in ("candidate", "benchmark", "buy_hold"):
        row[key]["equity_curve"] = row[key]["equity_curve"][1:]
    args = arguments("--dataset-run", "twelve/a", "--dataset-run", "thirteen/b")
    assert etf_research.dispatch(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["scored_calendar"] == DAYS[1:]
    assert result["trials"][0]["recorded_window"]["warmup_status"] == "verified"
    row["warmup"] = row["frozen_warmup"]
    assert etf_research.dispatch(args) == 2
