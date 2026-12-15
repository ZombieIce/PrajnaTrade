"""One installed operator seam. All market and execution evidence is invented."""

import hashlib
import json
import shutil

import pytest
import yaml
from cli_helpers import assert_hex, repo_root
from test_v2_observed_discovery import MACOS
from test_v2_python_factor import declaration

from prajna_core.data.daily_builds import build_daily
from prajna_core.data.daily_cycles import freeze_daily_cycle
from prajna_core.data.market_versions import import_daily

DAYS = ["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30",
        "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
OWNER = ("--for-strategy", "demo_template")
EXPIRY = "2099-01-01T00:00:00Z"


def fixed_fixture(root, *, stock=False, late_quote=None, late_flag=None, late_day=DAYS[3], final_gap=True):
    package = json.loads((repo_root() / "examples/daily-synthetic.json").read_text())
    package["securities"]["518880"] = package["securities"]["513300"]
    package.update(calendar={d: ["SSE", "SZSE"] for d in DAYS},
                   collected_at=DAYS[-1] + "T16:00:00+08:00", daily=[], status=[])
    record_workspace(root)
    package["calendar"].update({"2026-11-28": [], "2026-11-29": []})
    symbols = ["000066"] if stock else ["513300", "518880"]
    strategy = root / "PrajnaStrategies/demo_template"
    shutil.copytree(repo_root() / "examples/strategies/demo_template", strategy)
    path = strategy / "manifest.yaml"
    config = yaml.safe_load(path.read_text())
    market = "cn_a_share_main_board" if stock else "cn_etf"
    config.update(market=market, benchmark=symbols[-1])
    config["data_requirements"][0].update(market=market, universe=symbols, history_range="auto")
    path.write_text(yaml.safe_dump(config))
    for d, price in zip(DAYS, [10, 12, 12, 18, 18, 18, 18, 18], strict=True):
        for symbol in symbols:
            p = str(20 if symbol == "518880" else price)
            row = {"date": d, "symbol": symbol, "available_at": d + "T15:31:00+08:00"}
            flag = dict(row, st=None, suspended=False)
            if d == late_day and symbol == late_flag:
                flag["available_at"] = d + "T15:31:01+08:00"
            package["status"].append(flag)
            if d == late_day and symbol == late_quote:
                row["available_at"] = d + "T15:31:01+08:00"
            if d != DAYS[4] or not final_gap:
                package["daily"].append(dict(row, open=p, high=p, low=p, close=p, volume=1,
                                             previous_close=None, amount=p, turnover=None))
    src = root / "fixture.json"
    src.write_text(json.dumps(package))
    return src, symbols


def record_workspace(root, data=None):
    """Write the recorded-root portion of setup state for an isolated fixture."""
    from prajna_core.contracts.schema import canonical_json
    from prajna_core.workspace import WorkspaceRoots

    roots = WorkspaceRoots(root, root / "PrajnaTrade", root / "PrajnaStrategies",
                           data if data is not None else root / "PrajnaData", root / ".venv")
    roots.state_path.parent.mkdir(mode=0o700, exist_ok=True)
    fingerprint = hashlib.sha256(json.dumps(roots.to_json(), sort_keys=True).encode()).hexdigest()
    roots.state_path.write_text(canonical_json({
        "schema_version": 1, "repository": "synthetic", "revision": "0" * 40,
        "roots": roots.to_json(), "installation": {"roots_sha256": fingerprint},
    }))


def prepare(root, *, stock=False, opening=True, **scenario):
    src, symbols = fixed_fixture(root, stock=stock, **scenario)
    data = root / "PrajnaData"
    version = import_daily(data, src, hashlib.sha256(src.read_bytes()).hexdigest())
    assert "version_id" in version, version
    prefix = "" if stock else "etf_"
    fields = ["suspended", prefix + "close"] + ([prefix + "open"] if opening else [])
    build = build_daily(data, version["version_id"], symbols=symbols, fields=fields,
                        start=DAYS[0], end=DAYS[-1], as_of=DAYS[-1] + "T16:00:00+08:00")
    return freeze_daily_cycle(data, "pilot", build["build_id"], warmup=1)


def request(factor, cycle, name="etf_returns"):
    study = factor("start", *OWNER, "--factor", name)
    assert not study["computed"]
    return (*OWNER, "--study", study["study_id"], "--name", "pilot", "--cycle", cycle["cycle_id"])


def authorize(factor, req, symbol="513300", day=DAYS[1], *extra):
    return factor("authorize-fixed", *req, "--symbol", symbol, "--session", day,
                  "--expires-at", EXPIRY, *extra)["grant_id"]


@pytest.mark.parametrize(("stock", "field", "symbol"), [(True, "close", "000066"), (False, "etf_close", "513300")])
def test_fixed_first_evaluation_warmup_and_replay_after_upgrade(tmp_path, factor, stock, field, symbol):
    cycle = prepare(tmp_path, stock=stock)
    spec = factor("resolve", "--factor", "returns" if stock else "etf_returns")["definition"]
    old = factor("register", "--factor", "trial", "--definition", json.dumps(spec))
    req = request(factor, cycle, "trial")
    args = ("evaluate-fixed", *req, "--grant", authorize(factor, req, symbol))
    result = factor(*args)
    assert result["status"] == "computed" and result["value"] == pytest.approx(.2)
    assert result["reason"] is None and result["version"] == old["version"]
    assert result["sessions"] == DAYS[:2] and result["inputs"] == spec["inputs"]
    assert result["decision_at"] == DAYS[1] + "T15:31:00+08:00"
    assert result["grade_cap"] == "L3" and result["purpose"] == "discovery_decision"
    assert result["formal_validation_eligible"] is False and result["data_kind"] == "synthetic"
    assert_hex(result["receipt_id"])
    assert DAYS[-1] not in json.dumps(result)
    newer = dict(spec, formula=f"lag({field}, days) / {field} - 1")
    factor("upgrade", "--factor", "trial", "--previous", old["version"], "--definition", json.dumps(newer))
    assert factor(*args) == result
    zero = factor(*args[:-1], authorize(factor, req, symbol, DAYS[2]))
    assert zero["value"] == 0 and zero["reason"] is None
    gap = factor(*args[:-1], authorize(factor, req, symbol, DAYS[4]))
    assert gap["value"] is None and gap["reason"]


def status_fixture(factor, req, key, *, late=None, timing="received_at"):
    statuses = {}
    for symbol in ["513300", "518880"]:
        statuses[symbol] = {}
        for day in DAYS[2:5]:
            item = {"value": "tradable", "economic_at": day + "T09:30:00+08:00",
                    "available_at": day + "T09:31:00+08:00"}
            if day == DAYS[3] and symbol == late:
                item[timing] = day + "T15:31:01+08:00"
            statuses[symbol][day] = item
    return factor("register-open-fixture", *req, "--grant", key, "--fixture",
                  json.dumps({"source": "synthetic-open-v1", "statuses": statuses}))["fixture_version"]


def fit(factor, req, key, version, *, fit_day=DAYS[3]):
    result = factor("authorize-fit", *req, "--grant", key, "--fixture-version", version,
                    "--fit-session", fit_day, "--horizons", "[1,2,3]", "--benchmark", "518880")
    assert result["purpose"] == "discovery_fit" and result["decision_input"] is False
    return factor("fit-fixed", *req, "--grant", result["grant_id"])


def test_open_labels_require_separate_grant_and_actual_maturity(tmp_path, factor):
    req = request(factor, prepare(tmp_path))
    key = authorize(factor, req)
    factor("fit-fixed", *req, "--grant", key, code=2)
    early = fit(factor, req, key, status_fixture(factor, req, key, late="518880"))
    assert early["clipped"] == [3] and early["pending"] == [2]
    row, = early["rows"]
    assert row["entry_session"] == DAYS[2] and row["exit_session"] == DAYS[3]
    assert row["returns"]["raw"]["value"] == pytest.approx(.5)
    assert row["returns"]["excess"]["value"] is None
    assert row["returns"]["excess"]["reason"] == "benchmark:exit:status_not_visible"
    late = status_fixture(factor, req, key, late="513300", timing="available_at")
    assert fit(factor, req, key, late)["rows"][0]["returns"]["raw"]["reason"] == "exit:status_not_visible"
    later = fit(factor, req, key, late, fit_day=DAYS[4])
    assert later["rows"][0]["returns"]["raw"]["mature_at"] == DAYS[3] + "T15:31:01+08:00"
    assert later["rows"][1]["returns"]["raw"]["value"] is None
    assert later["clipped"] == [3] and later["pending"] == []
    factor("evaluate-fixed", *req, "--grant", later["grant_id"], code=2)


def test_close_only_cycle_does_not_imply_approval_for_open_labels(tmp_path, factor):
    req = request(factor, prepare(tmp_path, opening=False))
    key = authorize(factor, req)
    assert factor("evaluate-fixed", *req, "--grant", key)["status"] == "computed"
    result = factor("authorize-fit", *req, "--grant", key, "--fixture-version", "0" * 64,
                    "--fit-session", DAYS[3], "--horizons", "[1]", code=2)
    assert "open" in result["error"]


def _python(factor, cycle, field):
    source = f"""
def compute(window, params):
    assert set(window) == {{"sessions", "fields"}}
    assert window["sessions"] == {DAYS[:2]!r} and set(window["fields"]) == {{"{field}"}}
    first, last = window["fields"]["{field}"]
    return (last - first) * params["days"]
"""
    original = "etf_returns" if field.startswith("etf") else "returns"
    inputs = factor("resolve", "--factor", original)["definition"]["inputs"]
    spec = declaration(factor, source, inputs=inputs)
    factor("register", "--factor", "custom", "--definition", spec)
    lock = factor("prepare-python", "--factor", "custom")["environment_lock"]
    return request(factor, cycle, "custom"), lock


@pytest.mark.isolation
@MACOS
@pytest.mark.parametrize(("stock", "field", "symbol"), [(True, "close", "000066"), (False, "etf_close", "513300")])
def test_python_first_calculation_only_gets_declared_window(tmp_path, factor, stock, field, symbol):
    req, lock = _python(factor, prepare(tmp_path, stock=stock), field)
    key = authorize(factor, req, symbol, DAYS[1], "--environment-lock", lock)
    result = factor("evaluate-fixed", *req, "--grant", key)
    assert result["value"] == 40 and result["environment_lock"] == lock


def test_bad_python_lock_and_worker_failure_never_fall_back(tmp_path, factor, monkeypatch):
    from prajna_core.registry.runner import RestrictedRunner

    req, lock = _python(factor, prepare(tmp_path), "etf_close")
    with monkeypatch.context() as guard:
        guard.setattr("prajna_core.factor.fixed.verify_projection_pins", lambda *a: pytest.fail("read before lock"))
        factor("authorize-fixed", *req, "--symbol", "513300", "--session", DAYS[1],
               "--expires-at", EXPIRY, "--environment-lock", "1" * 64, code=2)
    key = authorize(factor, req, "513300", DAYS[1], "--environment-lock", lock)

    def refuse(*args):
        raise RuntimeError("isolation unavailable")

    monkeypatch.setattr(RestrictedRunner, "factor", refuse)
    assert factor("evaluate-fixed", *req, "--grant", key, code=2)["error"] == "isolation unavailable"


def test_permission_precedes_projection_and_cached_results(tmp_path, factor, monkeypatch):
    cycle = prepare(tmp_path)
    req = request(factor, cycle)
    key = authorize(factor, req)
    result = factor("evaluate-fixed", *req, "--grant", key)
    bad = [cycle["dev_snapshot_id"], cycle["authorization"]["build_id"], result["receipt_id"], "../" + key]

    def forbid(*args):
        pytest.fail("access before grant")

    monkeypatch.setattr("prajna_core.factor.fixed.load_daily_projection", forbid)
    monkeypatch.setattr("prajna_core.factor.fixed.verify_projection_pins", forbid)
    for invalid in bad:
        factor("evaluate-fixed", *req, "--grant", invalid, code=2)
    for index, value in [(1, "wrong"), (3, "0" * 64), (5, "fake"), (7, cycle["dev_snapshot_id"])]:
        factor("evaluate-fixed", *req[:index], value, *req[index+1:], "--grant", key, code=2)
    for symbol, day, expiry in [("000066", DAYS[1], EXPIRY), ("513300", DAYS[0], EXPIRY),
                                ("513300", DAYS[-1], EXPIRY), ("513300", DAYS[1], "2000-01-01T00:00:00Z")]:
        factor("authorize-fixed", *req, "--symbol", symbol, "--session", day, "--expires-at", expiry, code=2)
    for keyname in ["--path", "--cutoff", "--fit-at", "--fields", "--label", "--sample", "--purpose"]:
        with pytest.raises(SystemExit):
            factor("evaluate-fixed", *req, "--grant", key, keyname, "bad")
    (tmp_path / "PrajnaData/factor_studies/decisions").rename(tmp_path / "saved")
    (tmp_path / "PrajnaData/factor_studies/decisions").symlink_to(tmp_path / "saved")
    factor("evaluate-fixed", *req, "--grant", key, code=2)


def test_public_consumer_never_opens_unsplit_or_held_out_payloads(tmp_path, factor, monkeypatch):
    from pathlib import Path

    from prajna_core.data.daily_builds import read_build_manifest
    from prajna_core.data.market_versions import read_daily_version_header

    cycle = prepare(tmp_path)
    req = request(factor, cycle)
    data = tmp_path / "PrajnaData"
    build = read_build_manifest(data, cycle["authorization"]["build_id"])
    meta = read_daily_version_header(data, build["version_id"])
    parts = {(p["date"], p["table"]): p["sha256"] for p in meta["partitions"]}
    forbidden = {sha for (day, _), sha in parts.items() if day in DAYS[5:]} | {meta["package_sha256"]}
    reads = []
    original = Path.open

    def guard(path, mode="r", *args, **kwargs):
        if "r" in mode and data in path.parents:
            assert path.name not in forbidden
            reads.append(path.name)
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guard)
    key = authorize(factor, req)
    assert not set(reads).intersection(parts.values())
    assert cycle["dev_snapshot_id"] not in reads
    args = ("evaluate-fixed", *req, "--grant", key)
    result = factor(*args)
    assert_hex(result["partition_index_id"])
    approved = {parts[d, name] for d in DAYS[:2] for name in ("daily", "status")}
    assert set(reads).intersection(parts.values()) == approved
    assert reads.index(key) < min(reads.index(k) for k in approved)
    assert max(reads.index(k) for k in approved) < reads.index(cycle["dev_snapshot_id"])
    reads.clear()
    fixture = status_fixture(factor, req, key)
    labels = fit(factor, req, key, fixture)
    assert labels["partition_index_id"] != result["partition_index_id"]
    assert cycle["dev_snapshot_id"] not in reads
    assert set(reads).intersection(parts.values()) == {parts[d, name] for d in DAYS[2:4] for name in ("daily", "status")}
    sha = parts[DAYS[1], "daily"]
    path = data / "market_data/daily_parquet" / sha[:2] / sha
    preserved = path.read_bytes()
    for damaged in (None, b"replaced"):
        if damaged is None:
            path.unlink()
        else:
            path.write_bytes(damaged)
        reads.clear()
        factor(*args, code=2)
        assert cycle["dev_snapshot_id"] not in reads
        path.write_bytes(preserved)
    assert factor(*args) == result


