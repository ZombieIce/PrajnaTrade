"""Owner-issued Build and narrowly authorized reads from native #355 ETF evidence."""

import pytest
from cli_helpers import data_report
from test_v2_etf_evidence_handoff import acquire, physical_request, publish_args
from test_v2_etf_field_evidence import DAY, FUNDS, claim
from test_v2_factor_fixed import record_workspace

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
CUT = f"{DAY}T15:31:00+08:00"


def source(path, capsys, records, *, split=True):
    if split:
        packets = [acquire(path, capsys, [r for r in records if r["symbol"] == symbol], funds=(symbol,))
                   for symbol in FUNDS]
        args, _ = physical_request(packets)
    else:
        packet = acquire(path, capsys, records)
        args = publish_args(packet)
    plan = data_report(path, capsys, *args, "--preview")
    return data_report(path, capsys, *args, "--execute", "--confirm-private-archive", plan["plan_id"])


def issue(path, capsys, handoff, *, purpose="historical_discovery", end=DAY, until="2099-12-31T00:00:00+08:00",
          allow_l3=False, symbols=("511260",), fields=("etf_close",)):
    args = ("authorize-etf-research", "--etf-handoff-version", handoff["etf_handoff_version"],
            "--research-purpose", purpose, "--symbols", *symbols, "--fields", *fields, "--start", DAY,
            "--end", end, "--as-of", f"{end}T15:31:00+08:00", "--expires-at", until)
    return data_report(path, capsys, *args, *(("--allow-l3",) if allow_l3 else ()))["grant_id"]


def create(path, capsys, grant, *, code=0, fields=("etf_close",), symbols=("511260",), end=DAY, cutoff=CUT):
    return data_report(path, capsys, "build-daily", "--research-grant", grant, "--symbols", *symbols,
                       "--fields", *fields, "--start", DAY, "--end", end, "--as-of", cutoff, code=code)


def test_historical_build_uses_original_market_evidence_without_rewriting_receipt(tmp_path, capsys):
    record_workspace(tmp_path)
    publication = source(tmp_path, capsys, [claim()])
    grant = issue(tmp_path, capsys, publication)
    build = create(tmp_path, capsys, grant)
    assert build["scope"] == "daily_build" and build["version_id"] == publication["etf_handoff_version"]
    assert build["decision_ready"] is build["formal_validation_eligible"] is build["shadow_eligible"] is False
    read = ("read-build", "--build", build["build_id"], "--research-grant", grant)
    report = data_report(tmp_path, capsys, *read)
    item, = report["observations"]
    assert item["value"] == "9"
    assert item["field"] == "etf_close" and item["grade"] == "L1" and item["cutoff"] == CUT
    assert item["release"]["upper"] == f"{DAY}T15:30:00+08:00"
    shard = next(s for s in publication["shards"] if "511260" in s["securities"])
    assert item["system"]["received_at"] == shard["collected_at"]
    assert item["system"]["received_at"] > CUT
    assert data_report(tmp_path, capsys, *read) == report
    data_report(tmp_path, capsys, "read-build", "--build", build["build_id"], code=2)


