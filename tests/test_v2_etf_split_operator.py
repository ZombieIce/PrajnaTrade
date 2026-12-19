"""No-write, installed ETF operator preview of prospective date policies."""

import pytest
from test_v2_etf_prepare import granted
from test_v2_etf_research_bridge import operator, raw_operator  # noqa: F401
from test_v2_native_etf_cycle_plan import SESSIONS

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def _args(request, verb):
    return ("etf", verb, "--name", request["name"], "--research-grant", request["research_grant"],
            "--strategy", "mix", "--template", "permanent", "--warmup", "2")


def test_installed_split_preview_is_prospective_and_never_writes(tmp_path, capsys, operator):  # noqa: F811
    roots, request = granted(tmp_path, capsys)
    (tmp_path / "PrajnaStrategies").mkdir()
    options = dict(program="prajna-discovery", allowed=set())
    before = set(roots.data.rglob("*"))
    preview = _args(request, "preview")
    default = operator(*preview, **options)
    by_date = operator(*preview, "--discovery-end", "2024-04-06", "--dividends", "reviewed", **options)
    by_percent = operator(*preview, "--discovery-percent", "20", **options)
    assert default["development"][-1] > "2024-04-05"
    assert default["validation_overlap_status"] == "known" and default["validation_overlap_count"] == 0
    for plan in (by_date, by_percent):
        assert plan["window"]["score_start"] == SESSIONS[3]
        assert plan["window"]["score_end"] == SESSIONS[4]
        assert plan["window"]["warmup_start"] == SESSIONS[1]
        assert plan["scoring_sessions"] == plan["warmup_sessions"] == 2
        assert "authorized_interval" not in plan["window"]
        assert all("session_issues" not in row for row in plan["coverage"].values())
        assert plan["split_preview_only"] and not plan["formal_validation_eligible"]
        assert plan["validation_overlap_status"] == "unknown" and plan["validation_overlap_count"] is None
        assert not {"preview_id", "validation", "validation_boundary", "development", "warmup",
                    "share_events", "dividend_evidence", "package", "parameters"} & plan.keys()
    short = operator(*preview, "--holdout-years", "1", **options, code=3)
    assert short["status"] == "partial" and short["split_preview_only"] and "blocking" not in short
    assert set(roots.data.rglob("*")) == before


def test_installed_preview_options_are_mutually_exclusive_and_invalid_input_does_not_write(
    tmp_path, capsys, raw_operator, operator,  # noqa: F811
):
    roots, request = granted(tmp_path, capsys)
    (tmp_path / "PrajnaStrategies").mkdir()
    before = set(roots.data.rglob("*"))
    options = dict(program="prajna-discovery")
    preview = _args(request, "preview")
    refused = raw_operator(*preview, "--discovery-end", SESSIONS[4], "--holdout-years", "1", **options)
    assert refused.returncode == 2 and "not allowed" in refused.stderr
    refused = raw_operator(*_args(request, "run"), "--run", "trial", "--preview-id", "a" * 64,
                           "--discovery-end", SESSIONS[4], **options)
    assert refused.returncode == 2 and "unrecognized arguments" in refused.stderr
    for flag, value in (("--discovery-percent", "100"), ("--holdout-years", "-1"),
                        ("--discovery-end", "2024-04-31")):
        assert operator(*preview, flag, value, **options, code=2)["status"] == "blocked"
    assert set(roots.data.rglob("*")) == before


def test_installed_explicit_split_cannot_replan_existing_or_inherited_cycle(tmp_path, capsys, operator):  # noqa: F811
    from prajna_core.data.etf_prepare import prepare_etf_discovery

    roots, request = granted(tmp_path, capsys)
    (tmp_path / "PrajnaStrategies").mkdir()
    frozen = prepare_etf_discovery(roots, **request)
    folder = roots.data / "market_data" / "daily_cycles" / "native-etf"
    before = {p.name: p.read_bytes() for p in folder.glob("*.json")}
    assert len(before) == 1
    preview = _args(request, "preview")
    options = dict(program="prajna-discovery", allowed=set())
    operator(*preview, "--discovery-percent", "20", **options, code=2)
    operator(*preview, "--discovery-end", SESSIONS[4], "--inherit-cycle", frozen["cycle_id"], **options, code=2)
    reopened = operator(*preview, **options)
    assert reopened["development"] == frozen["development"] and reopened["reused_cycle"]
    assert reopened["preview_id"] and not reopened.get("split_preview_only")
    assert {p.name: p.read_bytes() for p in folder.glob("*.json")} == before


def test_split_preview_assesses_only_dates_in_the_proposed_discovery_prefix(tmp_path, capsys, monkeypatch):
    from prajna_core.data.etf_prepare import preview_etf_discovery
    from prajna_core.data.etf_research_builds import ETFResearchAccess
    from test_v2_etf_builds import no_payload

    roots, request = granted(tmp_path, capsys)
    before = set(roots.data.rglob("*"))
    assess = ETFResearchAccess.assess
    checked = []

    def bounded(access, selected):
        assert selected["end"] <= "2024-04-05"
        checked.append((selected["start"], selected["end"]))
        return assess(access, selected)

    monkeypatch.setattr(ETFResearchAccess, "assess", bounded)
    with no_payload(monkeypatch):
        preview = preview_etf_discovery(roots, **request, split={"discovery_end": "2024-04-06"})
    assert preview["development"] == SESSIONS[3:5]
    assert checked and checked[-1][1] == SESSIONS[4]
    assert set(roots.data.rglob("*")) == before