def test_no_open_label_or_review_input_at_decision_and_no_untrusted_upgrade(tmp_path, factor, monkeypatch):
    from prajna_core.contracts.schema import canonical_json, digest

    req = request(factor, prepare(tmp_path))
    key = authorize(factor, req)
    path = tmp_path / "PrajnaData/factor_studies/decisions"
    valid = json.loads((path / key).read_bytes())

    def forbid(*args):
        pytest.fail("untrusted authorization reached projection")

    monkeypatch.setattr("prajna_core.factor.fixed.verify_projection_pins", forbid)
    for changes in [{"purpose": "validation"}, {"grade_cap": "L1"}, {"shadow_eligible": True},
                    {"sessions": DAYS}, {"decision_at": DAYS[1] + "T16:00:00+08:00"},
                    {"partition_index_id": "0" * 64}]:
        forged = {**valid, **changes}
        (path / digest(forged)).write_text(canonical_json(forged))
        factor("evaluate-fixed", *req, "--grant", digest(forged), code=2)
    for i, (field, unit) in enumerate([("etf_open", "CNY/unit"), ("etf_nav", "CNY/unit"), ("label", "ratio")]):
        spec = factor("resolve", "--factor", "etf_returns")["definition"]
        spec.update(inputs={field: {"type": "number", "unit": unit}}, formula=f"{field} / lag({field}, days) - 1")
        name = f"refused{i}"
        factor("register", "--factor", name, "--definition", json.dumps(spec), code=2 if field == "label" else 0)
        if field != "label":
            study = factor("start", *OWNER, "--factor", name)
            factor("authorize-fixed", *req[:3], study["study_id"], *req[4:], "--symbol", "513300",
                   "--session", DAYS[1], "--expires-at", EXPIRY, code=2)


