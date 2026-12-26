"""Synthetic, fixed single-ETF study extensions at the operator CLI seam."""

import pytest
from cli_helpers import data_report
from test_v2_etf_momentum import authorize, request
from test_v2_etf_research_bridge import operator  # noqa: F401 - installed CLI audit fixture
from test_v2_factor_fixed import record_workspace
from test_v2_native_etf_cycle_plan import SESSIONS, synthetic_release
from test_v2_native_etf_factor import native_cycle

pytestmark = pytest.mark.usefixtures("isolated_market_roots")


def bind(root, capsys, *, fields=("etf_close", "suspended"), **kwargs):
    record_workspace(root)
    release, _ = synthetic_release(root, capsys, fields=fields, **kwargs)
    return native_cycle(lambda *args: data_report(root, capsys, *args), release, fields=fields)


def test_trend_uses_prior_window_and_same_close_control(tmp_path, capsys, factor):
    research, cycle = bind(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"})
    req = request(factor, cycle, days=2, name="etf_trend")
    fit = authorize(factor, req, research)
    report = factor("study-etf", *req, "--grant", fit["grant_id"])
    assert report["factor"] == "etf_trend" and report["data_kind"] == "synthetic"
    assert not report["decision_input"] and report["executable_open"]["value"] is None
    one = report["horizons"][0]
    assert one["matched"] == 6 and one["selected"] == 1
    assert one["selected_mean"] == pytest.approx(-1 / 11)
    assert one["hold_mean"] == one["timing_mean"] == pytest.approx(-1 / 66)


def test_volume_scope_and_late_volume_are_not_zero_evidence(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    target = "513300"
    research, cycle = bind(tmp_path, capsys, closes={(target, SESSIONS[3]): "9.9"},
                           fields=("etf_close", "suspended", "etf_volume"),
                           claim_overrides={(target, SESSIONS[4], "etf_volume"): {"lower": "15:32:00"}})
    req = request(factor, cycle, name="etf_price_volume")
    with no_payload(monkeypatch):
        fit = authorize(factor, req, research)
    assert fit["selection"]["fields"] == ["etf_close", "etf_volume", "suspended"]
    report = factor("study-etf", *req, "--grant", fit["grant_id"])
    one = report["horizons"][0]
    assert one["matched"] == 5 and one["selected"] == 1
    assert one["selected_mean"] == pytest.approx(-1 / 11)
    assert one["losses"] == {"signal:missing_input:etf_volume": 1}
    assert report["evidence_gaps"] == {"known_after_cutoff": 1}


def test_reject_volume_without_full_field_permission(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    research, cycle = bind(tmp_path, capsys)
    req = request(factor, cycle, name="etf_price_volume")
    with no_payload(monkeypatch):
        reject = authorize(factor, req, research, code=2)
    assert "fields" in reject["error"] and "grant_id" not in reject


def test_predeclared_volatility_threshold_is_pinned_and_not_derived(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    research, cycle = bind(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"})
    req = request(factor, cycle, days=2, name="etf_volatility")
    with no_payload(monkeypatch):
        authorize(factor, req, research, code=2)
        authorize(factor, (*req, "--split-threshold", "NaN"), research, code=2)
        fit = authorize(factor, (*req, "--split-threshold", "0.04"), research)
    result = factor("study-etf", *req, "--grant", fit["grant_id"])
    assert result["signal_rule"] == {"rule": "above", "threshold": .04}
    one = result["horizons"][0]
    assert one["matched"] == 6 and one["selected"] == 3
    assert one["selected_mean"] == pytest.approx(-1 / 33)


@pytest.mark.parametrize("name", ["etf_returns", "etf_breakout"])
def test_returns_and_price_breakout_not_company_events(tmp_path, capsys, factor, name):
    research, cycle = bind(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"})
    req = request(factor, cycle, days=1, name=name)
    fit = authorize(factor, req, research)
    report = factor("study-etf", *req, "--grant", fit["grant_id"])
    one = report["horizons"][0]
    assert one["matched"] == 6 and one["selected"] == 1
    assert one["selected_mean"] == pytest.approx(-1 / 11)
    if name == "etf_breakout":
        assert report["signal_rule"] == {"rule": "price_breakout"}


@pytest.mark.parametrize("diagnostics", [False, True])
def test_incremental_cache_rematches_pending_windows_and_equals_independent_full(tmp_path, capsys, factor, diagnostics):
    research, cycle = bind(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"})
    req = request(factor, cycle, days=2, name="etf_trend")
    study_options = (*req, "--diagnostics") if diagnostics else req
    old = authorize(factor, study_options, research, end=SESSIONS[5])
    new = authorize(factor, study_options, research)
    first = factor("study-etf", *req, "--grant", old["grant_id"])
    assert first["horizons"][0]["pending"] == 1
    run = ("study-etf", *req, "--grant", new["grant_id"])
    appended = factor(*run, "--extend-from", old["grant_id"], "--prior-receipt", first["receipt_id"])
    independent = factor(*run)
    assert appended == independent
    assert appended["horizons"][0]["matched"] == 6 and appended["horizons"][0]["pending"] == 0
    assert appended["signal_cache_id"] != first["signal_cache_id"]
    if diagnostics:
        assert appended["horizons"][0]["diagnostics"]["effective_pairs"] == 6
    assert factor(*run, "--verify", independent["receipt_id"]) == independent


def test_expired_or_cross_scope_prefix_denied_before_payload_and_cache(tmp_path, capsys, factor, monkeypatch):
    from datetime import UTC, datetime

    from test_v2_etf_builds import no_payload

    from prajna_core.factor import fixed

    research, cycle = bind(tmp_path, capsys)
    req = request(factor, cycle, days=2, name="etf_trend")
    early = authorize(factor, req, research, end=SESSIONS[5], expiry="2090-01-01T00:00:00Z")
    prior = factor("study-etf", *req, "--grant", early["grant_id"])
    suffix = ("--extend-from", early["grant_id"], "--prior-receipt", prior["receipt_id"])
    extend = (*req, "--grant", authorize(factor, req, research)["grant_id"])
    wrong = (*req, "--grant", authorize(factor, req, research, symbol="511260")["grant_id"])

    original = fixed.lookup

    def only_grants(roots, group, key):
        assert group == "etf_fits", "A denied request opened the receipt or cache"
        return original(roots, group, key)

    class ExpiredPrefix(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2090, 1, 1, tzinfo=UTC).astimezone(tz)

    with no_payload(monkeypatch):
        monkeypatch.setattr(fixed, "lookup", only_grants)
        assert "same fit scope" in factor("study-etf", *wrong, *suffix, code=2)["error"]
        monkeypatch.setattr(fixed, "datetime", ExpiredPrefix)
        assert "Expired" in factor("study-etf", *extend, *suffix, code=2)["error"]


def test_cache_and_its_sealed_report_do_not_survive_revocation_or_corruption(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    research, cycle = bind(tmp_path, capsys)
    req = request(factor, cycle, days=2, name="etf_trend")
    early = authorize(factor, req, research, end=SESSIONS[5])
    prior = factor("study-etf", *req, "--grant", early["grant_id"])
    run = ("study-etf", *req, "--grant", authorize(factor, req, research)["grant_id"])
    append = (*run, "--extend-from", early["grant_id"], "--prior-receipt", prior["receipt_id"])
    full = factor(*append)
    enough = tmp_path / "PrajnaData/factor_studies" / f"etf_stat_signals-{early['grant_id']}"
    (enough / prior["signal_cache_id"]).write_text("{}")
    with no_payload(monkeypatch):
        rejected = factor(*append, code=2)
        assert "Hash mismatch" in rejected["error"]
    assert factor(*run, "--verify", full["receipt_id"]) == full
    data_report(tmp_path, capsys, "revoke-etf-research", "--research-grant", research)
    with no_payload(monkeypatch):
        assert "revoked" in factor(*append, code=2)["error"]
        assert "revoked" in factor(*run, "--verify", full["receipt_id"], code=2)["error"]


def test_installed_volume_study_reads_only_one_etf_through_fit_cutoff(tmp_path, capsys, operator):  # noqa: F811
    from prajna_core.data.market_versions import read_daily_version_header

    fields = ("etf_close", "etf_volume", "suspended")
    record_workspace(tmp_path)
    release, captures = synthetic_release(tmp_path, capsys, fields=fields, closes={("513300", SESSIONS[3]): "9.9"})
    research, cycle = native_cycle(lambda *args: data_report(tmp_path, capsys, *args), release, fields=fields)

    def factor(*args, **kwargs):
        return operator(*args, program="prajna-factor", **kwargs)

    req = request(factor, cycle, name="etf_price_volume")
    fit = authorize(factor, req, research, end=SESSIONS[5], allowed=set())
    run = ("study-etf", *req, "--grant", fit["grant_id"])
    operator(*run, program="prajna-factor", code=87, blocked_group="daily_parquet")
    pinned = read_daily_version_header(tmp_path / "PrajnaData", captures[1]["version_id"])
    permitted = {p["sha256"] for p in pinned["partitions"]
                 if p["date"] in SESSIONS[2:6] and p["table"] in {"daily", "status"}}
    assert len(permitted) == 8
    result = factor(*run, allowed=permitted)
    assert result["horizons"][0]["selected_mean"] == pytest.approx(-1 / 11)
    assert result["horizons"][0]["pending"] == 1
    assert cycle["validation_boundary"]["start"] not in str(result)


def test_stale_source_expiry_precedes_prefix_cache_or_payload_open(tmp_path, capsys, factor, monkeypatch):
    from datetime import UTC, datetime

    from test_v2_etf_builds import no_payload

    from prajna_core.data import etf_research_grants
    from prajna_core.factor import fixed

    research, cycle = bind(tmp_path, capsys, source_expiry="2050-01-01T00:00:00+08:00")
    req = request(factor, cycle, days=2, name="etf_trend")
    old = authorize(factor, req, research, end=SESSIONS[5])
    prior = factor("study-etf", *req, "--grant", old["grant_id"])
    new = authorize(factor, req, research)
    command = ("study-etf", *req, "--grant", new["grant_id"], "--extend-from", old["grant_id"],
               "--prior-receipt", prior["receipt_id"])

    class AfterSourceExpiry:
        @staticmethod
        def now(zone):
            return datetime(2050, 1, 2, tzinfo=UTC).astimezone(zone)

    lookup = fixed.lookup

    def deny_cache(roots, group, key):
        assert group == "etf_fits"
        return lookup(roots, group, key)

    with no_payload(monkeypatch):
        monkeypatch.setattr(fixed, "lookup", deny_cache)
        monkeypatch.setattr(etf_research_grants, "datetime", AfterSourceExpiry)
        assert "expir" in factor(*command, code=2)["error"].lower()


def test_revised_frozen_source_version_does_not_reuse_signal_prefix(tmp_path, capsys, factor, monkeypatch):
    from test_v2_etf_builds import no_payload

    research, cycle = bind(tmp_path, capsys)
    req = request(factor, cycle, days=2, name="etf_trend")
    early = authorize(factor, req, research, end=SESSIONS[5])
    prior = factor("study-etf", *req, "--grant", early["grant_id"])
    replacement, _ = synthetic_release(tmp_path, capsys, revision_tag="changed-price",
                                       closes={("513300", SESSIONS[3]): "9.9"})
    newer, next_cycle = native_cycle(lambda *args: data_report(tmp_path, capsys, *args), replacement, name="later")
    next_req = request(factor, next_cycle, days=2, name="etf_trend")
    new = authorize(factor, next_req, newer)
    assert new["version_id"] != early["version_id"]
    run = ("study-etf", *next_req, "--grant", new["grant_id"])
    with no_payload(monkeypatch):
        denied = factor(*run, "--extend-from", early["grant_id"], "--prior-receipt", prior["receipt_id"], code=2)
    assert "same fit scope" in denied["error"]
    assert factor(*run)["horizons"][0]["selected_mean"] == pytest.approx(-1 / 11)


def test_extended_returns_diagnostics_use_existing_mature_association_cohort(tmp_path, capsys, factor):
    prices = {("513300", SESSIONS[i]): "9.9" if i % 2 else "9" for i in range(2, 10)}
    research, cycle = bind(tmp_path, capsys, closes=prices)
    req = request(factor, cycle, days=1, name="etf_returns")
    fit = authorize(factor, (*req, "--diagnostics", "--rolling-sessions", "3", "--rolling-min-pairs", "3"), research)
    run = ("study-etf", *req, "--grant", fit["grant_id"])
    r = factor(*run)
    assert r["schema"] == "etf-stat-report-v2"
    one = r["horizons"][0]
    # +10% is always followed by -1/11, vice versa.
    assert one["diagnostics"]["full"]["pearson"]["value"] == pytest.approx(-1)
    assert one["diagnostics"]["full"]["spearman"]["value"] == pytest.approx(-1)
    assert one["diagnostics"]["effective_pairs"] == one["matched"] == 6
    assert one["diagnostics"]["regression"]["slope"] == pytest.approx(-1)
    assert one["diagnostics"]["regression"]["r_squared"] == pytest.approx(1)
    assert one["diagnostics"]["rolling"]["windows"][-1]["regression"]["slope"] == pytest.approx(-1)
    profile = r["factor_profile"]
    assert profile["summary"]["observations"] == 7 and profile["summary"]["missing_rate"] == 0
    assert profile["summary"]["mean"] == pytest.approx((4 * .1 - 3 / 11) / 7)
    assert profile["summary"]["quantiles"]["0.50"] == pytest.approx(.1)
    assert profile["autocorrelation"][0]["pairs"] == 6
    assert profile["autocorrelation"][0]["value"] == pytest.approx(-1)
    assert r["executable_open"]["value"] is None
    assert factor(*run, "--verify", r["receipt_id"]) == r


def test_strata_are_assigned_using_only_past_uncompacted_signals(tmp_path, capsys, factor):
    prices = dict(zip((("513300", day) for day in SESSIONS[2:10]),
                      ("9", "9", "9.1", "9", "9.2", "9.3", "9", "9.5"), strict=True))
    research, cycle = bind(tmp_path, capsys, closes=prices)
    req = request(factor, cycle, name="etf_returns")
    fit = authorize(factor, (*req, "--quantile-lookback", "3", "--quantile-min-history", "3"), research)
    result = factor("study-etf", *req, "--grant", fit["grant_id"])
    strata = result["horizons"][0]["quantile_strata"]
    # D6 exceeds all three prior returns; D7 is between Q1 and median;
    # D8 is below Q1. D9's unobservable label is not assigned a return.
    assert [group["pairs"] for group in strata["groups"]] == [1, 1, 0, 1]
    assert [group["mean"] for group in strata["groups"]] == [
        pytest.approx(.5 / 9), pytest.approx(-.3 / 9.3), None, pytest.approx(.1 / 9.2),
    ]
    assert strata["unassigned"] == {"insufficient_past_history": 3}
    assert strata["top_minus_bottom"] == pytest.approx(.1 / 9.2 - .5 / 9)
    assert strata["classified_pairs"] == 3


def test_breakout_episode_dedup_and_spacing_happen_before_fit_labels(tmp_path, capsys, factor):
    prices = dict(zip((("513300", day) for day in SESSIONS[2:10]),
                      ("9", "9", "9.1", "9.2", "9", "9.5", "9.4", "9.8"), strict=True))
    research, cycle = bind(tmp_path, capsys, closes=prices)
    req = request(factor, cycle, name="etf_breakout")
    fit = authorize(factor, (*req, "--event-spacing", "5"), research)
    result = factor("study-etf", *req, "--grant", fit["grant_id"])
    report = result["price_event_signals"]
    assert report["selected_on_decision_axis"] == 2
    assert report["ignored"] == {"continuing_episode": 1, "minimum_spacing": 1}
    one = result["horizons"][0]
    # The second distinct event is on the clipped last session.
    assert one["price_events"]["paired"] == 1
    assert one["price_events"]["mean"] == pytest.approx(.1 / 9.1)
    assert one["price_events"]["event_minus_always_hold"] == pytest.approx(.1 / 9.1 - one["hold_mean"])
    assert one["quantile_strata"] == {"reason": "binary_price_event"}


def test_stationarity_extra_is_explicit_uses_contiguous_history_and_replays(tmp_path, capsys, factor):
    from datetime import date, timedelta

    from test_v2_etf_field_evidence import FUNDS
    from test_v2_factor_fixed import EXPIRY
    from test_v2_native_etf_cycles import cycle_args

    record_workspace(tmp_path)
    dates = [date(2024, 4, 1) + timedelta(days=i) for i in range(105)]
    days = [d.isoformat() for d in dates if d.weekday() < 5]
    # One status gap splits the sample. The longer suffix remains long
    # enough for both tests; the missing session cannot be compacted away.
    prices = {("513300", d): f"{9 + ((i * 37 + i * i * 11) % 101) / 100:.2f}" for i, d in enumerate(days)}
    release, _ = synthetic_release(tmp_path, capsys, dates=dates, evidence_sessions=len(days), closes=prices,
                                   claim_overrides={("513300", days[5], "suspended"): {"lower": "15:32:00"}})

    def data(*cmd):
        return data_report(tmp_path, capsys, *cmd)

    selected = ("--symbols", *FUNDS, "--fields", "etf_close", "suspended", "--start", days[0], "--end", days[-1],
                "--as-of", days[-1] + "T15:31:00+08:00")
    research = data("authorize-etf-research", "--etf-handoff-version", release["etf_handoff_version"],
                    "--research-purpose", "historical_discovery", "--allow-l3", *selected, "--expires-at", EXPIRY)
    key = research["grant_id"]
    build = data("build-daily", "--cycle-reference", "--research-grant", key, *selected)
    cycle = data(*cycle_args(build["build_id"], key))
    req = request(factor, cycle, name="etf_returns")

    def run(end):
        fit = authorize(factor, (*req, "--stationarity"), key, end=end)
        args = ("study-etf", *req, "--grant", fit["grant_id"])
        return factor(*args), args

    short, _ = run(cycle["development"][12])
    assert short["factor_profile"]["stationarity"]["adf"]["reason"] == "insufficient_contiguous_history"
    report, args = run(cycle["development"][-1])
    stationarity = report["factor_profile"]["stationarity"]
    settings = report["analysis_policy"]["stationarity"]
    assert settings["backend"] == "statsmodels" and settings["version"] == "0.15.0"
    assert settings["regression"] == "c"
    assert stationarity["segment_sessions"] == report["development_sessions"] - 4
    assert stationarity["segment_sessions"] < report["factor_profile"]["summary"]["observations"]
    assert stationarity["adf"]["lag_sessions"] == 1 and stationarity["kpss"]["lag_sessions"] == 4
    for method in ("adf", "kpss"):
        assert stationarity[method]["reason"] is None and 0 <= stationarity[method]["p_value"] <= 1
    assert factor(*args, "--verify", report["receipt_id"]) == report


def test_stationarity_missing_optional_dependency_denies_fit_before_payload(tmp_path, capsys, factor, monkeypatch):
    from importlib.metadata import PackageNotFoundError

    from test_v2_etf_builds import no_payload

    from prajna_core.factor import etf_stationarity

    research, cycle = bind(tmp_path, capsys)
    req = request(factor, cycle, name="etf_returns")

    def missing(name):
        raise PackageNotFoundError(name)

    with no_payload(monkeypatch):
        monkeypatch.setattr(etf_stationarity, "version", missing)
        rejected = authorize(factor, (*req, "--stationarity"), research, code=2)
        assert "factor-diagnostics" in rejected["error"] and "grant_id" not in rejected
        assert authorize(factor, req, research)["status"] == "authorized"


def test_installed_one_day_trend_never_opens_unused_warmup_and_replays(tmp_path, capsys, operator):  # noqa: F811
    from prajna_core.data.market_versions import read_daily_version_header

    record_workspace(tmp_path)
    release, captures = synthetic_release(tmp_path, capsys)
    research, cycle = native_cycle(lambda *args: data_report(tmp_path, capsys, *args), release)

    def factor(*args, **opts):
        return operator(*args, program="prajna-factor", **opts)

    req = request(factor, cycle, days=1, name="etf_trend")
    end = SESSIONS[5]
    fit = authorize(factor, req, research, end=end, allowed=set())
    pinned = read_daily_version_header(tmp_path / "PrajnaData", captures[1]["version_id"])
    reads = {p["sha256"] for p in pinned["partitions"]
             if p["date"] in SESSIONS[3:6] and p["table"] in {"daily", "status"}}
    assert len(reads) == 6
    run = ("study-etf", *req, "--grant", fit["grant_id"])
    report = factor(*run, allowed=reads)
    assert len(cycle["warmup"]) == 2 and report["warmup_used"] == 0
    assert report["selection"]["start"] == SESSIONS[3]
    resumed = factor("resume", "--study", req[1], allowed=set())
    assert resumed["resolution"]["parameters"] == {"days": 1}
    assert factor(*run, "--verify", report["receipt_id"], allowed=reads) == report
    older = authorize(factor, req, research, end=SESSIONS[4], allowed=set())
    earlier_reads = {p["sha256"] for p in pinned["partitions"]
                     if p["date"] in SESSIONS[3:5] and p["table"] in {"daily", "status"}}
    prior = factor("study-etf", *req, "--grant", older["grant_id"], allowed=earlier_reads)
    assert factor(*run, "--extend-from", older["grant_id"], "--prior-receipt", prior["receipt_id"],
                  allowed=reads) == report


@pytest.mark.parametrize(("field", "invalid"), [("scope", None), ("scope", "shadow"), ("data_kind", "real")])
def test_installed_cache_requires_inherited_scope_even_with_intact_hash(tmp_path, capsys, operator, field, invalid):  # noqa: F811
    from prajna_core.factor import fixed
    from prajna_core.workspace import resolve_workspace

    research, cycle = bind(tmp_path, capsys)

    def factor(*args, **opts):
        return operator(*args, program="prajna-factor", **opts)

    req = request(factor, cycle, days=2, name="etf_trend")
    old = authorize(factor, req, research, end=SESSIONS[5], allowed=set())
    new = authorize(factor, req, research, allowed=set())
    prior = factor("study-etf", *req, "--grant", old["grant_id"])
    roots = resolve_workspace(tmp_path)
    cache_group = f"etf_stat_signals-{old['grant_id']}"
    report_group = f"etf_stat_receipts-{old['grant_id']}"
    packet = fixed.lookup(roots, cache_group, prior["signal_cache_id"])
    # Re-seal the invented malformed content under a correct content hash.
    # A checksum failure cannot stand in for a policy failure.
    malformed = {**packet, "scope": old["scope"], "data_kind": old["data_kind"]}
    if invalid is None:
        del malformed[field]
    else:
        malformed[field] = invalid
    forged = fixed.record(roots, cache_group, malformed)
    rebound = {**fixed.lookup(roots, report_group, prior["receipt_id"]), "signal_cache_id": forged}
    rebound_id = fixed.record(roots, report_group, rebound)
    blocked = factor("study-etf", *req, "--grant", new["grant_id"], "--extend-from", old["grant_id"],
                     "--prior-receipt", rebound_id, allowed=set(), code=2)
    assert "fit scope" in blocked["error"]
    assert packet["scope"] == old["scope"] == "fixed_etf_discovery"
    assert packet["data_kind"] == old["data_kind"] == "synthetic"
