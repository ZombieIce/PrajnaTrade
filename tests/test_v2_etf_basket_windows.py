"""#438: preserve a frozen open interval; calendar extensions are not new Discovery days."""
import pytest

from prajna_core.data.etf_basket_windows import inherited_sessions


def cal(start, stop, *, closed=()):
    return [{"date": f"2026-12-{i:02}", "open_exchanges": [] if i in closed else ["SSE", "SZSE"]}
            for i in range(start, stop + 1)]


def test_extension_and_narrowing_use_original_open_sessions_only():
    original = cal(1, 15, closed=(5, 6, 12, 13))
    new = cal(1, 17, closed=(5, 6, 12, 13))
    opened = [r["date"] for r in original if r["open_exchanges"] and r["date"] <= "2026-12-10"]
    selection = {"start": "2026-12-03", "end": "2026-12-17", "as_of": "2026-12-17T15:31:00+08:00"}
    assert inherited_sessions(original, new, opened, selection) == opened[2:]
    with pytest.raises(ValueError, match="calendar"):
        inherited_sessions(original, cal(1, 17, closed=(5, 6, 11, 12, 13)), opened, selection)


def test_selection_prefers_most_recent_generation_within_single_verified_root():
    from prajna_core.data.etf_basket_windows import parent_candidates

    def row(k, parent=None, symbols=("a", "b")):
        return {"cycle_id": k, "name": k, "authorization": {"workspace_ref": "me", "purpose": "historical_discovery",
                "selection": {"symbols": list(symbols)}, **({"inherit_cycle": parent} if parent else {})}}
    rows = [row("base"), row("five", "base"), row("thirteen", "five")]
    assert parent_candidates(rows, {"me"}, None) == [rows[2]]
    assert parent_candidates(rows, {"me"}, "five") == [rows[1]]
    assert parent_candidates([*rows, row("other")], {"me"}, None) == [rows[2], row("other")]
    assert parent_candidates(rows, {"someone-else"}, None) == []
