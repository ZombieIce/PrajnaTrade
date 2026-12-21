"""#438 B1: installed product-entry lifecycle. All SDK responses are invented; no market connection."""
import json
from datetime import date, timedelta

import pytest
from cli_helpers import repo_root
from test_v2_etf_history import FUNDS, history, transfers  # noqa: F401
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_observed_discovery import MACOS
from test_workspace_setup import initialize, platform  # noqa: F401

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
FIVE = [*FUNDS, "510360", "512100"]
THIRTEEN = [*FIVE, "510300", "510500", "512880", "512690", "512660", "512480", "512010", "515080"]
START, OLD, NEW = "2026-11-02", "2026-12-15", "2026-12-17"
LATE = "2026-11-12"


def invented_basket_history(calls, *, listed=None):
    sample = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_text())
    def populate(packet):
        start, end, codes = calls[-1]
        code, = codes
        listing = LATE if code.endswith(THIRTEEN[-1]) else (listed or START)
        dates = [date.fromisoformat(start) + timedelta(days=i)
                 for i in range((date.fromisoformat(end) - date.fromisoformat(start)).days + 1)]
        packet["calendar"]["rows"] = [[d.isoformat(), str(int(d.weekday() < 5))] for d in dates]
        for table in ("directory", "bars"):
            packet[table] = {code: dict(sample[table]["sh.511260"])}
        packet["directory"][code]["rows"] = [[code, "invented", listing, "", "5", "1"]]
        packet["bars"][code]["rows"] = [[d.isoformat(), code, "10", "11", "8", "9", "9", "100", "950", "3", "1"]
                                        for d in dates if d.weekday() < 5 and d.isoformat() >= listing]
    calls.amend = populate


@pytest.mark.parametrize("execute", [False, pytest.param(True, marks=(pytest.mark.isolation, MACOS))],
                         ids=("metadata", "isolated"))
def test_b1_installed_continuity(tmp_path, capsys, transfers, platform, operator, execute):  # noqa: F811
    from prajna_core.data.etf_prepare import prepare_etf_discovery
    from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt
    from prajna_core.workspace.roots import resolve_workspace

    assert initialize(tmp_path, platform).returncode == 0
    data_root = tmp_path / "PrajnaData"
    invented_basket_history(transfers)
    roots = resolve_workspace(tmp_path)
    def sync(symbols, end):
        return history(tmp_path, capsys, "--execute", "--personal-research", "--symbols", *symbols, start=START, end=end)
    def discover(*args, **kwargs):
        return operator("etf", *args, program="prajna-discovery", **kwargs)
    def preview(symbols, title, *extra):
        return discover("preview", "--symbols", *symbols, "--strategy", title, "--template", "permanent",
                        "--warmup", "2", *extra, allowed=set())
    def allowed_days(plan, release):
        receipt = read_pack_receipt(data_root, release["etf_handoff_version"])
        opened = set(plan["warmup"] + plan["development"])
        return {p["sha256"] for v in receipt["plan"]["versions"]
                for p in read_daily_version_header(data_root, v)["partitions"]
                if p["date"] in opened and p["table"] in {"daily", "status"}}
    def run(symbols, title, release, *extra):
        plan = preview(symbols, title, *extra)
        if not execute:
            pinned = prepare_etf_discovery(
                roots, name=plan["name"], research_grant=release["discovery_registration"]["grant_id"],
                warmup=2, inherit_cycle=plan["inherited_cycle_id"], symbols=symbols,
            )
            assert pinned["development"] == plan["development"]
            return plan, pinned
        result = discover("run", "--symbols", *symbols, "--strategy", title, "--template", "permanent",
                          "--warmup", "2", "--preview-id", plan["preview_id"], "--run", "first", *extra,
                          allowed=allowed_days(plan, release), metadata_writes=("daily_builds", "daily_cycles"))
        assert result["status"] == "completed"
        return plan, result

    original = sync(FUNDS, OLD)
    grant = operator("authorize-etf-research", "--etf-handoff-version", original["etf_handoff_version"],
                     "--research-purpose", "historical_discovery", "--allow-l3", "--fields", "etf_close", "etf_open",
                     "suspended", "--start", START, "--end", OLD, "--as-of", OLD + "T15:31:00+08:00",
                     "--symbols", *FUNDS, "--confirm-source-until-revoked", "--remember-etf-discovery-preference")
    spec = ("--name", "original", "--research-grant", grant["grant_id"], "--strategy", "original",
            "--template", "permanent", "--warmup", "2")
    base = discover("preview", *spec, allowed=set())
    if execute:
        discover("run", *spec, "--preview-id", base["preview_id"], "--run", "original",
                 allowed=allowed_days(base, original), metadata_writes=("daily_builds", "daily_cycles"))
    else:
        prepare_etf_discovery(roots, name="original", research_grant=grant["grant_id"], warmup=2)
    # The durable preference is already recorded. No second approval or manual internal IDs.
    mid = sync(FIVE, OLD)
    assert mid["discovery_registration"]["status"] in {"recorded", "reused"}
    five_name = () if execute else ("--name", "five_reference")
    five, first = run(FIVE, "five", mid, *five_name)
    assert five["development"] == base["development"]
    wide = sync(THIRTEEN, NEW)
    assert wide["discovery_registration"]["status"] in {"recorded", "reused"}
    thirteen, _ = run(THIRTEEN, "thirteen", wide)
    assert thirteen["warmup"][0] == LATE
    assert thirteen["window"]["listing_limiting_members"] == [THIRTEEN[-1]]
    assert thirteen["development"][-1] == five["development"][-1] < OLD
    n = len(transfers)
    # Prove files dated later than the requested end can be reused with zero transport.
    narrow = sync(THIRTEEN, OLD)
    assert narrow["requests"] == 0 and len(transfers) == n
    if execute:
        assert discover("resume", "--symbols", *FIVE, "--run", "first", allowed=set()) == first
    else:
        assert discover("resume", "--symbols", *FIVE, allowed=set())["cycle_id"] == first["cycle_id"]
    for subset, strategy in (([FUNDS[0]], "one"), ([FIVE[-1], THIRTEEN[6]], "group")):
        subset_plan, _ = run(subset, strategy, wide, "--from-study", thirteen["name"])
        assert subset_plan["warmup"] == five["warmup"]
        assert subset_plan["development"] == five["development"]
    if execute:
        compared = discover("compare", "--study-run", five["name"] + "/first",
                            "--study-run", thirteen["name"] + "/first", allowed=set())
        assert compared["status"] == "completed" and compared["scored_calendar"] == thirteen["development"]
    else:
        # Each operator invocation starts a separate console process. Recompose
        # the original five from the wider data version without shifting the cut.
        restored, second = run(FIVE, "five_again", wide, "--from-study", thirteen["name"],
                               "--name", "five_from_thirteen")
        assert restored["version_id"] == wide["etf_handoff_version"] != five["version_id"]
        assert second["cycle_id"] != first["cycle_id"]
        for field in ("warmup", "score_start", "development"):
            assert restored[field] == five[field]

        ambiguous = discover("resume", "--symbols", *FIVE, allowed=set(), code=2)
        assert {row["study"] for row in ambiguous["choices"]} == {"five_reference", "five_from_thirteen"}
        for expected, pinned in ((five, first), (restored, second)):
            reopened = discover("resume", "--name", expected["name"], allowed=set())
            assert reopened["cycle_id"] == pinned["cycle_id"]
            new_preview = preview(FIVE, "later_strategy", "--name", expected["name"])
            for field in ("version_id", "warmup", "score_start", "development"):
                assert new_preview[field] == expected[field]

    operator("revoke-etf-research", "--research-grant", grant["grant_id"])
    discover("resume", "--symbols", *FIVE, "--run", "first", allowed=set(), code=2)
    if not execute:
        for name in ("five_reference", "five_from_thirteen"):
            discover("resume", "--name", name, allowed=set(), code=2, forbid_cycle_and_result=True)
    assert len(transfers) == n


