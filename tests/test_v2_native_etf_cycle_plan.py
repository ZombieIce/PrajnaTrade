"""Native #355 synthetic calendars, with no #226 wide research read."""

from datetime import date, timedelta

import pytest
from cli_helpers import data_report
from test_v2_etf_evidence_handoff import reference
from test_v2_etf_field_evidence import FUNDS, capture, claim

START, END = "2024-04-01", "2024-04-17"
DATES = [date.fromisoformat(START) + timedelta(days=i) for i in range(17)]
SESSIONS = [day.isoformat() for day in DATES if day.weekday() < 5]
FIELDS = ("etf_close", "suspended")
CELLS = {(symbol, field) for symbol in FUNDS for field in FIELDS}
pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def synthetic_release(root, capsys, *, revision_tag="original-1", common=True, anchor_delay=1, source_expiry=None,
                      closes=None, opens=None, fields=FIELDS, claim_overrides=None, invoke=None, dates=DATES,
                      evidence_sessions=10, halted=frozenset()):
    """Produce actual independent single-ETF #225 captures and a recorded #355 release."""
    if invoke is None:
        def invoke(*args):
            return data_report(root, capsys, *args)

    start, end = dates[0].isoformat(), dates[-1].isoformat()
    sessions = [d.isoformat() for d in dates if d.weekday() < 5]
    acquisitions = []
    for symbol in FUNDS:
        def amend(packet, selected=symbol):
            code = "sh." + selected
            packet["calendar"]["rows"] = [[d.isoformat(), "1" if d.weekday() < 5 else "0"] for d in dates]
            packet["bars"][code]["rows"] = [
                [day, code, (opens or {}).get((selected, day), "10"), "11", "8", (closes or {}).get((selected, day), "9"), "9",
                 "100", "950", "3", "1"] for day in sessions
            ]

            for row in packet["bars"][code]["rows"]:
                if (selected, row[0]) in halted:
                    row[2:] = ["", "", "", "", "9", "0", "0", "3", "0"]

        evidence = []
        for i, day in enumerate(sessions):
            for field in fields:
                if (symbol, day) in halted and field != "suspended":
                    continue
                if not common and symbol == "518880" and field == "suspended":
                    continue
                if i < anchor_delay and symbol == "518880" and field == "suspended":
                    continue
                if i >= evidence_sessions:
                    continue  # A verified market calendar, not proof for protected decisions.
                params = {}
                if (i, symbol, field) == (3, "513300", "etf_close"):
                    params = {"lower": "15:31:00"}
                elif (i, symbol, field) == (4, "511260", "etf_close"):
                    params = {"kind": "exploratory_assumption", "upper": "15:30:42"}
                elif (i, symbol, field) == (5, "518880", "suspended"):
                    params = {"lower": "15:31:00.000001"}
                elif (i, symbol, field) == (6, "518880", "suspended"):
                    params = {"kind": "contemporaneous_bound", "lower": "15:30:59", "upper": "15:31:00.000001"}
                params.update((claim_overrides or {}).get((symbol, day, field), {}))
                evidence.append(claim(symbol, field, day=day, revision=revision_tag, expires_at=source_expiry,
                                      **params))
        args, path = capture(root, evidence, start=start, end=end, funds=(symbol,), amend=amend)
        preview = invoke(*args, "--preview")
        acquired = invoke(*args, "--archive-reference", "fixture-v1", "--confirm-private-archive",
                          preview["plan_id"], "--execute", "--synthetic-sdk", path)
        assert acquired["requests"] == 0 and acquired["data_kind"] == "synthetic"
        acquisitions.append(acquired)
    publish = (
        "init-packs", "--publish-etf", *(a["version_id"] for a in acquisitions), "--etf-symbols", *FUNDS,
        "--expect-data-kind", "synthetic", "--archive-reference", "fixture-v1", "--start", start, "--end", end,
        "--etf-evidence-purpose", "field_evidence_review", "--etf-field-references", *map(reference, acquisitions),
    )
    preview = invoke(*publish, "--preview")
    release = invoke(*publish, "--execute", "--confirm-private-archive", preview["plan_id"])
    return release, acquisitions


def test_calendar_replays_authenticated_native_headers_without_opening_market(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload

    from prajna_core.data.etf_handoff import read_field_handoff_headers
    from prajna_core.data.etf_research_cycle_plan import checked_calendar
    from prajna_core.workspace.roots import resolve_workspace

    release, _ = synthetic_release(tmp_path, capsys)
    with no_payload(monkeypatch):
        stored, headers, _ = read_field_handoff_headers(
            resolve_workspace(tmp_path), release["etf_handoff_version"], lambda: None,
        )
        assert checked_calendar(stored, headers) == [
            {"date": d.isoformat(), "open_exchanges": ["SSE", "SZSE"] if d.weekday() < 5 else []}
            for d in DATES
        ]
        with pytest.raises(ValueError, match="calendar"):
            checked_calendar({**stored, "calendar_sha256": "0" * 64}, headers)


def test_first_common_anchor_uses_only_prefix_and_retains_later_gaps():
    from prajna_core.data.etf_research_cycle_plan import plan_split

    accessed = []

    def evidence(day, prior):
        seen = SESSIONS.index(day)
        accessed.append(day)
        if seen > 3:
            pytest.fail("Planner evaluated a session after the first common anchor")
        return (CELLS - {("518880", "suspended")} if seen == 0 else CELLS), {}

    schedule = plan_split(SESSIONS, CELLS, warmup=2, evidence=evidence)
    assert accessed == SESSIONS[:4]
    assert schedule["warmup"] == SESSIONS[1:3]
    assert schedule["development"] == SESSIONS[3:10]  # Retains 5, even if a field is late.
    assert schedule["validation"] == SESSIONS[10:]


def test_no_common_warmup_anchor_names_blocking_cells_and_never_produces_split():
    from prajna_core.data.etf_research_cycle_plan import plan_split

    def evidence(day, prior):
        return (CELLS - {("518880", "suspended")} if day in SESSIONS[::2] else CELLS), {}

    result = plan_split(SESSIONS, CELLS, warmup=1, evidence=evidence)
    assert result["status"] == "partial" and result["reason"] == "no_common_point_in_time_start"
    assert result["blocking"] == [
        {"session": day, "missing": [{"symbol": "518880", "field": "suspended"}]} for day in SESSIONS[::2]
    ]
    assert set(result).isdisjoint({"development", "validation", "warmup"})


def test_calendar_does_not_move_original_day_cutoff_or_extend_authorized_window():
    from prajna_core.data.etf_research_cycle_plan import scoped_sessions

    closed = [row.isoformat() for row in DATES if row.weekday() >= 5]
    calendar = [{"date": d.isoformat(), "open_exchanges": [] if d.isoformat() in closed else ["SSE", "SZSE"]}
                for d in DATES]
    first, last = SESSIONS[1], SESSIONS[5]
    selection = {"start": first, "end": last, "as_of": f"{last}T15:30:59+08:00"}
    assert scoped_sessions(calendar, selection) == SESSIONS[1:5]
    selection["as_of"] = f"{last}T15:31:00+08:00"
    assert scoped_sessions(calendar, selection) == SESSIONS[1:6]