def test_fit_cap_binds_fixture_and_expires_before_any_projection(tmp_path, factor, monkeypatch):
    from datetime import UTC, datetime

    req = request(factor, prepare(tmp_path))
    key = authorize(factor, req)
    alt = authorize(factor, req, "518880")
    fixture = status_fixture(factor, req, key)
    args = ("authorize-fit", *req, "--fixture-version", fixture, "--horizons", "[1]")
    factor(*args, "--grant", alt, "--fit-session", DAYS[3], code=2)
    factor(*args, "--grant", key, "--fit-session", DAYS[5], code=2)
    grant = factor(*args, "--grant", key, "--fit-session", DAYS[3])["grant_id"]
    for invalid in ["tradable", {"value": "tradable", "economic_at": DAYS[2] + "T09:30:00+08:00"},
                    {"value": "tradable", "economic_at": DAYS[2] + "T09:30:00+08:00",
                     "available_at": DAYS[2] + "T09:30:00+08:00", "raw": 99}]:
        payload = {"source": "synthetic-open-v1", "statuses": {"513300": {DAYS[2]: invalid}}}
        factor("register-open-fixture", *req, "--grant", key, "--fixture", json.dumps(payload), code=2)

    class Expired:
        @staticmethod
        def now(tz):
            return datetime(2099, 1, 1, tzinfo=UTC)

    monkeypatch.setattr("prajna_core.factor.fixed.datetime", Expired)
    monkeypatch.setattr("prajna_core.factor.fixed.verify_projection_pins", lambda *a: pytest.fail("expired grant"))
    assert "Expired" in factor("evaluate-fixed", *req, "--grant", key, code=2)["error"]
    assert "Expired" in factor("fit-fixed", *req, "--grant", grant, code=2)["error"]