def test_installed_synthetic_preview_keeps_crossing_native_shards(tmp_path, capsys, operator):  # noqa: F811
    from test_v2_etf_evidence_handoff import reference
    from test_v2_etf_prepare import PRICES
    from test_v2_factor_fixed import record_workspace
    from test_v2_native_etf_cycle_plan import END, START, synthetic_release

    from prajna_core.data.etf_prepare import prepare_etf_discovery
    from prajna_core.data.market_versions import read_pack_receipt
    from prajna_core.workspace.roots import resolve_workspace

    record_workspace(tmp_path)
    (tmp_path / "PrajnaStrategies").mkdir()
    original, shards = synthetic_release(tmp_path, capsys, fields=PRICES, anchor_delay=0)
    end = "2024-04-12"
    publish = ("init-packs", "--publish-etf", *(a["version_id"] for a in shards), "--etf-symbols", *FUNDS,
               "--expect-data-kind", "synthetic", "--archive-reference", "fixture-v1", "--start", START, "--end", end,
               "--etf-evidence-purpose", "field_evidence_review", "--etf-field-references", *map(reference, shards))
    view = operator(*publish, "--preview")
    view = operator(*publish, "--execute", "--confirm-private-archive", view["plan_id"])
    assert view["requests"] == 0 and view["etf_handoff_version"] != original["etf_handoff_version"]
    receipt = read_pack_receipt(tmp_path / "PrajnaData", view["etf_handoff_version"])
    assert receipt["plan"]["interval"]["end"] == end
    assert all(shard["interval"]["end"] == END for shard in receipt["shards"])
    def grant_for(release, last):
        return operator("authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
                        "--research-purpose", "historical_discovery", "--allow-l3", "--fields", *PRICES,
                        "--start", START, "--end", last, "--as-of", last + "T15:31:00+08:00",
                        "--symbols", *FUNDS, "--expires-at", "2099-01-01T00:00:00+08:00")["grant_id"]
    root_cycle = prepare_etf_discovery(resolve_workspace(tmp_path), name="original", warmup=0,
                                      research_grant=grant_for(original, END))
    plan = operator("etf", "preview", "--name", "synthetic", "--research-grant", grant_for(view, end),
                    "--inherit-cycle", root_cycle["cycle_id"], "--strategy", "synthetic",
                    "--template", "permanent", "--warmup", "0", program="prajna-discovery", allowed=set())
    assert plan["data_kind"] == "synthetic" and plan["status"] == "planned"
    assert plan["development"][0] == START and plan["development"][-1] < end
    assert plan["development"] == root_cycle["development"]
