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


def test_incremental_cache_rematches_pending_windows_and_equals_independent_full(tmp_path, capsys, factor):
    research, cycle = bind(tmp_path, capsys, closes={("513300", SESSIONS[3]): "9.9"})
    req = request(factor, cycle, days=2, name="etf_trend")
    old = authorize(factor, req, research, end=SESSIONS[5])
    new = authorize(factor, req, research)
    first = factor("study-etf", *req, "--grant", old["grant_id"])
    assert first["horizons"][0]["pending"] == 1
    run = ("study-etf", *req, "--grant", new["grant_id"])
    appended = factor(*run, "--extend-from", old["grant_id"], "--prior-receipt", first["receipt_id"])
    independent = factor(*run)
    assert appended == independent
    assert appended["horizons"][0]["matched"] == 6 and appended["horizons"][0]["pending"] == 0
    assert appended["signal_cache_id"] != first["signal_cache_id"]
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
