"""Local read-only dashboard. No actual account, worker or provider."""
import pytest

from prajna_core.shadow import cli, dashboard


def sample(index=0):
    if index == 3:
        raise ValueError("private error detail")
    return {"data_kind": "synthetic", "symbols": ["511260"], "weights": {"511260": 1},
            "curve": [{"date": "2026-12-24", "tracking": 100, "backtest": 100},
                      {"date": "2026-12-25", "tracking": 103, "backtest": 104}],
            "reason": "</script>unsafe"}


def test_standalone_visible_result_and_fault_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard, "snapshot", lambda: dashboard.catalog(sample))
    monkeypatch.setattr(cli, "resolve_workspace", lambda *_: pytest.fail("real root"))
    path = tmp_path/"board.html"
    assert cli.main(["dashboard", "--demo", "--export", str(path)]) == 0
    html = path.read_text()
    assert "基本盘" in html and "</script>unsafe" not in html
    assert "private error detail" not in html and "样例不可用" in html
    assert not any(key in html for key in ("__MODEL__", "__BOARD_JS__", "__MODEL_JS__", "__STYLE__"))
    assert cli.main(["dashboard", "--demo", "--export", str(path)]) == 2
    assert html == path.read_text()


def test_only_demo_results_are_selectable_and_quote_selection_is_bounded():
    rows = dashboard.catalog(lambda i: dict(sample(0), data_kind="real" if i == 2 else "synthetic"))
    assert len(rows) == 10 and rows[2]["error"] and "curve" not in rows[2]
    assert dashboard.requested_symbols(rows, ["s01", "s03", "s04", "s01"]) == ["511260"]
    for ids in ([], ["s11"], {"s01": True}, ["511260"]):
        with pytest.raises(ValueError):
            dashboard.requested_symbols(rows, ids)