def test_copied_and_shared_lake_grants_cannot_follow_other_workspace(tmp_path, capsys, factor, monkeypatch):
    from prajna_core.factor.cli import main

    first = tmp_path
    cycle = prepare(first)
    req = request(factor, cycle)
    key = authorize(factor, req)
    fixture = status_fixture(factor, req, key)
    granted = factor("authorize-fit", *req, "--grant", key, "--fixture-version", fixture,
                     "--fit-session", DAYS[3], "--horizons", "[1]")["grant_id"]
    expected = factor("evaluate-fixed", *req, "--grant", key)
    labels = factor("fit-fixed", *req, "--grant", granted)
    second = tmp_path / "other"
    second.mkdir(mode=0o700)
    shutil.copytree(first / "PrajnaStrategies", second / "PrajnaStrategies")
    shutil.copytree(first / "PrajnaData", second / "PrajnaData")
    record_workspace(second)

    def invoke(action, *args):
        rc = main([action, "--workspace", str(second), *args])
        return rc, json.loads(capsys.readouterr().out)

    def blocked_read(*args, **kwargs):
        pytest.fail("foreign grant accessed a partition, projection, or cached result")

    with monkeypatch.context() as check:
        check.setattr("prajna_core.factor.fixed.project", blocked_read)
        check.setattr("prajna_core.factor.fixed_fit.read_discovery_open_pins", blocked_read)
        check.setattr("prajna_core.factor.fixed_fit.opening_status", blocked_read)
        for shared in (False, True):
            if shared:
                record_workspace(second, first / "PrajnaData")
            for verb, grant in [("evaluate-fixed", key), ("fit-fixed", granted)]:
                status, refusal = invoke(verb, *req, "--grant", grant)
                assert status == 2 and "workspace" in refusal["error"].lower()
    assert factor("evaluate-fixed", *req, "--grant", key) == expected
    assert factor("fit-fixed", *req, "--grant", granted) == labels

    # An explicit new authority can reuse the private synthetic version, not
    # the other workspace's grants, fit statuses, result or cache identity.
    def independent(action, *args, code=0):
        rc, output = invoke(action, *args)
        assert rc == code, output
        return output

    new_key = authorize(independent, req)
    assert new_key != key
    new_value = independent("evaluate-fixed", *req, "--grant", new_key)
    assert new_value["value"] == expected["value"]
    assert new_value["workspace_ref"] != expected["workspace_ref"]
    assert new_value["receipt_id"] != expected["receipt_id"]
    independent("authorize-fit", *req, "--grant", new_key, "--fixture-version", fixture,
                "--fit-session", DAYS[3], "--horizons", "[1]", code=2)
    new_fixture = status_fixture(independent, req, new_key)
    new_label = fit(independent, req, new_key, new_fixture)
    assert new_label["rows"][0]["returns"]["raw"] == labels["rows"][0]["returns"]["raw"]
    assert new_label["receipt_id"] != labels["receipt_id"]



