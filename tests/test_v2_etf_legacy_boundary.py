"""Frozen portfolio continuity across a pre-binding setup generation (invented SDK data only)."""

import json
from datetime import date, datetime, timedelta
from hashlib import sha256

import pytest
from cli_helpers import repo_root
from test_v2_etf_basket_continuity import FIVE, THIRTEEN
from test_v2_etf_history import history, legacy_daily
from test_v2_etf_history import transfers as transfers
from test_v2_etf_research_bridge import operator as operator
from test_v2_observed_discovery import MACOS
from test_workspace_setup import platform as platform

from prajna_core.data.etf_field_evidence import PERSONAL_ARCHIVE
from prajna_core.data.etf_prepare import prepare_etf_discovery
from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt
from prajna_core.workspace.roots import resolve_workspace
from prajna_core.workspace.setup import previous_overlap_owners

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
CUT = "2025-02-18"
FIELDS = ("etf_close", "etf_open", "suspended")


def _sessions():
    anchor = date.fromisoformat(CUT)
    candidates = [anchor + timedelta(days=i) for i in range(-220, 18)]
    return [d.isoformat() for d in candidates if d <= anchor and d.weekday() < 5][-141:] + [
        d.isoformat() for d in candidates if d > anchor and d.weekday() < 5
    ][:9]


@pytest.mark.parametrize("isolated", [False, pytest.param(True, marks=(pytest.mark.isolation, MACOS))],
                         ids=("metadata", "isolated"))
