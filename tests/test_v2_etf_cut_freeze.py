"""Only an exact confirmed synthetic ETF cut can add a native cycle."""

import pytest
from cli_helpers import data_report
from test_v2_etf_builds import no_payload
from test_v2_etf_history import history, transfers  # noqa: F401
from test_v2_etf_prepare import PRICES, granted
from test_v2_etf_research_bridge import operator  # noqa: F401
from test_v2_native_etf_cycle_plan import SESSIONS
from test_v2_native_etf_cycles import registration

pytestmark = pytest.mark.usefixtures("isolated_market_roots")
SPLIT = {"discovery_end": "2024-04-06"}


def _options(request):
    return ("etf", "freeze-cut", "--name", request["name"], "--research-grant", request["research_grant"],
            "--warmup", str(request["warmup"]), "--discovery-end", SPLIT["discovery_end"])


def _records(roots):
    return {p.name: p.read_bytes() for p in (roots.data / "market_data/daily_cycles/native-etf").glob("*.json")}


def _builds(roots):
    return {p.name: p.read_bytes() for p in (roots.data / "market_data/daily_builds").glob("*/*") if p.is_file()}


@pytest.mark.parametrize("registered", [False, True])
def test_installed_explicit_confirmation_preserves_exact_reference(tmp_path, capsys, operator, registered):  # noqa: F811
    roots, request = granted(tmp_path, capsys)
    if registered:
        data_report(tmp_path, capsys, *registration(request["research_grant"], fields=PRICES))
    base = _builds(roots)
    args = _options(request)
    options = dict(program="prajna-discovery", allowed=set())
    plan = operator(*args, **options)
    assert plan["status"] == "planned" and "validation" not in plan and "validation_boundary" not in plan
    assert plan["window"]["score_end"] == SESSIONS[4]
    assert not _records(roots) and _builds(roots) == base
    invalid = operator(*args[:-1], "2024-04-08", "--preview-id", plan["preview_id"], **options, code=2)
    assert invalid["status"] == "blocked" and not _records(roots) and _builds(roots) == base
    result = operator(*args, "--preview-id", plan["preview_id"], **{**options,
                      "metadata_writes": ("daily_builds", "daily_cycles")})
    after = _records(roots)
    assert result["status"] == "recorded" and not result["reused_cycle"] and len(after) == 1
    assert result["window"]["score_end"] == SESSIONS[4] and "validation_boundary" not in result
    build = _builds(roots)
    assert len(build) == 1 and (not registered or build == base)
    same = operator(*args, "--preview-id", plan["preview_id"], **options)
    assert same["reused_cycle"] and same["cycle_id"] == result["cycle_id"]
    assert _records(roots) == after and _builds(roots) == build
    operator(*args, **options, code=2)
    reopened = operator("etf", "resume", "--name", request["name"], "--research-grant",
                        request["research_grant"], "--cycle", result["cycle_id"], **options)
    assert reopened["cycle_id"] == result["cycle_id"]
    assert _records(roots) == after


def test_normal_build_failure_never_appends_and_cycle_failure_keeps_exact_build(tmp_path, capsys, monkeypatch):
    from prajna_core.data import etf_prepare, etf_research_cycles

    roots, request = granted(tmp_path, capsys)
    arguments = {**request, "split": SPLIT}
    with no_payload(monkeypatch):
        plan = etf_prepare.prepare_etf_cut(roots, **arguments)
        commit = {**arguments, "preview_id": plan["preview_id"]}

        def fail(*args, **kwargs):
            raise OSError("synthetic pre-publication fault")

        with monkeypatch.context() as patch:
            patch.setattr(etf_prepare, "archive_build", fail)
            with pytest.raises(OSError, match="synthetic"):
                etf_prepare.prepare_etf_cut(roots, **commit)
        assert not _builds(roots) and not _records(roots)
        with monkeypatch.context() as patch:
            patch.setattr(etf_research_cycles, "append_cycle", fail)
            with pytest.raises(OSError, match="synthetic"):
                etf_prepare.prepare_etf_cut(roots, **commit)
        preserved = _builds(roots)
        assert len(preserved) == 1 and not _records(roots)
        recovered = etf_prepare.prepare_etf_cut(roots, **commit)
    assert recovered["status"] == "recorded" and _builds(roots) == preserved


