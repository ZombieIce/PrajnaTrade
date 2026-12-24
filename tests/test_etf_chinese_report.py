"""Chinese operator HTML, from two existing sealed synthetic ledgers only."""

from test_v2_etf_research_bridge import raw_operator  # noqa: F401
from test_v2_etf_research_html import authorized_trial  # noqa: F401


def test_installed_chinese_dashboard_reconciles_single_and_comparison(authorized_trial, raw_operator):  # noqa: F811
    (name, cycle, grant), report = authorized_trial
    for verb, runs in (("resume", ["first"]), ("compare", ["first", "second"])):
        page = raw_operator("etf", verb, "--name", name, "--cycle", cycle, "--research-grant", grant,
                            "--run", *runs, "--format", "html", program="prajna-discovery", allowed=set())
        assert page.returncode == 3, page.stderr or page.stdout
        for expected in ('lang="zh-CN"', "净值", "回撤", "价格收益", "年度收益", "成交明细",
                         "目标权重", "实际持仓", 'type="checkbox"', 'type="radio"', "已封存",
                         report["dev_calendar"][0], "112.50", "1.38", "2.76", "511260", "202.34"):
            assert expected in page.stdout
        for forbidden in ("OMIT-FILL-ROW", "OMIT-UNRELATED-PAYLOAD", grant, "<script", "<img"):
            assert forbidden not in page.stdout
        if verb == "compare":
            assert "second" in page.stdout and "共同计分区间" in page.stdout


def test_compare_reads_each_sealed_receipt_exactly_once(authorized_trial, tmp_path, capsys, monkeypatch):  # noqa: F811
    from prajna_core.data import etf_research_reports
    from prajna_core.discovery import main

    (name, cycle, grant), _ = authorized_trial
    restored = []
    restore = etf_research_reports.restore

    def counted(path, binding, checkpoint):
        restored.append(path.name)
        return restore(path, binding, checkpoint)

    monkeypatch.setattr(etf_research_reports, "restore", counted)
    args = ["etf", "--workspace", str(tmp_path), "compare", "--name", name, "--cycle", cycle,
            "--research-grant", grant, "--run", "first", "second", "--format", "html"]
    assert main(args) == 3
    assert restored == ["first", "second"] and "共同计分区间" in capsys.readouterr().out


def test_derived_periods_and_drawdown_are_reconciled_with_opening_cash_and_gaps():
    from prajna_core.data.etf_report_dashboard import project

    days = ["2024-12-30", "2024-12-31", "2025-01-02", "2025-01-03"]
    receipt = {"run_name": "example", "score_start": days[0], "dev_calendar": days, "symbols": ["511260"],
               "options": {"initial_cash": 100}, "execution_policy": {"return_basis": "unadjusted_price_only"},
               "status": "completed", "candidate": {"settled": True, "metrics": {"raw_price_return": .2},
                   "equity_curve": [{"date": day, "nav": nav} for day, nav in zip(days, (80, 100, 125, 120), strict=True)]}}
    r = project(receipt)["roles"][0]
    assert [round(d, 3) for d in r["draw"]] == [-.2, 0, 0, -.04]
    assert [round(v[-1], 3) for v in r["annual"]] == [0, .2]
    receipt["candidate"]["equity_curve"][1]["nav"] = None
    r = project(receipt)["roles"][0]
    assert r["draw"][1:] == [None, None, None] and all(v[-1] is None for v in r["annual"])


def test_outside_nav_does_not_contradict_robustness_panel_or_expose_point(authorized_trial, raw_operator):  # noqa: F811
    import json

    (name, cycle, grant), _ = authorized_trial
    args = ("etf", "compare", "--name", name, "--cycle", cycle, "--research-grant", grant,
            "--run", "intact", "outside", "duplicate", "--robustness")
    options = {"program": "prajna-discovery", "allowed": set()}
    raw = raw_operator(*args, **options)
    assert raw.returncode == 3
    robustness = json.loads(raw.stdout)["parameter_robustness"]["observed_trials"]
    good, bad, duplicate = [t["accounts"]["candidate"]["annual"][0] for t in robustness]
    assert good["return"] == .125 and bad["return"] is None
    assert bad["reason"] == "nav_outside_scoring_interval"
    assert duplicate["return"] is None and duplicate["reason"] == "duplicate_nav_session"
    page = raw_operator(*args, "--format", "html", **options)
    assert page.returncode == 3
    for run, value in (("intact", "12.50%"), ("outside", "未记录"), ("duplicate", "未记录")):
        detail = page.stdout.split(f"<summary>{run} · 研究策略", 1)[1].split("</details>", 1)[0]
        assert f"<td>{value}</td>" in detail.split("</table>", 1)[0]
    assert "nav_outside_scoring_interval" in page.stdout
    assert "987654321" not in page.stdout
    assert 'curve-3"><title>' not in page.stdout and 'curve-6"><title>' not in page.stdout
    assert 'curve-0"><title>' in page.stdout and 'curve-5"><title>' in page.stdout
    assert "净值序列超出计分区间" in page.stdout and "净值日期重复" in page.stdout