def test_installed_legacy_owner_keeps_the_exact_frozen_five_to_thirteen_cut(
        tmp_path, capsys, transfers, operator, monkeypatch, platform, isolated):
    from test_v2_etf_builds import no_payload
    from test_v2_etf_grant_upgrade import upgrade
    from test_v2_factor_fixed import record_workspace
    from test_workspace_setup import initialize, publish_skills

    from prajna_core.data import etf_research_grants

    assert initialize(tmp_path, platform).returncode == 0
    roots = resolve_workspace(tmp_path)
    initial_state = roots.state_path.read_bytes()
    sessions = _sessions()
    start, end = sessions[0], sessions[-1]
    late = sessions[5]
    added = [s for s in THIRTEEN if s not in FIVE]
    sdk = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())

    def populate(packet):
        first, last, (code,) = transfers[-1]
        begin, finish = date.fromisoformat(first), date.fromisoformat(last)
        days = [(begin + timedelta(days=i)).isoformat() for i in range((finish - begin).days + 1)]
        listing = late if code.endswith(THIRTEEN[-1]) else start
        packet["calendar"]["rows"] = [[day, str(int(day in sessions))] for day in days]
        for table in ("directory", "bars"):
            packet[table] = {code: dict(sdk[table]["sh.511260"])}
        packet["directory"][code]["rows"] = [[code, "invented ETF", listing, "", "5", "1"]]
        packet["bars"][code]["rows"] = [
            [day, code, "10", "11", "8", "9", "9", "100", "950", "3", "1"]
            for day in days if day in sessions and day >= listing
        ]

    def capture(symbols):
        return history(tmp_path, capsys, "--execute", "--personal-research", "--symbols", *symbols,
                       start=start, end=end)["etf_handoff_version"]

    def grant(view, symbols, limit, expiry, *options, **context):
        return operator("authorize-etf-research", "--etf-handoff-version", view, "--symbols", *symbols,
                        "--fields", *FIELDS, "--start", start, "--end", limit, "--as-of", limit + "T15:31:00+08:00",
                        "--research-purpose", "historical_discovery", "--allow-l3", "--expires-at", expiry,
                        *options, allowed=set(), **context)["grant_id"]

    transfers.amend = populate
    # These custody tests corrupt physical daily partitions of an older publication.
    with monkeypatch.context() as writer:
        legacy_daily(writer)
        parents = [capture(FIVE), capture(added)]
    original_grant = grant(parents[0], FIVE, end, "2098-01-01T00:00:00+08:00")
    common = ("--template", "permanent", "--warmup", "120")
    legacy = ("--name", "old_five", "--research-grant", original_grant, "--strategy", "five", *common)
    before = operator("etf", "preview", *legacy, program="prajna-discovery", allowed=set())
    assert before["development"][-1] == CUT
    lake = roots.data / "market_data"
    def files(parent):
        return [p for v in read_pack_receipt(roots.data, parent)["plan"]["versions"]
                for p in read_daily_version_header(roots.data, v)["partitions"] if p["table"] in ("daily", "status")]

    originals = files(parents[0])
    all_parts = originals + files(parents[1])
    for part in all_parts:
        if part["date"] > CUT:
            key = part["sha256"]
            (lake / "daily_parquet" / key[:2] / key).write_bytes(b"protected invented quote")

    if isolated:
        prior = operator("etf", "run", *legacy, "--preview-id", before["preview_id"], "--run", "original",
                         program="prajna-discovery", metadata_writes=("daily_builds", "daily_cycles"),
                         allowed={p["sha256"] for p in originals if p["date"] <= CUT}, timeout_seconds=300)
        assert prior["status"] == "completed"
    else:
        with no_payload(monkeypatch):
            prior = prepare_etf_discovery(roots, name="old_five", research_grant=original_grant, warmup=120)
    old_cycle = prior["cycle_id"]
    records = lake / "daily_cycles" / "native-etf"
    before_cycle = next(records.glob(f"*-{old_cycle}.json")).read_bytes()
    resume = ("etf", "resume", "--name", "old_five", "--cycle", old_cycle, "--research-grant", original_grant)
    if isolated:
        resume += ("--run", "original")

    releases = publish_skills(platform, "prajna-validation", "prajna-shadow")
    upgrade(tmp_path, releases)
    # Recreate the older writer's documented shape, then let the real setup
    # command bind that exact older generation in the next formal upgrade.
    unbound = json.loads(roots.state_path.read_bytes())
    del unbound["previous_state_sha256"]
    roots.state_path.write_text(json.dumps(unbound))
    legacy_generation = upgrade(tmp_path, publish_skills(releases))
    current = resolve_workspace(tmp_path)
    assert previous_overlap_owners(current) is None
    reopened = operator(*resume, program="prajna-discovery", allowed=set())
    if isolated:
        assert reopened == prior
    else:
        assert reopened["cycle_id"] == old_cycle

    derive = ("init-packs", "--derive-etf-date-view", *parents, "--etf-symbols", *THIRTEEN, "--start", start,
              "--end", CUT, "--expect-data-kind", "real", "--archive-reference", PERSONAL_ARCHIVE)
    draft = operator(*derive, "--preview", allowed=set())
    view = operator(*derive, "--execute", "--confirm-private-archive", draft["plan_id"],
                    allowed=set(), metadata_writes=("pack_receipts",))["etf_handoff_version"]
    fresh = grant(view, THIRTEEN, CUT, "2099-01-01T00:00:00+08:00")
    explicit = ("etf", "preview", "--name", "expanded", "--research-grant", fresh,
                "--inherit-cycle", old_cycle, "--strategy", "thirteen", *common)
    automatic = ("etf", "preview", "--symbols", *THIRTEEN, "--from-study", "old_five",
                 "--strategy", "thirteen", *common)
    chosen = operator(*explicit, program="prajna-discovery", allowed=set())
    suggested = operator(*automatic, program="prajna-discovery", allowed=set())
    assert chosen["warmup"] == sessions[5:125] and chosen["development"] == sessions[125:141]
    assert chosen["development"][-1] == CUT and chosen["inherited_cycle_id"] == old_cycle
    assert (chosen["validation_overlap_status"], chosen["validation_overlap_count"]) == ("unknown", None)
    assert suggested["inherited_cycle_id"] == old_cycle and suggested["development"] == chosen["development"]
    if isolated:
        expanded = operator("etf", "run", *explicit[2:], "--preview-id", chosen["preview_id"], "--run", "inherited",
                            program="prajna-discovery", metadata_writes=("daily_builds", "daily_cycles"),
                            allowed={p["sha256"] for p in all_parts if late <= p["date"] <= CUT}, timeout_seconds=300)
        assert expanded["status"] == "completed"
        assert [r["date"] for r in expanded["candidate"]["equity_curve"]] == sessions[125:141]
        assert expanded["inherited_cycle_id"] == old_cycle and expanded["validation_overlap_status"] == "unknown"
    else:
        with no_payload(monkeypatch):
            expanded = prepare_etf_discovery(current, name="expanded", research_grant=fresh,
                                             warmup=120, inherit_cycle=old_cycle)
        assert expanded["development"] == chosen["development"] and expanded["inherited_cycle_id"] == old_cycle

    # Distinguish a missing old digest from a validly linked generation
    # whose own recorded predecessor digest is now wrong.
    active = current.state_path.read_bytes()
    older = legacy_generation.read_bytes()
    damaged = json.loads(older)
    damaged["previous_state_sha256"] = "a" * 64
    broken = json.dumps(damaged).encode()
    latest = json.loads(active)
    latest["previous_state_sha256"] = sha256(broken).hexdigest()
    legacy_generation.write_bytes(broken)
    current.state_path.write_text(json.dumps(latest))
    operator(*explicit, program="prajna-discovery", code=2)
    operator(*automatic, program="prajna-discovery", code=2)
    legacy_generation.write_bytes(older)
    current.state_path.write_bytes(active)

    # A Build altered at the immutable identity cannot donate its cut.
    key = prior["build_id"]
    path = lake / "daily_builds" / key[:2] / key
    original_build = path.read_bytes()
    misleading = json.loads(original_build)
    misleading["version_id"] = view
    path.write_text(json.dumps(misleading))
    operator(*explicit, program="prajna-discovery", code=2)
    path.write_bytes(original_build)

    # Sharing the same archive is not sharing the old workspace's authority.
    other = tmp_path / "other-owner"
    other.mkdir(mode=0o700)
    record_workspace(other, data=roots.data)
    data_root = ("--data-root", roots.data)
    foreign_plan = operator(*derive, "--preview", *data_root, workspace=other, allowed=set())
    foreign_view = operator(*derive, "--execute", "--confirm-private-archive", foreign_plan["plan_id"], *data_root,
                            workspace=other, allowed=set(), metadata_writes=("pack_receipts",))["etf_handoff_version"]
    foreign = grant(foreign_view, THIRTEEN, CUT, "2099-01-01T00:00:00+08:00", *data_root, workspace=other)
    foreign_preview = tuple(foreign if arg == fresh else arg for arg in explicit)
    operator(*foreign_preview, workspace=other, program="prajna-discovery", code=2)

    class AfterOriginalGrant(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2098, 1, 2, tzinfo=tz)

    with no_payload(monkeypatch), monkeypatch.context() as time:
        time.setattr(etf_research_grants, "datetime", AfterOriginalGrant)
        with pytest.raises(etf_research_grants.ResearchBuildError, match="expired or revoked"):
            prepare_etf_discovery(current, name="expired_source", research_grant=fresh,
                                  inherit_cycle=old_cycle, warmup=120)

    # Use the supported same-owner revoke from the original installed
    # generation; a legacy hint is not permission to revoke across upgrades.
    current.state_path.write_bytes(initial_state)
    operator("revoke-etf-research", "--research-grant", original_grant, allowed=set())
    current.state_path.write_bytes(active)
    operator(*explicit, program="prajna-discovery", code=2)
    assert next(records.glob(f"*-{old_cycle}.json")).read_bytes() == before_cycle