def test_stale_authority_and_old_receipts_remain_unchanged(tmp_path, capsys, monkeypatch):
    from prajna_core.data import etf_prepare

    roots, request = granted(tmp_path, capsys)
    with no_payload(monkeypatch):
        plan = etf_prepare.prepare_etf_cut(roots, **request, split=SPLIT)
        # A normally published older/default cycle cannot be relabeled as this confirmation.
        prior = etf_prepare.prepare_etf_discovery(roots, **request)
        original = _records(roots)
        assert prior["status"] == "recorded"
        with pytest.raises(ValueError):
            etf_prepare.prepare_etf_cut(roots, **request, split=SPLIT, preview_id=plan["preview_id"])
        with pytest.raises(ValueError):
            etf_prepare.prepare_etf_cut(roots, **{**request, "research_grant": "b" * 64}, split=SPLIT,
                                        preview_id=plan["preview_id"])
    assert _records(roots) == original


def test_owner_mismatch_and_expiry_after_build_publish_fail_closed(tmp_path, capsys, monkeypatch):
    from datetime import UTC, datetime
    from prajna_core.data import etf_prepare, etf_research_grants
    from prajna_core.workspace.roots import resolve_workspace
    from test_v2_factor_fixed import record_workspace

    roots, request = granted(tmp_path, capsys)
    foreign = tmp_path / "other"
    foreign.mkdir()
    record_workspace(foreign)
    original = etf_prepare.archive_build

    class ExpiredClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2100, 1, 1, tzinfo=UTC).astimezone(tz)

    def archive_then_expire(*args, **kwargs):
        saved = original(*args, **kwargs)
        monkeypatch.setattr(etf_research_grants, "datetime", ExpiredClock)
        return saved

    with no_payload(monkeypatch):
        plan = etf_prepare.prepare_etf_cut(roots, **request, split=SPLIT)
        commit = {**request, "split": SPLIT, "preview_id": plan["preview_id"]}
        with pytest.raises(ValueError):
            etf_prepare.prepare_etf_cut(resolve_workspace(foreign, data_root=roots.data), **commit)
        assert not _builds(roots) and not _records(roots)
        monkeypatch.setattr(etf_prepare, "archive_build", archive_then_expire)
        with pytest.raises(ValueError, match="expired"):
            etf_prepare.prepare_etf_cut(roots, **commit)
    assert len(_builds(roots)) == 1 and not _records(roots)