def test_strategy_package_escape_rejected_before_manifest_load(tmp_path, factor, monkeypatch):
    req = request(factor, prepare(tmp_path))
    key = authorize(factor, req)
    source = tmp_path / "PrajnaStrategies/demo_template"
    outside = tmp_path / "outside"
    source.rename(outside)
    source.symlink_to(outside)

    def blocked_read(*args):
        pytest.fail("loaded package through a symlink before the strategy root check")

    monkeypatch.setattr("prajna_core.registry.packages._read_sources", blocked_read)
    refusal = factor("evaluate-fixed", *req, "--grant", key, code=2)
    assert "symlink" in refusal["error"].lower()


@pytest.mark.parametrize("late", [{"late_quote": "518880"}, {"late_flag": "518880"}])
def test_fit_later_than_signal_recovers_daily_price_or_status_without_widening_decisions(tmp_path, factor, late):
    req = request(factor, prepare(tmp_path, **late))
    key = authorize(factor, req)
    fixture = status_fixture(factor, req, key)
    early = fit(factor, req, key, fixture)
    later = fit(factor, req, key, fixture, fit_day=DAYS[4])
    assert early["rows"][0]["returns"]["raw"]["value"] == pytest.approx(.5)
    assert early["rows"][0]["returns"]["excess"]["value"] is None
    assert later["rows"][0]["returns"]["excess"]["value"] == pytest.approx(.5)
    assert later["rows"][0]["returns"]["excess"]["mature_at"] == DAYS[3] + "T15:31:01+08:00"
    assert later["clipped"] == [3]
    original = authorize(factor, req, "518880", DAYS[3])
    assert factor("evaluate-fixed", *req, "--grant", original)["value"] is None


