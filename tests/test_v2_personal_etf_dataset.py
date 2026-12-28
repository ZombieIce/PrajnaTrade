"""Empty-workspace intake on the official history command; no provider connection."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from test_v2_etf_basket_continuity import THIRTEEN
from test_v2_etf_history import history
from test_v2_etf_history import transfers as transfers
from test_workspace_setup import command, initialize, publish_skills
from test_workspace_setup import platform as platform

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def test_dataset_intake_refuses_unmanaged_workspace_before_provider_access(tmp_path, capsys, transfers):
    report = history(tmp_path, capsys, "--execute", "--personal-research", "--dataset", "十三只", code=2)
    assert report == {
        "status": "error",
        "stage": "etf-history",
        "error": "Use a fresh managed workspace with its own private ETF data root",
    }
    assert not transfers
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_managed_history_pins_thirteen_verified_sources_without_registering_research(tmp_path, capsys, transfers, platform):
    from cli_helpers import repo_root

    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0

    def invented_sdk(packet):
        start, end, codes = transfers[-1]
        assert start == "2024-04-29" and end == "2024-04-30"
        code, = codes
        template = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())
        for group in ("directory", "bars"):
            packet[group] = {code: dict(template[group]["sh.511260"])}
        packet["directory"][code]["rows"] = [[code, "synthetic", start, "", "5", "1"]]
        packet["bars"][code]["rows"] = [
            [day, code, "10", "11", "8", "9", "9", "100", "950", "3", "1"] for day in (start, end)
        ]

    transfers.amend = invented_sdk
    args = ("--execute", "--personal-research", "--symbols", *THIRTEEN, "--dataset", "十三只")
    first = history(ws, capsys, *args)
    source = first["dataset_source"]
    assert source["name"] == "十三只" and source["symbols"] == sorted(THIRTEEN)
    assert source["source_version_id"] == first["etf_handoff_version"]
    assert source["scope"] == "personal_etf_dataset_source_v1" and source["status"] == "recorded"
    assert source["ready_for_discovery"] is False
    assert "discovery_registration" not in first
    assert not (ws / ".prajna/etf-research").exists()
    assert len(transfers) == 13

    repeated = history(ws, capsys, *args)
    assert repeated["requests"] == 0 and repeated["dataset_source"] == source
    assert len(transfers) == 13 and "discovery_registration" not in repeated


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_staged_install_resumes_named_history_without_rebinding_origin_or_refetching(
    tmp_path, capsys, platform, monkeypatch,
):
    from cli_helpers import data_report
    from test_v2_etf_history_batch import provider

    from prajna_core.data import etf_handoff
    from prajna_core.data.etf_evidence_refs import require_current_evidence

    previous = publish_skills(platform, "prajna-validation", "prajna-shadow")
    ws = tmp_path / "managed"
    assert initialize(ws, previous).returncode == 0
    selection = ("--personal-research", "--symbols", *THIRTEEN)
    named = (*selection, "--execute", "--dataset", "thirteen")
    # This test exercises two separate commands of this revision. The
    # installed pre-batch-to-batch handoff is a separate synthetic rehearsal.
    with monkeypatch.context() as prior_batch:
        old_queries, old_launches = provider(prior_batch, stop=sorted(THIRTEEN)[10])
        first = history(ws, capsys, *named, code=3)
        assert first["requests"] == len(old_queries) == 23 and len(old_launches) == 11
        assert len(first["completed_intervals"]) == 10
        assert sum(item["requests"] for item in first["transfers"][:-1]) == 21
    before = history(ws, capsys, *selection, "--preview")
    assert before["requests"] == 0 and len(before["missing_intervals"]) == 3
    origin = ws / ".prajna/etf-datasets/origin.json"
    original_origin = origin.read_bytes()
    lake = ws / "PrajnaData/market_data"
    prior_receipts = {p: p.read_bytes() for p in (lake / "pack_receipts").glob("*/*")}
    assert len(prior_receipts) == 10

    target = publish_skills(previous)
    active = command("upgrade", "--workspace", ws, "--revision", target[1], "--confirm", env=target[2])
    assert active.returncode == 0, active.stdout
    activation = json.loads(active.stdout)
    prior = Path(activation["previous_state"])
    expected_prior = prior.read_bytes()
    assert history(ws, capsys, *selection, "--preview") == before
    queries, launches = provider(monkeypatch)

    prior.write_bytes(expected_prior + b"\n")
    history(ws, capsys, *named, code=2)
    assert not launches and origin.read_bytes() == original_origin
    prior.write_bytes(expected_prior)
    history(ws, capsys, *named, "--data-root", ws / "different-dataset-lake", code=2)
    assert not launches and not (ws / "different-dataset-lake").exists()

    with monkeypatch.context() as expired:
        # The source verifier must still deny expired evidence before the
        # first post-upgrade provider call.
        expired.setattr(etf_handoff, "evidence_receipts",
                        lambda *a, **kw: require_current_evidence(datetime(2000, 1, 1, tzinfo=UTC)))
        history(ws, capsys, *named, code=2)
    assert not launches

    complete = history(ws, capsys, *named)
    assert complete["requests"] == len(queries) == 7 and len(launches) == 3
    assert [role for role, _ in queries] == ["calendar", "security_directory", "selected_etf_daily",
                                              "security_directory", "selected_etf_daily",
                                              "security_directory", "selected_etf_daily"]
    assert [req["plan"]["codes"][0][3:] for req in launches] == [w["symbols"][0] for w in before["missing_intervals"]]
    assert all(p.read_bytes() == raw for p, raw in prior_receipts.items())
    assert origin.read_bytes() == original_origin
    assert complete["dataset_source"]["name"] == "thirteen"
    assert history(ws, capsys, *named)["requests"] == 0

    assert data_report(ws, capsys, "etf-dataset", "--name", "thirteen", "--withdraw-source")["status"] == "completed"
    history(ws, capsys, *named, code=2)
    assert len(launches) == 3


def _refuse_legacy_after_missing_origin(ws, capsys, monkeypatch, version, *, registry_missing=False, record_only=False):
    from cli_helpers import data_report
    from test_v2_etf_builds import no_payload

    from prajna_core.data.market_versions import read_pack_receipt

    receipt = read_pack_receipt(ws / "PrajnaData", version)
    shard = receipt["shards"][0]
    assert len(shard["securities"]) == 1
    first, last = shard["interval"]["start"], shard["interval"]["end"]
    scope = ("--symbols", *shard["securities"], "--fields", "etf_close", "--start", first, "--end", last,
             "--as-of", f"{last}T15:31:00+08:00")
    registry = ws / ".prajna/etf-datasets"
    target = registry if registry_missing else registry / "origin.json"
    retained = target.with_name(target.name + ".fixture-retained")
    target.rename(retained)
    if record_only:
        pin, = (ws / "PrajnaData/market_data/daily_cycles/native-etf").glob("personal-*.pin")
        retained_pin = pin.with_suffix(".fixture-retained")
        pin.rename(retained_pin)

    def snapshot():
        return {p.relative_to(ws): (p.stat().st_mtime_ns, p.stat().st_size)
                for base in (ws / ".prajna", ws / "PrajnaData/market_data")
                for p in base.rglob("*") if p.is_file()}

    before = snapshot()
    try:
        with no_payload(monkeypatch):
            build = data_report(ws, capsys, "build-daily", "--version", shard["version_id"], *scope, code=2)
            assert build["error"] == "Selection outside daily Build"
            refusal = "Select a named ETF dataset in its original managed workspace"
            issue = data_report(ws, capsys, "authorize-etf-research", "--etf-handoff-version", version,
                                "--research-purpose", "historical_discovery", "--allow-l3",
                                "--expires-at", "2099-01-01T00:00:00+08:00", *scope, code=2)
            assert issue["error"] == ("Cannot verify current ETF research scope" if record_only else refusal)
            review = data_report(ws, capsys, "read-build", "--build", "0" * 64,
                                 "--research-grant", "1" * 64, code=2)
            assert review["status"] == "error" if record_only else review["error"] == refusal
            revoke = data_report(ws, capsys, "revoke-etf-research", "--research-grant", "1" * 64, code=2)
            assert revoke["error"] == "Invalid ETF research scope or evidence" and "grant_id" not in revoke
        assert snapshot() == before and not (ws / ".prajna/etf-research").exists()
    finally:
        if record_only:
            retained_pin.rename(pin)
        retained.rename(target)


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_missing_origin_before_first_freeze_does_not_enable_grant_or_build(tmp_path, capsys, monkeypatch, transfers, platform):
    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    history_result = history(ws, capsys, "--execute", "--personal-research", "--dataset", "原篮子")
    assert not (ws / "PrajnaData/market_data/daily_cycles/native-etf").exists()
    _refuse_legacy_after_missing_origin(ws, capsys, monkeypatch, history_result["etf_handoff_version"])


def test_dataset_intake_requires_explicit_private_execution(tmp_path, capsys, transfers):
    for flag, message in (
        ("--offline", "Select the exact frozen ETF dataset, symbols and personal history interval"),
        ("--preview", "Use --dataset with an explicit --execute --personal-research request"),
    ):
        report = history(tmp_path, capsys, flag, "--personal-research", "--dataset", "十三只", code=2)
        assert report["error"] == message
        assert not transfers and not list(tmp_path.iterdir())


@pytest.mark.parametrize("platform", [True], indirect=True)
def test_managed_intake_does_not_select_existing_warehouse_data(tmp_path, capsys, transfers, platform):
    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    original = ws / "PrajnaData/market_data/existing-native-archive"
    original.write_bytes(b"synthetic original must be left alone")

    refused = history(ws, capsys, "--execute", "--personal-research", "--dataset", "十三只", code=2)

    assert refused["error"] == "Use a fresh managed workspace with its own private ETF data root"
    assert not transfers and not (ws / ".prajna/etf-datasets").exists()
    assert original.read_bytes() == b"synthetic original must be left alone"


@pytest.mark.parametrize("platform", [True], indirect=True)
@pytest.mark.parametrize("legacy", [False, True])
def test_frozen_personal_dataset_issues_only_development_and_checks_source_withdrawal(
    tmp_path, capsys, monkeypatch, transfers, platform, legacy,
):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import date, timedelta
    from pathlib import Path

    from cli_helpers import data_report, repo_root
    from test_v2_etf_builds import no_payload

    from prajna_core.data.etf_personal_dataset import (
        DatasetIntakeError,
        open_personal_discovery,
        prepare_personal_dataset_cut,
    )
    from prajna_core.data.market_versions import read_daily_version_header, read_pack_receipt
    from prajna_core.data.native_cycle_guard import (
        CycleProtectionError,
        guard_personal_dataset_dates,
    )
    from prajna_core.workspace.roots import resolve_workspace

    ws = tmp_path / "managed"
    assert initialize(ws, platform).returncode == 0
    sample = json.loads((repo_root() / "examples/sdk-daily-synthetic.json").read_bytes())

    def invented_sdk(packet):
        first, last, (code,) = transfers[-1]
        start, end = date.fromisoformat(first), date.fromisoformat(last)
        dates = [start + timedelta(days=i) for i in range((end - start).days + 1)]
        packet["calendar"]["rows"] = [[day.isoformat(), str(int(day.weekday() < 5))] for day in dates]
        for group in ("directory", "bars"):
            packet[group] = {code: dict(sample[group]["sh.511260"])}
        packet["directory"][code]["rows"] = [[code, "synthetic", first, "", "5", "1"]]
        packet["bars"][code]["rows"] = [
            [day.isoformat(), code, "10", "11", "8", "9", "9", "100", "950", "3", "1"]
            for day in dates if day.weekday() < 5
        ]

    transfers.amend = invented_sdk
    from prajna_core.data import etf_handoff, etf_members

    def acquire():
        return history(ws, capsys, "--execute", "--personal-research", "--dataset", "十三只", "--symbols",
                       *THIRTEEN, start="2024-04-15", end="2024-04-26")
    with monkeypatch.context() as prior:
        if legacy:
            from test_v2_etf_history import legacy_daily

            legacy_daily(prior)
            archive = etf_handoff.archive_pack_receipt

            def original(root, report):
                report.pop("member_indexes", None)
                return archive(root, report)

            def legacy_publish(_data, _members, *, column_layout):
                return {}

            prior.setattr(etf_members, "publish", legacy_publish)
            prior.setattr(etf_handoff, "archive_pack_receipt", original)
        acquisition = acquire()
    assert len(transfers) == 13
    args = ("etf-dataset", "--name", "十三只", "--warmup", "2", "--discovery-percent", "60")
    date_args = ("etf-dataset", "--name", "十三只", "--warmup", "2", "--discovery-end", "2024-04-21")
    roots = resolve_workspace(ws)
    with no_payload(monkeypatch):
        planned = data_report(ws, capsys, *args)
        assert planned["status"] == "planned"
        assert planned["warmup"] == {"start": "2024-04-15", "sessions": 2}
        assert planned["development"] == {"start": "2024-04-17", "end": "2024-04-22", "sessions": 4}
        assert "validation" not in planned
        dated = data_report(ws, capsys, *date_args)
        assert dated["development"] == {"start": "2024-04-17", "end": "2024-04-19", "sessions": 3}

        def confirm(split, report):
            try:
                return prepare_personal_dataset_cut(roots, "十三只", warmup=2, split=split,
                                                    confirm=report["preview_id"])
            except DatasetIntakeError as error:
                assert "cannot be replaced" in str(error)
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            percent = workers.submit(confirm, {"discovery_percent": 60}, planned)
            inclusive = workers.submit(confirm, {"discovery_end": "2024-04-21"}, dated)
            actual, = [value for result in (percent, inclusive) if (value := result.result(timeout=30)) is not None]
        assert actual["status"] == "recorded"
        if actual["dataset_id"] == planned["dataset_id"]:
            chosen_args, chosen_plan = args, planned
            dev = ["2024-04-17", "2024-04-18", "2024-04-19", "2024-04-22"]
        else:
            chosen_args, chosen_plan = date_args, dated
            dev = ["2024-04-17", "2024-04-18", "2024-04-19"]
        assert actual["dataset_id"] == chosen_plan["dataset_id"]
        assert data_report(ws, capsys, *chosen_args, "--confirm", chosen_plan["preview_id"]) == actual
        data_report(ws, capsys, "etf-dataset", "--name", "十三只", "--warmup", "2",
                    "--discovery-percent", "70", code=2)
        with open_personal_discovery(roots, "十三只", version_id=actual["dataset_id"]) as view:
            assert view.metadata["dev_calendar"] == dev
            assert view.evidence()["exploration_only"]
            with pytest.raises(ValueError, match="outside"):
                view.observations(start="2024-04-22", end="2024-04-23")
            with pytest.raises(ValueError, match="outside"):
                view.member_observations(start="2024-04-22", end="2024-04-23")
        with pytest.raises(DatasetIntakeError, match="no longer open"):
            view.evidence()

    from test_v2_etf_research_bridge import audited_operator

    discover = audited_operator(ws)
    access = ("--dataset", "十三只", "--dataset-version", actual["dataset_id"])
    meta_only = dict(program="prajna-discovery", allowed=set())
    first = discover("etf", "preview", *access, "--strategy", "portfolio_demo",
                     "--template", "permanent", **meta_only)
    assert first["status"] == "planned" and first["dataset_id"] == actual["dataset_id"]
    assert first["symbols"] == sorted(THIRTEEN)
    assert first["development"] == dev
    # A legacy trial under the very same cycle must never appear in this dataset's real listing.
    from prajna_core.data.etf_research_reports import trial_path

    legacy_only = trial_path(roots, first["cycle_id"], "legacy_only")
    legacy_only.mkdir(mode=0o700, parents=True)
    legacy_only.parent.chmod(0o700)
    legacy_only.parent.parent.chmod(0o700)
    assert [path.name for path in legacy_only.parent.iterdir()] == ["legacy_only"]
    blocked = discover("etf", "resume", *access, **meta_only, code=2)
    assert blocked["status"] == "blocked" and "runs" not in blocked
    discover("etf", "resume", *access, "--run", "legacy_only", **meta_only, code=2)
    # Remove only this test's manufactured ambiguity, not a real study or receipt.
    legacy_only.parent.parent.rename(tmp_path / "invented_legacy_reports")
    listing = discover("etf", "resume", *access, **meta_only)
    assert listing["history_status"] == "no_recorded_trials" and listing["runs"] == []
    discover("etf", "resume", *access, "--run", "no_result", **meta_only, code=2)
    discover("etf", "compare", *access, "--run", "no_result", "also_missing", **meta_only, code=2)
    for picker in (("--dataset", "absent"), ("--dataset", "十三只", "--dataset-version", "f" * 64)):
        discover("etf", "resume", *picker, **meta_only, code=2, forbid_cycle_and_result=False)

    source = read_pack_receipt(roots.data, acquisition["etf_handoff_version"])
    pins = source.get("member_indexes")
    dates = {"2024-04-15", "2024-04-16", *dev}
    allowed = {part["sha256"] for version in source["plan"]["versions"]
               for part in read_daily_version_header(roots.data, version)["partitions"]
               if part["table"] in ("daily", "status") and part["date"] in dates}
    opened = set()
    original_open = Path.open

    def only_development(path, *args, **kwargs):
        if path.parent.parent.name in {"daily_sources", "daily_parquet", "daily_clocks"}:
            assert path.parent.parent.name == "daily_parquet" and path.name in allowed
            opened.add(path.name)
        return original_open(path, *args, **kwargs)

    if legacy:
        assert not pins
        with monkeypatch.context() as guard, open_personal_discovery(roots, "十三只") as old:
            guard.setattr(Path, "open", only_development)
            original_projection = old.observations()
        assert opened == allowed
        opened.clear()
        version = acquisition["etf_handoff_version"]
        frozen = {p: p.read_bytes() for base in (ws / ".prajna/etf-datasets", roots.data / "market_data/daily_cycles")
                  for p in base.rglob("*") if p.is_file()}
        assert frozen
        assert acquire() == {**acquisition, "requests": 0, "transfers": []}
        assert len(transfers) == 13
        assert all(p.read_bytes() == body for p, body in frozen.items())
        assert read_pack_receipt(roots.data, version) == source
        pins = etf_members.layout(roots.data, version)
    with monkeypatch.context() as patch, open_personal_discovery(roots, "十三只", version_id=actual["dataset_id"]) as view:
        patch.setattr(Path, "open", only_development)
        projection = view.observations()
        assert not opened
        if legacy:
            assert projection == original_projection
        assert view.member_observations() == projection["observations"]
        narrowed = view.for_scoring(dev[-2], dev[-1])
        reference = narrowed.observations()
        approved = set(reference["warmup"] + reference["dev_calendar"])
        assert approved < dates
        import os

        lake = roots.data / "market_data"
        permitted = {}
        for symbol, pin in pins.items():
            index = json.loads((lake / "etf_indexes" / pin[:2] / pin).read_bytes())
            key = index["file"]
            inode = (lake / "etf_members" / key[:2] / (key + ".parquet")).stat().st_ino
            allowed_spans = {index["footer"]: index["size"]}
            for row in reference["observations"]:
                if row["symbol"] != symbol:
                    continue
                day = row["session"]
                assert day in approved
                col = row["field"].removeprefix("etf_")
                for field in (col, "status_available_at" if col == "suspended" else "available_at"):
                    start, end, _ = index["locations"][day][field]
                    allowed_spans[start] = end
            permitted[inode] = allowed_spans
        pread = os.pread
        seen = set()

        def bounded(fd, size, offset):
            inode = os.fstat(fd).st_ino
            cursor = offset
            while cursor < offset + size:
                cursor = permitted[inode].pop(cursor)
            assert cursor == offset + size
            seen.add(inode)
            return pread(fd, size, offset)

        patch.setattr(os, "pread", bounded)
        assert narrowed.member_observations() == reference["observations"]
        assert seen == set(permitted) and not any(permitted.values())
        assert {row["session"] for row in projection["observations"]} == set(
            projection["warmup"] + projection["dev_calendar"]
        )
        assert {row["symbol"] for row in projection["observations"]} == set(THIRTEEN)
        assert not projection["formal_validation_eligible"] and "validation" not in projection

    with no_payload(monkeypatch):
        shard = source["shards"][0]
        scope = ("--symbols", *shard["securities"], "--fields", "etf_close",
                 "--start", "2024-04-23", "--end", "2024-04-26", "--as-of", "2024-04-26T15:31:00+08:00")
        # The old direct Build operator cannot consume this fresh source or
        # reissue legacy authority for it, even with an ordinary HTTP-free input.
        data_report(ws, capsys, "build-daily", "--version", shard["version_id"], *scope, code=2)
        data_report(ws, capsys, "authorize-etf-research", "--etf-handoff-version", acquisition["etf_handoff_version"],
                    "--research-purpose", "historical_discovery", "--expires-at", "2099-01-01T00:00:00+08:00",
                    *scope, code=2)
        with pytest.raises(CycleProtectionError, match="protected"):
            guard_personal_dataset_dates(roots.data / "market_data", "2024-04-23", "2024-04-23")

        # An interrupted or missing record must not look like an empty cut.
        record, = (roots.data / "market_data/daily_cycles/native-etf").glob("*.json")
        retained = record.with_suffix(".retained")
        record.rename(retained)
        with pytest.raises(CycleProtectionError, match="verify"):
            with open_personal_discovery(roots, "十三只"):
                pytest.fail("a missing freeze record issued an ETF view")
        retained.rename(record)

        # An independently pinned commitment survives rollback of both
        # trailing market-index files. Neither preview nor old confirmation
        # may replace the lost pair or open payload in this condition.
        pin, = record.parent.glob("personal-*.pin")
        old_pin = pin.with_suffix(".retained-pin")
        record.rename(retained)
        pin.rename(old_pin)
        data_report(ws, capsys, *chosen_args, code=2)
        data_report(ws, capsys, *chosen_args, "--confirm", chosen_plan["preview_id"], code=2)
        with pytest.raises(CycleProtectionError, match="verify"):
            with open_personal_discovery(roots, "十三只"):
                pytest.fail("a partial index restore issued an ETF view")
        assert not record.exists() and not pin.exists()
        retained.rename(record)
        old_pin.rename(pin)

        commitment = ws / ".prajna/etf-datasets/origin.json"
        saved = commitment.read_bytes()
        changed = json.loads(saved)
        changed["freeze"]["cycle_id"] = "0" * 64
        commitment.write_text(json.dumps(changed), encoding="utf-8")
        data_report(ws, capsys, *chosen_args, "--confirm", chosen_plan["preview_id"], code=2)
        with pytest.raises(CycleProtectionError, match="verify"):
            with open_personal_discovery(roots, "十三只"):
                pytest.fail("a mismatched origin commitment issued an ETF view")
        commitment.write_bytes(saved)

        revoked = data_report(ws, capsys, "etf-dataset", "--name", "十三只", "--withdraw-source")
        assert revoked["status"] == "completed"
        discover("etf", "resume", *access, **meta_only, code=2)
        with pytest.raises(DatasetIntakeError, match="not current"):
            with open_personal_discovery(roots, "十三只"):
                pytest.fail("a revoked source issued an ETF view")
        named = ("--execute", "--personal-research", "--symbols", *THIRTEEN, "--dataset")
        for alias, end in (("十三只", "2024-04-26"), ("别名", "2024-04-29")):
            refused = history(ws, capsys, *named, alias, start="2024-04-15", end=end, code=2)
            assert refused["error"] == "ETF dataset source permission is not current"
        withdrawal, = (ws / ".prajna/etf-datasets").glob("withdrawn-*.json")
        retained_withdrawal = withdrawal.with_suffix(".retained")
        withdrawal.rename(retained_withdrawal)
        refused = history(ws, capsys, *named, "十三只", start="2024-04-15", end="2024-04-26", code=2)
        assert refused["error"] == "Cannot verify ETF source withdrawals"
        with pytest.raises(DatasetIntakeError, match="withdrawals"):
            with open_personal_discovery(roots, "十三只"):
                pytest.fail("a missing withdrawal record issued an ETF view")
        assert not withdrawal.exists()
        retained_withdrawal.rename(withdrawal)
    assert len(transfers) == 13
    assert not (ws / ".prajna/etf-research").exists()
    _refuse_legacy_after_missing_origin(ws, capsys, monkeypatch, acquisition["etf_handoff_version"],
                                        registry_missing=True)
    _refuse_legacy_after_missing_origin(ws, capsys, monkeypatch, acquisition["etf_handoff_version"],
                                        registry_missing=True, record_only=True)