def test_same_confirmation_two_writers_publish_one_cycle(tmp_path, capsys, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from prajna_core.data import etf_prepare

    roots, request = granted(tmp_path, capsys)
    original = etf_prepare.archive_build
    rendezvous = Barrier(2)

    def stage(*args, **kwargs):
        complete = original(*args, **kwargs)
        rendezvous.wait(timeout=20)
        return complete

    monkeypatch.setattr(etf_prepare, "archive_build", stage)
    with no_payload(monkeypatch):
        preview = etf_prepare.prepare_etf_cut(roots, **request, split=SPLIT)
        def confirm():
            return etf_prepare.prepare_etf_cut(roots, **request, split=SPLIT, preview_id=preview["preview_id"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(confirm) for _ in range(2)]
            results = [task.result(timeout=30) for task in tasks]
    assert sorted(result["reused_cycle"] for result in results) == [False, True]
    assert len({result["cycle_id"] for result in results}) == len(_records(roots)) == len(_builds(roots)) == 1


def test_new_boundary_won_between_build_and_cycle_does_not_get_overwritten(tmp_path, capsys, monkeypatch):
    from argparse import Namespace

    from prajna_core.data import etf_prepare, etf_research_cycles

    roots, request = granted(tmp_path, capsys)
    alternate = {**request, "name": "independent"}
    alternate_split = {"discovery_end": "2024-04-08"}
    original = etf_prepare.archive_build
    early = etf_prepare.prepare_etf_cut(roots, **request, split=SPLIT)
    later = etf_prepare.prepare_etf_cut(roots, **alternate, split=alternate_split)
    committed = []

    def finish_other_cut(*args, **kwargs):
        build = original(*args, **kwargs)
        cli = Namespace(**alternate, build=build, signal_cutoff=None)
        committed.append(etf_research_cycles.freeze_native_etf_cycle(
            roots, cli, {}, portfolio=True, reuse_alias=True, split=alternate_split, preview_id=later["preview_id"],
        ))
        return build

    monkeypatch.setattr(etf_prepare, "archive_build", finish_other_cut)
    with no_payload(monkeypatch), pytest.raises(ValueError, match="frozen ETF boundary"):
        etf_prepare.prepare_etf_cut(roots, **request, split=SPLIT, preview_id=early["preview_id"])
    assert len(committed) == len(_records(roots)) == len(_builds(roots)) == 1
    assert committed[0]["status"] == "recorded"


def test_native_short_confirmation_cannot_issue_token_or_append_to_existing_build(tmp_path, capsys, monkeypatch):
    from argparse import Namespace

    from prajna_core.data.etf_research_builds import authorize_research_access
    from prajna_core.data.etf_research_cycles import freeze_native_etf_cycle, preview_native_etf_cycle

    roots, request = granted(tmp_path, capsys)
    key = request["research_grant"]
    build = data_report(tmp_path, capsys, *registration(key, fields=PRICES))["build_id"]
    access = authorize_research_access(roots, key, portfolio=True)
    selected = access.selection(access.grant["selection"], fields=PRICES)
    before = _builds(roots)
    split = {"discovery_end": SESSIONS[3]}  # One scoring session after common anchor and warmup.
    with no_payload(monkeypatch):
        preview, _ = preview_native_etf_cycle(access, request["name"], selected, request["warmup"],
                                              split=split, confirm_cut=True)
        result = freeze_native_etf_cycle(roots, Namespace(**request, build=build, signal_cutoff=None), {},
                                         portfolio=True, reuse_alias=True, split=split, preview_id="a" * 64)
    assert preview == {"status": "partial", "reason": "insufficient_discovery_after_warmup"}
    assert result["status"] == "partial" and result["reason"] == preview["reason"]
    assert not _records(roots) and _builds(roots) == before


@pytest.mark.parametrize("flag, amount, cutoff", [
    ("--discovery-percent", "20", "2024-04-05"),
    ("--holdout-years", "1", "2023-01-12"),
])
def test_installed_percentage_and_years_freeze_exact_verified_date(
    tmp_path, capsys, operator, transfers, flag, amount, cutoff,  # noqa: F811
):
    if flag == "--holdout-years":
        from datetime import date, timedelta
        from prajna_core.workspace.roots import resolve_workspace
        from test_v2_factor_fixed import record_workspace
        from test_v2_native_etf_cycles import grant_args

        record_workspace(tmp_path)
        first, last = date(2023, 1, 2), date(2024, 1, 12)
        def populated(packet):
            start, end, (code,) = transfers[-1]
            low, high = date.fromisoformat(start), date.fromisoformat(end)
            dates = [low + timedelta(days=i) for i in range((high - low).days + 1)]
            packet["calendar"]["rows"] = [[d.isoformat(), str(int(d.weekday() < 5))] for d in dates]
            packet["directory"][code]["rows"] = [[code, "invented", first.isoformat(), "", "5", "1"]]
            packet["bars"][code]["rows"] = [
                [d.isoformat(), code, "10", "11", "8", "9", "9", "100", "950", "3", "1"]
                for d in dates if d.weekday() < 5
            ]

        transfers.amend = populated
        publication = history(tmp_path, capsys, "--execute", "--personal-research",
                              start=first.isoformat(), end=last.isoformat())
        args = list(grant_args(publication, fields=PRICES))
        for flag_name, value in (("--start", first), ("--end", last), ("--as-of", f"{last}T15:31:00+08:00")):
            args[args.index(flag_name) + 1] = str(value)
        key = data_report(tmp_path, capsys, *args)["grant_id"]
        roots, request = resolve_workspace(tmp_path), {"name": "preview", "research_grant": key, "warmup": 2}
    else:
        roots, request = granted(tmp_path, capsys)
    args = _options(request)[:-2]
    opts = dict(program="prajna-discovery", allowed=set())
    by_date = operator(*args, "--discovery-end", cutoff, **opts)
    preview = operator(*args, flag, amount, **opts)
    assert preview["window"] == by_date["window"] and preview["window"]["score_end"] == cutoff
    assert preview["scoring_sessions"] == by_date["scoring_sessions"]
    assert preview["preview_id"] != by_date["preview_id"] and not _records(roots)
    result = operator(*args, flag, amount, "--preview-id", preview["preview_id"],
                      **{**opts, "metadata_writes": ("daily_builds", "daily_cycles")})
    assert result["status"] == "recorded" and result["window"] == preview["window"] and len(_records(roots)) == 1
