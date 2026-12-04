"""Synthetic mechanism checks through the offline Operator CLI."""

import json
import re
import subprocess

import pytest
from cli_helpers import ok, write_json
from cli_helpers import subprocess_cli as run
from test_etf_pool_cli import SSE_ETF, SZSE_ETF, etf_tracking_operator
from test_operator_etf_cli import operator_args


def dashboard(root, releases, *, overview=False):
    output, page = root / "dashboard.json", root / "dashboard.html"
    args = (
        "release", "overview" if overview else "report", *operator_args(root),
        "--output", str(output), "--html", str(page),
    )
    if overview:
        args += ("--data", str(root / "feed.json"), "--benchmark-release", releases[-1])
    for rid in releases if overview else releases[:1]:
        args += ("--release-id", rid)
    ok(run(*args))
    return json.loads(output.read_text()), page


def test_cli_dashboard_empty_and_scheduled_are_self_contained(tmp_path):
    _, sessions, _, _, releases, _, update = etf_tracking_operator(tmp_path)
    for committed in (False, True):
        if committed:
            ok(run(*update, "--date", sessions[0], clock_at=sessions[0] + "T16:00:00+08:00"))
        for overview in (False, True):
            report, page = dashboard(tmp_path, releases, overview=overview)
            text = page.read_text()
            assert 'id="tracking-data"' in text
            assert text.count('<canvas ') == 3
            assert "Porcelain" in text and "Slate Obsidian" in text
            assert "REAL" in text and "manual_tracking" in text
            assert SSE_ETF in text and SZSE_ETF in text
            assert "510300" not in text and "159915" not in text
            assert not re.search(r'(?:src|href)=["\'](?:https?:)?//', text)
            assert "prior_close" in text if committed else "insufficient_evidence" in text
            payload = json.loads(re.search(
                r'<script id="tracking-data" type="application/json">(.*?)</script>',
                text, re.S,
            )[1])
            assert payload["benchmark_release_id"] == (releases[-1] if overview else releases[0])
            assert payload["releases"][0]["pending_orders"]["status"] == (
                "scheduled" if committed else "insufficient_evidence"
            )
            scripts = re.findall(r"<script>(.*?)</script>", text, re.S)
            assert scripts
            for script in scripts:
                subprocess.run(["node", "--check"], input=script, text=True, check=True,
                               capture_output=True)
            if overview:
                assert payload["common_interval"] == report["common_interval"]


def test_cli_dashboard_portfolio_fills_and_deadline_alert_are_operational(tmp_path):
    _, sessions, _, _, releases, _, update = etf_tracking_operator(tmp_path)
    for session in sessions[:2]:
        ok(run(*update, "--date", session, clock_at=session + "T16:00:00+08:00"))
    report, page = dashboard(tmp_path, releases)
    text = page.read_text()
    operations = text.split('id="operations"', 1)[1].split("<details>", 1)[0]
    assert "Current portfolio" in operations and "Cash" in operations
    assert "Whole-lot fill ledger" in operations
    assert "Single frozen execution cost" in operations
    assert "Estimated target holdings" in operations and "prior_close" in operations
    assert "not executable prices or promised fills" in operations
    for position in report["latest_portfolio"]["positions"]:
        assert position["symbol"] in operations and str(position["shares"]) in operations
    for fill in report["rebalance_history"][0]["fills"]:
        assert str(fill["price"]) in operations and str(fill["fee"]) in operations
    for session in sessions[2:4]:
        ok(run(*update, "--date", session, clock_at=sessions[3] + "T16:00:00+08:00"))
    _, page = dashboard(tmp_path, releases, overview=True)
    text = page.read_text()
    before_audit = text.split("<details>", 1)[0]
    assert 'role="alert"' in before_audit and "missed_deadline" in before_audit
    assert sessions[3] in before_audit


@pytest.mark.parametrize("paused", [False, True])
def test_cli_dashboard_clean_hold_is_not_paused_evidence(tmp_path, paused):
    _, sessions, _, _, releases, feed, update = etf_tracking_operator(
        tmp_path, tracking_idle=not paused,
    )
    if paused:
        for row in feed["derived"]:
            if row["date"] == sessions[0]:
                row["available_at"] = sessions[0] + "T16:00:00+08:00"
        write_json(tmp_path / "feed.json", feed)
    ok(run(*update, "--date", sessions[0], clock_at=sessions[0] + "T16:01:00+08:00"))
    _, page = dashboard(tmp_path, releases)
    operations = page.read_text().split('id="operations"', 1)[1].split("<details>", 1)[0]
    assert ('data-pending-status="insufficient_evidence"' if paused
            else 'data-pending-status="none"') in operations
    assert ("SIGNAL_PAUSED" if paused else "Clean hold / no rebalance") in operations
    assert "Estimated target holdings" not in operations


def test_cli_dashboard_locked_calendar_and_escaped_review_for_browser(tmp_path):
    malicious = '</script><img src="https://invalid.example/leak" onerror="alert(1)"> & 审核'
    _, sessions, _, _, releases, _, update = etf_tracking_operator(
        tmp_path, future=["2026-12-07", "2027-01-08", "2027-02-08", "2027-03-08", "2027-04-08"],
        review_reason=malicious,
    )
    for session in sessions[:4]:
        ok(run(*update, "--date", session, clock_at=session + "T16:00:00+08:00"))
    ok(run(*update, "--release-id", releases[0], "--date", sessions[4],
           clock_at=sessions[4] + "T16:00:00+08:00"))
    _, single = dashboard(tmp_path, releases)
    single.rename(tmp_path / "single.html")
    document, page = dashboard(tmp_path, releases, overview=True)
    text = page.read_text()
    assert 'id="crosshair-tooltip"' in text
    assert malicious not in text and "&lt;/script&gt;&lt;img" in text
    assert document["common_interval"] == {
        "start": sessions[0], "end": sessions[3], "sessions": 4,
    }
    page.rename(tmp_path / "overview.html")
    (tmp_path / "dashboard.json").rename(tmp_path / "overview.json")


def test_cli_dashboard_audits_persisted_scheduler_and_dividend_records_read_only(tmp_path):
    _, sessions, _, _, releases, _, update = etf_tracking_operator(tmp_path, funded=True)
    for session in sessions[:3]:
        ok(run(*update, "--date", session, clock_at=session + "T16:00:00+08:00"))
    tick = run(
        "shadow", "tick", "--ledger", str(tmp_path / "ledger"),
        "--store", str(tmp_path / "trusted"), "--data", str(tmp_path / "feed.json"),
        "--calendar", str(tmp_path / "missing-calendar.json"),
        "--corrections-store", str(tmp_path / "snapshots"),
        clock_at=sessions[2] + "T16:00:00+08:00",
    )
    assert "INVALID_CALENDAR" in tick.stdout
    before = (tmp_path / "ledger" / "shadow.sqlite").read_bytes()
    for overview in (False, True):
        _, page = dashboard(tmp_path, releases, overview=overview)
        text = page.read_text()
        assert 'role="alert"' in text.split("<details>", 1)[0]
        assert "INVALID_CALENDAR" in text.split("<details>", 1)[0]
        audit = text.split("<summary>Audit ·", 1)[1]
        assert "Dividend events" in audit and "invented-etf-dividend" in audit
        assert "Scheduler alerts" in audit and "INVALID_CALENDAR" in audit
        if overview:
            assert str(tmp_path) not in text
    assert (tmp_path / "ledger" / "shadow.sqlite").read_bytes() == before
