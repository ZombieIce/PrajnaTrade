"""Installed operator evidence for #438: no protected/native pooled payload opens."""

import json
from argparse import Namespace
from datetime import date, datetime, timedelta

import pytest
from cli_helpers import data_report, repo_root
from test_v2_etf_history import FUNDS, history, legacy_daily
from test_v2_etf_history import transfers as transfers
from test_v2_etf_research_bridge import operator as operator
from test_v2_observed_discovery import MACOS
from test_workspace_setup import platform as platform

from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE
from prajna_core.data.etf_prepare import prepare_etf_discovery
from prajna_core.data.market_versions import (
    archive_pack_receipt,
    read_daily_version_header,
    read_pack_receipt,
)
from prajna_core.workspace.roots import resolve_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
EXTRA = ["159612", "515080"]
FIELDS = ("etf_close", "etf_open", "suspended")


@pytest.mark.parametrize("isolated", [False, pytest.param(True, marks=(pytest.mark.isolation, MACOS))],
                         ids=("project", "isolated_discovery"))
def test_installed_bounded_handoff_inherits_original_cut_without_dirtying_archives(
        tmp_path, capsys, transfers, operator, monkeypatch, platform, isolated):
    from test_v2_etf_builds import no_payload
    from test_v2_etf_grant_upgrade import upgrade
    from test_v2_factor_fixed import record_workspace
    from test_workspace_setup import initialize, publish_skills

    from prajna_core.data.etf_builds import operate_etf_build
    from prajna_core.data.etf_handoff import ETFHandoffError
    from prajna_core.data.etf_history import history as read_history

    assert initialize(tmp_path, platform).returncode == 0
    roots = resolve_workspace(tmp_path)
    dates = [date(2024, 1, 1) + timedelta(days=i) for i in range(28)]
    sessions = [d.isoformat() for d in dates if d.weekday() < 5]
    first, last = dates[0].isoformat(), dates[-1].isoformat()

    def populate(packet):
        code, = transfers[-1][-1]
        sample = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
        packet["calendar"]["rows"] = [[d.isoformat(), str(int(d.weekday() < 5))] for d in dates]
        for table in ("directory", "bars"):
            packet[table] = {code: sample[table]["sh.511260"]}
        packet["directory"][code]["rows"] = [[code, "invented", first, "", "5", "1"]]
        packet["bars"][code]["rows"] = [
            [day, code, "10", "11", "8", "9", "9", "100", "950", "3", "1"] for day in sessions
        ]

    def old_history(symbols):
        return history(tmp_path, capsys, "--execute", "--personal-research", "--symbols", *symbols,
                       start=first, end=last)["etf_handoff_version"]

    def query_scope(symbols, end):
        return ("--symbols", *symbols, "--fields", *FIELDS, "--start", first, "--end", end,
                "--as-of", end + "T15:31:00+08:00")

    def issue(id):
        return ("authorize-etf-research", "--etf-handoff-version", id, "--research-purpose",
                "historical_discovery", "--allow-l3", "--expires-at", "2099-01-01T00:00:00+08:00")

    transfers.amend = populate
    # These custody tests corrupt physical daily partitions of an older publication.
    with monkeypatch.context() as writer:
        legacy_daily(writer)
        parents = [old_history(FUNDS), old_history(EXTRA)]
    old_grant = data_report(tmp_path, capsys, *issue(parents[0]), *query_scope(FUNDS, last))["grant_id"]
    base = prepare_etf_discovery(roots, name="base", research_grant=old_grant, warmup=0)
    cutoff = base["development"][-1]
    assert cutoff < last
    lake = roots.data / "market_data"

    def object_path(group, key):
        return lake / group / key[:2] / key

    source_receipts = {id: object_path("pack_receipts", id).read_bytes() for id in parents}
    basket = FUNDS + EXTRA
    versions = [v for parent in parents for v in read_pack_receipt(roots.data, parent)["plan"]["versions"]]
    headers = [read_daily_version_header(roots.data, v) for v in versions]
    review_clock = max(datetime.fromisoformat(header["collected_at"]) for header in headers).isoformat()
    ordinary = ("init-packs", "--publish-etf", *versions, "--etf-symbols", *basket,
                "--start", first, "--end", last, "--expect-data-kind", "real", "--archive-reference", PERSONAL_ARCHIVE)
    ordinary_plan = data_report(tmp_path, capsys, *ordinary, "--preview")
    ordinary_id = data_report(tmp_path, capsys, *ordinary, "--execute", "--confirm-private-archive",
                              ordinary_plan["plan_id"])["etf_handoff_version"]
    allowed, protected = set(), set()
    for header in headers:
        for part in header["partitions"]:
            if part["table"] in ("daily", "status"):
                (allowed if part["date"] <= cutoff else protected).add(part["sha256"])
    assert allowed and protected and not allowed & protected
    for key in protected:
        object_path("daily_parquet", key).write_bytes(b"unreadable protected synthetic object")
    native = ("daily_versions", "daily_sources", "daily_parquet", "daily_acquisitions", "daily_acquisition_commits")
    original_objects = {group: sorted((lake / group).glob("*/*")) for group in native}

    params = ("--etf-symbols", *basket, "--start", first, "--end", cutoff,
              "--expect-data-kind", "real", "--archive-reference", PERSONAL_ARCHIVE)
    derive = ("init-packs", "--derive-etf-date-view", *parents, *params)
    planned = operator(*derive, "--preview", allowed=set())
    operator("init-packs", "--derive-etf-date-view", parents[0], "a" * 64, *params, "--preview", code=2)
    malformed = archive_pack_receipt(roots.data, {"scope": "etf_field_evidence_handoff_v1", "plan": []})
    bad = operator("init-packs", "--derive-etf-date-view", parents[0], malformed, *params, "--preview", code=2)
    assert malformed in bad["error"] and str(tmp_path) not in bad["error"]
    original_path = object_path("pack_receipts", parents[1])
    original_path.write_bytes(b"invalid parent publication")
    operator(*derive, "--execute", "--confirm-private-archive", planned["plan_id"], code=2)
    original_path.write_bytes(source_receipts[parents[1]])
    operator(*derive, "--execute", "--confirm-private-archive", "a" * 64, code=2)
    applied = operator(*derive, "--execute", "--confirm-private-archive", planned["plan_id"],
                       allowed=set(), metadata_writes=("pack_receipts",))
    id = applied["etf_handoff_version"]
    reopen = ("init-packs", "--etf-handoff-version", id, "--offline")
    reopened = operator(*reopen, *params, allowed=set())
    rejected = tuple(last if option == cutoff else option for option in params)
    operator(*reopen, *rejected, code=2)
    other = tmp_path / "another-workspace"
    other.mkdir(mode=0o700)
    record_workspace(other, data=roots.data)
    operator(*reopen, *params, "--data-root", roots.data, workspace=other, code=2)
    assert applied == reopened and applied["requests"] == 0
    assert applied["verification"] == {"source": "prior_full_handoff", "market_payload_reads": 0}
    assert len(applied["plan"]["versions"]) == len(basket)
    assert applied["plan"]["interval"] == {"start": first, "end": cutoff}

    wrong_field = tuple("etf_volume" if arg == "etf_open" else arg for arg in query_scope(basket, cutoff))
    operator(*issue(id), *wrong_field, code=2)
    grant = operator(*issue(id), *query_scope(basket, cutoff), allowed=set())["grant_id"]
    permission = ("--research-grant", grant)
    operator("build-daily", *permission, *query_scope(basket, cutoff), code=2)
    old_history_read = ("etf-history", "--offline", "--personal-research", "--version", id, "--symbols", *basket,
                        "--start", first, "--end", cutoff)
    blocked_history = operator(*old_history_read, allowed=set(), code=2)
    assert blocked_history["error"] == "Invalid ETF history scope, storage or evidence"

    def review(pin, grant_end):
        return ("build-daily", *query_scope(basket, cutoff)[:-1], review_clock, "--etf-handoff-version", pin,
                "--purpose", "review", "--expect-data-kind", "real", "--archive-reference", PERSONAL_ARCHIVE,
                "--grant-symbols", *basket, "--grant-start", first, "--grant-end", grant_end,
                "--grant-fields", *FIELDS, "--grant-as-of", review_clock)

    # The ordinary handoff requires a grant matching its full physical span,
    # but the selected dates, fields and actual receipt cutoffs are identical.
    # The audit abort proves its eligible review reached the first raw open.
    operator(*review(ordinary_id, last), allowed=set(), code=87, blocked_group="daily_sources")
    blocked_review = operator(*review(id, cutoff), allowed=set(), code=2)
    assert blocked_review["error"] == "Invalid ETF Build scope, grant, cutoff or evidence"
    with no_payload(monkeypatch):
        # Public CLI messages are sanitized. At the product boundaries,
        # distinguish wrong receipt family from the generic full-reader refusal.
        with pytest.raises(ValueError, match="Expected a recorded ETF input handoff"):
            operate_etf_build(
                roots, Namespace(command="build-daily", purpose="review", expect_data_kind="real",
                                 archive_reference=PERSONAL_ARCHIVE, etf_handoff_version=id, grant_symbols=basket,
                                 grant_start=first, grant_end=cutoff, grant_fields=FIELDS, grant_as_of=review_clock),
                dict(symbols=basket, fields=FIELDS, start=first, end=cutoff, as_of=review_clock),
            )
        with pytest.raises(ETFHandoffError, match="not a full ETF archive replay"):
            read_history(roots, Namespace(mode="offline", personal_research=True, version=id,
                                          symbols=basket, start=first, end=cutoff))
    build = operator("build-daily", "--cycle-reference", *permission, *query_scope(basket, cutoff),
                     allowed=set(), metadata_writes=("daily_builds",))
    operator("cycle-daily", "--name", "wrong", "--build", build["build_id"], "--warmup", "0", *permission, code=2)
    with no_payload(monkeypatch):
        extended = prepare_etf_discovery(roots, name="expanded", research_grant=grant, warmup=0,
                                         inherit_cycle=base["cycle_id"])
    assert extended["boundary_source"] == "inherited" and extended["development"] == base["development"]
    trial_options = ("--name", "expanded", *permission, "--inherit-cycle", base["cycle_id"],
                     "--strategy", "base", "--template", "permanent", "--warmup", "0")
    preview = operator("etf", "preview", *trial_options, program="prajna-discovery", allowed=set())
    assert preview["development"] == base["development"]
    if isolated:
        completed = operator("etf", "run", *trial_options, "--preview-id", preview["preview_id"], "--run", "bounded",
                             program="prajna-discovery", allowed=allowed,
                             metadata_writes=("daily_builds", "daily_cycles"))
        assert completed["status"] == "completed" and completed["cycle_id"] == extended["cycle_id"]
        assert [row["date"] for row in completed["candidate"]["equity_curve"]] == base["development"]
    project = ("project-daily", "--name", "expanded", "--cycle", extended["cycle_id"], *permission)
    result = operator(*project, allowed=allowed, metadata_writes=("daily_projections",))
    assert result["dev_calendar"] == base["development"] and len(result["observations"]) == len(basket) * len(FIELDS) * len(base["development"])

    # The same code path must actually open selected pre-cut market bytes.
    operator(*project, allowed=set(), code=87, metadata_writes=("daily_projections",))
    first_allowed = next(x for x in allowed if object_path("daily_parquet", x).is_file())
    object_path("daily_parquet", first_allowed).write_bytes(b"tampered approved synthetic object")
    operator(*project, allowed=allowed, code=2, metadata_writes=("daily_projections",))
    assert len(transfers) == len(basket)
    assert {id: object_path("pack_receipts", id).read_bytes() for id in parents} == source_receipts
    assert {group: sorted((lake / group).glob("*/*")) for group in native} == original_objects

    # The current installation can authenticate an exact unchanged historical
    # view after a genuine upgrade without issuing a new grant or opening prices.
    upgrade(tmp_path, publish_skills(platform, "prajna-validation", "prajna-shadow"))
    assert operator(*reopen, *params, allowed=set()) == applied
    operator(*derive, "--execute", "--confirm-private-archive", planned["plan_id"], code=2)
    resume = ("etf", "resume", "--name", "expanded", "--cycle", extended["cycle_id"], *permission)
    if isolated:
        assert operator(*resume, "--run", "bounded", program="prajna-discovery", allowed=set()) == completed
    else:
        assert operator(*resume, program="prajna-discovery", allowed=set())["cycle_id"] == extended["cycle_id"]
    active = roots.state_path
    old = active.read_bytes()
    unbound = json.loads(old)
    del unbound["previous_state_sha256"]
    active.write_text(json.dumps(unbound))
    operator(*reopen, *params, code=2)
    operator(*resume, program="prajna-discovery", code=2)
    active.write_bytes(old)