def test_actual_system_replay_and_unknown_evidence_deny_without_opening_payload(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    publication = source(tmp_path, capsys, [claim()])
    actual = issue(tmp_path, capsys, publication, purpose="system_replay")
    unknown = issue(tmp_path, capsys, publication, fields=("etf_amount",))
    with no_payload(monkeypatch):
        missed = create(tmp_path, capsys, actual, code=3)
        assert missed["gaps"][0]["reason"] == "system_received_after_cutoff"
        not_known = create(tmp_path, capsys, unknown, fields=("etf_amount",), code=3)
        assert not_known["gaps"][0]["reason"] == "no_historical_evidence"
        assert all("build_id" not in item and "observations" not in item for item in (missed, not_known))


def test_mixed_l3_eligibility_keeps_restrictions_and_cannot_borrow_other_grant(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    publication = source(tmp_path, capsys, [
        claim(),
        claim(field="etf_amount", kind="exploratory_assumption", upper="15:30:40"),
        claim(field="suspended", kind="contemporaneous_bound", lower="15:30:59", upper="15:31:01"),
    ])
    fields = ("etf_close", "etf_amount", "suspended")
    ordinary = issue(tmp_path, capsys, publication, fields=fields)
    explorer = issue(tmp_path, capsys, publication, fields=fields, allow_l3=True)
    base = create(tmp_path, capsys, ordinary, fields=fields)
    exploratory = create(tmp_path, capsys, explorer, fields=fields)
    assert base["build_id"] != exploratory["build_id"]
    read = ("read-build", "--build", exploratory["build_id"], "--research-grant")
    allowed = data_report(tmp_path, capsys, *read, explorer)
    assert {(r["field"], r["grade"]) for r in allowed["observations"]} == {("etf_close", "L1"), ("etf_amount", "L3")}
    l3 = next(r for r in allowed["observations"] if r["grade"] == "L3")
    assert l3["release"]["kind"] == "exploratory_assumption"
    assert l3["restriction"] == "discovery_exploration_only"
    assert l3["limitations"] == ["original_release_or_revision_chain_unverified"]
    assert allowed["gaps"][0]["reason"] == "release_interval_crosses_cutoff"
    assert not allowed["formal_validation_eligible"] and not allowed["shadow_eligible"]
    assert {item["reason"] for item in base["gaps"]} == {
        "exploration_permission_required", "release_interval_crosses_cutoff",
    }
    with no_payload(monkeypatch):
        assert "observations" not in data_report(tmp_path, capsys, *read, ordinary, code=2)
        assert "observations" not in data_report(tmp_path, capsys, *read, exploratory["build_id"], code=2)
        assert "observations" not in data_report(tmp_path, capsys, *read, explorer, "--fields", "etf_open", code=2)
        data_report(tmp_path, capsys, "cycle-daily", "--build", exploratory["build_id"], "--name", "forbidden", code=2)


def test_revoked_expired_and_copied_grants_fail_before_even_reading_build_metadata(tmp_path, capsys, monkeypatch):
    import shutil
    from datetime import UTC, datetime

    from prajna_core.data import etf_research_grants as authority

    record_workspace(tmp_path)
    publication = source(tmp_path, capsys, [claim()])
    revoked = issue(tmp_path, capsys, publication)
    live = issue(tmp_path, capsys, publication, until="2080-01-01T00:00:00+08:00")
    saved = {g: create(tmp_path, capsys, g)["build_id"] for g in (revoked, live)}
    copied = tmp_path / "different-owner-workspace"
    copied.mkdir(mode=0o700)
    data = tmp_path / "PrajnaData"
    record_workspace(copied, data=data)
    folder, = tmp_path.glob("*/etf-research")
    relative = folder.relative_to(tmp_path)
    shutil.copytree(folder, copied / relative)
    assert data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", revoked)["status"] == "completed"

    original_open = type(tmp_path).open

    def guarded(path, *args, **kwargs):
        if path.parent.parent.name in {"daily_builds", "daily_sources", "daily_parquet"}:
            pytest.fail("Denied grant opened a Build or protected payload")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "open", guarded)
    for owner, key, extra in (
        (copied, live, ("--data-root", data)), (tmp_path, revoked, ()),
    ):
        report = data_report(owner, capsys, "read-build", "--build", saved[key], "--research-grant", key, *extra, code=2)
        assert "observations" not in report

    class AfterExpiry:
        @staticmethod
        def now(zone):
            return datetime(2080, 1, 2, tzinfo=UTC).astimezone(zone)

    monkeypatch.setattr(authority, "datetime", AfterExpiry)
    refusal = data_report(tmp_path, capsys, "read-build", "--build", saved[live], "--research-grant", live, code=2)
    assert "expired or revoked" in refusal["error"]


def test_open_only_selected_eligible_physical_day_partitions(tmp_path, capsys, monkeypatch):
    from test_v2_etf_evidence_handoff import physical_request
    from test_v2_etf_field_evidence import FUNDS

    from prajna_core.data.market_versions import read_daily_version_header

    record_workspace(tmp_path)
    packets = [
        acquire(tmp_path, capsys, [claim(s)], funds=(s,), end="2024-04-30")
        for s in FUNDS
    ]
    plan, _ = physical_request(packets)
    preview = data_report(tmp_path, capsys, *plan, "--preview")
    handoff = data_report(tmp_path, capsys, *plan, "--execute", "--confirm-private-archive", preview["plan_id"])
    target = ("511260", "518880")
    wanted = set()
    for symbol, pkg in zip(FUNDS, packets, strict=True):
        native = read_daily_version_header(tmp_path / "PrajnaData", pkg["version_id"])
        wanted.update(p["sha256"] for p in native["partitions"]
                      if symbol in target and p["date"] == DAY and p["table"] == "daily")
    original_open = type(tmp_path).open
    opened = set()

    def guarded(path, *args, **kwargs):
        group = path.parent.parent.name
        if group in {"daily_sources", "daily_parquet", "daily_clocks", "daily_projections"}:
            assert group == "daily_parquet" and path.name in wanted, "Lookup opened a sibling or unsplit source"
            opened.add(path.name)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "open", guarded)
    grant = issue(tmp_path, capsys, handoff, symbols=target)
    assert opened == set()
    frozen = create(tmp_path, capsys, grant, symbols=target)
    got = data_report(tmp_path, capsys, "read-build", "--build", frozen["build_id"], "--research-grant", grant)
    assert {row["symbol"] for row in got["observations"]} == set(target)
    assert opened == wanted and len(opened) == 2