def test_conflicting_explicit_strategy_clock_refused_before_projection(tmp_path, factor, monkeypatch):
    req = request(factor, prepare(tmp_path))
    fixed = authorize(factor, req)
    strategy = tmp_path / "PrajnaStrategies/demo_template/manifest.yaml"
    manifest = yaml.safe_load(strategy.read_text())
    manifest["schedule_policy"]["signal_cutoff"] = "15:30"
    strategy.write_text(yaml.safe_dump(manifest))

    def forbid(*args):
        pytest.fail("decision projection read at wrong clock")

    monkeypatch.setattr("prajna_core.factor.fixed.verify_projection_pins", forbid)
    assert "clock" in factor("evaluate-fixed", *req, "--grant", fixed, code=2)["error"]
    blocked = factor("authorize-fixed", *req, "--symbol", "513300", "--session", DAYS[1], "--expires-at", EXPIRY,
                     code=2)
    assert "clock" in blocked["error"]


def test_require_current_recorded_workspace_before_decision_or_fit(tmp_path, factor, monkeypatch):
    req = request(factor, prepare(tmp_path))
    key = authorize(factor, req)
    fixture = status_fixture(factor, req, key)
    grant = factor("authorize-fit", *req, "--grant", key, "--fixture-version", fixture,
                   "--fit-session", DAYS[3], "--horizons", "[1]")["grant_id"]

    def forbid(*args):
        pytest.fail("unrecorded workspace reached feature or fit bytes")

    monkeypatch.setattr("prajna_core.factor.fixed.load_daily_projection", forbid)
    monkeypatch.setattr("prajna_core.factor.fixed_fit.read_discovery_open_pins", forbid)
    state = tmp_path / ".prajna/workspace.json"
    state.unlink()
    for verb, ident in (("evaluate-fixed", key), ("fit-fixed", grant)):
        assert "recorded workspace roots" in factor(verb, *req, "--grant", ident, code=2)["error"]


def test_daily_endpoint_one_second_beyond_discovery_cap_never_matures(tmp_path, factor):
    cycle = prepare(tmp_path, late_quote="513300", late_day=DAYS[4], final_gap=False)
    req = request(factor, cycle)
    key = authorize(factor, req)
    evidence = status_fixture(factor, req, key)
    final = fit(factor, req, key, evidence, fit_day=DAYS[4])
    short, long = final["rows"]
    assert short["returns"]["raw"]["value"] == pytest.approx(.5)
    assert long["returns"]["raw"] == {
        "value": None, "reason": "exit:no_visible_observation", "mature_at": None,
    }
    assert final["clipped"] == [3]