def test_late_revision_does_not_rewrite_original_release_or_issue_build(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    original = source(tmp_path, capsys, [claim()])
    grant = issue(tmp_path, capsys, original)
    build = create(tmp_path, capsys, grant)
    read = ("read-build", "--build", build["build_id"], "--research-grant", grant)
    before = data_report(tmp_path, capsys, *read)
    predecessor = before["observations"][0]["record_id"]
    late = source(tmp_path, capsys, [claim(lower="15:32:00", revision="r2", state="corrected", replaces=predecessor)])
    later = issue(tmp_path, capsys, late)
    with no_payload(monkeypatch):
        blocked = create(tmp_path, capsys, later, code=3)
        assert not blocked.get("build_id") and blocked["gaps"][0]["reason"] == "known_after_cutoff"
    assert data_report(tmp_path, capsys, *read) == before


def test_mixed_native_partition_cannot_be_opened_for_only_one_symbol(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    handoff = source(tmp_path, capsys, [claim()], split=False)
    grant = issue(tmp_path, capsys, handoff)
    with no_payload(monkeypatch):
        refused = create(tmp_path, capsys, grant, code=2)
        assert "complete native partition" in refused["error"]


def test_expired_source_rights_are_checked_before_build_metadata(tmp_path, capsys, monkeypatch):
    from datetime import UTC, datetime

    from prajna_core.data import etf_evidence_refs

    record_workspace(tmp_path)
    handoff = source(tmp_path, capsys, [claim(expires_at="2050-01-01T00:00:00+08:00")])
    grant = issue(tmp_path, capsys, handoff)
    build = create(tmp_path, capsys, grant)["build_id"]
    original_open = type(tmp_path).open

    def guarded(path, *args, **kwargs):
        if path.parent.parent.name in {"daily_builds", "daily_sources", "daily_parquet"}:
            pytest.fail("Expired source rights must deny before touching a Build or payload")
        return original_open(path, *args, **kwargs)

    class AfterRightsExpiry:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 2, tzinfo=UTC).astimezone(zone)

    monkeypatch.setattr(etf_evidence_refs, "datetime", AfterRightsExpiry)
    monkeypatch.setattr(type(tmp_path), "open", guarded)
    refused = data_report(tmp_path, capsys, "read-build", "--build", build, "--research-grant", grant, code=2)
    assert "observations" not in refused


@pytest.mark.parametrize("deadline_side", ["source", "grant"])
def test_expiry_while_waiting_for_grant_lock_prevents_publication(tmp_path, capsys, monkeypatch, deadline_side):
    from contextlib import contextmanager
    from datetime import UTC, datetime

    from prajna_core.data import etf_research_grants as grant_storage

    record_workspace(tmp_path)
    expiry = "2050-01-01T00:00:00+08:00"
    handoff = source(tmp_path, capsys, [claim(expires_at=expiry if deadline_side == "source" else None)])
    writer = grant_storage.legacy_v1.writer_lock

    class AfterLock:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 2, tzinfo=UTC).astimezone(zone)

    @contextmanager
    def lock(base):
        with writer(base):
            monkeypatch.setattr(grant_storage, "datetime", AfterLock)
            yield

    monkeypatch.setattr(grant_storage.legacy_v1, "writer_lock", lock)
    refused = data_report(
        tmp_path, capsys, "authorize-etf-research", "--etf-handoff-version", handoff["etf_handoff_version"],
        "--research-purpose", "historical_discovery", "--symbols", "511260", "--fields", "etf_close",
        "--start", DAY, "--end", DAY, "--as-of", CUT,
        "--expires-at", expiry if deadline_side == "grant" else "2099-01-01T00:00:00+08:00", code=2,
    )
    assert "grant_id" not in refused
    folder, = tmp_path.glob("*/etf-research")
    assert not any(path.name != ".writer.lock" for path in folder.iterdir())


def test_mixed_object_reads_only_when_complete_scope_and_uniform_fields_are_eligible(tmp_path, capsys, monkeypatch):
    from test_v2_etf_builds import no_payload

    record_workspace(tmp_path)
    complete = source(tmp_path, capsys, [claim(symbol) for symbol in FUNDS], split=False)
    grant = issue(tmp_path, capsys, complete, symbols=FUNDS)
    build = create(tmp_path, capsys, grant, symbols=FUNDS)
    read = ("read-build", "--build", build["build_id"], "--research-grant", grant)
    assert {item["symbol"] for item in data_report(tmp_path, capsys, *read)["observations"]} == set(FUNDS)
    with no_payload(monkeypatch):
        result = data_report(tmp_path, capsys, *read, "--symbols", FUNDS[0], code=2)
        assert "complete native partition" in result["error"]

    uneven = source(tmp_path, capsys, [*[claim(symbol) for symbol in FUNDS], claim(field="etf_amount")], split=False)
    fields = ("etf_close", "etf_amount")
    narrower = issue(tmp_path, capsys, uneven, symbols=FUNDS, fields=fields)
    with no_payload(monkeypatch):
        result = create(tmp_path, capsys, narrower, symbols=FUNDS, fields=fields, code=2)
        assert "complete native partition" in result["error"]
